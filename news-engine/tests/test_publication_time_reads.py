"""Zprávy bez známého času zveřejnění se nečtou tam, kde se měří od času zprávy (#2093).

Jedna datová sada pro všechna místa čtení: zpráva RSS (čas známý), zpráva
Alpaca s odkazem na benzinga.com (čas známý) a tisková zpráva Alpaca
s odkazem jinam (od 21. 10. 2026, čas = doručení). Každá má reakci ES,
predikci a outcome; liší se kategorií a minutou, aby šlo poznat, co prošlo.
"""

import datetime as dt
from pathlib import Path
from types import SimpleNamespace

from sqlalchemy import create_engine, insert
from sqlalchemy.engine import Engine

from gexlens_engine.storage.sentiment import (
    ReactionWindow,
    ensure_sentiment_schema,
    news_events,
    news_prediction_outcomes,
    news_predictions,
    news_reactions,
    reaction_row_values,
)
from gexlens_news.bars import BarsRepository
from gexlens_news.contamination import classified_events
from gexlens_news.drift import DriftJob
from gexlens_news.model_stats import surprise_bucket
from gexlens_news.model_stats_job import ModelStatsJob
from gexlens_news.ngram_job import NgramShadowJob
from gexlens_news.prediction_job import PredictionJob
from gexlens_news.reaction_job import ReactionJob
from gexlens_news.sentiment_backfill import load_scored_events
from gexlens_news.sentindex_job import SentIndexJob

NOW = dt.datetime(2026, 12, 1, 16, 0, tzinfo=dt.UTC)
TS = NOW - dt.timedelta(hours=2)
WINDOWS = (1, 5, 15, 60)

#: (titulek, zdroj, raw, kategorie, minuta po TS)
EVENTS = [
    ("RSS", "rss_news", {}, "FED", 0),
    ("Benzinga", "alpaca", {"benzinga_url": "https://www.benzinga.com/news/x"}, "TECH", 2),
    ("Tisková", "alpaca", {"benzinga_url": "https://www.globenewswire.com/x"}, "TECH", 4),
]


def make(tmp_path: Path) -> tuple[Engine, dict[str, int]]:
    engine = create_engine(f"sqlite+pysqlite:///{tmp_path / 'news.sqlite'}")
    ensure_sentiment_schema(engine)
    ids: dict[str, int] = {}
    with engine.begin() as conn:
        for title, source, raw, category, minute in EVENTS:
            ts = TS + dt.timedelta(minutes=minute)
            key = conn.execute(
                insert(news_events).values(
                    ts_event=ts,
                    ts_ingested=ts,
                    source=source,
                    kind="headline",
                    title=title,
                    category=category,
                    importance=2,
                    sentiment_dir=1,
                    sentiment_score=0.5,
                    sentiment_source="rule",
                    symbols=[],
                    market_closed=False,
                    dedup_hash=title,
                    raw=raw,
                )
            ).inserted_primary_key
            assert key is not None
            event_id = ids[title] = int(key[0])
            measured = [
                ReactionWindow(
                    window_min=window,
                    ret_bp=8.0,
                    range_bp=10.0,
                    vol_z=None,
                    contaminated=False,
                    deferred=False,
                    gex_regime=None,
                    computed_at=NOW,
                )
                for window in WINDOWS
            ]
            conn.execute(
                insert(news_reactions).values(
                    event_id=event_id, symbol="ES", **reaction_row_values(measured)
                )
            )
            pkey = conn.execute(
                insert(news_predictions).values(
                    event_id=event_id,
                    predicted_dir=1,
                    predictor="rule",
                    classification_version=1,
                    created_at=NOW,
                )
            ).inserted_primary_key
            assert pkey is not None
            conn.execute(
                insert(news_prediction_outcomes),
                [
                    {
                        "prediction_id": int(pkey[0]),
                        "symbol": "ES",
                        "window_min": window,
                        "realized_dir": 1,
                        "correct": True,
                        "computed_at": NOW,
                    }
                    for window in WINDOWS
                ],
            )
    return engine, ids


def test_statistiky_modelu_neberou_reakce_zpravy_s_neznamym_casem(tmp_path: Path) -> None:
    engine, _ = make(tmp_path)
    samples = list(ModelStatsJob(engine).iter_samples())
    per_category = {
        category: sum(1 for s in samples if s.category == category) for category in ("FED", "TECH")
    }
    # Každá zpráva dává 4 okna; z TECH zbyla jen zpráva Benzinga
    assert per_category == {"FED": 4, "TECH": 4}


def test_vahy_predikci_nepocitaji_outcomes_zpravy_s_neznamym_casem(tmp_path: Path) -> None:
    engine, _ = make(tmp_path)
    counts = {c.category: c.n for c in PredictionJob(engine).load_hit_counts(NOW, "ES")}
    assert counts == {"FED": 1, "TECH": 1}


def test_sentindex_a_jeho_backfill_neberou_zpravu_s_neznamym_casem(tmp_path: Path) -> None:
    engine, _ = make(tmp_path)
    live = SentIndexJob(engine, tmp_path).load_events(NOW, "ES")
    retro = load_scored_events(engine, "ES")
    expected = [TS, TS + dt.timedelta(minutes=2)]
    assert sorted(e.ts_event for e in live) == expected
    assert sorted(e.ts_event for e in retro) == expected


def test_zprava_s_neznamym_casem_nekontaminuje_pri_mereni_reakce(tmp_path: Path) -> None:
    engine, _ = make(tmp_path)
    job = ReactionJob(engine, BarsRepository(tmp_path))
    found = job._contaminating(TS - dt.timedelta(minutes=1), "OTHER", TS)
    assert sorted(found) == [TS, TS + dt.timedelta(minutes=2)]


def test_klasifikovane_eventy_nesou_priznak_casu(tmp_path: Path) -> None:
    """Přepočet K1 (hodinový i skript) staví kontaminující jen ze zpráv s `time_known`."""
    engine, ids = make(tmp_path)
    with engine.connect() as conn:
        flags = {int(row.id): bool(row.time_known) for row in classified_events(conn)}
    assert flags == {ids["RSS"]: True, ids["Benzinga"]: True, ids["Tisková"]: False}


def test_drift_nebere_reakce_zpravy_s_neznamym_casem(tmp_path: Path) -> None:
    engine, _ = make(tmp_path)
    bucket = SimpleNamespace(
        category="TECH",
        importance=2,
        symbol="ES",
        deferred=False,
        surprise_bucket=surprise_bucket(None),
    )
    assert DriftJob(engine)._recent_bucket_hits(bucket) == (1, 1)


def test_ngram_netrenuje_na_zprave_s_neznamym_casem(tmp_path: Path) -> None:
    engine, _ = make(tmp_path)
    titles = sorted(row[0] for row in NgramShadowJob(engine)._training_rows())
    assert titles == ["Benzinga", "RSS"]
