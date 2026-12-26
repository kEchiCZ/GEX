"""REST endpointy SentimentLensu (#285, SPEC kap. 8).

Routy jsou namespacované (`/sentiment/index/{sym}`, ne `/sentiment/{sym}`),
aby path parametr nespolkl statické `/sentiment/state`, `/topics` a `/daily` —
pořadím registrace se to ve FastAPI ohackovat dá, ale je to křehké.

Endpointy nad tabulkami pozdějších milestones (signály, review fronta, vlny,
track record) tu **jsou už teď a vracejí prázdné výsledky**. Frontend tak má
stabilní kontrakt a N7/N8 mění jen data, ne tvar API.
"""

import datetime as dt
import functools
import logging
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from statistics import median
from typing import Any

import pyarrow.parquet as pq
from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy import Table, case, desc, func, insert, literal, select
from sqlalchemy import update as sql_update
from sqlalchemy.engine import Engine

from gexlens_api.news_explain import (
    ExplainBudgetExceeded,
    ExplainDisabled,
    ExplainEventMissing,
    ExplainOptions,
    explain_event,
)
from gexlens_engine.compute.news_significance import significance_tier
from gexlens_engine.compute.sentwaves import (
    DailyClose,
    DailyZ,
    assess_episode,
    assess_state,
    correction_levels,
)
from gexlens_engine.compute.signal_gate import gate_thresholds
from gexlens_engine.storage.partition_read import read_replaced
from gexlens_engine.storage.sentiment import (
    NEWS_CATEGORIES,
    REACTION_ALL_WINDOWS,
    crowd_sentiment,
    news_classifications,
    news_events,
    news_model_stats,
    news_prediction_outcomes,
    news_predictions,
    news_reactions,
    news_sources,
    outcome_reaction_onclause,
    outcome_window_clean,
    publication_time_known_sql,
    reaction_contaminated,
    reaction_ret,
    release_hypotheses,
    review_queue,
    sentiment_daily,
    sentiment_episodes,
    sentiment_waves,
    signal_outcomes,
    signals,
    track_record,
    unpivot_reaction,
)

logger = logging.getLogger(__name__)

SENTIMENT_SUBDIR = "sentiment"
DEFAULT_FEED_LIMIT = 200
MAX_FEED_LIMIT = 1000

#: Nejdelší rozsah `/news/markers` (#1290): okno seance [17:00 CT D−1, 17:00 CT D)
#: má 24 h, v den přechodu DST 25 h; delší dotaz je chyba — graf načítá po seancích
MARKERS_MAX_RANGE = dt.timedelta(hours=26)
#: Strop `ids` na proklik z upozornění — shluk i předobchodní souhrn nesou jednotky
MARKERS_MAX_IDS = 100
#: Sloupce markeru a jeho dialogu (#1290). Bez `body`, `raw`, reakcí a indexu
#: tématu: graf je nečte a u 5 tis. zpráv za seanci by stály MB a desítky sekund
MARKER_COLUMNS = (
    news_events.c.id,
    news_events.c.ts_event,
    news_events.c.kind,
    news_events.c.category,
    news_events.c.importance,
    news_events.c.title,
    news_events.c.summary,
    news_events.c.sentiment_dir,
    news_events.c.sentiment_score,
    news_events.c.forecast,
    news_events.c.previous,
    news_events.c.actual,
    news_events.c.surprise_z,
)


def _parse_ids(raw: str) -> list[int]:
    """`?ids=1,2,3` → seznam id; nečitelný token nebo překročený strop = 422."""
    try:
        ids = sorted({int(token) for token in raw.split(",") if token.strip()})
    except ValueError as exc:
        raise HTTPException(422, "ids musí být celá čísla oddělená čárkou") from exc
    if not ids:
        raise HTTPException(422, "ids je prázdné")
    if len(ids) > MARKERS_MAX_IDS:
        raise HTTPException(422, f"nejvýš {MARKERS_MAX_IDS} ids na dotaz")
    return ids


def _reaction_windows(engine: Engine, event_id: int) -> list[dict[str, Any]]:
    """Reakce eventu jako řádky per (symbol, okno) — JSON tvar detailu zprávy."""
    with engine.connect() as conn:
        rows = (
            conn.execute(
                select(news_reactions)
                .where(news_reactions.c.event_id == event_id)
                .order_by(news_reactions.c.symbol)
            )
            .mappings()
            .all()
        )
    out: list[dict[str, Any]] = []
    for row in rows:
        for window in unpivot_reaction(row):
            out.append(
                {
                    "event_id": int(row["event_id"]),
                    "symbol": row["symbol"],
                    "window_min": window.window_min,
                    "ret_bp": window.ret_bp,
                    "range_bp": window.range_bp,
                    "vol_z": window.vol_z,
                    "gex_regime": window.gex_regime,
                    "contaminated": window.contaminated,
                    "deferred": window.deferred,
                    "computed_at": window.computed_at.isoformat(),
                }
            )
    return out


def _rows(engine: Engine, stmt: Any) -> list[dict[str, Any]]:
    """Výsledek dotazu jako JSON-serializovatelné slovníky."""
    with engine.connect() as conn:
        result = conn.execute(stmt).fetchall()
    out: list[dict[str, Any]] = []
    for row in result:
        record = dict(row._mapping)
        for key, value in record.items():
            if isinstance(value, dt.datetime | dt.date):
                record[key] = value.isoformat()
            elif isinstance(value, Decimal):
                # PG vrací Numeric jako Decimal a ten by se serializoval jako
                # řetězec — frontend pak volá toFixed nad stringem a spadne
                record[key] = float(value)
        out.append(record)
    return out


def _utc(value: dt.datetime) -> dt.datetime:
    return value if value.tzinfo else value.replace(tzinfo=dt.UTC)


def _percentile(ordered: list[float], fraction: float) -> float | None:
    """Nearest-rank percentil seřazené řady; None pro prázdnou."""
    if not ordered:
        return None
    rank = max(0, min(len(ordered) - 1, round(fraction * (len(ordered) - 1))))
    return ordered[rank]


def _attach_topic_values(engine: Engine, rows: list[dict[str, Any]]) -> None:
    """Index tématu k okamžiku zprávy na kartu (#656 bod 5).

    Referenční formát nese Intraday | Week, u nás obě okna splývají: poločasy
    kategorií jsou ≤ 6 h, takže příspěvky starší než den jsou prakticky nulové
    a dvě čísla by byla vždy stejná. Karta proto nese JEDNU hodnotu — index
    tématu v čase zprávy (kontext „jak na tom narativ byl, když tohle přišlo").
    """
    from gexlens_news.sentindex import ScoredEvent, sent_index

    categories = {row["category"] for row in rows if row.get("category")}
    stamps = [
        _utc(dt.datetime.fromisoformat(row["ts_event"]))
        for row in rows
        if isinstance(row.get("ts_event"), str)
    ]
    if not categories or not stamps:
        return
    # Dozvuk: 2 dny před nejstarší kartou je i nejdelší poločas zanedbatelný
    since = min(stamps) - dt.timedelta(days=2)
    stmt = select(
        news_events.c.ts_event,
        news_events.c.category,
        news_events.c.importance,
        news_events.c.sentiment_score,
    ).where(
        news_events.c.ts_event >= since,
        news_events.c.category.in_(categories),
        news_events.c.sentiment_score.is_not(None),
    )
    with engine.connect() as conn:
        scored = conn.execute(stmt).fetchall()
    by_category: dict[str, list[ScoredEvent]] = {}
    for r in scored:
        by_category.setdefault(r.category, []).append(
            ScoredEvent(
                ts_event=_utc(r.ts_event),
                category=r.category,
                importance=int(r.importance or 1),
                score=float(r.sentiment_score),
            )
        )
    for row in rows:
        category = row.get("category")
        stamp = row.get("ts_event")
        events = by_category.get(category) if isinstance(category, str) else None
        row["topic_value"] = (
            sent_index(events, _utc(dt.datetime.fromisoformat(stamp)))
            if events and isinstance(stamp, str)
            else None
        )


#: Okna typické reakce (#1090): rychlá (5), doznívající (15), hodinová (60)
TYPICAL_WINDOWS = (5, 15, 60)
#: Minimum měření per kategorie × okno, aby medián něco říkal
TYPICAL_MIN_SAMPLES = 10


def _attach_series_conventions(rows: list[dict[str, Any]]) -> None:
    """Konvence řady pro nadcházející eventy (#1090): `series_name`, `series_sign`.

    +1 = hodnota nad konsensem je pro riziková aktiva pozitivní, −1 negativní,
    None = řada není v mapě. Před tiskem směr neexistuje — tohle říká jen,
    kterým směrem překvapení trh čte (režimově závislé, viz conventions.py).
    """
    from gexlens_news.conventions import match_series

    for row in rows:
        if row.get("kind") != "scheduled":
            continue
        convention = match_series(str(row.get("title") or ""))
        row["series_name"] = convention.name if convention else None
        row["series_sign"] = convention.sign if convention else None


def _attach_scheduled_directions(rows: list[dict[str, Any]]) -> None:
    """Směr scheduled eventu z konvence řady (#462 A).

    `surprise_direction` = sign(surprise_z) × polarita řady (CPI −1, payrolls
    +1, …). None = neznámá řada nebo chybí překvapení; 0 = přesně na konsensu.
    Verdikt (dle očekávání / vyšší / nižší) si frontend odvodí ze `surprise_z`
    sám — prahy ±0,5σ jsou stejné jako `surprise_bucket` v model_stats.
    """
    from gexlens_news.conventions import scheduled_direction

    for row in rows:
        if row.get("kind") != "scheduled":
            continue
        z = row.get("surprise_z")
        row["surprise_direction"] = scheduled_direction(
            str(row.get("title") or ""), float(z) if isinstance(z, int | float) else None
        )


def _attach_significance(rows: list[dict[str, Any]]) -> None:
    """Stupeň významnosti zprávy (#1305, ADR-0045): 0–3, None = nevýznamná.

    Tatáž čistá funkce jako upozornění a předobchodní souhrn
    (`news_significance`) — graf podle ní filtruje „Významné“ a řadí dialog,
    frontend pravidla nekopíruje. Počítá se při čtení: reklasifikace i ruční
    korekce se projeví hned, bez backfillu.
    """
    for row in rows:
        kind, importance, category = row.get("kind"), row.get("importance"), row.get("category")
        row["significance"] = significance_tier(
            kind if isinstance(kind, str) else None,
            importance if isinstance(importance, int) else None,
            category if isinstance(category, str) else None,
        )


@dataclass
class _SourceReality:
    """Součty jednoho zdroje za okno auditu (`/news/sources`)."""

    events: int = 0
    today: int = 0
    significant: int = 0
    last_ts: dt.datetime | None = None

    def add(
        self, *, events: int, today: int, last_ts: dt.datetime | None, significant: bool
    ) -> None:
        self.events += events
        self.today += today
        if significant:
            self.significant += events
        if last_ts is not None and (self.last_ts is None or last_ts > self.last_ts):
            self.last_ts = last_ts


def _empty_table(engine: Engine, table: Table, **filters: Any) -> list[dict[str, Any]]:
    """Dotaz nad tabulkou pozdějšího milestonu — dnes vrací prázdno, ale tvar drží."""
    stmt = select(table)
    for column, value in filters.items():
        if value is not None:
            stmt = stmt.where(table.c[column] == value)
    return _rows(engine, stmt)


def build_sentiment_router(
    engine_factory: Any, data_dir: Path, explain: ExplainOptions | None = None
) -> APIRouter:
    """Router; `engine_factory` vrací SQLAlchemy Engine (lazy, sdílený s API).

    `explain` = konfigurace vysvětlení zpráv (#1126 3d); None = vypnuto.
    """
    explain_options = explain if explain is not None else ExplainOptions()
    router = APIRouter(tags=["sentiment"])

    # ── Feed zpráv ─────────────────────────────────────────────────

    @router.get("/news")
    def news_feed(
        from_ts: dt.datetime | None = Query(None, alias="from"),
        to_ts: dt.datetime | None = Query(None, alias="to"),
        category: str | None = None,
        importance: int | None = None,
        kind: str | None = None,
        limit: int = Query(DEFAULT_FEED_LIMIT, ge=1, le=MAX_FEED_LIMIT),
        symbol: str = "ES",
    ) -> dict[str, object]:
        """Feed s filtrem; nejnovější první.

        Karta zprávy (#656) nese i naměřený dopad: `reactions_bp` mapuje
        uzavřená párovací okna z `news_reactions` (minuty → ret_bp pro daný
        symbol) a `reaction_contaminated` říká, že do okna spadl jiný významný
        event (pohyb nejde přičíst téhle zprávě, SPEC 5.1).
        """
        stmt = select(news_events).order_by(desc(news_events.c.ts_event)).limit(limit)
        if from_ts is not None:
            stmt = stmt.where(news_events.c.ts_event >= from_ts)
        if to_ts is not None:
            stmt = stmt.where(news_events.c.ts_event <= to_ts)
        if category is not None:
            stmt = stmt.where(news_events.c.category == category)
        if importance is not None:
            stmt = stmt.where(news_events.c.importance >= importance)
        if kind is not None:
            stmt = stmt.where(news_events.c.kind == kind)
        rows = _rows(engine_factory(), stmt)
        event_ids = [row["id"] for row in rows if isinstance(row.get("id"), int)]
        if event_ids:
            with engine_factory().connect() as conn:
                measured = (
                    conn.execute(
                        select(news_reactions).where(
                            news_reactions.c.event_id.in_(event_ids),
                            news_reactions.c.symbol == symbol,
                        )
                    )
                    .mappings()
                    .all()
                )
            by_event: dict[int, dict[str, float]] = {}
            contaminated: set[int] = set()
            for reaction in measured:
                measured_id = int(reaction["event_id"])
                for window in unpivot_reaction(reaction):
                    by_event.setdefault(measured_id, {})[str(window.window_min)] = window.ret_bp
                    if window.contaminated:
                        contaminated.add(measured_id)
            for row in rows:
                event_id = row.get("id")
                row["reactions_bp"] = by_event.get(event_id) if isinstance(event_id, int) else None
                row["reaction_contaminated"] = event_id in contaminated
        _attach_topic_values(engine_factory(), rows)
        _attach_scheduled_directions(rows)
        _attach_significance(rows)
        return {"news": rows}

    @router.get("/news/markers")
    def news_markers(
        from_ts: dt.datetime | None = Query(None, alias="from"),
        to_ts: dt.datetime | None = Query(None, alias="to"),
        ids: str | None = None,
    ) -> JSONResponse:
        """Zprávy pro markery grafu (#1290): celý rozsah bez stropu, nebo výčet id.

        `from`/`to` = polouzavřený interval [from, to) — graf žádá po seancích,
        takže hranice sousedních seancí se nepřekrývají. Vrací VŠECHNY zprávy
        rozsahu; strop by tiše uřízl čas (#1290), proto je omezená jen délka
        rozsahu (`MARKERS_MAX_RANGE`). `ids` (≤ 100) slouží prokliku
        z upozornění. Řazení vzestupně podle času. Každý řádek nese
        `significance` (stupeň 0–3, None = nevýznamná, ADR-0045).

        Sloupce jsou jen ty, které čte marker a jeho dialog; feed `/news`
        s reakcemi a indexem tématu zůstává pro obrazovku News.
        """
        stmt = select(*MARKER_COLUMNS).order_by(news_events.c.ts_event, news_events.c.id)
        if ids is not None:
            if from_ts is not None or to_ts is not None:
                raise HTTPException(422, "zadej buď ids, nebo from/to — ne obojí")
            stmt = stmt.where(news_events.c.id.in_(_parse_ids(ids)))
        else:
            if from_ts is None or to_ts is None:
                raise HTTPException(422, "chybí from a to (nebo ids)")
            start, end = _utc(from_ts), _utc(to_ts)
            if start >= end:
                raise HTTPException(422, "from musí být před to")
            if end - start > MARKERS_MAX_RANGE:
                raise HTTPException(
                    422,
                    f"rozsah nad {int(MARKERS_MAX_RANGE.total_seconds() // 3600)} h — "
                    "načítej po seancích",
                )
            # Značka stojí v čase zprávy: bez známého času zveřejnění by stála
            # v čase doručení (#2093). Výčet `ids` (proklik) vrací zprávu vždy.
            stmt = stmt.where(
                news_events.c.ts_event >= start,
                news_events.c.ts_event < end,
                publication_time_known_sql(),
            )
        rows = _rows(engine_factory(), stmt)
        _attach_scheduled_directions(rows)
        # Stupeň významnosti i u `ids`: proklik z upozornění vrací i nevýznamné
        # zprávy a graf je zobrazí jako připnuté (#1305)
        _attach_significance(rows)
        # Řádky jsou po `_rows` čisté JSON typy — přímý render místo
        # `jsonable_encoder`, který u seance (~5 tis. řádků) stál ~4× víc
        return JSONResponse({"news": rows})

    @router.get("/news/sources")
    def news_sources_report(days: int = Query(7, ge=1, le=90)) -> dict[str, object]:
        """Audit pokrytí zdrojů (#578 B): registr + realita za okno.

        Per zdroj: tier, čekaný denní objem, dnešní počet, denní průměr okna,
        podíl významných a čas poslední události. „Významná“ = stejná čistá
        funkce jako filtr grafu a upozornění (`news_significance`, #1293) —
        SQL seskupí podle (zdroj, druh, kategorie, importance) a stupeň se
        spočte tady. Latence vůči prvnímu jinému zdroji téže zprávy tu ZATÍM
        není — dedup duplicitní kopie zahazuje, páry nejsou uložené (poctivé
        follow-up, ne tichý dojem).
        """
        engine = engine_factory()
        now = dt.datetime.now(dt.UTC)
        since = now - dt.timedelta(days=days)
        today_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
        stmt = (
            select(
                news_events.c.source,
                news_events.c.kind,
                news_events.c.category,
                news_events.c.importance,
                func.count().label("events"),
                func.max(news_events.c.ts_event).label("last_ts"),
                func.sum(case((news_events.c.ts_event >= today_start, 1), else_=0)).label("today"),
            )
            .where(news_events.c.ts_event >= since)
            .group_by(
                news_events.c.source,
                news_events.c.kind,
                news_events.c.category,
                news_events.c.importance,
            )
        )
        reality: dict[str, _SourceReality] = {}
        with engine.connect() as conn:
            for row in conn.execute(stmt):
                item = reality.setdefault(row.source, _SourceReality())
                item.add(
                    events=int(row.events),
                    today=int(row.today),
                    last_ts=row.last_ts,
                    significant=significance_tier(row.kind, row.importance, row.category)
                    is not None,
                )
            registry = [dict(row._mapping) for row in conn.execute(select(news_sources))]
        known = {entry["source"] for entry in registry}
        # Zdroje mimo registr se hlásí taky — registr má popisovat realitu
        for source in reality:
            if source not in known:
                registry.append(
                    {
                        "source": source,
                        "tier": "neregistrovaný",
                        "expected_daily_volume": None,
                        "enabled": True,
                        "notes": None,
                    }
                )
        report = []
        for entry in registry:
            source_row = reality.get(entry["source"])
            events = source_row.events if source_row else 0
            report.append(
                {
                    **entry,
                    "events_window": events,
                    "events_today": source_row.today if source_row else 0,
                    "daily_avg": round(events / days, 1),
                    "significant_share": (
                        round(source_row.significant / events, 3) if source_row and events else None
                    ),
                    "last_event_ts": (
                        source_row.last_ts.isoformat()
                        if source_row and source_row.last_ts is not None
                        else None
                    ),
                }
            )
        report.sort(key=lambda item: -item["events_window"])
        return {"days": days, "sources": report}

    class SourceToggleIn(BaseModel):
        enabled: bool

    @router.patch("/news/sources/{source}")
    def news_source_toggle(source: str, body: SourceToggleIn) -> dict[str, object]:
        """Zapnutí/vypnutí zdroje v registru (#578) — projeví se po restartu
        news-engine (collectory se staví při startu); UI to u přepínače říká."""
        engine = engine_factory()
        with engine.begin() as conn:
            result = conn.execute(
                sql_update(news_sources)
                .where(news_sources.c.source == source)
                .values(enabled=body.enabled)
            )
        if result.rowcount == 0:
            raise HTTPException(404, f"Zdroj {source!r} není v registru")
        return {"source": source, "enabled": body.enabled}

    @router.get("/news/upcoming")
    def news_upcoming(hours: int = Query(24, ge=1, le=168)) -> dict[str, object]:
        """Nadcházející plánované eventy — podklad pro countdown v UI (9.5)."""
        now = dt.datetime.now(dt.UTC)
        stmt = (
            select(news_events)
            .where(
                news_events.c.kind == "scheduled",
                news_events.c.ts_event > now,
                news_events.c.ts_event <= now + dt.timedelta(hours=hours),
            )
            .order_by(news_events.c.ts_event)
        )
        rows = _rows(engine_factory(), stmt)
        _attach_series_conventions(rows)
        _attach_significance(rows)
        return {"upcoming": rows}

    @functools.cache
    def card_cache() -> Any:
        """Stav karty (partice barů, zafixované dopady); vznikne při prvním dotazu."""
        from gexlens_api.breaking_card import CardCache

        return CardCache(data_dir)

    @router.get("/news/breaking")
    def news_breaking(
        at: dt.datetime | None = None,
        hours: int = Query(12, ge=1, le=72),
        limit: int = Query(50, ge=1, le=200),
    ) -> dict[str, Any]:
        """Karta Breaking news (E-6.28b, ADR-0059 bod 4 a 8), nejnovější první.

        Výběr (`is_breaking` s čerstvostí tier 3), potvrzení, skupina, téma,
        zdroje se zpožděním a dopad ES/NQ z barů — vše při čtení tímiž čistými
        funkcemi jako `news_reactions`. Bez `at` živě; `at` (ISO s pásmem) =
        stav karty v tom okamžiku, jen z dat dostupných v `at`.
        """
        from gexlens_api.breaking_card import breaking_card

        if at is not None and at.tzinfo is None:
            raise HTTPException(422, "at musí nést časové pásmo (např. +00:00)")
        return breaking_card(
            engine_factory(),
            card_cache(),
            at=at,
            now=dt.datetime.now(dt.UTC),
            hours=hours,
            limit=limit,
        )

    @router.get("/news/reactions/typical")
    def news_reactions_typical(symbol: str = "ES") -> dict[str, object]:
        """Typická naměřená reakce per kategorie plánovaných eventů (#1090).

        Medián |ret_bp| v oknech 5/15/60 min z `news_reactions` (ADR-0031)
        pro scheduled eventy dané kategorie, bez kontaminovaných oken (SPEC 5.1).
        Pod `TYPICAL_MIN_SAMPLES` měření se kategorie nevrací — Briefing pak
        poctivě říká „bez měřené reakce", nic se nedosazuje.
        """
        stmt = (
            select(news_reactions, news_events.c.category)
            .join(news_events, news_events.c.id == news_reactions.c.event_id)
            .where(news_events.c.kind == "scheduled", news_reactions.c.symbol == symbol)
        )
        with engine_factory().connect() as conn:
            measured = conn.execute(stmt).mappings().all()
        samples: dict[str, dict[int, list[float]]] = {}
        for reaction in measured:
            category = reaction["category"]
            if not isinstance(category, str):
                continue
            for window in unpivot_reaction(reaction):
                if window.contaminated or window.window_min not in TYPICAL_WINDOWS:
                    continue
                samples.setdefault(category, {}).setdefault(window.window_min, []).append(
                    abs(window.ret_bp)
                )
        typical: list[dict[str, object]] = []
        for category, by_window in sorted(samples.items()):
            windows = {
                str(window_min): {"median_abs_bp": median(values), "n": len(values)}
                for window_min, values in sorted(by_window.items())
                if len(values) >= TYPICAL_MIN_SAMPLES
            }
            if windows:
                typical.append({"category": category, "windows": windows})
        return {"symbol": symbol, "typical": typical}

    @router.get("/news/stats")
    def news_stats(regime: str | None = None) -> dict[str, object]:
        """Empirický model pro inspekci — hit-raty per okno včetně Wilson LB.

        `regime` (#402): all / RiskOn / RiskOff / Neutral / gamma_positive /
        gamma_negative; bez filtru se vrací všechny pohledy. Řádek nese
        `gate_open` z přepočtu, `gate` jsou prahy pro text a progres ve Stats
        (#1267 — frontend nemá vlastní kopii pravidla).
        """
        stmt = select(news_model_stats).order_by(
            news_model_stats.c.category, news_model_stats.c.window_min
        )
        if regime is not None:
            stmt = stmt.where(news_model_stats.c.regime == regime)
        return {"stats": _rows(engine_factory(), stmt), "gate": gate_thresholds()}

    @router.get("/news/latency")
    def news_latency(days: int = Query(7, ge=1, le=14)) -> dict[str, object]:
        """Latence zdrojů: `ts_ingested − ts_event` per zdroj (#358).

        Měří zpoždění ZDROJE, ne naše (cesta je od #335 event-driven).
        Scheduled eventy se neměří — `ts_event` je plánovaný slot, ne čas
        publikace. Latence nad strop se počítají zvlášť (`n_over_cutoff`):
        typicky staré články z prvního fetche feedu nebo backfill, které by
        medián zdroje nesmyslně nafoukly — ale nesmí zmizet beze stopy.
        """
        cutoff_s = 6 * 3600
        since = dt.datetime.now(dt.UTC) - dt.timedelta(days=days)
        stmt = select(
            news_events.c.source,
            news_events.c.ts_event,
            news_events.c.ts_ingested,
        ).where(
            news_events.c.ts_ingested >= since,
            news_events.c.kind != "scheduled",
        )
        with engine_factory().connect() as conn:
            rows = conn.execute(stmt).fetchall()

        by_source: dict[str, dict[str, Any]] = {}
        ingests: dict[str, list[dt.datetime]] = {}
        for row in rows:
            entry = by_source.setdefault(
                row.source,
                {"source": row.source, "n": 0, "n_over_cutoff": 0, "latencies": []},
            )
            latency = (_utc(row.ts_ingested) - _utc(row.ts_event)).total_seconds()
            if latency < 0:
                continue  # budoucí ts_event u ne-scheduled = vadné razítko zdroje
            if latency > cutoff_s:
                entry["n_over_cutoff"] += 1
                continue
            entry["n"] += 1
            entry["latencies"].append(latency)
            ingests.setdefault(row.source, []).append(_utc(row.ts_ingested))

        out = []
        for entry in by_source.values():
            latencies = sorted(entry.pop("latencies"))
            entry["median_s"] = _percentile(latencies, 0.5)
            entry["p90_s"] = _percentile(latencies, 0.9)
            # Dávkované doručení (#358): podíl eventů do 2 s od jiného ingestu
            # téhož zdroje — u dávek je „latence" zčásti artefakt doručování
            arrivals = sorted(ingests.get(str(entry["source"]), []))
            bursts = sum(
                1
                for index in range(1, len(arrivals))
                if (arrivals[index] - arrivals[index - 1]).total_seconds() <= 2
            )
            entry["batch_share"] = bursts / len(arrivals) if arrivals else None
            out.append(entry)
        out.sort(key=lambda item: str(item["source"]))
        return {"days": days, "cutoff_s": cutoff_s, "latency": out}

    @router.get("/news/{event_id}")
    def news_detail(event_id: int) -> dict[str, object]:
        """Detail včetně reakcí, **všech verzí klasifikace** a predikcí (S11)."""
        engine = engine_factory()
        event = _rows(engine, select(news_events).where(news_events.c.id == event_id))
        if not event:
            raise HTTPException(404, f"Event {event_id} neexistuje")
        predictions = _rows(
            engine, select(news_predictions).where(news_predictions.c.event_id == event_id)
        )
        outcomes: list[dict[str, Any]] = []
        if predictions:
            ids = [int(p["id"]) for p in predictions]
            # Okno, které po vyhodnocení přešlo na kontaminované (#1708), se
            # neukáže — tytéž outcomes čtou váhy v news-engine
            outcomes = _rows(
                engine,
                select(news_prediction_outcomes)
                .select_from(
                    news_prediction_outcomes.join(
                        news_predictions,
                        news_predictions.c.id == news_prediction_outcomes.c.prediction_id,
                    ).outerjoin(news_reactions, outcome_reaction_onclause())
                )
                .where(news_prediction_outcomes.c.prediction_id.in_(ids), outcome_window_clean()),
            )
        return {
            "event": event[0],
            # Reakce per (symbol, okno) — tvar z doby před #998 (široký řádek se
            # rozkládá tady, klient tabulku nezná)
            "reactions": _reaction_windows(engine, event_id),
            # Historie verzí, ne jen poslední — bez ní nejde rekonstruovat,
            # co systém věděl v okamžiku predikce
            "classifications": _rows(
                engine,
                select(news_classifications)
                .where(news_classifications.c.event_id == event_id)
                .order_by(news_classifications.c.version),
            ),
            "predictions": predictions,
            "outcomes": outcomes,
        }

    @router.post("/news/{event_id}/explain")
    def news_explain(event_id: int) -> dict[str, object]:
        """Vysvětlení zprávy na vyžádání (#1126 3d): cache navždy, jinak Gemini.

        Informativní vrstva pro člověka — do SentIndexu, vah ani signálů
        neteče. 503 = vypnuto/bez klíče/filtr, 429 = denní strop nebo kvóta.
        """
        try:
            result = explain_event(
                engine_factory(),
                event_id,
                enabled=explain_options.enabled,
                model=explain_options.model,
                daily_tokens=explain_options.daily_tokens,
                api_key=explain_options.api_key,
            )
        except ExplainEventMissing as exc:
            raise HTTPException(404, str(exc)) from exc
        except ExplainBudgetExceeded as exc:
            raise HTTPException(429, str(exc)) from exc
        except ExplainDisabled as exc:
            raise HTTPException(503, str(exc)) from exc
        return {
            "event_id": result.event_id,
            "model": result.model,
            "text": result.text,
            "input_tokens": result.input_tokens,
            "output_tokens": result.output_tokens,
            "created_at": result.created_at.isoformat(),
            "cached": result.cached,
        }

    # ── Sentiment ──────────────────────────────────────────────────

    @router.get("/sentiment/index/{symbol}")
    def sentiment_index(symbol: str, date: dt.date | None = None) -> dict[str, object]:
        """1min řada SentIndexu daného dne (SPEC 5.4), per symbol (ADR-0026).

        Partice `derived/sentiment/{SYMBOL}/{den}.parquet`; historické ploché
        soubory (před ADR-0026) jsou ES legacy — fallback jen pro ES.
        """
        day = date or dt.datetime.now(dt.UTC).date()
        base = data_dir / "derived" / SENTIMENT_SUBDIR
        path = base / symbol / f"{day.isoformat()}.parquet"
        if not path.exists() and symbol == "ES":
            path = base / f"{day.isoformat()}.parquet"
        if not path.exists():
            return {"symbol": symbol, "date": day.isoformat(), "series": []}
        try:
            rows = read_replaced(path, pq.read_table).to_pylist()
        except Exception:
            logger.exception("Nečitelná partice SentIndexu %s", path)
            return {"symbol": symbol, "date": day.isoformat(), "series": []}
        return {
            "symbol": symbol,
            "date": day.isoformat(),
            "series": [
                {"ts_min": row["ts_min"].isoformat(), "value": row["value"]} for row in rows
            ],
        }

    @router.get("/sentiment/daily")
    def sentiment_daily_route(
        symbol: str | None = None,
        from_date: dt.date | None = Query(None, alias="from"),
        to_date: dt.date | None = Query(None, alias="to"),
    ) -> dict[str, object]:
        """OHLC svíčky sentimentu (SPEC 7.1) — zdroj pro Daily pohled i vlny.

        Se `symbol` nese každý řádek i `correction_level_z` (#565): práh korekce
        v σ = 20denní maximum close_z − D, spočtený sdílenou funkcí nad CELOU
        řadou symbolu (okno potřebuje historii před `from`), ať UI nekreslí
        vlastní výklad prahu.
        """
        stmt = select(sentiment_daily).order_by(sentiment_daily.c.date)
        if symbol is not None:
            stmt = stmt.where(sentiment_daily.c.symbol == symbol)
        if from_date is not None:
            stmt = stmt.where(sentiment_daily.c.date >= from_date)
        if to_date is not None:
            stmt = stmt.where(sentiment_daily.c.date <= to_date)
        rows = _rows(engine_factory(), stmt)
        if symbol is not None and rows:
            z_stmt = (
                select(sentiment_daily.c.date, sentiment_daily.c.close, sentiment_daily.c.close_z)
                .where(sentiment_daily.c.symbol == symbol)
                .order_by(sentiment_daily.c.date)
            )
            with engine_factory().connect() as conn:
                z_rows = conn.execute(z_stmt).fetchall()
            points = [
                DailyZ(
                    date=r.date,
                    close=float(r.close),
                    z=float(r.close_z) if r.close_z is not None else None,
                )
                for r in z_rows
            ]
            levels = dict(
                zip((p.date.isoformat() for p in points), correction_levels(points), strict=True)
            )
            for row in rows:
                row["correction_level_z"] = levels.get(str(row.get("date")))
        return {"daily": rows}

    @router.get("/sentiment/topics")
    def sentiment_topics(active: int = Query(0)) -> dict[str, object]:
        """Topic indexy dle kategorií (SPEC 5.5).

        Počítá se z živých dat, ne z uložené řady — topic index je okamžitá
        hodnota a ukládat ho zvlášť by znamenalo držet N řad navíc.
        """
        from gexlens_news.sentindex import ScoredEvent, topic_indexes

        now = dt.datetime.now(dt.UTC)
        stmt = select(
            news_events.c.ts_event,
            news_events.c.category,
            news_events.c.importance,
            news_events.c.sentiment_score,
        ).where(
            news_events.c.ts_event >= now - dt.timedelta(days=7),
            news_events.c.sentiment_score.is_not(None),
            news_events.c.category.is_not(None),
        )
        with engine_factory().connect() as conn:
            rows = conn.execute(stmt).fetchall()
        events = [
            ScoredEvent(
                ts_event=r.ts_event if r.ts_event.tzinfo else r.ts_event.replace(tzinfo=dt.UTC),
                category=r.category,
                importance=int(r.importance or 1),
                score=float(r.sentiment_score),
            )
            for r in rows
        ]
        topics = topic_indexes(events, now)
        if active:
            topics = [topic for topic in topics if topic.active]
        return {
            "topics": [
                {
                    "category": topic.category,
                    "value": topic.value,
                    "events_in_window": topic.events_in_window,
                    "active": topic.active,
                }
                for topic in topics
            ]
        }

    @router.get("/sentiment/topics/series")
    def sentiment_topics_series(days: int = Query(7, ge=1, le=400)) -> dict[str, object]:
        """Kumulativní index per téma v čase + rozpad příspěvků (#566 fáze 1+2).

        Krok řady roste s rozsahem, ať odpověď zůstane malá; eventy se načítají
        i 2 dny PŘED oknem — jejich dozvuk do okna patří (index nemá reset),
        po 2 dnech je příspěvek i nejdelšího half-life zanedbatelný.
        """
        from gexlens_news.sentindex import ScoredEvent, topic_series, topic_shares

        step = 15 if days <= 2 else 60 if days <= 14 else 240 if days <= 92 else 1440
        now = dt.datetime.now(dt.UTC)
        start = now - dt.timedelta(days=days)
        stmt = select(
            news_events.c.ts_event,
            news_events.c.category,
            news_events.c.importance,
            news_events.c.sentiment_score,
        ).where(
            news_events.c.ts_event >= start - dt.timedelta(days=2),
            news_events.c.ts_event <= now,
            news_events.c.sentiment_score.is_not(None),
            news_events.c.category.is_not(None),
        )
        with engine_factory().connect() as conn:
            rows = conn.execute(stmt).fetchall()
        events = [
            ScoredEvent(
                ts_event=r.ts_event if r.ts_event.tzinfo else r.ts_event.replace(tzinfo=dt.UTC),
                category=r.category,
                importance=int(r.importance or 1),
                score=float(r.sentiment_score),
            )
            for r in rows
        ]
        series = topic_series(events, start, now, step_minutes=step)
        shares = topic_shares(events, start, now)
        return {
            "from": start.isoformat(),
            "to": now.isoformat(),
            "step_minutes": step,
            "topics": [
                {
                    "category": share.category,
                    "events": share.events,
                    "weight": share.weight,
                    "share": share.share,
                    "points": [
                        {"ts": ts.isoformat(), "value": value}
                        for ts, value in series.get(share.category, [])
                    ],
                }
                for share in shares
            ],
        }

    @router.get("/sentiment/topics/{category}/events")
    def sentiment_topic_events(
        category: str,
        days: int = Query(7, ge=1, le=400),
        limit: int = Query(50, ge=1, le=200),
    ) -> dict[str, object]:
        """Zprávy, které téma v období tvoří (#566 fáze 3) — dohledatelnost hodnoty."""
        if category not in NEWS_CATEGORIES:
            raise HTTPException(404, f"Neznámá kategorie: {category!r}")
        now = dt.datetime.now(dt.UTC)
        stmt = (
            select(
                news_events.c.id,
                news_events.c.ts_event,
                news_events.c.title,
                news_events.c.source,
                news_events.c.importance,
                news_events.c.sentiment_dir,
                news_events.c.sentiment_score,
            )
            .where(
                news_events.c.category == category,
                news_events.c.ts_event >= now - dt.timedelta(days=days),
                news_events.c.ts_event <= now,
                news_events.c.sentiment_score.is_not(None),
            )
            .order_by(desc(news_events.c.ts_event))
            .limit(limit)
        )
        return {"category": category, "events": _rows(engine_factory(), stmt)}

    @router.get("/sentiment/state")
    def sentiment_state(symbol: str = "ES") -> dict[str, object]:
        """Stav RiskOn/RiskOff/Neutral (#292, SPEC 5.6).

        Počítá se sdílenými pravidly z `gexlens_engine.compute.sentwaves` —
        toutéž implementací, kterou news-engine ukládá vlny. Potvrzený stav
        stojí jen na UZAVŘENÝCH dnech; dnešní průběžný close dává pouze
        „unconfirmed" indikaci.
        """
        from gexlens_news.waves_job import episode_state_payload

        engine = engine_factory()
        stmt = (
            select(
                sentiment_daily.c.date,
                sentiment_daily.c.close,
                sentiment_daily.c.sigma,
                sentiment_daily.c.close_z,
            )
            .where(sentiment_daily.c.symbol == symbol)
            .order_by(sentiment_daily.c.date)
        )
        with engine.connect() as conn:
            rows = conn.execute(stmt).fetchall()
        today = dt.datetime.now(dt.UTC).date()
        completed = [
            DailyClose(date=row.date, close=float(row.close)) for row in rows if row.date < today
        ]
        # Korekční epizody (#565) — jen uzavřené dny, stejně jako vlny
        episode_assessment = assess_episode(
            [
                DailyZ(
                    date=row.date,
                    close=float(row.close),
                    z=float(row.close_z) if row.close_z is not None else None,
                )
                for row in rows
                if row.date < today
            ]
        )
        provisional = next(
            (
                DailyClose(date=row.date, close=float(row.close))
                for row in rows
                if row.date == today
            ),
            None,
        )
        confirmed = assess_state(completed)
        provisional_assessment = (
            assess_state([*completed, provisional]) if provisional is not None else confirmed
        )
        wave = confirmed.wave
        # Škála #640: poslední známá σ(100) — sparkline v UI dělí minutové
        # hodnoty touto σ, ať je výchylka čitelná jako „kolik σ od normálu"
        sigma = next((float(row.sigma) for row in reversed(rows) if row.sigma is not None), None)
        return {
            "symbol": symbol,
            "sigma": sigma,
            "state": confirmed.state,
            "polarity": confirmed.polarity,
            "unconfirmed": provisional is not None
            and provisional_assessment.state != confirmed.state,
            "unconfirmed_state": provisional_assessment.state,
            "last_close": provisional.close if provisional else confirmed.close,
            "ma5": confirmed.ma5,
            "ma10": confirmed.ma10,
            "threshold": confirmed.threshold,
            "current_wave": {
                "direction": wave.direction,
                "start_date": wave.start.isoformat(),
                "end_date": wave.end.isoformat() if wave.end else None,
                "depth": wave.depth,
                "length_days": wave.length_days,
            }
            if wave is not None
            else None,
            **episode_state_payload(episode_assessment),
        }

    @router.get("/sentiment/crowd")
    def sentiment_crowd(
        source: str | None = None,
        from_ts: dt.datetime | None = Query(None, alias="from"),
        to_ts: dt.datetime | None = Query(None, alias="to"),
    ) -> dict[str, object]:
        """Crowd řady (SPEC 2.6) — plní se v N6 (#290)."""
        stmt = select(crowd_sentiment).order_by(crowd_sentiment.c.ts)
        if source is not None:
            stmt = stmt.where(crowd_sentiment.c.source == source)
        if from_ts is not None:
            stmt = stmt.where(crowd_sentiment.c.ts >= from_ts)
        if to_ts is not None:
            stmt = stmt.where(crowd_sentiment.c.ts <= to_ts)
        return {"crowd": _rows(engine_factory(), stmt)}

    # ── Milestones N7/N8 — tvar API drží, data přibudou ────────────

    @router.get("/signals")
    def signals_route(
        mode: str | None = None,
        from_ts: dt.datetime | None = Query(None, alias="from"),
        to_ts: dt.datetime | None = Query(None, alias="to"),
        limit: int = Query(200, ge=1, le=1000),
    ) -> dict[str, object]:
        """Signály včetně `inputs` zdůvodnění a realizované úspěšnosti (#294).

        `from`/`to` vymezují čas signálu — replay konkrétního dne (#295)
        nemá listovat celou historií přes `limit`.
        """
        engine = engine_factory()
        stmt = select(signals).order_by(desc(signals.c.ts)).limit(limit)
        if mode is not None:
            stmt = stmt.where(signals.c.mode == mode)
        if from_ts is not None:
            stmt = stmt.where(signals.c.ts >= from_ts)
        if to_ts is not None:
            stmt = stmt.where(signals.c.ts <= to_ts)
        rows = _rows(engine, stmt)
        if rows:
            ids = [int(row["id"]) for row in rows]
            outcome_rows = _rows(
                engine, select(signal_outcomes).where(signal_outcomes.c.signal_id.in_(ids))
            )
            by_signal: dict[int, list[dict[str, Any]]] = {}
            for outcome in outcome_rows:
                by_signal.setdefault(int(outcome["signal_id"]), []).append(outcome)
            for row in rows:
                row["outcomes"] = sorted(
                    by_signal.get(int(row["id"]), []), key=lambda o: o["window_min"]
                )
        return {"signals": rows}

    @router.get("/review")
    def review_route(resolved: bool = False) -> dict[str, object]:
        """Review fronta s detaily eventů (#293, SPEC 5.7); default nevyřízené."""
        engine = engine_factory()
        stmt = (
            select(
                review_queue.c.event_id,
                review_queue.c.reason,
                review_queue.c.created_at,
                review_queue.c.resolved_at,
                news_events.c.title,
                news_events.c.ts_event,
                news_events.c.category,
                news_events.c.importance,
                news_events.c.sentiment_dir,
                news_events.c.sentiment_score,
                news_events.c.sentiment_source,
            )
            .join(news_events, news_events.c.id == review_queue.c.event_id)
            .order_by(desc(review_queue.c.created_at))
        )
        if not resolved:
            stmt = stmt.where(review_queue.c.resolved_at.is_(None))
        return {"review": _rows(engine, stmt)}

    class ReviewCorrection(BaseModel):
        """Ruční korekce směru/kategorie — aspoň jedno pole (#293)."""

        direction: int | None = Field(None, ge=-1, le=1)
        category: str | None = None

    @router.post("/review/{event_id}")
    def review_correct(event_id: int, correction: ReviewCorrection) -> dict[str, object]:
        """Korekce → NOVÁ verze klasifikace (`source='manual'`, S11).

        Minulé predikce a signály zůstávají nedotčené — nesou verzi, ze
        které vznikly. Denormalizace v `news_events` se přepíše na manual,
        takže korekce se propíše do budoucích výpočtů i trénovacích statistik.
        """
        if correction.direction is None and correction.category is None:
            raise HTTPException(422, "Korekce musí měnit směr nebo kategorii")
        if correction.category is not None and correction.category not in NEWS_CATEGORIES:
            raise HTTPException(422, f"Neznámá kategorie {correction.category!r}")
        engine = engine_factory()
        now = dt.datetime.now(dt.UTC)
        with engine.begin() as conn:
            event = conn.execute(select(news_events).where(news_events.c.id == event_id)).first()
            if event is None:
                raise HTTPException(404, f"Event {event_id} neexistuje")
            latest = conn.execute(
                select(news_classifications)
                .where(news_classifications.c.event_id == event_id)
                .order_by(desc(news_classifications.c.version))
                .limit(1)
            ).first()
            direction = (
                correction.direction
                if correction.direction is not None
                else int(latest.direction if latest is not None else event.sentiment_dir or 0)
            )
            category = (
                correction.category
                or (latest.category if latest is not None else event.category)
                or "OTHER"
            )
            # Síla se korekcí nemění — oprava říká „jiný směr/kategorie",
            # ne „jiná intenzita"; bez předchozí verze neutrální 0.5
            strength = float(latest.strength) if latest is not None else 0.5
            importance = int(latest.importance if latest is not None else event.importance or 1)
            version = int(latest.version) + 1 if latest is not None else 1
            conn.execute(
                insert(news_classifications).values(
                    event_id=event_id,
                    version=version,
                    source="manual",
                    category=category,
                    importance=importance,
                    direction=direction,
                    strength=strength,
                    created_at=now,
                )
            )
            conn.execute(
                sql_update(news_events)
                .where(news_events.c.id == event_id)
                .values(
                    category=category,
                    sentiment_dir=direction,
                    sentiment_score=direction * strength,
                    sentiment_source="manual",
                )
            )
            conn.execute(
                sql_update(review_queue)
                .where(review_queue.c.event_id == event_id)
                .values(resolved_at=now)
            )
        logger.info("Ruční korekce eventu %d: dir=%s, kategorie=%s", event_id, direction, category)
        return {
            "event_id": event_id,
            "version": version,
            "direction": direction,
            "category": category,
            "strength": strength,
        }

    @router.get("/stats/newsvol")
    def stats_newsvol(
        symbol: str = "ES",
        window: int = Query(5, ge=1, le=14400),
        min_sample: int = Query(3, ge=1, le=100),
    ) -> dict[str, object]:
        """Index volatility zpráv (#567): denní průměr |ret_bp| měřených reakcí.

        Směr a velikost jsou dvě informace — SentIndex říká KAM, tohle JAK MOC
        trh na zprávy reaguje. Odvozená řada (žádný nový sběr): agreguje se
        nad `news_reactions` bez kontaminovaných oken (SPEC 5.1); den pod
        `min_sample` reakcí se vynechává (tenký den by lhal extrémem).
        Pásma min/max/průměr přes celou historii dávají hodnotě měřítko.
        """
        if window not in REACTION_ALL_WINDOWS:
            raise HTTPException(400, f"Neznámé okno {window}; povolená: {REACTION_ALL_WINDOWS}")
        stmt = (
            select(
                func.date(news_events.c.ts_event).label("day"),
                func.avg(func.abs(reaction_ret(window))).label("value"),
                func.count().label("sample"),
            )
            .select_from(
                news_reactions.join(news_events, news_events.c.id == news_reactions.c.event_id)
            )
            .where(
                news_reactions.c.symbol == symbol,
                reaction_ret(window).is_not(None),
                reaction_contaminated(window).is_(False),
            )
            .group_by(func.date(news_events.c.ts_event))
            .order_by(func.date(news_events.c.ts_event))
        )
        with engine_factory().connect() as conn:
            rows = conn.execute(stmt).fetchall()
        series: list[dict[str, object]] = []
        values: list[float] = []
        for row in rows:
            if int(row.sample) < min_sample:
                continue
            value = float(row.value)
            values.append(value)
            series.append({"date": str(row.day), "value": value, "sample": int(row.sample)})
        bands = (
            {
                "min": min(values),
                "max": max(values),
                "mean": sum(values) / len(values),
            }
            if values
            else None
        )
        return {"symbol": symbol, "window_min": window, "series": series, "bands": bands}

    @router.get("/stats/waves")
    def stats_waves() -> dict[str, object]:
        """Statistika vln — N8 (#297)."""
        return {"waves": _empty_table(engine_factory(), sentiment_waves)}

    @router.get("/stats/episodes")
    def stats_episodes(symbol: str | None = None) -> dict[str, object]:
        """Korekční epizody SentIndexu (#565, ADR-0037) — řádky `sentiment_episodes`.

        Plní WavesJob full-replace; `params_version` v řádku říká, pod jakými
        D/H epizoda vznikla (v1 = placeholder z prvního měření, ne kalibrace).
        """
        stmt = select(sentiment_episodes).order_by(
            sentiment_episodes.c.symbol, sentiment_episodes.c.start_date
        )
        if symbol is not None:
            stmt = stmt.where(sentiment_episodes.c.symbol == symbol)
        return {"episodes": _rows(engine_factory(), stmt)}

    @router.get("/stats/trackrecord")
    def stats_trackrecord(strategy: str | None = None) -> dict[str, object]:
        """Equity křivky — N8 (#298)."""
        return {"track_record": _empty_table(engine_factory(), track_record, strategy=strategy)}

    @router.get("/stats/releases/hypotheses")
    def stats_release_hypotheses() -> dict[str, object]:
        """Předem registrované hypotézy o reakci na releasy a jejich živý stav (#1296, ADR-0044).

        Stav počítá news-engine (`release_hypotheses`, přepis po každém měření,
        vyhodnocený úsek zmrazený); API jen čte a přidává definice z registru
        v kódu. Bez řádku
        (čerstvá DB, žádný živý release) = „ověřuje se“ s n = 0 — není to chyba.
        """
        from gexlens_news.release_hypotheses import (
            CHECKPOINTS,
            HYPOTHESES,
            REGISTERED_AT,
            STATUS_TESTING,
            next_checkpoint,
        )

        stored = {
            (row["hypothesis"], row["symbol"]): row
            for row in _rows(engine_factory(), select(release_hypotheses))
        }
        hypotheses: list[dict[str, object]] = []
        for hypothesis in HYPOTHESES:
            symbols: dict[str, object] = {}
            for symbol in hypothesis.symbols:
                row = stored.get((hypothesis.id, symbol))
                hits, n = hypothesis.historical[symbol]
                status = str(row["status"]) if row else STATUS_TESTING
                count = int(row["n"]) if row else 0
                symbols[symbol] = {
                    "historical": {"hits": hits, "n": n},
                    "hits": int(row["hits"]) if row else 0,
                    "n": count,
                    "wilson_lb": row["wilson_lb"] if row else None,
                    "wilson_ub": row["wilson_ub"] if row else None,
                    "status": status,
                    "decided_at_n": row["decided_at_n"] if row else None,
                    "next_checkpoint": (
                        next_checkpoint(count) if status == STATUS_TESTING else None
                    ),
                    "outcomes": list(row["outcomes"] or []) if row else [],
                    "computed_at": row["computed_at"] if row else None,
                }
            hypotheses.append(
                {
                    "id": hypothesis.id,
                    "label": hypothesis.label,
                    "rule": hypothesis.rule,
                    "in_preview": hypothesis.in_preview,
                    "symbols": symbols,
                }
            )
        return {
            "registered_at": REGISTERED_AT.isoformat(),
            "criteria": {
                "checkpoints": list(CHECKPOINTS),
                "confidence": 0.95,
                "verified": "dolní mez Wilsonova 95% intervalu nad 50 %",
                "rejected": "horní mez pod 50 %, nebo n = 30 bez ověření",
            },
            "hypotheses": hypotheses,
        }

    @router.get("/sentiment/summary")
    def sentiment_summary() -> dict[str, object]:
        """Rychlý přehled pro UI: kolik dat modul má."""
        engine = engine_factory()
        with engine.connect() as conn:
            events = conn.execute(select(func.count()).select_from(news_events)).scalar() or 0
            # Počet změřených OKEN (jako před #998), ne řádků širokého tvaru
            reactions = (
                conn.execute(
                    select(
                        sum(
                            (func.count(reaction_ret(window)) for window in REACTION_ALL_WINDOWS),
                            start=literal(0),
                        )
                    ).select_from(news_reactions)
                ).scalar()
                or 0
            )
            buckets = conn.execute(select(func.count()).select_from(news_model_stats)).scalar() or 0
        return {"events": int(events), "reactions": int(reactions), "model_buckets": int(buckets)}

    return router
