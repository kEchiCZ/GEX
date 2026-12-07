"""Testy predikcí, per-okno vyhodnocení a vah (#282)."""

import datetime as dt
import random
from dataclasses import dataclass
from pathlib import Path

import pytest
from sqlalchemy import create_engine, delete, insert, select, update
from sqlalchemy.engine import Engine

from gexlens_engine.compute.setupstats import wilson_lower_bound
from gexlens_engine.storage.sentiment import (
    ReactionWindow,
    ensure_sentiment_schema,
    news_classifications,
    news_events,
    news_prediction_outcomes,
    news_predictions,
    news_reactions,
    news_weights,
    reaction_row_values,
)
from gexlens_news.prediction_job import (
    PredictionJob,
    event_weight,
    load_weight_map,
    outcome_of,
)
from gexlens_news.predictions import (
    DEFAULT_PRIMARY_WINDOW_MIN,
    DEFAULT_ROLLING_DAYS,
    MIN_SAMPLES_FOR_WEIGHT,
    WEIGHT_EDGE_GAIN,
    WEIGHT_MAX,
    WEIGHT_MIN,
    HitCount,
    PredictorWeight,
    compute_weights,
    weight_from_hit_rate,
)

NOW = dt.datetime(2026, 7, 28, 20, 0, tzinfo=dt.UTC)


def hits(n: int, hit: int, *, category: str = "FED", predictor: str = "rule") -> HitCount:
    return HitCount(category=category, predictor=predictor, n=n, hits=hit)


# ── Váha z úspěšnosti ──────────────────────────────────────────────


def test_coin_flip_is_exactly_neutral() -> None:
    """ADR-0036 (#1150): LB = 0,5 dává PŘESNĚ 1,0 — totéž co chybějící váha.

    Dosažení MIN_SAMPLES tak nedělá skok a kategorie bez edge se z indexu
    nevymaže (původní `max(0, 2·LB − 1)` ji nulovalo, index byl identicky 0).
    """
    assert weight_from_hit_rate(0.5) == 1.0


def test_edge_above_coin_flip_amplifies_up_to_cap() -> None:
    assert weight_from_hit_rate(0.6) == pytest.approx(1.0 + WEIGHT_EDGE_GAIN * 0.2)
    assert weight_from_hit_rate(0.75) == WEIGHT_MAX  # 1 + 2·0,5 = 2,0 = strop
    assert weight_from_hit_rate(1.0) == WEIGHT_MAX


def test_worse_than_coin_flip_is_damped_never_zero_nor_negative() -> None:
    """Horší než mince tlumí (podlaha WEIGHT_MIN) — nikdy nula, nikdy otočené znaménko."""
    assert weight_from_hit_rate(0.4) == pytest.approx(1.0 - WEIGHT_EDGE_GAIN * 0.2)
    assert weight_from_hit_rate(0.2) == WEIGHT_MIN
    assert weight_from_hit_rate(0.0) == WEIGHT_MIN
    assert WEIGHT_MIN > 0.0


def test_small_samples_get_no_weight_at_all() -> None:
    """Chybějící váha znamená „zatím nevíme"; volající použije neutrální 1.0."""
    few = MIN_SAMPLES_FOR_WEIGHT - 1
    assert compute_weights([hits(few, few)]) == []


def test_weight_reflects_sample_size_at_same_hit_rate() -> None:
    """Stejná úspěšnost, ale víc vzorků = vyšší důvěra = vyšší váha.

    60 % trefy: z 20 vzorků je Wilson LB pod mincí (tlumí), z 200 nad ní
    (zesiluje) — obojí pod stropem WEIGHT_MAX, aby se rozdíl neořízl.
    """
    small = compute_weights([hits(MIN_SAMPLES_FOR_WEIGHT, MIN_SAMPLES_FOR_WEIGHT * 3 // 5)])[0]
    large = compute_weights([hits(200, 120)])[0]
    assert small.hit_rate == large.hit_rate == 0.6
    assert small.weight < 1.0 < large.weight < WEIGHT_MAX


def test_categories_and_predictors_are_separate() -> None:
    n = MIN_SAMPLES_FOR_WEIGHT
    items = [hits(n, n), hits(n, 0, category="TECH"), hits(n, n, predictor="llm")]
    weights = {(w.category, w.predictor): w for w in compute_weights(items)}
    assert len(weights) == 3
    assert weights[("FED", "rule")].weight > 1.0
    assert weights[("TECH", "rule")].weight == WEIGHT_MIN  # samé minutí → podlaha, ne nula


# ── Job nad DB ─────────────────────────────────────────────────────


def seed(
    engine: Engine,
    *,
    direction: int,
    ret_bp: float,
    contaminated: bool = False,
    ts_event: dt.datetime = NOW - dt.timedelta(hours=2),
) -> int:
    with engine.begin() as conn:
        key = conn.execute(
            insert(news_events).values(
                ts_event=ts_event,
                ts_ingested=ts_event,
                source="rss_news",
                kind="headline",
                title=f"zprava-{ret_bp}-{contaminated}",
                category="FED",
                importance=3,
                symbols=[],
                market_closed=False,
                dedup_hash=f"h-{ret_bp}-{contaminated}-{ts_event.isoformat()}",
                raw={},
            )
        ).inserted_primary_key
        assert key is not None
        event_id = int(key[0])
        conn.execute(
            insert(news_classifications).values(
                event_id=event_id,
                version=1,
                source="rule",
                category="FED",
                importance=3,
                direction=direction,
                strength=0.4,
                created_at=NOW,
            )
        )
        window = ReactionWindow(
            window_min=5,
            ret_bp=ret_bp,
            range_bp=10.0,
            vol_z=None,
            contaminated=contaminated,
            deferred=False,
            gex_regime=None,
            computed_at=NOW,
        )
        conn.execute(
            insert(news_reactions).values(
                event_id=event_id, symbol="ES", **reaction_row_values([window])
            )
        )
    return event_id


def counted(job: PredictionJob, symbol: str = "ES") -> int:
    """Kolik outcomes vstupuje do vah symbolu (součet `n` přes skupiny)."""
    return sum(count.n for count in job.load_hit_counts(NOW, symbol))


def make(tmp_path: Path) -> tuple[Engine, PredictionJob]:
    engine = create_engine(f"sqlite+pysqlite:///{tmp_path / 'news.sqlite'}")
    ensure_sentiment_schema(engine)
    return engine, PredictionJob(engine)


def test_prediction_carries_classification_version_and_is_created_once(tmp_path: Path) -> None:
    engine, job = make(tmp_path)
    seed(engine, direction=1, ret_bp=5.0)

    assert job.create_predictions(NOW) == 1
    assert job.create_predictions(NOW) == 0  # immutable, nezakládá se znovu

    with engine.connect() as conn:
        row = conn.execute(select(news_predictions)).fetchone()
    assert row is not None
    assert row.classification_version == 1
    assert row.predictor == "rule"
    assert row.predicted_dir == 1


def test_outcome_is_written_per_window_and_skips_contaminated(tmp_path: Path) -> None:
    engine, job = make(tmp_path)
    seed(engine, direction=1, ret_bp=5.0)  # trefa
    seed(engine, direction=1, ret_bp=-5.0, contaminated=True)  # kontaminované okno
    job.create_predictions(NOW)

    assert job.evaluate(NOW) == 1  # kontaminované se nevyhodnocuje
    assert job.evaluate(NOW) == 0  # idempotentní

    with engine.connect() as conn:
        row = conn.execute(select(news_prediction_outcomes)).fetchone()
    assert row is not None
    assert row.window_min == 5
    assert row.realized_dir == 1
    assert row.correct is True


def test_okno_kontaminovane_po_vyhodnoceni_vahy_nectou(tmp_path: Path) -> None:
    """#1708 = A: retro K1 (#1679) nebo hodinový K1 přepne vyhodnocené okno na
    kontaminované. Outcome zůstane v DB, váhy ho při čtení vynechají."""
    engine, job = make(tmp_path)
    seed(engine, direction=1, ret_bp=5.0)
    later = seed(engine, direction=1, ret_bp=6.0)
    job.create_predictions(NOW)
    assert job.evaluate(NOW) == 2
    assert counted(job) == 2

    with engine.begin() as conn:
        conn.execute(
            update(news_reactions).where(news_reactions.c.event_id == later).values(cont_5=True)
        )
    assert counted(job) == 1  # jen čisté okno první zprávy
    with engine.connect() as conn:  # nic se nemaže
        assert len(conn.execute(select(news_prediction_outcomes)).fetchall()) == 2
    assert job.evaluate(NOW) == 0  # kontaminované okno se znovu nevyhodnotí


def test_kontaminace_se_cte_podle_symbolu_a_vratit_jde(tmp_path: Path) -> None:
    """#1708: spojení s reakcí jde přes symbol, okno zpět na čisté se znovu
    započte a outcome bez řádku reakce se čte jako dosud (LEFT OUTER)."""
    engine, job = make(tmp_path)
    event_id = seed(engine, direction=1, ret_bp=5.0)
    job.create_predictions(NOW)
    assert job.evaluate(NOW) == 1
    nq = ReactionWindow(
        window_min=5,
        ret_bp=-5.0,
        range_bp=10.0,
        vol_z=None,
        contaminated=True,
        deferred=False,
        gex_regime=None,
        computed_at=NOW,
    )
    with engine.begin() as conn:
        conn.execute(
            insert(news_reactions).values(
                event_id=event_id, symbol="NQ", **reaction_row_values([nq])
            )
        )
    assert counted(job) == 1  # kontaminace NQ outcome ES neskryje

    es_reaction = news_reactions.c.event_id == event_id, news_reactions.c.symbol == "ES"
    with engine.begin() as conn:
        conn.execute(update(news_reactions).where(*es_reaction).values(cont_5=True))
    assert job.load_hit_counts(NOW, "ES") == []
    with engine.begin() as conn:
        conn.execute(update(news_reactions).where(*es_reaction).values(cont_5=False))
    assert counted(job) == 1  # zpět na čisté = znovu ve vahách

    with engine.begin() as conn:
        conn.execute(delete(news_reactions).where(*es_reaction))
    assert counted(job) == 1


def test_weights_land_in_db_and_map_defaults_to_neutral(tmp_path: Path) -> None:
    engine, job = make(tmp_path)
    for i in range(MIN_SAMPLES_FOR_WEIGHT):
        seed(engine, direction=1, ret_bp=float(i + 1))  # samé trefy
    job.run(NOW)

    with engine.connect() as conn:
        rows = conn.execute(select(news_weights)).fetchall()
    assert len(rows) == 1
    assert rows[0].category == "FED"
    assert rows[0].weight > 1.0

    weights = load_weight_map(engine)
    assert weights[("FED", "rule")] > 1.0
    # Kategorie bez vyhodnocení v mapě není → volající použije 1.0
    assert ("GEOPOLITICS", "rule") not in weights
    assert event_weight(weights, "GEOPOLITICS", "rule") == 1.0
    assert event_weight(weights, "FED", None) == 1.0  # event bez zdroje skóre


def test_klouzave_okno_vah_podle_casu_zpravy(tmp_path: Path) -> None:
    """#1293: reklasifikace vyhodnotí jednorázově i staré predikce (computed_at =
    teď). Okno vah se řídí časem zprávy — staré zprávy do vah nevstoupí."""
    engine, job = make(tmp_path)
    old = NOW - dt.timedelta(days=200)
    for i in range(MIN_SAMPLES_FOR_WEIGHT):
        seed(engine, direction=1, ret_bp=float(i + 1), ts_event=old)
    job.run(NOW)  # outcomes starých zpráv vznikly teď
    with engine.connect() as conn:
        assert len(conn.execute(select(news_prediction_outcomes)).fetchall()) == (
            MIN_SAMPLES_FOR_WEIGHT
        )
        assert conn.execute(select(news_weights)).fetchall() == []

    for i in range(MIN_SAMPLES_FOR_WEIGHT):
        seed(engine, direction=1, ret_bp=float(i + 1), ts_event=NOW - dt.timedelta(days=10))
    job.run(NOW)
    with engine.connect() as conn:
        rows = conn.execute(select(news_weights)).fetchall()
    assert [(row.category, row.n) for row in rows] == [("FED", MIN_SAMPLES_FOR_WEIGHT)]


def test_weight_map_keeps_predictors_apart(tmp_path: Path) -> None:
    """#1150: rule i llm mají vlastní řádek — dict per kategorie nechal vyhrát poslední."""
    engine, _job = make(tmp_path)
    with engine.begin() as conn:
        conn.execute(
            insert(news_weights),
            [
                {
                    "category": "FED",
                    "predictor": predictor,
                    "window_min": 5,
                    "symbol": "ES",
                    "n": 50,
                    "hit_rate": 0.5,
                    "hit_rate_lb": 0.4,
                    "weight": weight,
                    "computed_at": NOW,
                }
                for predictor, weight in (("rule", 0.5), ("llm", 1.5))
            ],
        )

    weights = load_weight_map(engine, "ES")
    assert weights == {("FED", "rule"): 0.5, ("FED", "llm"): 1.5}
    assert event_weight(weights, "FED", "rule") == 0.5
    assert event_weight(weights, "FED", "llm") == 1.5
    assert load_weight_map(engine, "NQ") == {}


# ── Agregace v SQL = stará cesta (#1962) ───────────────────────────


@dataclass(frozen=True)
class SeededOutcome:
    """Jeden outcome datové sady: co je v DB a z čeho počítá stará cesta."""

    symbol: str
    category: str | None
    predictor: str
    ts_event: dt.datetime
    window_min: int
    predicted_dir: int
    ret_bp: float
    contaminated: bool | None  # None = zpráva bez řádku reakce symbolu


def seed_dataset(engine: Engine, rng: random.Random) -> list[SeededOutcome]:
    """Deterministická náhodná sada outcomes ES a NQ pro srovnání obou cest.

    Obsahuje vše, co výběr vah rozlišuje: tři okna, nulový předpovězený
    i realizovaný směr, okno kontaminované až po vyhodnocení (#1708), zprávu
    bez řádku reakce (LEFT OUTER), zprávu bez kategorie, zprávu mimo klouzavé
    okno a vzácnou kategorii pod `min_samples`. Outcomes zapisuje stejně jako
    `PredictionJob.evaluate` (`outcome_of`), jen bez mezikroku klasifikace.
    """
    windows = (1, DEFAULT_PRIMARY_WINDOW_MIN, 60)
    seeded: list[SeededOutcome] = []
    with engine.begin() as conn:
        for index in range(400):
            category = rng.choices(("FED", "TECH", "VZACNA", None), weights=(45, 40, 4, 11))[0]
            ts_event = NOW - dt.timedelta(days=rng.uniform(0, DEFAULT_ROLLING_DAYS + 30))
            key = conn.execute(
                insert(news_events).values(
                    ts_event=ts_event,
                    ts_ingested=ts_event,
                    source="rss_news",
                    kind="headline",
                    title=f"zprava-{index}",
                    category=category,
                    importance=3,
                    symbols=[],
                    market_closed=False,
                    dedup_hash=f"ekvivalence-{index}",
                    raw={},
                )
            ).inserted_primary_key
            assert key is not None
            event_id = int(key[0])

            reactions: dict[str, tuple[dict[int, float], dict[int, bool] | None]] = {}
            for symbol in ("ES", "NQ"):
                rets = {w: rng.choice((-1.0, 0.0, 1.0)) * rng.uniform(1.0, 20.0) for w in windows}
                cont = {w: rng.random() < 0.15 for w in windows}
                if rng.random() < 0.1:  # řádek reakce chybí, outcome zůstal
                    reactions[symbol] = (rets, None)
                    continue
                reactions[symbol] = (rets, cont)
                measured = [
                    ReactionWindow(
                        window_min=w,
                        ret_bp=rets[w],
                        range_bp=10.0,
                        vol_z=None,
                        contaminated=cont[w],
                        deferred=False,
                        gex_regime=None,
                        computed_at=NOW,
                    )
                    for w in windows
                ]
                conn.execute(
                    insert(news_reactions).values(
                        event_id=event_id, symbol=symbol, **reaction_row_values(measured)
                    )
                )

            for predictor in ("rule", "llm"):
                if rng.random() < 0.2:  # ne každá zpráva má oba predictory
                    continue
                predicted_dir = rng.choice((-1, 0, 1))
                pkey = conn.execute(
                    insert(news_predictions).values(
                        event_id=event_id,
                        predicted_dir=predicted_dir,
                        predictor=predictor,
                        classification_version=1,
                        created_at=NOW,
                    )
                ).inserted_primary_key
                assert pkey is not None
                rows = []
                for symbol, (measured_ret, contamination) in reactions.items():
                    for w in windows:
                        realized, correct = outcome_of(predicted_dir, measured_ret[w])
                        rows.append(
                            {
                                "prediction_id": int(pkey[0]),
                                "symbol": symbol,
                                "window_min": w,
                                "realized_dir": realized,
                                "correct": correct,
                                "computed_at": NOW,
                            }
                        )
                        seeded.append(
                            SeededOutcome(
                                symbol=symbol,
                                category=category,
                                predictor=predictor,
                                ts_event=ts_event,
                                window_min=w,
                                predicted_dir=predicted_dir,
                                ret_bp=measured_ret[w],
                                contaminated=None if contamination is None else contamination[w],
                            )
                        )
                conn.execute(insert(news_prediction_outcomes), rows)
    return seeded


def old_weights(seeded: list[SeededOutcome], symbol: str) -> list[PredictorWeight]:
    """Stará cesta před #1962: všechny outcomes symbolu do Pythonu, výběr a počty tam.

    Výběr odpovídá dřívějšímu `load_outcomes` (symbol, čas zprávy v klouzavém
    okně, kategorie, okno čisté podle aktuální reakce), filtr okna a směru,
    práh, Wilson LB, váha a řazení dřívějšímu `compute_weights`. Trefa podle
    `outcome_of`, jediného pravidla zápisu outcomes.
    """
    since = NOW - dt.timedelta(days=DEFAULT_ROLLING_DAYS)
    grouped: dict[tuple[str, str], list[bool]] = {}
    for item in seeded:
        if item.symbol != symbol or item.ts_event < since or item.category is None:
            continue
        if item.contaminated:  # None (bez reakce) se čte jako čisté
            continue
        if item.window_min != DEFAULT_PRIMARY_WINDOW_MIN or item.predicted_dir == 0:
            continue
        _, correct = outcome_of(item.predicted_dir, item.ret_bp)
        grouped.setdefault((item.category, item.predictor), []).append(correct)

    weights: list[PredictorWeight] = []
    for (category, predictor), results in grouped.items():
        if len(results) < MIN_SAMPLES_FOR_WEIGHT:
            continue
        hit = sum(results)
        lb = wilson_lower_bound(hit, len(results))
        weights.append(
            PredictorWeight(
                category=category,
                predictor=predictor,
                window_min=DEFAULT_PRIMARY_WINDOW_MIN,
                n=len(results),
                hit_rate=hit / len(results),
                hit_rate_lb=lb,
                weight=weight_from_hit_rate(lb),
            )
        )
    return sorted(weights, key=lambda w: (w.category, w.predictor))


@pytest.mark.parametrize("rng_seed", [1962, 7])
def test_agregace_v_sql_dava_stejne_vahy_jako_stara_cesta(tmp_path: Path, rng_seed: int) -> None:
    """#1962: počty z PG dají stejné n, hit_rate, hit_rate_lb, váhu i řazení jako
    dřívější načtení všech outcomes, pro ES a NQ zvlášť a i po zápisu do `news_weights`."""
    engine, job = make(tmp_path)
    seeded = seed_dataset(engine, random.Random(rng_seed))

    # Sada musí pokrýt každou větev výběru, jinak shoda nic nedokazuje
    primary = [item for item in seeded if item.window_min == DEFAULT_PRIMARY_WINDOW_MIN]
    assert any(item.predicted_dir == 0 and item.ret_bp != 0 for item in primary)
    assert any(item.predicted_dir != 0 and item.ret_bp == 0 for item in primary)
    assert any(item.predicted_dir == 0 and item.ret_bp == 0 for item in primary)
    assert any(item.contaminated for item in primary)
    assert any(item.contaminated is None for item in primary)
    assert any(item.category is None for item in primary)
    assert len({item.window_min for item in seeded}) == 3

    stored: dict[str, list[PredictorWeight]] = {}
    for symbol in ("ES", "NQ"):
        counts = job.load_hit_counts(NOW, symbol)
        old = old_weights(seeded, symbol)
        assert compute_weights(counts) == old
        # Vzácná kategorie je pod prahem: skupina v počtech je, váha ne
        rare = [count for count in counts if count.category == "VZACNA"]
        assert rare and all(count.n < MIN_SAMPLES_FOR_WEIGHT for count in rare)
        assert len(old) >= 4 and all(w.category != "VZACNA" for w in old)

        job.recompute_weights(NOW, symbol=symbol)
        with engine.connect() as conn:
            rows = conn.execute(
                select(news_weights)
                .where(news_weights.c.symbol == symbol)
                .order_by(news_weights.c.category, news_weights.c.predictor)
            ).fetchall()
        stored[symbol] = [
            PredictorWeight(
                category=row.category,
                predictor=row.predictor,
                window_min=row.window_min,
                n=row.n,
                hit_rate=row.hit_rate,
                hit_rate_lb=row.hit_rate_lb,
                weight=row.weight,
            )
            for row in rows
        ]
        assert stored[symbol] == old
    assert stored["ES"] != stored["NQ"]  # outcomes symbolů se nemíchají (ADR-0026)
