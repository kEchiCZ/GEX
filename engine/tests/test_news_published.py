"""Čas zveřejnění zprávy známý? (#2093) — čistá funkce a její SQL protějšek."""

import datetime as dt
from pathlib import Path

import pytest
from sqlalchemy import create_engine, insert, select

from gexlens_engine.compute.news_published import publication_time_known
from gexlens_engine.storage.sentiment import (
    ensure_sentiment_schema,
    news_events,
    publication_time_known_sql,
)

TS = dt.datetime(2026, 12, 1, 15, 0, tzinfo=dt.UTC)

#: (zdroj, raw, čas známý) — každá větev pravidla a okraje vzoru odkazu
CASES: list[tuple[str, dict[str, object] | None, bool]] = [
    ("alpaca", {"benzinga_url": "https://www.benzinga.com/news/26/10/1/x", "author": "B"}, True),
    ("alpaca", {"benzinga_url": "https://benzinga.com/markets/x"}, True),
    ("alpaca", {"benzinga_url": "http://www.benzinga.com/x"}, True),
    # Od 21. 10. 2026: tiskové zprávy s odkazem jinam, čas = doručení
    ("alpaca", {"benzinga_url": "https://www.globenewswire.com/news-release/x"}, False),
    ("alpaca", {"benzinga_url": "https://fiscal.ai/x", "author": "fiscal.ai"}, False),
    # Doména jen podobná, nebo benzinga.com jinde než na začátku
    ("alpaca", {"benzinga_url": "https://www.benzinga.com.evil.io/x"}, False),
    ("alpaca", {"benzinga_url": "https://example.com/?u=https://www.benzinga.com/x"}, False),
    ("alpaca", {"benzinga_url": "ftp://www.benzinga.com/x"}, False),
    ("alpaca", {"benzinga_url": "https://www.benzinga.com"}, False),
    ("alpaca", {"benzinga_url": None, "author": "B"}, False),
    ("alpaca", {"author": "Benzinga Newsdesk"}, False),
    ("alpaca", {}, False),
    ("alpaca", None, False),
    # Ostatní zdroje: čas zveřejnění známý bez ohledu na payload
    ("rss_news", {}, True),
    ("finnhub", {"benzinga_url": "https://fiscal.ai/x"}, True),
    ("ibkr_brfg", None, True),
    ("bluesky", {"curated": True}, True),
]


@pytest.mark.parametrize(("source", "raw", "known"), CASES)
def test_cista_funkce(source: str, raw: dict[str, object] | None, known: bool) -> None:
    assert publication_time_known(source, raw) is known


def test_sql_protejsek_dava_totez_co_cista_funkce(tmp_path: Path) -> None:
    """Ekvivalence obou podob pravidla nad týmiž řádky, ve WHERE i jako sloupec."""
    engine = create_engine(f"sqlite+pysqlite:///{tmp_path / 'news.sqlite'}")
    ensure_sentiment_schema(engine)
    expected: dict[int, bool] = {}
    with engine.begin() as conn:
        for index, (source, raw, _known) in enumerate(CASES):
            key = conn.execute(
                insert(news_events).values(
                    ts_event=TS,
                    ts_ingested=TS,
                    source=source,
                    kind="headline",
                    title=f"zpráva {index}",
                    symbols=[],
                    market_closed=False,
                    dedup_hash=f"cas-{index}",
                    raw=raw if raw is not None else {},
                )
            ).inserted_primary_key
            assert key is not None
            expected[int(key[0])] = publication_time_known(source, raw)
    with engine.connect() as conn:
        kept = {
            int(row.id)
            for row in conn.execute(select(news_events.c.id).where(publication_time_known_sql()))
        }
        column = {
            int(row.id): row.known
            for row in conn.execute(
                select(news_events.c.id, publication_time_known_sql().label("known"))
            )
        }
    assert kept == {event_id for event_id, known in expected.items() if known}
    # Jako sloupec bool bez NULL: chybějící odkaz je False, ne None
    assert {event_id: bool(value) for event_id, value in column.items()} == expected
    assert all(value is not None for value in column.values())
    assert set(expected.values()) == {True, False}
