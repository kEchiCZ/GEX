"""Testy REST endpointů SentimentLensu (#285) a WS kanálů (#286)."""

import datetime as dt
from pathlib import Path
from typing import cast

import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import insert

from gexlens_api.main import create_app
from gexlens_api.meta_repo import MetaRepository
from gexlens_engine.config import Settings
from gexlens_engine.storage.sentiment import (
    ReactionWindow,
    ensure_sentiment_schema,
    news_events,
    news_prediction_outcomes,
    news_predictions,
    news_reactions,
    reaction_row_values,
    sentiment_daily,
)

# Endpoint /news/upcoming porovnává s reálným časem, takže fixture musí být
# relativní — pevné datum by test po pár hodinách přestalo platit
NOW = dt.datetime.now(dt.UTC).replace(second=0, microsecond=0)

INTERNAL_TOKEN = "test-token"


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    # Interní ingest je od #542 za tokenem; news-engine ho posílá stejně
    monkeypatch.setenv("GEXLENS_API_TOKEN", INTERNAL_TOKEN)
    settings = Settings(
        data_dir=tmp_path / "data",
        database_url=f"sqlite+pysqlite:///{tmp_path / 'meta.sqlite'}",
    )
    app = create_app(settings)
    engine = MetaRepository(settings).engine()
    ensure_sentiment_schema(engine)

    with engine.begin() as conn:
        conn.execute(
            insert(news_events),
            [
                {
                    "ts_event": NOW - dt.timedelta(hours=1),
                    "ts_ingested": NOW,
                    "source": "rss_news",
                    "kind": "headline",
                    "title": "Fed holds rates",
                    "category": "FED",
                    "importance": 3,
                    "sentiment_dir": 1,
                    "sentiment_score": 0.4,
                    "sentiment_source": "rule",
                    "symbols": [],
                    "market_closed": False,
                    "dedup_hash": "a",
                    "raw": {},
                },
                {
                    "ts_event": NOW + dt.timedelta(minutes=30),
                    "ts_ingested": NOW,
                    "source": "forexfactory",
                    "kind": "scheduled",
                    "title": "USD CPI m/m",
                    "category": "MACRO_INFLATION",
                    "importance": 3,
                    "sentiment_dir": None,
                    "sentiment_score": None,
                    "sentiment_source": None,
                    "symbols": [],
                    "market_closed": False,
                    "dedup_hash": "b",
                    "raw": {},
                },
            ],
        )
        conn.execute(
            insert(sentiment_daily).values(
                date=NOW.date(),
                symbol="ES",
                open=-0.5,
                high=1.1,
                low=-1.7,
                close=0.5,
                update_time=NOW,
            )
        )

    series_dir = settings.data_dir / "derived" / "sentiment"
    series_dir.mkdir(parents=True, exist_ok=True)
    schema = pa.schema([("ts_min", pa.timestamp("us", tz="UTC")), ("value", pa.float64())])
    # ES jako plochý legacy soubor (před ADR-0026) — fallback musí dál fungovat
    pq.write_table(
        pa.Table.from_pylist([{"ts_min": NOW, "value": 0.5}], schema=schema),
        series_dir / f"{NOW.date().isoformat()}.parquet",
    )
    # NQ v per-symbol layoutu (ADR-0026)
    (series_dir / "NQ").mkdir(exist_ok=True)
    pq.write_table(
        pa.Table.from_pylist([{"ts_min": NOW, "value": 0.7}], schema=schema),
        series_dir / "NQ" / f"{NOW.date().isoformat()}.parquet",
    )
    return TestClient(app, headers={"X-GEXLens-Token": INTERNAL_TOKEN})


def wide_reaction(*windows: tuple[int, float, float, bool]) -> dict[str, object]:
    """Sloupce širokého řádku `news_reactions` (#998) z oken (w, ret, range, cont)."""
    return reaction_row_values(
        [
            ReactionWindow(
                window_min=window_min,
                ret_bp=ret_bp,
                range_bp=range_bp,
                vol_z=None,
                contaminated=contaminated,
                deferred=False,
                gex_regime=None,
                computed_at=NOW,
            )
            for window_min, ret_bp, range_bp, contaminated in windows
        ]
    )


def test_news_feed_filters(client: TestClient) -> None:
    assert len(client.get("/news").json()["news"]) == 2
    assert len(client.get("/news", params={"kind": "headline"}).json()["news"]) == 1
    assert len(client.get("/news", params={"category": "FED"}).json()["news"]) == 1
    # importance je dolní mez, ne přesná shoda
    assert len(client.get("/news", params={"importance": 3}).json()["news"]) == 2


def test_upcoming_returns_only_future_scheduled(client: TestClient) -> None:
    upcoming = client.get("/news/upcoming").json()["upcoming"]
    assert [u["title"] for u in upcoming] == ["USD CPI m/m"]


def test_static_routes_are_not_swallowed_by_path_param(client: TestClient) -> None:
    """`/news/upcoming` a `/news/stats` nesmí spadnout do `/news/{event_id}`."""
    assert client.get("/news/upcoming").status_code == 200
    stats = client.get("/news/stats")
    assert stats.status_code == 200
    assert stats.json()["gate"] == {"min_samples": 30, "wilson_lb": 0.5, "min_effect_bp": 1.0}
    assert client.get("/sentiment/state").status_code == 200
    assert client.get("/sentiment/daily").status_code == 200
    assert client.get("/sentiment/topics").status_code == 200


def test_news_detail_includes_classification_history(client: TestClient) -> None:
    event_id = client.get("/news").json()["news"][0]["id"]
    detail = client.get(f"/news/{event_id}").json()
    assert detail["event"]["id"] == event_id
    # Klíče drží tvar i když jsou zatím prázdné
    assert detail["reactions"] == []
    assert detail["classifications"] == []
    assert detail["predictions"] == []
    assert client.get("/news/999999").status_code == 404


def test_news_detail_vynecha_outcome_okna_kontaminovaneho_po_vyhodnoceni(
    client: TestClient,
) -> None:
    """#1708 = A: retro K1 (#1679) přepne vyhodnocené okno na kontaminované —
    detail jeho outcome neukáže, stejně jako ho vynechají váhy."""
    engine = cast(FastAPI, client.app).state.meta_repository.engine()
    event_id = client.get("/news").json()["news"][0]["id"]
    windows = [
        ReactionWindow(
            window_min=window,
            ret_bp=2.0,
            range_bp=4.0,
            vol_z=None,
            contaminated=window == 15,
            deferred=False,
            gex_regime=None,
            computed_at=NOW,
        )
        for window in (5, 15)
    ]
    with engine.begin() as conn:
        conn.execute(
            insert(news_reactions).values(
                event_id=event_id, symbol="ES", **reaction_row_values(windows)
            )
        )
        key = conn.execute(
            insert(news_predictions).values(
                event_id=event_id, predicted_dir=1, predictor="rule", created_at=NOW
            )
        ).inserted_primary_key
        assert key is not None
        conn.execute(
            insert(news_prediction_outcomes),
            [
                {
                    "prediction_id": int(key[0]),
                    "symbol": "ES",
                    "window_min": window,
                    "realized_dir": 1,
                    "correct": True,
                    "computed_at": NOW,
                }
                for window in (5, 15)
            ],
        )
    detail = client.get(f"/news/{event_id}").json()
    assert [outcome["window_min"] for outcome in detail["outcomes"]] == [5]


def test_sentiment_index_reads_series_and_survives_missing_day(client: TestClient) -> None:
    today = client.get("/sentiment/index/ES", params={"date": NOW.date().isoformat()}).json()
    assert len(today["series"]) == 1
    assert today["series"][0]["value"] == pytest.approx(0.5)
    # Den bez partice vrací prázdnou řadu, ne chybu
    missing = client.get("/sentiment/index/ES", params={"date": "2020-01-01"}).json()
    assert missing["series"] == []


def test_sentiment_index_per_symbol_layout(client: TestClient) -> None:
    """ADR-0026: NQ čte vlastní partici; legacy plochý soubor patří jen ES."""
    nq = client.get("/sentiment/index/NQ", params={"date": NOW.date().isoformat()}).json()
    assert len(nq["series"]) == 1
    assert nq["series"][0]["value"] == pytest.approx(0.7)
    # NQ bez partice NEpadá na ES legacy soubor — cizí řada je horší než žádná
    missing = client.get("/sentiment/index/NQ", params={"date": "2020-01-01"}).json()
    assert missing["series"] == []


def test_daily_candles_and_state(client: TestClient) -> None:
    daily = client.get("/sentiment/daily").json()["daily"]
    assert len(daily) == 1
    assert daily[0]["open"] == pytest.approx(-0.5)

    state = client.get("/sentiment/state").json()
    # Jediný den v řadě → MA okna nejsou plná → Neutral (#292, SPEC 5.6)
    assert state["state"] == "Neutral"
    assert state["unconfirmed"] is False
    assert state["last_close"] == pytest.approx(0.5)
    assert state["current_wave"] is None
    # Epizodová část (#565): bez close_z historie žádná epizoda, ale tvar drží
    assert state["episode_status"] == "none"
    assert state["episode"] is None
    assert state["correction_threshold"] is None
    assert state["correction_threshold_d"] == pytest.approx(1.0)
    assert state["episode_params_version"] == 1


def test_episodes_and_correction_levels(client: TestClient) -> None:
    """#565: uzavřené dny s close_z → epizoda `open` ve stavu, práh per den
    v `/sentiment/daily`, řádky `/stats/episodes` z tabulky."""
    from gexlens_engine.storage.sentiment import sentiment_episodes

    app = cast(FastAPI, client.app)
    engine = app.state.meta_repository.engine()
    today = NOW.date()
    rows = []
    z_values = [0.0] * 25 + [-2.0, -1.5]
    for offset, z in enumerate(reversed(z_values), start=1):
        day = today - dt.timedelta(days=offset)
        rows.append(
            {
                "date": day,
                "symbol": "NQ",
                "open": z,
                "high": z,
                "low": z,
                "close": z * 2.0,
                "sigma": 2.0,
                # Nejstarší řádek bez škály (jako začátek řady před #640)
                "close_z": None if offset == len(z_values) else z,
                "update_time": NOW,
            }
        )
    with engine.begin() as conn:
        conn.execute(insert(sentiment_daily), rows)
        conn.execute(
            insert(sentiment_episodes).values(
                symbol="NQ",
                start_date=today - dt.timedelta(days=2),
                end_date=None,
                ref_level_z=0.0,
                depth_z=2.0,
                label=None,
                length_days=1,
                params_version=1,
                series_variant="zscore_100",
            )
        )
    state = client.get("/sentiment/state?symbol=NQ").json()
    assert state["episode_status"] == "open"
    assert state["episode"]["depth_z"] == pytest.approx(2.0)
    assert state["episode"]["start_date"] == (today - dt.timedelta(days=2)).isoformat()
    # Práh = 20denní maximum close_z (0) − D (1)
    assert state["correction_threshold"] == pytest.approx(-1.0)

    daily = client.get("/sentiment/daily?symbol=NQ").json()["daily"]
    assert daily[-1]["correction_level_z"] == pytest.approx(-1.0)
    # Okno 20 řádků obsahuje řádek bez close_z → práh není definovaný
    assert daily[0]["correction_level_z"] is None
    assert daily[5]["correction_level_z"] is None

    episodes = client.get("/stats/episodes?symbol=NQ").json()["episodes"]
    assert len(episodes) == 1 and episodes[0]["params_version"] == 1
    assert client.get("/stats/episodes?symbol=ES").json() == {"episodes": []}


def test_topics_computed_from_live_events(client: TestClient) -> None:
    topics = client.get("/sentiment/topics").json()["topics"]
    assert [t["category"] for t in topics] == ["FED"]
    assert not topics[0]["active"]  # jedna zpráva topic neaktivuje
    assert client.get("/sentiment/topics", params={"active": 1}).json()["topics"] == []


def test_news_feed_carries_topic_value(client: TestClient) -> None:
    """#656 bod 5: karta nese index tématu k okamžiku zprávy."""
    rows = client.get("/news").json()["news"]
    by_title = {row["title"]: row for row in rows}
    # Jediná zpráva tématu: index v čase zprávy = její vlastní skóre (exp(0))
    assert by_title["Fed holds rates"]["topic_value"] == pytest.approx(0.4)
    # CPI nemá skóre ani žádnou skórovanou zprávu v kategorii → None
    assert by_title["USD CPI m/m"]["topic_value"] is None


def test_news_feed_scheduled_direction(client: TestClient) -> None:
    """#462 A: směr scheduled eventu z konvence řady (CPI −, payrolls +)."""
    from sqlalchemy import update

    app = cast(FastAPI, client.app)
    engine = app.state.meta_repository.engine()
    # CPI vyšlo níž než konsensus → surprise_z záporné, konvence CPI −1 → risk-on (+1)
    with engine.begin() as conn:
        conn.execute(
            update(news_events)
            .where(news_events.c.title == "USD CPI m/m")
            .values(actual=2.7, surprise_z=-1.4)
        )
    rows = client.get("/news").json()["news"]
    by_title = {row["title"]: row for row in rows}
    assert by_title["USD CPI m/m"]["surprise_direction"] == 1
    # Headline směr nedostává (klíč úplně chybí — jiný stav než None u scheduled)
    assert "surprise_direction" not in by_title["Fed holds rates"]


def test_news_sources_report(client: TestClient) -> None:
    """#578 B: audit pokrytí — registr + realita, neregistrované zdroje viditelně."""
    app = cast(FastAPI, client.app)
    engine = app.state.meta_repository.engine()
    from gexlens_engine.storage.sentiment import seed_news_sources

    seed_news_sources(engine)
    payload = client.get("/news/sources").json()
    sources = {row["source"]: row for row in payload["sources"]}
    # Fixture má rss_news event → počítá se do okna i dneška
    assert sources["rss_news"]["tier"] == "core"
    assert sources["rss_news"]["events_window"] >= 1
    assert sources["rss_news"]["last_event_ts"] is not None
    # Registrovaný zdroj bez eventů zůstává viditelný s nulou (audit, ne dojem)
    assert sources["bluesky"]["events_window"] == 0
    assert sources["bluesky"]["significant_share"] is None
    # forexfactory event z fixture (scheduled) — zdroj v reportu
    assert "forexfactory" in sources
    # „Významné“ = tatáž definice jako graf a upozornění (#1293): kalendář USD
    # High je významný i bez skóre
    assert sources["forexfactory"]["significant_share"] == pytest.approx(1.0)
    assert sources["rss_news"]["significant_share"] == pytest.approx(1.0)

    # Vypnutí zdroje (#578): PATCH přepne enabled, neznámý zdroj → 404
    response = client.patch("/news/sources/bluesky", json={"enabled": False})
    assert response.status_code == 200
    payload = client.get("/news/sources").json()
    sources = {row["source"]: row for row in payload["sources"]}
    assert sources["bluesky"]["enabled"] is False
    assert client.patch("/news/sources/neexistuje", json={"enabled": True}).status_code == 404

    # Výsledky firem s importance 3 významné nejsou (sdílená `significance_tier`)
    with engine.begin() as conn:
        conn.execute(
            insert(news_events).values(
                ts_event=NOW - dt.timedelta(hours=2),
                ts_ingested=NOW,
                source="rss_news",
                kind="headline",
                title="Acme beats earnings estimates",
                category="EARNINGS",
                importance=3,
                sentiment_dir=1,
                sentiment_score=0.4,
                sentiment_source="rule",
                symbols=[],
                market_closed=False,
                dedup_hash="earnings",
                raw={},
            )
        )
    sources = {row["source"]: row for row in client.get("/news/sources").json()["sources"]}
    assert sources["rss_news"]["events_window"] == 2
    assert sources["rss_news"]["significant_share"] == pytest.approx(0.5)

    # Uživatelské seznamy (#578): validní zápis + čtení zpět přes /settings
    put = client.put("/settings/news_bluesky_authors", json={"value": ["cnbc.com", "did:plc:x"]})
    assert put.status_code == 200
    assert client.put("/settings/news_rss_extra", json={"value": []}).status_code == 200
    stored = client.get("/settings").json()["settings"]
    assert stored["news_bluesky_authors"] == ["cnbc.com", "did:plc:x"]
    assert stored["news_rss_extra"] == []


def test_topics_series_and_shares(client: TestClient) -> None:
    """#566 fáze 1+2: řada per téma + rozpad příspěvků za období."""
    payload = client.get("/sentiment/topics/series", params={"days": 1}).json()
    assert payload["step_minutes"] == 15
    topics = payload["topics"]
    # Jen FED má skóre (CPI je scheduled bez sentimentu) a nese celý podíl
    assert [t["category"] for t in topics] == ["FED"]
    fed = topics[0]
    assert fed["events"] == 1
    assert fed["share"] == pytest.approx(1.0)
    assert len(fed["points"]) > 0
    # Poslední bod řady je kladný (zpráva před hodinou ještě nedozněla)
    assert fed["points"][-1]["value"] > 0


def test_topic_events_listing(client: TestClient) -> None:
    """#566 fáze 3: dohledatelnost — zprávy, které téma tvoří."""
    payload = client.get("/sentiment/topics/FED/events", params={"days": 7}).json()
    assert [e["title"] for e in payload["events"]] == ["Fed holds rates"]
    assert payload["events"][0]["sentiment_score"] == pytest.approx(0.4)
    assert client.get("/sentiment/topics/NESMYSL/events").status_code == 404


def test_stats_newsvol_aggregates_daily(client: TestClient) -> None:
    """#567: denní průměr |ret_bp|, kontaminované mimo, min_sample filtruje."""
    app = cast(FastAPI, client.app)
    engine = app.state.meta_repository.engine()
    with engine.begin() as conn:
        # Další eventy TÉHOŽ UTC dne jako event 1 (NOW − 1 h) — PK reakcí je
        # (event, symbol, okno). Event 2 z fixture leží v NOW + 30 min, takže
        # kolem půlnoci UTC padal na jiný den, agregace se rozpadla na dva
        # jednovzorkové dny a min_sample=2 je oba vyřadil (CI 00:10 UTC, #1079).
        same_day = NOW - dt.timedelta(hours=1)

        def event(title: str, dedup: str) -> int:
            key = conn.execute(
                insert(news_events).values(
                    ts_event=same_day,
                    ts_ingested=NOW,
                    source="rss_news",
                    kind="headline",
                    title=title,
                    category="OTHER",
                    importance=2,
                    symbols=[],
                    market_closed=False,
                    dedup_hash=dedup,
                    raw={},
                )
            ).inserted_primary_key
            assert key is not None
            return int(key[0])

        third = event("Kontaminovaná zpráva", "c")
        fourth = event("Druhá čistá zpráva", "d")
        conn.execute(
            insert(news_reactions),
            [
                {"event_id": 1, "symbol": "ES", **wide_reaction((5, 10.0, 12.0, False))},
                {"event_id": fourth, "symbol": "ES", **wide_reaction((5, -30.0, 35.0, False))},
                # Kontaminované okno nesmí do agregace (SPEC 5.1)
                {
                    "event_id": third,
                    "symbol": "ES",
                    **wide_reaction((5, 500.0, 500.0, True)),
                },
            ],
        )
    payload = client.get("/stats/newsvol", params={"min_sample": 2}).json()
    assert payload["window_min"] == 5
    assert len(payload["series"]) == 1
    point = payload["series"][0]
    assert point["value"] == pytest.approx(20.0)  # (|10| + |−30|) / 2
    assert point["sample"] == 2
    assert payload["bands"] == {
        "min": point["value"],
        "max": point["value"],
        "mean": point["value"],
    }
    # min_sample nad počtem reakcí → den vypadne a pásma jsou null
    empty = client.get("/stats/newsvol", params={"min_sample": 5}).json()
    assert empty["series"] == [] and empty["bands"] is None


def test_later_milestone_endpoints_hold_shape(client: TestClient) -> None:
    """Signály, review a statistiky existují už teď — N7/N8 mění data, ne API."""
    assert client.get("/signals").json() == {"signals": []}
    assert client.get("/review").json() == {"review": []}
    assert client.get("/stats/waves").json() == {"waves": []}
    assert client.get("/stats/trackrecord").json() == {"track_record": []}
    assert client.get("/sentiment/crowd").json() == {"crowd": []}


def test_summary_counts(client: TestClient) -> None:
    summary = client.get("/sentiment/summary").json()
    assert summary == {"events": 2, "reactions": 0, "model_buckets": 0}


def test_ws_channels_accept_news_subscriptions(client: TestClient) -> None:
    """#286: kanály jsou generické, stačí je odebírat a publikovat."""
    with client.websocket_connect("/ws/live") as ws:
        ws.send_json({"action": "subscribe", "channels": ["news", "sentiment.ES", "news.upcoming"]})
        ack = ws.receive_json()
        assert ack["type"] == "ack"
        assert set(ack["channels"]) == {"news", "sentiment.ES", "news.upcoming"}

        client.post(
            "/internal/publish",
            json={"channel": "sentiment.ES", "data": {"value": 0.42, "topics": []}},
        )
        message = ws.receive_json()
        assert message["channel"] == "sentiment.ES"
        assert message["data"]["value"] == pytest.approx(0.42)


def test_numeric_columns_are_json_numbers_not_strings(client: TestClient) -> None:
    """PG vrací Numeric jako Decimal — serializace na řetězec shodí frontend.

    UI nad hodnotou volá `toFixed`, takže string znamená pád celé aplikace,
    ne jen špatné zobrazení.
    """
    row = next(r for r in client.get("/news").json()["news"] if r["sentiment_score"] is not None)
    assert isinstance(row["sentiment_score"], (int, float))
    assert not isinstance(row["sentiment_score"], str)


def test_review_correction_creates_manual_version(client: TestClient) -> None:
    """#293: korekce → nová verze source=manual + denormalizace + resolved."""
    event_id = client.get("/news").json()["news"][0]["id"]

    # Prázdná korekce se odmítá
    assert client.post(f"/review/{event_id}", json={}).status_code == 422
    # Neznámá kategorie se odmítá
    assert client.post(f"/review/{event_id}", json={"category": "HACKED"}).status_code == 422
    assert client.post("/review/999999", json={"direction": 1}).status_code == 404

    response = client.post(f"/review/{event_id}", json={"direction": -1, "category": "GEOPOLITICS"})
    assert response.status_code == 200
    body = response.json()
    assert body["direction"] == -1
    assert body["category"] == "GEOPOLITICS"

    # Nová verze je v historii klasifikací (S11 — append, ne přepis)
    detail = client.get(f"/news/{event_id}").json()
    versions = detail["classifications"]
    assert versions[-1]["source"] == "manual"
    assert versions[-1]["direction"] == -1
    # Denormalizace na eventu se propsala
    assert detail["event"]["sentiment_source"] == "manual"
    assert detail["event"]["category"] == "GEOPOLITICS"


def test_news_latency_measures_source_delay(client: TestClient) -> None:
    """#358: medián/p90 per zdroj; scheduled a latence nad strop mimo percentily."""
    payload = client.get("/news/latency").json()
    assert payload["days"] == 7
    by_source = {row["source"]: row for row in payload["latency"]}
    # Scheduled event (forexfactory) se neměří vůbec
    assert "forexfactory" not in by_source
    rss = by_source["rss_news"]
    assert rss["n"] == 1
    assert rss["median_s"] == pytest.approx(3600)
    assert rss["p90_s"] == pytest.approx(3600)
    assert rss["n_over_cutoff"] == 0


def test_news_feed_measured_reactions(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """#656: feed nese naměřený dopad z news_reactions per symbol + kontaminaci."""
    from gexlens_engine.storage.sentiment import news_reactions

    monkeypatch.setenv("GEXLENS_API_TOKEN", INTERNAL_TOKEN)
    settings = Settings(
        data_dir=tmp_path / "data",
        database_url=f"sqlite+pysqlite:///{tmp_path / 'meta.sqlite'}",
    )
    app = create_app(settings)
    engine = MetaRepository(settings).engine()
    ensure_sentiment_schema(engine)

    with engine.begin() as conn:
        inserted = conn.execute(
            insert(news_events).values(
                ts_event=NOW - dt.timedelta(hours=1),
                ts_ingested=NOW,
                source="rss_news",
                kind="headline",
                title="CPI hot",
                category="INFLATION",
                importance=3,
                sentiment_dir=-1,
                sentiment_score=-0.4,
                sentiment_source="rule",
                symbols=[],
                market_closed=False,
                dedup_hash="reakce-1",
                raw={},
            )
        ).inserted_primary_key
        assert inserted is not None
        event_id = int(inserted[0])
        # Široký řádek (#998): ES má okna 5 a 15 v jednom řádku, NQ jen 5
        conn.execute(
            insert(news_reactions).values(
                event_id=event_id,
                symbol="ES",
                **wide_reaction((5, -16.5, 20.0, False), (15, -12.0, 25.0, True)),
            )
        )
        conn.execute(
            insert(news_reactions).values(
                event_id=event_id, symbol="NQ", **wide_reaction((5, 99.0, 30.0, False))
            )
        )

    api = TestClient(app)
    row = next(item for item in api.get("/news").json()["news"] if item["id"] == event_id)
    assert row["reactions_bp"] == {"5": -16.5, "15": -12.0}  # jen ES (default symbol)
    assert row["reaction_contaminated"] is True  # kterékoli okno kontaminované

    nq = next(
        item
        for item in api.get("/news", params={"symbol": "NQ"}).json()["news"]
        if item["id"] == event_id
    )
    assert nq["reactions_bp"] == {"5": 99.0}
    assert nq["reaction_contaminated"] is False


def test_upcoming_nese_konvenci_rady(client: TestClient) -> None:
    """#1090: nadcházející scheduled event říká, kterým směrem trh čte překvapení."""
    rows = client.get("/news/upcoming").json()["upcoming"]
    cpi = next(row for row in rows if row["title"] == "USD CPI m/m")
    assert cpi["series_name"] == "inflace"
    assert cpi["series_sign"] == -1  # vyšší inflace = risk-off


def test_typicka_reakce_per_kategorie(client: TestClient) -> None:
    """#1090: medián |ret_bp| scheduled eventů kategorie; pod 10 měření nic."""
    engine = client.app.state.meta_repository.engine()  # type: ignore[attr-defined]
    with engine.begin() as conn:
        event_ids: list[int] = []
        for index in range(12):
            key = conn.execute(
                insert(news_events).values(
                    ts_event=NOW - dt.timedelta(days=index + 1),
                    ts_ingested=NOW,
                    source="forexfactory",
                    kind="scheduled",
                    title=f"USD CPI m/m #{index}",
                    category="MACRO_INFLATION",
                    importance=3,
                    symbols=[],
                    market_closed=False,
                    dedup_hash=f"cpi-{index}",
                    raw={},
                )
            ).inserted_primary_key
            assert key is not None
            event_ids.append(int(key[0]))
        conn.execute(
            insert(news_reactions),
            [
                {
                    "event_id": event_id,
                    "symbol": "ES",
                    # |ret| 10..21 bp v 5 min; 15min okno u dvou kontaminované
                    **wide_reaction(
                        (5, float(10 + index) * (-1 if index % 2 else 1), 30.0, False),
                        (15, 40.0, 50.0, index < 2),
                    ),
                }
                for index, event_id in enumerate(event_ids)
            ],
        )
    payload = client.get("/news/reactions/typical", params={"symbol": "ES"}).json()
    [row] = payload["typical"]
    assert row["category"] == "MACRO_INFLATION"
    assert row["windows"]["5"] == {"median_abs_bp": pytest.approx(15.5), "n": 12}
    assert row["windows"]["15"]["n"] == 10  # dvě kontaminovaná okna vynechaná
    assert "60" not in row["windows"]  # neměřené okno se nevrací
    # Jiný symbol bez měření → prázdno, žádný dosazený default
    assert client.get("/news/reactions/typical", params={"symbol": "NQ"}).json()["typical"] == []


# ── Markery grafu (#1290) ──────────────────────────────────────────

#: Seance 16. 9. 2026: [17:00 CT 15. 9., 17:00 CT 16. 9.) = [22:00Z, 22:00Z)
SESSION_OPEN = dt.datetime(2026, 9, 15, 22, 0, tzinfo=dt.UTC)
SESSION_CLOSE = dt.datetime(2026, 9, 16, 22, 0, tzinfo=dt.UTC)
SESSION_EVENTS = 1200


def _marker_event(ts: dt.datetime, key: str, **values: object) -> dict[str, object]:
    return {
        "ts_event": ts,
        "ts_ingested": ts,
        "source": "alpaca",
        "kind": "headline",
        "title": f"Zpráva {key}",
        "category": "OTHER",
        "importance": 1,
        "symbols": [],
        "market_closed": False,
        "dedup_hash": f"marker-{key}",
        "body": "plné znění článku",
        # Odkaz na benzinga.com = čas zveřejnění známý (#2093)
        "raw": {"impact": "Low", "benzinga_url": "https://www.benzinga.com/news/x"},
        **values,
    }


@pytest.fixture
def markers_client(client: TestClient) -> TestClient:
    """Seance s 1 200 zprávami (víc než dřívější strop 100 i výchozí limit 200)."""
    engine = cast(FastAPI, client.app).state.meta_repository.engine()
    step = (SESSION_CLOSE - SESSION_OPEN) / SESSION_EVENTS
    # Vloženo sestupně — pořadí v odpovědi musí určit ORDER BY, ne pořadí zápisu
    events = [
        _marker_event(SESSION_OPEN + step * index, str(index))
        for index in reversed(range(SESSION_EVENTS))
    ]
    # Hranice: přesně na `to` už patří další seanci, minuta před `from` předchozí
    events.append(_marker_event(SESSION_CLOSE, "next-session"))
    events.append(_marker_event(SESSION_OPEN - dt.timedelta(minutes=1), "previous-session"))
    # Scheduled řádek má navíc sloupce → vlastní insert (executemany bere klíče
    # z prvního slovníku a ostatní by tiše zahodil)
    cpi = _marker_event(
        SESSION_OPEN + dt.timedelta(hours=16, minutes=30),
        "cpi",
        source="forexfactory",
        kind="scheduled",
        title="USD CPI m/m",
        category="MACRO_INFLATION",
        importance=3,
        forecast=2.9,
        previous=3.0,
        actual=2.7,
        surprise_z=-1.4,
    )
    with engine.begin() as conn:
        conn.execute(insert(news_events), events)
        conn.execute(insert(news_events).values(**cpi))
    return client


def _session_params() -> dict[str, str]:
    return {"from": SESSION_OPEN.isoformat(), "to": SESSION_CLOSE.isoformat()}


def test_news_markers_return_whole_session_without_cap(markers_client: TestClient) -> None:
    """#1290: všechny zprávy seance, vzestupně, jen sloupce markeru a dialogu."""
    response = markers_client.get("/news/markers", params=_session_params())
    assert response.status_code == 200
    rows = response.json()["news"]
    assert len(rows) == SESSION_EVENTS + 1  # + CPI; hranice seance vynechané
    titles = {row["title"] for row in rows}
    assert "Zpráva next-session" not in titles  # [from, to) — `to` už patří další seanci
    assert "Zpráva previous-session" not in titles
    stamps = [dt.datetime.fromisoformat(row["ts_event"]) for row in rows]
    assert stamps == sorted(stamps)
    assert set(rows[0]) == {
        "id",
        "ts_event",
        "kind",
        "category",
        "importance",
        "title",
        "summary",
        "sentiment_dir",
        "sentiment_score",
        "forecast",
        "previous",
        "actual",
        "surprise_z",
        "significance",
    }


def test_news_markers_carry_significance_from_shared_definition(
    markers_client: TestClient,
) -> None:
    """#1305: stupeň významnosti z `news_significance` — frontend pravidla nekopíruje."""
    rows = markers_client.get("/news/markers", params=_session_params()).json()["news"]
    cpi = next(row for row in rows if row["title"] == "USD CPI m/m")
    assert cpi["significance"] == 0  # kalendář s importance 3 (FF USD High)
    assert rows[0]["importance"] == 1 and rows[0]["significance"] is None


def test_news_markers_by_ids_return_insignificant_too(markers_client: TestClient) -> None:
    """Proklik z upozornění vrací i nevýznamné zprávy (graf je zobrazí jako připnuté)."""
    rows = markers_client.get("/news/markers", params=_session_params()).json()["news"]
    noise = rows[0]
    fetched = markers_client.get("/news/markers", params={"ids": str(noise["id"])}).json()["news"]
    assert [(row["id"], row["significance"]) for row in fetched] == [(noise["id"], None)]


def test_news_markers_skip_news_with_unknown_publication_time(
    markers_client: TestClient,
) -> None:
    """#2093: tisková zpráva Alpaca by stála v čase doručení — v rozsahu značka není,
    proklik přes `ids` ji vrací."""
    engine = cast(FastAPI, markers_client.app).state.meta_repository.engine()
    press = _marker_event(
        SESSION_OPEN + dt.timedelta(hours=3),
        "press",
        raw={"benzinga_url": "https://www.globenewswire.com/news-release/x"},
    )
    with engine.begin() as conn:
        key = conn.execute(insert(news_events).values(**press)).inserted_primary_key
    assert key is not None
    rows = markers_client.get("/news/markers", params=_session_params()).json()["news"]
    assert len(rows) == SESSION_EVENTS + 1
    assert "Zpráva press" not in {row["title"] for row in rows}
    fetched = markers_client.get("/news/markers", params={"ids": str(key[0])}).json()["news"]
    assert [row["title"] for row in fetched] == ["Zpráva press"]


def test_news_feed_and_upcoming_carry_significance(client: TestClient) -> None:
    feed = {row["title"]: row["significance"] for row in client.get("/news").json()["news"]}
    assert feed == {"Fed holds rates": 2, "USD CPI m/m": 0}
    upcoming = client.get("/news/upcoming").json()["upcoming"]
    assert [(row["title"], row["significance"]) for row in upcoming] == [("USD CPI m/m", 0)]


def test_news_markers_scheduled_carries_direction(markers_client: TestClient) -> None:
    """Dialog markeru ukazuje verdikt makra (#462 A) — směr musí dorazit i sem."""
    rows = markers_client.get("/news/markers", params=_session_params()).json()["news"]
    cpi = next(row for row in rows if row["title"] == "USD CPI m/m")
    assert cpi["surprise_direction"] == 1  # nižší CPI = risk-on
    assert cpi["actual"] == pytest.approx(2.7)  # číslo, ne řetězec z Decimal


def test_news_markers_do_not_compute_topic_index(
    markers_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Hlídač výkonu: index tématu je O(řádky × eventy), seance by trvala desítky s."""
    from gexlens_api import sentiment_routes

    def forbidden(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("/news/markers nesmí počítat topic_value")

    monkeypatch.setattr(sentiment_routes, "_attach_topic_values", forbidden)
    assert markers_client.get("/news/markers", params=_session_params()).status_code == 200


@pytest.mark.parametrize(
    "params",
    [
        {},  # chybí rozsah i ids
        {"from": SESSION_OPEN.isoformat()},
        {"to": SESSION_CLOSE.isoformat()},
        # from ≥ to
        {"from": SESSION_CLOSE.isoformat(), "to": SESSION_OPEN.isoformat()},
        {"from": SESSION_OPEN.isoformat(), "to": SESSION_OPEN.isoformat()},
        # nad 26 h — načítá se po seancích, strop se tiše neuplatní
        {
            "from": SESSION_OPEN.isoformat(),
            "to": (SESSION_OPEN + dt.timedelta(hours=26, minutes=1)).isoformat(),
        },
        # ids a rozsah zároveň
        {"ids": "1", "from": SESSION_OPEN.isoformat(), "to": SESSION_CLOSE.isoformat()},
        {"ids": "1,x"},
        {"ids": ","},
        {"ids": ",".join(str(index) for index in range(1, 102))},
    ],
)
def test_news_markers_reject_invalid_query(
    markers_client: TestClient, params: dict[str, str]
) -> None:
    assert markers_client.get("/news/markers", params=params).status_code == 422


def test_news_markers_accept_dst_session(markers_client: TestClient) -> None:
    """Seance přes konec letního času má 25 h — pod stropem 26 h projde."""
    # Konec letního času 2025, ne 2026: fixtura `client` vkládá zprávy podle hodin
    # běhu (NOW − 1 h, NOW + 30 min) a okno v budoucnosti by je v den okna vrátilo (#1728)
    params = {
        "from": dt.datetime(2025, 11, 1, 22, 0, tzinfo=dt.UTC).isoformat(),
        "to": dt.datetime(2025, 11, 2, 23, 0, tzinfo=dt.UTC).isoformat(),
    }
    response = markers_client.get("/news/markers", params=params)
    assert response.status_code == 200
    assert response.json()["news"] == []


def test_news_markers_by_ids(markers_client: TestClient) -> None:
    """Proklik z upozornění (#1290): právě požadované řádky, neznámé id se vynechá."""
    rows = markers_client.get("/news/markers", params=_session_params()).json()["news"]
    wanted = [rows[5]["id"], rows[700]["id"]]
    response = markers_client.get(
        "/news/markers", params={"ids": f"{wanted[1]},{wanted[0]},999999"}
    )
    assert response.status_code == 200
    assert [row["id"] for row in response.json()["news"]] == wanted  # vzestupně časem
    # Strop 100 ids platí včetně hranice
    hundred = ",".join(str(row["id"]) for row in rows[:100])
    assert len(markers_client.get("/news/markers", params={"ids": hundred}).json()["news"]) == 100


def test_news_markers_route_is_not_swallowed_by_event_detail(client: TestClient) -> None:
    """`/news/markers` je registrovaný před `/news/{event_id}` — jinak 422 z int parseru."""
    response = client.get("/news/markers", params={"ids": "1"})
    assert response.status_code == 200


def test_release_hypotheses_prazdna_db_a_radek_beze_zmeny(
    client: TestClient, tmp_path: Path
) -> None:
    """#1296: bez řádku „ověřuje se“ s n = 0 z registru; uložený stav API jen předá."""
    from sqlalchemy import create_engine

    from gexlens_engine.storage.sentiment import release_hypotheses

    empty = client.get("/stats/releases/hypotheses").json()
    assert empty["registered_at"] == "2026-10-01T00:00:00+00:00"
    assert empty["criteria"]["checkpoints"] == [10, 20, 30]
    assert [h["id"] for h in empty["hypotheses"]] == ["H1", "H3", "M1"]
    h1 = empty["hypotheses"][0]
    assert h1["in_preview"] == "testing" and set(h1["symbols"]) == {"ES", "NQ"}
    assert h1["symbols"]["ES"] == {
        "historical": {"hits": 13, "n": 14},
        "hits": 0,
        "n": 0,
        "wilson_lb": None,
        "wilson_ub": None,
        "status": "testing",
        "decided_at_n": None,
        "next_checkpoint": 10,
        "outcomes": [],
        "computed_at": None,
    }
    assert set(empty["hypotheses"][1]["symbols"]) == {"ES"}  # H3 jen ES

    engine = create_engine(f"sqlite+pysqlite:///{tmp_path / 'meta.sqlite'}")
    outcome = {"cluster_ts": "2026-10-02T12:30:00+00:00", "family": "NFP", "hit": True}
    with engine.begin() as conn:
        conn.execute(
            insert(release_hypotheses).values(
                hypothesis="M1",
                symbol="NQ",
                n=10,
                hits=10,
                wilson_lb=0.72,
                wilson_ub=1.0,
                status="verified",
                decided_at_n=10,
                outcomes=[outcome],
                computed_at=NOW,
            )
        )
    m1 = client.get("/stats/releases/hypotheses").json()["hypotheses"][2]["symbols"]["NQ"]
    assert (m1["hits"], m1["n"], m1["status"], m1["decided_at_n"]) == (10, 10, "verified", 10)
    assert m1["wilson_lb"] == 0.72 and m1["outcomes"] == [outcome]
    assert m1["next_checkpoint"] is None
