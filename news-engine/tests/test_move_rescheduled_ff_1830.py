"""Přesun posunutých releasů FF v historii a K1 sousedů (#1830).

Tvar z produkce: BOJ Policy Rate 30. 10. 2026 uložený živým sběrem ve 02:30, vyšel 03:02.
Sousední zpráva s jinou kategorií měla okno 15 min kontaminované minutou, kdy nic nevyšlo.
Skript žije ve `scripts/`, načítá se přes importlib jako ostatní skripty.
"""

from __future__ import annotations

import datetime as dt
import importlib.util
import json
import sys
from pathlib import Path
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq
from sqlalchemy import create_engine, func, insert, select
from sqlalchemy.engine import Engine

from gexlens_engine.compute.newstext import event_dedup_hash
from gexlens_engine.storage.sentiment import (
    ensure_sentiment_schema,
    news_events,
    news_prediction_outcomes,
    news_predictions,
    news_reactions,
)

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "move_rescheduled_ff_1830.py"
BOJ = "JPY BOJ Policy Rate"
STORED = dt.datetime(2026, 10, 30, 2, 30, tzinfo=dt.UTC)
RELEASED = dt.datetime(2026, 10, 30, 3, 2, tzinfo=dt.UTC)
NEIGHBOUR = dt.datetime(2026, 10, 30, 2, 18, tzinfo=dt.UTC)
NOW = dt.datetime(2026, 11, 20, 12, 0, tzinfo=dt.UTC)
#: Okna sousední zprávy (02:18): fantom z 02:30 padá do 15 a 60 min, release z 03:02 jen do 60
CONTAMINATED_BY_STORED = {1: False, 5: False, 15: True, 60: True}
CONTAMINATED_BY_RELEASE = {1: False, 5: False, 15: False, 60: True}
CLEAN = {1: False, 5: False, 15: False, 60: False}


def load_script() -> Any:
    spec = importlib.util.spec_from_file_location("move_rescheduled_ff_1830", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    # Dataclassy skriptu (odložené anotace) hledají svůj modul v sys.modules
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def write_bar_times(data_dir: Path, day: dt.date) -> None:
    """Minutové bary celého dne; K1 z archivu čte jen `ts_min`."""
    start = dt.datetime.combine(day, dt.time(), tzinfo=dt.UTC)
    stamps = [start + dt.timedelta(minutes=m) for m in range(24 * 60)]
    for symbol in ("ES", "NQ"):
        directory = data_dir / "derived" / symbol / "bars"
        directory.mkdir(parents=True, exist_ok=True)
        pq.write_table(
            pa.table({"ts_min": pa.array(stamps, pa.timestamp("us", tz="UTC"))}),
            directory / f"{day.isoformat()}.parquet",
        )


def _reaction(event_id: int, symbol: str, flags: dict[int, bool]) -> dict[str, Any]:
    return {
        "event_id": event_id,
        "symbol": symbol,
        "deferred_min": False,
        "computed_at_min": NOW,
        **{f"ret_{w}": 1.0 for w in flags},
        **{f"cont_{w}": value for w, value in flags.items()},
    }


def make_db(tmp_path: Path) -> tuple[Engine, int, int]:
    """Řádek BOJ ze živého sběru (bez FF `id`) s reakcí a predikcí, soused s K1 od něj."""
    engine = create_engine(f"sqlite+pysqlite:///{tmp_path / 'news.sqlite'}")
    ensure_sentiment_schema(engine)
    write_bar_times(tmp_path / "data", STORED.date())
    with engine.begin() as conn:
        boj = conn.execute(
            insert(news_events).values(
                ts_event=STORED,
                ts_ingested=STORED - dt.timedelta(days=3),
                source="forexfactory",
                source_uid=f"JPY|BOJ Policy Rate|{STORED.isoformat()}",
                kind="scheduled",
                category="OTHER",
                importance=2,
                title=BOJ,
                symbols=[],
                market_closed=False,
                dedup_hash=event_dedup_hash("scheduled", BOJ, STORED),
                raw={"title": BOJ},
            )
        ).inserted_primary_key
        neighbour = conn.execute(
            insert(news_events).values(
                ts_event=NEIGHBOUR,
                ts_ingested=NEIGHBOUR,
                source="finnhub",
                kind="headline",
                category="TECH",
                importance=1,
                title="Nikkei chip stocks slide",
                symbols=[],
                market_closed=False,
                dedup_hash="neighbour",
                raw={},
            )
        ).inserted_primary_key
        assert boj is not None and neighbour is not None
        boj_id, neighbour_id = int(boj[0]), int(neighbour[0])
        conn.execute(
            insert(news_reactions),
            [
                _reaction(boj_id, "ES", CLEAN),
                _reaction(boj_id, "NQ", CLEAN),
                _reaction(neighbour_id, "ES", CONTAMINATED_BY_STORED),
                _reaction(neighbour_id, "NQ", CONTAMINATED_BY_STORED),
            ],
        )
        prediction = conn.execute(
            insert(news_predictions).values(
                event_id=boj_id, predicted_dir=-1, predictor="rule", created_at=NOW
            )
        ).inserted_primary_key
        assert prediction is not None
        conn.execute(
            insert(news_prediction_outcomes).values(
                prediction_id=int(prediction[0]),
                symbol="ES",
                window_min=5,
                realized_dir=1,
                correct=False,
                computed_at=NOW,
            )
        )
    return engine, boj_id, neighbour_id


def fake_fetch(week: str) -> str:
    """Stránka týdne 26. 10. s BOJ v čase releasu; ostatní týdny prázdné."""
    events = []
    if week == "oct26.2026":
        events = [
            {
                "id": 140001,
                "name": "BOJ Policy Rate",
                "currency": "JPY",
                "dateline": int(RELEASED.timestamp()),
                "impactName": "high",
                "forecast": "0.75%",
                "previous": "0.75%",
                "actual": "0.75%",
            }
        ]
    days = [{"events": events}]
    return f"<script>window.calendarComponentStates[1] = {{ days: {json.dumps(days)} }};</script>"


def neighbour_flags(engine: Engine, event_id: int) -> dict[str, dict[int, bool]]:
    with engine.connect() as conn:
        rows = conn.execute(
            select(news_reactions).where(news_reactions.c.event_id == event_id)
        ).mappings()
        return {str(r["symbol"]): {w: bool(r[f"cont_{w}"]) for w in CLEAN} for r in rows}


def boj_state(engine: Engine, boj_id: int) -> tuple[dt.datetime, int, int, int]:
    with engine.connect() as conn:
        ts = conn.execute(
            select(news_events.c.ts_event).where(news_events.c.id == boj_id)
        ).scalar_one()
        reactions = conn.execute(
            select(func.count())
            .select_from(news_reactions)
            .where(news_reactions.c.event_id == boj_id)
        ).scalar_one()
        predictions = conn.execute(select(func.count()).select_from(news_predictions)).scalar_one()
        outcomes = conn.execute(
            select(func.count()).select_from(news_prediction_outcomes)
        ).scalar_one()
    return ts.replace(tzinfo=dt.UTC), reactions, predictions, outcomes


def test_dry_run_plans_move_and_neighbour_k1_and_writes_nothing(tmp_path: Path) -> None:
    script = load_script()
    engine, boj_id, neighbour_id = make_db(tmp_path)

    plan = script.plan_moves(engine, fetch=fake_fetch, now=NOW, data_dir=tmp_path / "data")

    [(row, event)] = plan.pairs
    assert (row.id, row.ts_event, event.ts_event) == (boj_id, STORED, RELEASED)
    assert (plan.reactions, plan.outcomes, plan.unclear, plan.too_recent) == (2, 1, 0, 0)
    # Sousedovi se uvolní okno 15 min u ES i NQ, 60 min kontaminuje i skutečný release
    assert sorted((c.event_id, c.symbol) for c in plan.k1) == [
        (neighbour_id, "ES"),
        (neighbour_id, "NQ"),
    ]
    assert all(c.new == CONTAMINATED_BY_RELEASE for c in plan.k1)
    assert (plan.k1_freed, plan.k1_new) == (2, 0)
    report = script.format_report(plan, None)
    assert "dry-run" in report and "| 32 |" in report
    # Nic se nezapsalo
    assert boj_state(engine, boj_id) == (STORED, 2, 1, 1)
    assert neighbour_flags(engine, neighbour_id)["ES"] == CONTAMINATED_BY_STORED


def test_apply_moves_row_writes_k1_and_is_idempotent(tmp_path: Path) -> None:
    script = load_script()
    engine, boj_id, neighbour_id = make_db(tmp_path)

    plan = script.plan_moves(engine, fetch=fake_fetch, now=NOW, data_dir=tmp_path / "data")
    applied = script.apply_plan(engine, plan)

    assert (applied.k1_rows, applied.moved, applied.reactions, applied.outcomes) == (2, 1, 2, 1)
    assert applied.skipped == []
    # Řádek na čase releasu bez reakcí a outcomes (přeměří je news-engine), predikce zůstává
    assert boj_state(engine, boj_id) == (RELEASED, 0, 1, 0)
    assert neighbour_flags(engine, neighbour_id) == {
        "ES": CONTAMINATED_BY_RELEASE,
        "NQ": CONTAMINATED_BY_RELEASE,
    }

    again = script.plan_moves(engine, fetch=fake_fetch, now=NOW, data_dir=tmp_path / "data")
    assert (again.pairs, again.k1) == ([], [])


def test_recent_reschedule_is_left_to_live_writer(tmp_path: Path) -> None:
    """Posun mladší než `min_age_days`: widget feed a živý zápis ho ještě drží."""
    script = load_script()
    engine, boj_id, _ = make_db(tmp_path)

    plan = script.plan_moves(
        engine,
        fetch=fake_fetch,
        now=RELEASED + dt.timedelta(days=3),
        data_dir=tmp_path / "data",
    )

    assert (plan.pairs, plan.too_recent, plan.k1) == ([], 1, [])
    assert boj_state(engine, boj_id)[0] == STORED
