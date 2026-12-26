"""Zápis predikcí, per-okno vyhodnocení a přepočet vah (#282).

Tři fáze, které na sebe navazují:

1. **Predikce** vzniká z klasifikace (immutable, S11 — nese `classification_version`).
2. **Outcome** se zapíše, jakmile existuje reakce; jeden řádek na okno.
3. **Váhy** se přepočítají z outcomes v klouzavém okně a vstupují do skóre.

Fáze 2 a 3 jsou oddělené schválně: reakce se dopočítávají zpětně, takže
outcome může přijít dlouho po predikci, a váhy se nesmí opírat o to, co
zrovna doběhlo.
"""

import datetime as dt
import logging
from typing import Any

from sqlalchemy import and_, case, delete, exists, func, insert, or_, select
from sqlalchemy.engine import Engine
from sqlalchemy.sql.elements import ColumnElement

from gexlens_engine.storage.sentiment import (
    REACTION_ALL_WINDOWS,
    news_classifications,
    news_events,
    news_prediction_outcomes,
    news_predictions,
    news_reactions,
    news_weights,
    outcome_reaction_onclause,
    outcome_window_clean,
    publication_time_known_sql,
    reaction_contaminated,
    reaction_ret,
    unpivot_reaction,
)
from gexlens_news.predictions import (
    DEFAULT_PRIMARY_WINDOW_MIN,
    DEFAULT_ROLLING_DAYS,
    HitCount,
    compute_weights,
)

logger = logging.getLogger(__name__)

#: Denní cesta vyhodnocení (#1996, varianta A): predikce zpráv z posledních 21 dní
#: nebo založené za posledních 21 dní. Nejdelší okno reakce je 10 dní
#: (`REACTION_DAILY_WINDOWS` 14 400 min), zbytek je rezerva na svátky a odklady
#: (`deferred_*`). Starší změny dožene noční průchod (`evaluate(full=True)`).
EVALUATE_RECENT_DAYS = 21
#: Predikcí na dávku vyhodnocení: hotové klíče a řádky reakcí jen pro dávku
EVALUATE_BATCH = 5000


def _has_pending_window(first_id: int, last_id: int) -> ColumnElement[bool]:
    """Řádek reakce má okno, které `pending_outcomes` může zapsat (#2002).

    Předfiltr v SQL: změřené (`ret_<w>`), nekontaminované okno bez outcome
    téže predikce a symbolu. Smí jen ubrat řádky, ze kterých by stejně nic
    nevzniklo; o zápisu dál rozhoduje pravidlo v `pending_outcomes`.
    Kontaminace jako `bool(cont_<w>)` v `unpivot_reaction`: NULL je čisté okno.
    Porovnává se okno po okně, ne počty: outcome okna, které po vyhodnocení
    přešlo na kontaminované, v DB zůstává (#1708) a srovnání počtů by nové
    okno téže reakce schovalo.

    Rozsah `first_id`–`last_id` dávky v poddotazu nic nemění na výsledku
    (predikce dávky v něm leží), jen plánovači PG dovolí číst outcomes dávky
    přes PK: bez něj staví pro každé okno hash z celé tabulky (3,7 M řádků,
    8 × ~0,5 s na dávku).
    """
    return or_(
        *(
            and_(
                reaction_ret(window).is_not(None),
                reaction_contaminated(window).is_not(True),
                ~exists().where(
                    news_prediction_outcomes.c.prediction_id.between(first_id, last_id),
                    news_prediction_outcomes.c.prediction_id == news_predictions.c.id,
                    news_prediction_outcomes.c.symbol == news_reactions.c.symbol,
                    news_prediction_outcomes.c.window_min == window,
                ),
            )
            for window in REACTION_ALL_WINDOWS
        )
    )


def outcome_of(predicted_dir: int, ret_bp: float) -> tuple[int, bool]:
    """Realizovaný směr a správnost predikce z výnosu okna.

    Jediný zdroj pro vyhodnocení (`PredictionJob.evaluate`) i retro přehodnocení
    po změně měření reakce (`scripts/remeasure_reactions_1502.py`). Agregace vah
    (`PredictionJob.load_hit_counts`) počítá trefy v SQL podle téhož pravidla;
    shodu hlídá test ekvivalence v `test_predictions.py` (#1962).
    """
    realized = 1 if ret_bp > 0 else (-1 if ret_bp < 0 else 0)
    return realized, bool(predicted_dir != 0 and predicted_dir == realized)


class PredictionJob:
    """Predikce z klasifikace + jejich vyhodnocení proti naměřeným reakcím."""

    def __init__(
        self,
        engine: Engine,
        *,
        primary_window_min: int = DEFAULT_PRIMARY_WINDOW_MIN,
        rolling_days: int = DEFAULT_ROLLING_DAYS,
    ) -> None:
        self._engine = engine
        self._primary_window = primary_window_min
        self._rolling_days = rolling_days

    # ── 1) Predikce ────────────────────────────────────────────────

    def create_predictions(self, now: dt.datetime, *, limit: int = 500) -> int:
        """Založí predikci pro klasifikace, které ji ještě nemají."""
        existing = select(news_predictions.c.event_id, news_predictions.c.predictor)
        with self._engine.connect() as conn:
            already = {(row.event_id, row.predictor) for row in conn.execute(existing)}
            rows = conn.execute(
                select(
                    news_classifications.c.event_id,
                    news_classifications.c.version,
                    news_classifications.c.source,
                    news_classifications.c.direction,
                    news_classifications.c.strength,
                )
                # Stínová ngram hlava (#740 fáze 2) predikce NEzakládá:
                # direction=0 by plnilo outcomes prohrami; stín se hodnotí
                # vlastní cestou (ngram_job), ne přes `news_weights`
                .where(news_classifications.c.source != "ngram")
                .order_by(news_classifications.c.event_id.desc())
                .limit(limit)
            ).fetchall()

        pending = [
            {
                "event_id": int(row.event_id),
                "predicted_dir": int(row.direction or 0),
                "predicted_strength": float(row.strength) if row.strength is not None else None,
                "predictor": row.source,
                "classification_version": int(row.version),
                "created_at": now,
            }
            for row in rows
            if (row.event_id, row.source) not in already and row.direction is not None
        ]
        if not pending:
            return 0
        with self._engine.begin() as conn:
            conn.execute(insert(news_predictions), pending)
        logger.info("Predikce: %d nových", len(pending))
        return len(pending)

    # ── 2) Vyhodnocení per okno ────────────────────────────────────

    def evaluate(self, now: dt.datetime, *, full: bool = False) -> int:
        """Zapíše outcomes pro predikce, jejichž reakce už existují (#1996, varianta A).

        Denní cesta (každý cyklus reakcí) bere jen predikce zpráv z posledních
        `EVALUATE_RECENT_DAYS` dní nebo predikce založené za tu dobu (pozdní
        predikce ke staré zprávě). Noční průchod (`full`, jednou denně) projde
        celou historii a dožene, co denní cesta minout může: okno staré zprávy,
        které přestalo být kontaminované (retro K1, #1679), nebo reakci staré
        zprávy změřenou zpětně. Obě cesty sdílejí pravidlo `pending_outcomes`
        a běží po dávkách `EVALUATE_BATCH` predikcí: paměť drží dávka, ne
        historie (do #1996 každý cyklus 3,7 M hotových klíčů a ~110 s).
        """
        ids = self.candidate_ids(now, full=full)
        written = 0
        for start in range(0, len(ids), EVALUATE_BATCH):
            pending = self.pending_outcomes(ids[start : start + EVALUATE_BATCH], now)
            if pending:
                with self._engine.begin() as conn:
                    conn.execute(insert(news_prediction_outcomes), pending)
                written += len(pending)
        if full:
            # Počítadlo úplnosti: denní cesta běží každý cyklus, takže co noční
            # průchod zapíše, denní cesta minula. Trvale nad ~0 = rozšířit okno.
            logger.info(
                "Noční vyhodnocení predikcí: %d oken navíc proti denní cestě (%d predikcí)",
                written,
                len(ids),
            )
        elif written:
            logger.info("Vyhodnocení predikcí: %d oken", written)
        return written

    def candidate_ids(self, now: dt.datetime, *, full: bool = False) -> list[int]:
        """Predikce k vyhodnocení: denní cesta (`EVALUATE_RECENT_DAYS`) nebo celá historie."""
        candidates = select(news_predictions.c.id).order_by(news_predictions.c.id)
        if not full:
            since = now - dt.timedelta(days=EVALUATE_RECENT_DAYS)
            candidates = candidates.join(
                news_events, news_events.c.id == news_predictions.c.event_id
            ).where(or_(news_events.c.ts_event >= since, news_predictions.c.created_at >= since))
        with self._engine.connect() as conn:
            return [int(i) for i in conn.scalars(candidates)]

    def pending_outcomes(self, prediction_ids: list[int], now: dt.datetime) -> list[dict[str, Any]]:
        """Outcomes dávky predikcí, které ještě nejsou v DB — jediné pravidlo vyhodnocení.

        Z DB jdou jen řádky reakcí s oknem k zápisu (`_has_pending_window`,
        #2002): v ustáleném stavu desítky místo všech řádků dávky, jejichž
        rozbalení v Pythonu stálo většinu času denní cesty (#1996).
        """
        if not prediction_ids:
            return []
        # Široký řádek reakce (#998) → okna v Pythonu; nezměřená okna vypadnou
        stmt = (
            select(
                news_predictions.c.id.label("prediction_id"),
                news_predictions.c.predicted_dir,
                news_reactions,
            )
            .select_from(
                news_predictions.join(
                    news_reactions, news_reactions.c.event_id == news_predictions.c.event_id
                )
            )
            .where(
                news_predictions.c.id.in_(prediction_ids),
                _has_pending_window(min(prediction_ids), max(prediction_ids)),
            )
        )
        with self._engine.connect() as conn:
            rows = conn.execute(stmt).mappings().fetchall()
            if not rows:
                return []
            measured = select(
                news_prediction_outcomes.c.prediction_id,
                news_prediction_outcomes.c.symbol,
                news_prediction_outcomes.c.window_min,
            ).where(
                news_prediction_outcomes.c.prediction_id.in_(
                    sorted({int(row["prediction_id"]) for row in rows})
                )
            )
            done = {(r.prediction_id, r.symbol, r.window_min) for r in conn.execute(measured)}

        pending: list[dict[str, Any]] = []
        for row in rows:
            for window in unpivot_reaction(row):
                # Kontaminované okno neměří reakci na tuhle zprávu — vyhodnocovat
                # proti němu by predictoru přičítalo cizí pohyb (SPEC 5.1)
                if window.contaminated:
                    continue
                key = (int(row["prediction_id"]), row["symbol"], window.window_min)
                if key in done:
                    continue
                realized, correct = outcome_of(int(row["predicted_dir"]), window.ret_bp)
                pending.append(
                    {
                        "prediction_id": int(row["prediction_id"]),
                        "symbol": row["symbol"],
                        "window_min": window.window_min,
                        "realized_dir": realized,
                        "correct": correct,
                        "computed_at": now,
                    }
                )
        return pending

    # ── 3) Váhy ────────────────────────────────────────────────────

    def load_hit_counts(self, now: dt.datetime, symbol: str) -> list[HitCount]:
        """Počty vyhodnocení a tref per (kategorie, predictor), agregované v PG (#1962).

        Jen primární okno a predikce se směrem. Klouzavé okno se řídí **časem
        zprávy**, ne časem vyhodnocení: `computed_at` je čas zápisu outcome,
        reklasifikace (#1293) nebo retro dopočet reakcí vyhodnotí jednorázově
        i měsíce staré predikce a filtr podle něj by váhy počítal 90 dní
        převážně z historie.

        Agregace v SQL místo načtení všech outcomes: 7. 12. to bylo 1,25 M
        řádků na symbol, +0,5 GB paměti a 38 s v každém cyklu reakcí (#1960).
        """
        since = now - dt.timedelta(days=self._rolling_days)
        # Trefa podle `outcome_of`: nenulový směr (filtr ve WHERE) shodný s realizovaným
        hit = news_predictions.c.predicted_dir == news_prediction_outcomes.c.realized_dir
        stmt = (
            select(
                news_events.c.category,
                news_predictions.c.predictor,
                func.count().label("n"),
                func.count(case((hit, 1))).label("hits"),
            )
            .select_from(
                news_prediction_outcomes.join(
                    news_predictions,
                    news_predictions.c.id == news_prediction_outcomes.c.prediction_id,
                )
                .join(news_events, news_events.c.id == news_predictions.c.event_id)
                .outerjoin(news_reactions, outcome_reaction_onclause())
            )
            .where(
                news_prediction_outcomes.c.symbol == symbol,
                news_events.c.ts_event >= since,
                news_events.c.category.is_not(None),
                news_prediction_outcomes.c.window_min == self._primary_window,
                news_predictions.c.predicted_dir != 0,
                # Okno, které po vyhodnocení přešlo na kontaminované (#1708)
                outcome_window_clean(),
                publication_time_known_sql(),  # neznámý čas zveřejnění (#2093)
            )
            .group_by(news_events.c.category, news_predictions.c.predictor)
        )
        with self._engine.connect() as conn:
            rows = conn.execute(stmt).fetchall()
        return [
            HitCount(
                category=row.category,
                predictor=row.predictor,
                n=int(row.n),
                hits=int(row.hits),
            )
            for row in rows
        ]

    def recompute_weights(self, now: dt.datetime, *, symbol: str = "ES") -> int:
        """Přepočte váhy symbolu z klouzavého okna; nahradí jen řádky symbolu.

        Per symbol (ADR-0026): outcomes ES a NQ se nesmí míchat — kategorie
        s dobrým track recordem na NQ by jinak nafoukla i váhu v ES indexu.
        """
        weights = compute_weights(
            self.load_hit_counts(now, symbol), primary_window_min=self._primary_window
        )
        with self._engine.begin() as conn:
            conn.execute(delete(news_weights).where(news_weights.c.symbol == symbol))
            if weights:
                conn.execute(
                    insert(news_weights),
                    [
                        {
                            "category": w.category,
                            "predictor": w.predictor,
                            "window_min": w.window_min,
                            "symbol": symbol,
                            "n": w.n,
                            "hit_rate": w.hit_rate,
                            "hit_rate_lb": w.hit_rate_lb,
                            "weight": w.weight,
                            "computed_at": now,
                        }
                        for w in weights
                    ],
                )
        if weights:
            logger.info(
                "Váhy %s: %d kategorií, nejlepší %s",
                symbol,
                len(weights),
                max(weights, key=lambda w: w.weight).category,
            )
        return len(weights)

    def run(
        self, now: dt.datetime, *, symbols: tuple[str, ...] = ("ES", "NQ")
    ) -> tuple[int, int, int]:
        created = self.create_predictions(now)
        evaluated = self.evaluate(now)
        weights = 0
        for symbol in symbols:
            weights += self.recompute_weights(now, symbol=symbol)
        return created, evaluated, weights


WeightMap = dict[tuple[str, str], float]


def load_weight_map(engine: Engine, symbol: str = "ES") -> WeightMap:
    """Váhy per (kategorie, predictor) pro škálování skóre (SPEC 5.3), per symbol.

    Klíč je dvojice — `news_weights` má řádek pro každý predictor (rule, llm)
    a event se váží vahou toho, kdo mu skóre dal (`news_events.sentiment_source`).
    Dict jen per kategorie (do #1150) nechal vyhrát libovolný poslední řádek.
    Chybějící váha = neutrální 1.0 (`event_weight`); od ADR-0036 je 1.0 zároveň
    hodnota pro kategorii na úrovni mince, takže mapa nikdy nic nenuluje.
    """
    with engine.connect() as conn:
        rows = conn.execute(
            select(news_weights.c.category, news_weights.c.predictor, news_weights.c.weight).where(
                news_weights.c.symbol == symbol
            )
        ).fetchall()
    return {(row.category, row.predictor): float(row.weight) for row in rows}


def event_weight(weights: WeightMap, category: str, sentiment_source: str | None) -> float:
    """Váha eventu = váha (kategorie, zdroj skóre); bez zdroje nebo bez řádku 1.0."""
    if sentiment_source is None:
        return 1.0
    return weights.get((category, sentiment_source), 1.0)
