"""Automatický scénář dne (#1173 A): port verdiktu, trend, generátor s atrapou API."""

import asyncio
import dataclasses
import datetime as dt
from pathlib import Path
from typing import Any, Literal

import pytest
from sqlalchemy import create_engine

from gexlens_engine.compute.dayverdict import (
    LevelInputs,
    VerdictInput,
    build_auto_scenario,
    day_verdict,
    turn_levels,
)
from gexlens_engine.compute.settle import settle_ts, us_open_ts
from gexlens_engine.compute.trend import Candle, assess_trends, ema, find_pivots
from gexlens_engine.runtime import EngineRuntime
from gexlens_engine.scenario_auto import (
    CreatedScenario,
    PreOpenVerdict,
    ScenarioGenerator,
    VerdictContext,
    gather_context,
    gather_day_levels,
    verdict_input,
)
from gexlens_engine.storage.parquet_store import LevelsRow
from gexlens_engine.storage.scenarios_store import ScenariosRepository

SESSION = dt.date(2026, 9, 15)
OPEN = us_open_ts(SESSION)  # 13:30 UTC v létě


def _report(higher: str | None, lower: str | None, expected: str | None) -> Any:
    from gexlens_engine.compute.trend import TrendReport

    return TrendReport(higher=higher, lower=lower, expected=expected, by_timeframe=())  # type: ignore[arg-type]


def test_verdikt_zrcadli_frontend_hlasovani() -> None:
    # Vyšší TF dolů (−2), nižší dolů (−1), tendence short (−1), sentiment RiskOff (−1),
    # cena pod PDC (−1), ΔOI převaha put (−1), negativní gamma s trendem dolů (−1) → −8 short
    inp = VerdictInput(
        trend=_report("down", "down", "down"),
        positive_gamma=False,
        tendency_band="short",
        sentiment_state="RiskOff",
        sentiment_unconfirmed=False,
        price=7590.0,
        prev_close=7632.0,
        oi_call_delta=100.0,
        oi_put_delta=900.0,
        oi_call_total=5000.0,
        oi_put_total=6000.0,
        news_before_open=False,
    )
    verdict = day_verdict(inp)
    assert verdict.verdict == "short" and verdict.score == -8
    assert [v.name for v in verdict.votes] == [
        "trend_higher",
        "trend_lower",
        "tendency",
        "sentiment",
        "overnight",
        "oi_delta",
        "gamma",
    ]
    # Pozitivní gamma táhne k nule; nepotvrzený sentiment nehlasuje; ΔOI pod 10 % nehlasuje
    mild = day_verdict(
        VerdictInput(
            trend=_report("up", "range", "up"),
            positive_gamma=True,
            tendency_band="neutral",
            sentiment_state="RiskOn",
            sentiment_unconfirmed=True,
            price=7650.0,
            prev_close=7632.0,
            oi_call_delta=200.0,
            oi_put_delta=100.0,
            oi_call_total=5000.0,
            oi_put_total=6000.0,
            news_before_open=False,
        )
    )
    assert mild.score == 2 and mild.verdict == "none"  # +2 +0 +0 +0 +1 +0 −1
    waiting = day_verdict(
        VerdictInput(
            trend=_report("up", "up", "up"),
            positive_gamma=None,
            tendency_band="strong_long",
            sentiment_state=None,
            sentiment_unconfirmed=False,
            price=None,
            prev_close=None,
            oi_call_delta=None,
            oi_put_delta=None,
            oi_call_total=None,
            oi_put_total=None,
            news_before_open=True,
        )
    )
    assert waiting.score == 5 and waiting.verdict == "wait_news"


def test_trend_port_ema_pivoty_a_smer() -> None:
    assert ema([1, 2, 3, 4], 2) == pytest.approx([1.5, 2.5, 3.5])
    # Rostoucí zigzag: swingy < trend → HH/HL + EMA up
    candles = []
    for i in range(60):
        phase = (i % 8) / 8
        swing = (phase * 2 if phase < 0.5 else (1 - phase) * 2) * 12
        close = 6000 + 2 * i + swing
        candles.append(Candle(high=close + 3, low=close - 3, close=close))
    pivots = find_pivots(candles, 3)
    assert any(p[2] == "high" for p in pivots) and any(p[2] == "low" for p in pivots)
    report = assess_trends({"W": candles, "D": candles, "240": candles, "60": [], "15": []})
    assert report.higher == "up" and report.expected == "up"
    assert report.by_timeframe[3].direction is None  # 1h málo dat


def test_cile_z_urovni_ve_smeru_verdiktu() -> None:
    levels = LevelInputs(
        flip=7620.0,
        call_wall=7650.0,
        put_wall=7550.0,
        centroid=7600.0,
        prev_high=7652.0,
        prev_low=7595.25,
        prev_close=7632.0,
        on_high=7633.25,
        on_low=7576.75,
    )
    ordered = turn_levels(7590.0, levels)
    assert ordered[0].label == "PDL" and ordered[0].role == "odpor"
    short = day_verdict(
        VerdictInput(
            trend=_report("down", "down", "down"),
            positive_gamma=False,
            tendency_band="short",
            sentiment_state=None,
            sentiment_unconfirmed=False,
            price=7590.0,
            prev_close=7632.0,
            oi_call_delta=None,
            oi_put_delta=None,
            oi_call_total=None,
            oi_put_total=None,
            news_before_open=False,
        )
    )
    now = OPEN - dt.timedelta(minutes=15)
    auto = build_auto_scenario(
        short, 7590.0, levels, now=now, deadline_ts=OPEN + dt.timedelta(hours=6, minutes=30)
    )
    assert auto is not None and auto.direction == "short"
    # Podpory pod 7590 od nejbližší: ONL 7576.75, put wall 7550 (PDC/PDL/flip jsou nad cenou)
    assert auto.targets == (7576.75, 7550.0) and auto.target_labels == ("ONL", "Put wall")
    assert auto.path[0] == (now, 7590.0) and auto.path[-1][1] == 7550.0
    # Bez úrovně ve směru → None; verdikt none → None
    assert (
        build_auto_scenario(short, 7500.0, LevelInputs(call_wall=7650.0), now=now, deadline_ts=OPEN)
        is None
    )
    none = day_verdict(
        VerdictInput(None, None, None, None, False, None, None, None, None, None, None, False)
    )
    assert build_auto_scenario(none, 7590.0, levels, now=now, deadline_ts=OPEN) is None


class FakeApi:
    """Atrapa `ApiReader`: odpovědi per cesta, chybějící = výjimka (chybějící vstup)."""

    def __init__(self, routes: dict[str, Any]) -> None:
        self.routes = routes
        self.calls: list[tuple[str, dict[str, Any] | None]] = []

    async def get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        self.calls.append((path, params))
        query = params or {}
        key = path if "tf" not in query else f"{path}?tf={query['tf']}"
        if "date" in query:
            key = f"{path}?date={query['date']}"
        if key not in self.routes:
            raise RuntimeError(f"404 {key}")
        return self.routes[key]


def _down_candles() -> list[dict[str, Any]]:
    rows = []
    for i in range(60):
        phase = (i % 8) / 8
        swing = (phase * 2 if phase < 0.5 else (1 - phase) * 2) * 12
        close = 7900 - 3 * i + swing
        rows.append({"high": close + 3, "low": close - 3, "close": close, "partial": False})
    return rows


def _verdict_api(session: dt.date, prev_day: dt.date) -> FakeApi:
    """Úplné vstupy verdiktu SHORT pro seanci `session` (PDC z RTH seance `prev_day`)."""
    open_ts = us_open_ts(session)
    return FakeApi(
        {
            **{
                f"/candles/ES?tf={tf}": {"candles": _down_candles()}
                for tf in ("W", "D", "240", "60", "15")
            },
            f"/bars/ES?date={session.isoformat()}": {
                "bars": [
                    {
                        "ts_min": (open_ts - dt.timedelta(hours=3)).isoformat(),
                        "high": 7633.25,
                        "low": 7600.0,
                        "close": 7610.0,
                    },
                    {
                        "ts_min": (open_ts - dt.timedelta(hours=1)).isoformat(),
                        "high": 7605.0,
                        "low": 7576.75,
                        "close": 7590.0,
                    },
                    {
                        "ts_min": (open_ts + dt.timedelta(minutes=5)).isoformat(),
                        "high": 7700.0,
                        "low": 7500.0,
                        "close": 7600.0,
                    },
                ]
            },
            "/instruments/ES/days": {
                "days": [{"date": prev_day.isoformat()}, {"date": session.isoformat()}]
            },
            f"/bars/ES?date={prev_day.isoformat()}": {
                "bars": [
                    {
                        "ts_min": (us_open_ts(prev_day) + dt.timedelta(minutes=30)).isoformat(),
                        "high": 7652.0,
                        "low": 7595.25,
                        "close": 7640.0,
                    },
                    {
                        "ts_min": (settle_ts(prev_day) - dt.timedelta(minutes=1)).isoformat(),
                        "high": 7640.0,
                        "low": 7630.0,
                        "close": 7632.0,
                    },
                ]
            },
            f"/oidelta/ES/{session:%Y%m%d}": {
                "call_delta": 100.0,
                "put_delta": 900.0,
                "call_total": 5000.0,
                "put_total": 6000.0,
                "days": {"previous": prev_day.isoformat()},
            },
            "/sentiment/state": {"state": "RiskOff", "unconfirmed": False},
            "/news/upcoming": {"upcoming": []},
        }
    )


def _runtime(session: dt.date) -> EngineRuntime:
    runtime = EngineRuntime.__new__(EngineRuntime)  # jen pole, která generátor čte
    runtime.expiry = f"{session:%Y%m%d}"
    runtime.last_levels = LevelsRow(
        ts_min=us_open_ts(session),
        flip=7620.0,
        call_wall=7650.0,
        put_wall=7550.0,
        centroid=7600.0,
        total_gex=-5.0,
    )
    runtime.tendency_band = "short"
    return runtime


def _pre_open(
    api: "FakeApi",
    session: dt.date,
    now: dt.datetime,
    spot: float,
    *,
    missing: tuple[str, ...] = (),
) -> PreOpenVerdict:
    """Verdikt minuty, jak ho scénáři předá zapisovač (#1595 d1)."""
    runtime = _runtime(session)
    ctx = asyncio.run(gather_context(api, "ES", runtime.expiry, session, now))  # type: ignore[arg-type]
    verdict = day_verdict(verdict_input(ctx, spot, runtime))
    return PreOpenVerdict(verdict=verdict, context=ctx, spot=spot, missing=missing)


class _Publisher:
    def __init__(self) -> None:
        self.alerts: list[dict[str, Any]] = []

    async def publish(self, channel: str, payload: dict[str, Any]) -> None:
        self.alerts.append({"channel": channel, **payload})


def test_generator_zalozi_auto_scenar_jednou_pred_openem(tmp_path: Path) -> None:
    db = create_engine(f"sqlite+pysqlite:///{tmp_path / 'db.sqlite'}")
    repo = ScenariosRepository(db)
    repo.ensure_schema()
    api = _verdict_api(SESSION, dt.date(2026, 9, 14))
    runtime = _runtime(SESSION)
    publisher = _Publisher()
    generator = ScenarioGenerator("ES", repo, publisher, minutes_before_open=15)
    # Před oknem nic (ani s verdiktem zapisovače); v okně jeden scénář; ne podruhé po restartu
    early = OPEN - dt.timedelta(minutes=30)
    asyncio.run(generator.on_minute(early, _pre_open(api, SESSION, early, 7590.0), runtime))
    assert repo.list_for("ES") == []
    now = OPEN - dt.timedelta(minutes=10)
    asyncio.run(generator.on_minute(now, _pre_open(api, SESSION, now, 7590.0), runtime))
    rows = repo.list_for("ES")
    assert len(rows) == 1
    row = rows[0]
    assert row.source == "auto" and row.targets == [7576.75, 7550.0]
    assert row.rationale is not None and row.rationale["verdict"] == "short"
    assert row.rationale["score"] <= -3 and row.rationale["targets"] == ["ONL", "Put wall"]
    assert row.deadline == SESSION and row.entry == 7590.0 and len(row.path) == 3
    alerts = publisher.alerts
    assert alerts and alerts[0]["kind"] == "scenario_created" and "SHORT" in alerts[0]["message"]
    # ONH/ONL jen z barů před openem (bar po openu s low 7500 se nepočítá)
    assert row.targets[0] == 7576.75
    fresh = ScenarioGenerator("ES", repo, _Publisher(), minutes_before_open=15)
    later = OPEN - dt.timedelta(minutes=5)
    asyncio.run(fresh.on_minute(later, _pre_open(api, SESSION, later, 7590.0), runtime))
    assert len(repo.list_for("ES")) == 1


def test_generator_preda_scenar_planu_qqq_a_chyba_predani_ho_nezastavi(tmp_path: Path) -> None:
    """F2b #1742: po zápisu jde scénář plánu opce QQQ; chyba předání scénář ani alert nezruší."""
    db = create_engine(f"sqlite+pysqlite:///{tmp_path / 'db.sqlite'}")
    repo = ScenariosRepository(db)
    repo.ensure_schema()
    api = _verdict_api(SESSION, dt.date(2026, 9, 14))
    runtime = _runtime(SESSION)
    received: list[CreatedScenario] = []
    generator = ScenarioGenerator(
        "NQ", repo, _Publisher(), minutes_before_open=15, on_created=received.append
    )
    now = OPEN - dt.timedelta(minutes=15)
    asyncio.run(generator.on_minute(now, _pre_open(api, SESSION, now, 7590.0), runtime))
    (row,) = repo.list_for("NQ")
    (created,) = received
    assert (created.scenario_id, created.session, created.created_at) == (row.id, SESSION, now)
    assert created.scenario.direction == "short" and list(created.scenario.targets) == row.targets
    assert (created.levels.flip, created.levels.put_wall) == (7620.0, 7550.0)

    def broken(_created: CreatedScenario) -> None:
        raise RuntimeError("plán spadl")

    publisher = _Publisher()
    other = ScenarioGenerator("ES", repo, publisher, minutes_before_open=15, on_created=broken)
    asyncio.run(other.on_minute(now, _pre_open(api, SESSION, now, 7590.0), runtime))
    assert len(repo.list_for("ES")) == 1
    assert publisher.alerts and publisher.alerts[0]["kind"] == "scenario_created"


@pytest.mark.parametrize("kind", ["none", "wait_news"])
def test_bez_prevahy_scenar_ani_plan_qqq_nevznikne(
    tmp_path: Path, kind: Literal["none", "wait_news"]
) -> None:
    """Verdikt none/wait_news: scénář nevzniká, takže plán opce QQQ nedostane vstup (#1742)."""
    db = create_engine(f"sqlite+pysqlite:///{tmp_path / 'db.sqlite'}")
    repo = ScenariosRepository(db)
    repo.ensure_schema()
    api = _verdict_api(SESSION, dt.date(2026, 9, 14))
    runtime = _runtime(SESSION)
    received: list[CreatedScenario] = []
    generator = ScenarioGenerator(
        "NQ", repo, _Publisher(), minutes_before_open=15, on_created=received.append
    )
    now = OPEN - dt.timedelta(minutes=15)
    pre_open = _pre_open(api, SESSION, now, 7590.0)
    flat = dataclasses.replace(
        pre_open, verdict=dataclasses.replace(pre_open.verdict, verdict=kind, score=0)
    )
    asyncio.run(generator.on_minute(now, flat, runtime))
    assert repo.list_for("NQ") == [] and received == []


def test_generator_ceka_na_uplny_verdikt_zapisovace(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """#1595 d1: minuta bez verdiktu nebo s neúplným (výpadek API) scénář jen odloží;
    vznikne v první minutě okna s úplným verdiktem. Neúplný až do openu = bez scénáře."""
    db = create_engine(f"sqlite+pysqlite:///{tmp_path / 'db.sqlite'}")
    repo = ScenariosRepository(db)
    repo.ensure_schema()
    api = _verdict_api(SESSION, dt.date(2026, 9, 14))
    runtime = _runtime(SESSION)
    generator = ScenarioGenerator("ES", repo, _Publisher(), minutes_before_open=15)
    first = OPEN - dt.timedelta(minutes=15)
    asyncio.run(generator.on_minute(first, None, runtime))
    incomplete = _pre_open(api, SESSION, first, 7590.0, missing=("gammacliff: HTTP 500",))
    asyncio.run(generator.on_minute(first, incomplete, runtime))
    assert repo.list_for("ES") == []
    second = first + dt.timedelta(minutes=1)
    asyncio.run(generator.on_minute(second, _pre_open(api, SESSION, second, 7590.0), runtime))
    (row,) = repo.list_for("ES")
    assert row.rationale is not None and row.rationale["verdict"] == "short"
    # Jiný symbol: neúplný verdikt i v poslední minutě před openem → varování, bez scénáře
    other = ScenarioGenerator("NQ", repo, _Publisher(), minutes_before_open=15)
    last = OPEN - dt.timedelta(minutes=1)
    with caplog.at_level("INFO", logger="gexlens_engine.scenario_auto"):
        asyncio.run(
            other.on_minute(
                last, _pre_open(api, SESSION, last, 7590.0, missing=("levels",)), runtime
            )
        )
    assert repo.list_for("NQ") == []
    assert any(
        record.levelname == "WARNING" and "dnes nevznikne" in record.getMessage()
        for record in caplog.records
    )


def test_generator_o_vikendu_scenar_nezalozi_v_pondeli_ano(tmp_path: Path) -> None:
    """#1309: neděle 27. 9. 15:15 CEST — `trading_session_date` = neděle bez RTH
    openu i settle; se stejně úplnými vstupy jako v pondělí scénář vznikat nesmí."""
    db = create_engine(f"sqlite+pysqlite:///{tmp_path / 'db.sqlite'}")
    repo = ScenariosRepository(db)
    repo.ensure_schema()
    friday = dt.date(2026, 9, 25)
    saturday, sunday, monday = (friday + dt.timedelta(days=offset) for offset in (1, 2, 3))
    publisher = _Publisher()
    generator = ScenarioGenerator("ES", repo, publisher, minutes_before_open=15)

    def minute(day: dt.date, now: dt.datetime) -> None:
        pre_open = _pre_open(_verdict_api(day, friday), day, now, 7590.0)
        asyncio.run(generator.on_minute(now, pre_open, _runtime(day)))

    # Sobota i neděle v okně [open − 15 min, open): ani s úplným verdiktem scénář ani alert
    # (zapisovač o víkendu verdikt nepočítá — test_verdict_writer)
    for day in (saturday, sunday):
        fire_at = us_open_ts(day) - dt.timedelta(minutes=15)
        for offset in (0, 10):
            minute(day, fire_at + dt.timedelta(minutes=offset))
    minute(sunday, dt.datetime(2026, 9, 27, 13, 15, tzinfo=dt.UTC))  # 15:15 CEST
    assert repo.list_for("ES") == []
    assert publisher.alerts == []
    # Pondělí 28. 9. 15:15 CEST: týž generátor scénář založí, termín = settle pondělí
    minute(monday, dt.datetime(2026, 9, 28, 13, 15, tzinfo=dt.UTC))
    rows = repo.list_for("ES")
    assert len(rows) == 1
    assert rows[0].day == monday and rows[0].deadline == monday
    assert rows[0].deadline_ts == settle_ts(monday)
    assert [alert["kind"] for alert in publisher.alerts] == ["scenario_created"]


def test_gather_context_pri_vypadku_api_hlasi_chybejici_vstupy() -> None:
    api = FakeApi({"/news/upcoming": {"upcoming": []}})
    ctx = asyncio.run(
        gather_context(
            api,  # type: ignore[arg-type]
            "ES",
            "20260915",
            SESSION,
            OPEN - dt.timedelta(minutes=15),
        )
    )
    assert ctx.trend is None and ctx.prev_close is None and ctx.sentiment_state is None
    assert any(item.startswith("candles W") for item in ctx.missing)
    assert any(item.startswith("oidelta") for item in ctx.missing)
    # Výpadek čtení ≠ „data nejsou" — zapisovač verdiktu (#1595) podle toho nepřepíše úplný řádek
    assert ctx.failed


def test_settle_close_bere_posledni_rth_bar_ne_globex() -> None:
    """#1241: PDC = close posledního baru US RTH; nedělní Globex partice bez RTH dá None."""
    from gexlens_engine.scenario_auto import _settle_close

    friday = [
        {"ts_min": "2026-09-18T13:30:00+00:00", "close": 7700.0},
        {"ts_min": "2026-09-18T19:59:00+00:00", "close": 7734.5},
        {"ts_min": "2026-09-18T20:30:00+00:00", "close": 7740.0},  # po close, Globex
    ]
    assert _settle_close(friday) == 7734.5
    sunday = [{"ts_min": "2026-09-20T22:30:00+00:00", "close": 7760.0}]
    assert _settle_close(sunday) is None
    # Bar v čase RTH o víkendu (den bez seance, #1309) PDC není
    saturday = [{"ts_min": "2026-09-19T14:00:00+00:00", "close": 7750.0}]
    assert _settle_close(saturday) is None
    # Zkrácená seance 27. 11. (settle 13:00 ET = 18:00 UTC, ADR-0046): bar 13:14 ET
    # už do seance nepatří, PDC = close baru 12:59 ET (#1595)
    early = [
        {"ts_min": "2026-11-27T17:59:00+00:00", "close": 7800.0},
        {"ts_min": "2026-11-27T18:00:00+00:00", "close": 7810.0},
        {"ts_min": "2026-11-27T18:14:00+00:00", "close": 7820.0},
    ]
    assert _settle_close(early) == 7800.0
    # Zimní čas: RTH 14:30–21:00 UTC — bar 20:59 UTC je poslední, 21:00 už ne
    winter = [
        {"ts_min": "2026-11-30T20:59:00+00:00", "close": 7900.0},
        {"ts_min": "2026-11-30T21:00:00+00:00", "close": 7905.0},
    ]
    assert _settle_close(winter) == 7900.0


def test_verdikt_po_utesu_gamma_nehlasuje() -> None:
    """#1241: po útesu ≥ 50 % „pozitivní gamma tlumí“ nesmí vyrušit trend."""
    from gexlens_engine.compute.dayverdict import VerdictInput, day_verdict
    from gexlens_engine.compute.trend import TrendReport

    def inp(cliff: float | None, thin: bool | None = None) -> VerdictInput:
        return VerdictInput(
            trend=TrendReport(higher="up", lower="up", expected="up", by_timeframe=()),
            positive_gamma=True,
            tendency_band="short",
            sentiment_state=None,
            sentiment_unconfirmed=False,
            price=30240.0,
            prev_close=30029.5,
            oi_call_delta=None,
            oi_put_delta=None,
            oi_call_total=None,
            oi_put_total=None,
            news_before_open=False,
            cliff_share=cliff,
            thin_map=thin,
        )

    plain = day_verdict(inp(None))
    cliffed = day_verdict(inp(0.83))
    gamma_plain = next(v for v in plain.votes if v.name == "gamma")
    gamma_cliffed = next(v for v in cliffed.votes if v.name == "gamma")
    assert gamma_plain.vote == -1 and gamma_cliffed.vote == 0
    assert cliffed.score == plain.score + 1
    # Tenká mapa (#1245) nuluje stejně; souběh s útesem = JEDEN hlas s oběma důvody
    thin = next(v for v in day_verdict(inp(None, True)).votes if v.name == "gamma")
    both = next(v for v in day_verdict(inp(0.83, True)).votes if v.name == "gamma")
    assert thin.vote == 0 and "tenká" in thin.reason
    assert both.vote == 0 and "útesu" in both.reason and "tenká" in both.reason
    assert day_verdict(inp(0.83, True)).score == cliffed.score


def _rth_bars(day: dt.date, close: float) -> list[dict[str, Any]]:
    """Dva bary US RTH seance `day`: US open a poslední minuta před settle (close)."""
    last = settle_ts(day) - dt.timedelta(minutes=1)
    return [
        {
            "ts_min": us_open_ts(day).isoformat(),
            "high": close + 5,
            "low": close - 5,
            "close": close,
        },
        {"ts_min": last.isoformat(), "high": close + 1, "low": close - 1, "close": close},
    ]


def _day_levels(
    session: dt.date, partitions: dict[dt.date, list[dict[str, Any]]]
) -> VerdictContext:
    routes: dict[str, Any] = {f"/bars/ES?date={session.isoformat()}": {"bars": []}}
    for day, bars in partitions.items():
        routes[f"/bars/ES?date={day.isoformat()}"] = {"bars": bars}
    return asyncio.run(gather_day_levels(FakeApi(routes), "ES", session))  # type: ignore[arg-type]


def test_pdc_z_predchozi_obchodni_seance_z_kalendare() -> None:
    """#1653: pondělí → pátek, den po svátku → den před ním, výpadek RTH = mezera."""
    friday, monday = dt.date(2026, 9, 18), dt.date(2026, 9, 21)
    sunday_globex = [
        {"ts_min": "2026-09-20T22:30:00+00:00", "high": 7770.0, "low": 7750.0, "close": 7760.0}
    ]
    ctx = _day_levels(
        monday, {friday: _rth_bars(friday, 7734.5), monday.replace(day=20): sunday_globex}
    )
    assert ctx.prev_close == 7734.5 and ctx.prev_high == 7739.5 and not ctx.missing
    # Den po Díkůvzdání (čt 26. 11. svátek NYSE): předchozí seance je středa 25. 11.
    wednesday = dt.date(2026, 11, 25)
    ctx = _day_levels(dt.date(2026, 11, 27), {wednesday: _rth_bars(wednesday, 7800.0)})
    assert ctx.prev_close == 7800.0 and not ctx.missing
    # Výpadek RTH předchozí seance: pondělí 14. 9. má jen Globex, páteční settle se nebere
    tuesday, monday_out, friday_before = (dt.date(2026, 9, d) for d in (15, 14, 11))
    globex_only = [
        {"ts_min": "2026-09-14T02:00:00+00:00", "high": 7610.0, "low": 7590.0, "close": 7600.0}
    ]
    ctx = _day_levels(
        tuesday, {monday_out: globex_only, friday_before: _rth_bars(friday_before, 7550.0)}
    )
    assert ctx.prev_close is None and ctx.prev_high is None and ctx.prev_low is None
    assert "bary včerejška: seance 2026-09-14 bez US close" in ctx.missing
