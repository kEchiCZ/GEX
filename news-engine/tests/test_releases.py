"""Ohlášené releasy (#1296): řady, headline shluku, rodina, znaménko překvapení, FF dopad."""

import datetime as dt
from pathlib import Path

from sqlalchemy import create_engine, insert

from gexlens_engine.storage.sentiment import ensure_sentiment_schema, news_events
from gexlens_news.releases import (
    ReleaseEvent,
    cluster_releases,
    family_of,
    impact_of,
    load_releases,
)

UTC = dt.UTC
T = dt.datetime(2026, 9, 11, 12, 30, tzinfo=UTC)


def event(
    event_id: int,
    title: str,
    *,
    impact: str | None = "high",
    at: dt.datetime = T,
    forecast: float | None = None,
    actual: float | None = None,
) -> ReleaseEvent:
    return ReleaseEvent(
        id=event_id, ts=at, title=title, impact=impact, forecast=forecast, actual=actual
    )


def headline_and_family(*titles: str) -> tuple[str, str | None]:
    (cluster,) = cluster_releases(event(i, title) for i, title in enumerate(titles, 1))
    return cluster.headline.series, cluster.family


def test_headline_a_rodina_shluku() -> None:
    assert headline_and_family(
        "USD CPI y/y", "USD CPI m/m", "USD Core CPI m/m", "USD Core CPI y/y"
    ) == ("Core CPI m/m", "CPI")
    assert headline_and_family("USD Unemployment Claims", "USD Retail Sales m/m") == (
        "Retail Sales m/m",
        "RETAIL",
    )
    assert headline_and_family("USD Retail Sales m/m", "USD Core PPI m/m") == (
        "Core PPI m/m",
        "PPI",
    )
    assert headline_and_family("USD FOMC Statement", "USD Federal Funds Rate") == (
        "Federal Funds Rate",
        "FOMC",
    )
    assert headline_and_family("USD Average Hourly Earnings m/m", "USD Unemployment Rate") == (
        "Unemployment Rate",
        "NFP",
    )
    assert headline_and_family("USD Advance GDP q/q", "USD Unemployment Claims")[1] is None
    assert family_of("Neznámá řada") is None


def test_shluk_po_minute_a_jen_high_medium() -> None:
    clusters = cluster_releases(
        [
            event(1, "USD Core PPI m/m", at=T + dt.timedelta(seconds=3)),
            event(2, "USD PPI m/m", impact="medium"),
            event(3, "USD Building Permits", impact="low"),
            event(4, "USD ISM Services PMI", at=T + dt.timedelta(minutes=90)),
        ]
    )
    assert [cluster.ts for cluster in clusters] == [T, T + dt.timedelta(minutes=90)]
    assert [item.id for item in clusters[0].events] == [1, 2]
    assert clusters[0].has_high
    # High před Medium u téže řady
    (same,) = cluster_releases(
        [event(5, "USD CPI m/m", impact="medium"), event(6, "USD CPI m/m", impact="high")]
    )
    assert same.headline.id == 6


def at(stamp: str) -> dt.datetime:
    return dt.datetime.fromisoformat(stamp).replace(tzinfo=UTC)


def test_dohanejici_polozka_minutu_pred_releasem_do_shluku_nejde() -> None:
    """Golden #1831: řádky `news_events` produkce (id, čas, titulek, odhad, actual, FF dopad).

    Opožděný starší měsíc přišel bez odhadu minutu před aktuálním releasem téže řady;
    dřív to byly dva shluky téhož pohybu (6 řádků `release_moves` navíc).
    """
    nfp = [  # 2025-12-16: říjen bez odhadu 13:29, listopad 13:30 (NFP)
        event(
            107129,
            "USD Average Hourly Earnings m/m",
            impact="medium",
            at=at("2025-12-16 13:29"),
            actual=0.4,
        ),
        event(
            107130,
            "USD Non-Farm Employment Change",
            impact="medium",
            at=at("2025-12-16 13:29"),
            actual=-105000,
        ),
        event(
            107132, "USD Core Retail Sales m/m", at=at("2025-12-16 13:30"), forecast=0.2, actual=0.4
        ),
        event(107134, "USD Retail Sales m/m", at=at("2025-12-16 13:30"), forecast=0.1, actual=0),
        event(107135, "USD Unemployment Rate", at=at("2025-12-16 13:30"), forecast=4.5, actual=4.6),
        event(
            18172369,
            "USD Average Hourly Earnings m/m",
            at=at("2025-12-16 13:30"),
            forecast=0.3,
            actual=0.1,
        ),
        event(
            18172370,
            "USD Non-Farm Employment Change",
            at=at("2025-12-16 13:30"),
            forecast=51000,
            actual=64000,
        ),
    ]
    ppi = [  # 2026-01-14 (PPI)
        event(107448, "USD Core PPI m/m", impact="medium", at=at("2026-01-14 13:29"), actual=0.3),
        event(107449, "USD PPI m/m", impact="medium", at=at("2026-01-14 13:29"), actual=0.1),
        event(
            107451, "USD Core Retail Sales m/m", at=at("2026-01-14 13:30"), forecast=0.4, actual=0.5
        ),
        event(107453, "USD Retail Sales m/m", at=at("2026-01-14 13:30"), forecast=0.5, actual=0.6),
        event(
            107454,
            "USD Current Account",
            impact="low",
            at=at("2026-01-14 13:30"),
            forecast=-235e9,
            actual=-226e9,
        ),
        event(18172378, "USD Core PPI m/m", at=at("2026-01-14 13:30"), forecast=0.2, actual=0),
        event(18172379, "USD PPI m/m", at=at("2026-01-14 13:30"), forecast=0.2, actual=0.2),
    ]
    pce = [  # 2026-01-22 (PCE)
        event(
            107587,
            "USD Core PCE Price Index m/m",
            impact="medium",
            at=at("2026-01-22 14:59"),
            actual=0.2,
        ),
        event(
            107588, "USD Personal Income m/m", impact="low", at=at("2026-01-22 14:59"), actual=0.1
        ),
        event(
            107589, "USD Personal Spending m/m", impact="low", at=at("2026-01-22 14:59"), actual=0.5
        ),
        event(
            18172383,
            "USD Core PCE Price Index m/m",
            at=at("2026-01-22 15:00"),
            forecast=0.2,
            actual=0.2,
        ),
        event(
            18172384,
            "USD Personal Income m/m",
            impact="low",
            at=at("2026-01-22 15:00"),
            forecast=0.4,
            actual=0.3,
        ),
        event(
            18172385,
            "USD Personal Spending m/m",
            impact="low",
            at=at("2026-01-22 15:00"),
            forecast=0.5,
            actual=0.5,
        ),
    ]
    clusters = cluster_releases(nfp + ppi + pce)
    assert [(c.ts, c.headline.id, c.family) for c in clusters] == [
        (at("2025-12-16 13:30"), 18172370, "NFP"),
        (at("2026-01-14 13:30"), 18172378, "PPI"),
        (at("2026-01-22 15:00"), 18172383, "PCE"),
    ]
    assert [item.id for item in clusters[0].events] == [18172370, 107134, 107132, 107135, 18172369]
    assert [item.id for item in clusters[1].events] == [18172378, 18172379, 107453, 107451]


def test_bez_odhadu_zustava_bez_releasu_tez_rady_minutu_pozdeji() -> None:
    later = T + dt.timedelta(minutes=1)
    clusters = cluster_releases(
        [
            # Obě minuty bez odhadu (týdenní ADP) — nic se nevyřazuje
            event(1, "USD ADP Weekly Employment Change", impact="medium"),
            event(2, "USD ADP Weekly Employment Change", impact="medium", at=later),
            # Jiná řada s odhadem minutu později dohánějící položku nedělá
            event(3, "USD Richmond Manufacturing Index", impact="medium"),
            event(4, "USD JOLTS Job Openings", at=later, forecast=7.1e6),
            # Táž řada s odhadem až za 2 minuty
            event(5, "USD New Home Sales", impact="medium"),
            event(6, "USD New Home Sales", at=T + dt.timedelta(minutes=2), forecast=7e5),
            # Řádek s odhadem minutu před releasem téže řady zůstává
            event(7, "USD Core PPI m/m", forecast=0.2),
            event(8, "USD Core PPI m/m", at=later, forecast=0.2),
        ]
    )
    assert [sorted(item.id for item in c.events) for c in clusters] == [
        [1, 3, 5, 7],
        [2, 4, 8],
        [6],
    ]


def test_znamenko_prekvapeni_s_polaritou() -> None:
    assert event(1, "USD Core CPI m/m", forecast=0.3, actual=0.4).surprise_sign() == 1
    assert event(1, "USD Core CPI m/m", forecast=0.3, actual=0.2).surprise_sign() == -1
    assert event(1, "USD Core CPI m/m", forecast=0.3, actual=0.3).surprise_sign() == 0
    # Vyšší nezaměstnanost = slabší ekonomika
    assert event(1, "USD Unemployment Rate", forecast=4.2, actual=4.3).surprise_sign() == -1
    assert event(1, "USD Core CPI m/m", forecast=None, actual=0.3).surprise_sign() is None
    assert event(1, "USD Neznámá", forecast=1.0, actual=2.0).surprise_sign() is None


def test_impact_z_raw() -> None:
    assert impact_of({"impact": "High"}) == "high"
    assert impact_of({"impactName": "medium"}) == "medium"
    assert impact_of({"impactName": "high", "impact": "Low"}) == "high"
    assert impact_of({}) is None
    assert impact_of(None) is None


def test_load_releases_z_db(tmp_path: Path) -> None:
    engine = create_engine(f"sqlite+pysqlite:///{tmp_path / 'news.sqlite'}")
    ensure_sentiment_schema(engine)

    def row(
        event_id: int, title: str, raw: dict[str, str], kind: str = "scheduled"
    ) -> dict[str, object]:
        return {
            "id": event_id,
            "ts_event": T,
            "ts_ingested": T - dt.timedelta(days=2),
            "source": "forexfactory",
            "kind": kind,
            "title": title,
            "symbols": [],
            "market_closed": False,
            "dedup_hash": f"h{event_id}",
            "forecast": 0.3,
            "raw": raw,
        }

    with engine.begin() as conn:
        conn.execute(
            insert(news_events),
            [
                row(1, "USD Core CPI m/m", {"impact": "High", "forecast": "0.3%"}),
                row(2, "USD CPI y/y", {"impactName": "medium"}),
                row(3, "USD Building Permits", {"impact": "Low"}),
                row(4, "EUR CPI m/m", {"impact": "High"}),
                row(5, "USD Core CPI m/m", {"impact": "High"}, kind="headline"),
            ],
        )
    events = load_releases(engine, T - dt.timedelta(minutes=1), T + dt.timedelta(minutes=1))
    assert [item.id for item in events] == [1, 2]
    assert events[0].forecast_text == "0.3%" and events[0].forecast == 0.3
    assert events[0].ts.tzinfo is not None
