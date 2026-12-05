"""Integrační testy REST API (issue #19) nad uloženým testovacím dnem."""

import base64
import datetime as dt
import io
import time
from dataclasses import replace
from pathlib import Path
from typing import Any

import pandas as pd
import pyarrow.ipc
import pytest
from fastapi.testclient import TestClient

from gexlens_api.main import create_app
from gexlens_engine.compute.heatmap import HeatmapCell, HeatmapMode, compute_mode
from gexlens_engine.config import Settings
from gexlens_engine.ibkr.underlying import Bar
from gexlens_engine.storage.parquet_store import (
    FlowRowLike,
    LevelsRow,
    SnapshotRow,
    SnapshotWriter,
)

DAY = dt.date(2026, 7, 16)
STRIKES = [7590.0, 7600.0, 7610.0]
MINUTES = 3


class _Flow:
    """Minimální FlowRowLike pro fixture (bez závislosti na compute)."""

    def __init__(
        self, ts_min: dt.datetime, flow_delta: float | None, cum_delta: float | None
    ) -> None:
        self.ts_min = ts_min
        self.flow_delta = flow_delta
        self.cum_delta = cum_delta
        # CVD podkladu (#829) — fixture běží bez tasty větve
        self.futures_cvd_delta: float | None = None
        self.futures_cvd: float | None = None
        # Zdroj znaménka (ADR-0032) — fixture jako partice před #615 fází 3
        self.source: str | None = None
        # Pokrytí trade větví (#1071) — fixture bez tasty větve = NULL
        self.printed_volume: float | None = None
        self.unknown_volume: float | None = None
        self.structured_volume: float | None = None
        self.fallback_volume: float | None = None
        self.dropped_no_delta: int | None = None


def ts(minute: int) -> dt.datetime:
    return dt.datetime(2026, 7, 16, 15, minute, tzinfo=dt.UTC)


def snapshot_rows(minute: int) -> list[SnapshotRow]:
    rows = []
    for i, strike in enumerate(STRIKES):
        for right in ("C", "P"):
            volume = 10.0 * (minute + 1) * (i + 1) + (5.0 if right == "C" else 0.0)
            rows.append(
                SnapshotRow(
                    ts_min=ts(minute),
                    strike=strike,
                    right=right,
                    bid=10.0,
                    ask=10.5,
                    last=10.25,
                    volume=volume,
                    iv=0.15,
                    delta=0.5 if right == "C" else -0.4,
                    gamma=0.01,
                    theta=-0.5,
                    vega=1.2,
                    oi=100.0 * (i + 1) + (50.0 if right == "P" else 0.0),
                    stale_age=0.0,
                )
            )
    return rows


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    s = Settings(
        data_dir=tmp_path,
        database_url=f"sqlite+pysqlite:///{tmp_path / 'meta.sqlite'}",
    )
    writer = SnapshotWriter(s)
    for minute in range(MINUTES):
        writer.write_minute("ES", "20260716", DAY, snapshot_rows(minute))
    levels_rows = [
        LevelsRow(ts(m), 7660.0 if m == 0 else None, 7650.0, 7500.0, 7598.2, 400.0)
        for m in range(MINUTES)
    ]
    writer.write_levels("ES", "20260716", DAY, levels_rows)
    flow_rows: list[FlowRowLike] = [_Flow(ts(m), 50.0, 50.0 * (m + 1)) for m in range(MINUTES)]
    writer.write_flow("ES", DAY, flow_rows)
    day_bars = [
        Bar(ts=ts(m), open=7600.0, high=7605.0, low=7595.0, close=7600.0 + m, volume=1000.0)
        for m in range(MINUTES)
    ]
    writer.write_bars("ES", DAY, day_bars)
    return s


@pytest.fixture
def client(settings: Settings) -> TestClient:
    return TestClient(create_app(settings))


def read_arrow(payload: bytes) -> pd.DataFrame:
    with pyarrow.ipc.open_stream(io.BytesIO(payload)) as reader:
        return reader.read_all().to_pandas()


def test_openapi_schema_complete(client: TestClient) -> None:
    """AC: OpenAPI schéma kompletní — všechny SPEC kap. 6 REST cesty existují."""
    paths = client.get("/openapi.json").json()["paths"]
    for expected in (
        "/instruments",
        "/instruments/{symbol}/expiries",
        "/snapshots/{symbol}/{expiry}",
        "/levels/{symbol}/{expiry}",
        "/profile/{symbol}/{expiry}",
        "/flow/{symbol}",
        "/replay/{symbol}/{expiry}/{date}",
        "/status",
    ):
        assert expected in paths, expected


def test_instruments_and_expiries(client: TestClient) -> None:
    assert client.get("/instruments").json() == {"instruments": ["ES"]}
    payload = client.get("/instruments/ES/expiries").json()
    assert payload["expiries"] == ["20260716"]
    # Bez OI archivu detail nese prázdné třídy — kalendář se obejde (#513)
    assert payload["detail"] == [{"date": "20260716", "trading_classes": []}]
    assert payload["multiplier"] == 50.0  # #1400: z jediného zdroje v enginu, ne fallback
    assert client.get("/instruments/SPY/expiries").status_code == 404


@pytest.mark.parametrize(("symbol", "multiplier"), [("NQ", 20.0), ("SPY", 100.0), ("NG", None)])
def test_expiries_multiplier(settings: Settings, symbol: str, multiplier: float | None) -> None:
    """#1400: equity ×100, NQ ×20, neznámý futures kořen null (ne tiché 50)."""
    SnapshotWriter(settings).write_minute(symbol, "20260716", DAY, snapshot_rows(0))
    client = TestClient(create_app(settings))
    assert client.get(f"/instruments/{symbol}/expiries").json()["multiplier"] == multiplier


def test_expiries_detail_trading_classes(settings: Settings) -> None:
    """#513: detail nese trading classes z OI archivu; multi-TC den má obě."""
    from gexlens_api.meta_repo import MetaRepository
    from gexlens_engine.storage.oi_archive import OIEodRepository, OIRecord

    repo = OIEodRepository(MetaRepository(settings).engine())
    repo.ensure_schema()
    repo.upsert_many(
        [
            OIRecord("ES", "20260716", 7600.0, "C", DAY, 10.0, trading_class="EW3"),
            OIRecord("ES", "20260716", 7600.0, "P", DAY, 12.0, trading_class="E3C"),
            # Legacy souhrn "" se v detailu nesmí objevit
            OIRecord("ES", "20260716", 7610.0, "C", DAY, 5.0),
        ]
    )
    client = TestClient(create_app(settings))
    payload = client.get("/instruments/ES/expiries").json()
    assert payload["detail"] == [{"date": "20260716", "trading_classes": ["E3C", "EW3"]}]


def test_search_and_adhoc_request(client: TestClient) -> None:
    """#521 C: našeptávač katalogu + založení/prodloužení ad-hoc požadavku."""
    matches = client.get("/search", params={"q": "cru"}).json()["matches"]
    assert {"symbol": "CL", "name": "Crude Oil", "kind": "futures"} in matches
    # Akcie/ETF/indexy (#206): katalog + volný ticker mimo katalog (řetěz ověří engine)
    assert {"symbol": "SPY", "name": "SPDR S&P 500 ETF", "kind": "equity"} in client.get(
        "/search", params={"q": "spy"}
    ).json()["matches"]
    assert client.get("/search", params={"q": "zzz"}).json()["matches"] == [
        {"symbol": "ZZZ", "name": "akcie / ETF (tastytrade)", "kind": "equity"}
    ]
    # Futures kořen mimo katalog se volně nenabízí (ES je v CME katalogu, esz6 je kontrakt)
    assert client.get("/search", params={"q": "esz6"}).json()["matches"] == []

    created = client.post("/adhoc/cl").json()
    assert created["symbol"] == "CL"
    assert client.post("/adhoc/ko").json()["symbol"] == "KO"  # akcie (#206)
    # Neznámý produkt se odmítá — engine nedostane nesmyslný požadavek
    assert client.post("/adhoc/NESMYSL").status_code == 404
    # Prodloužení téhož symbolu přepisuje čas, nedělá duplicitu
    renewed = client.post("/adhoc/CL").json()
    assert renewed["requested_ts"] >= created["requested_ts"]


def test_days_listing(settings: Settings) -> None:
    """Daily pohled: seznam uložených dnů s expirací per den, seřazený dle data."""
    writer = SnapshotWriter(settings)
    other_day = dt.date(2026, 7, 17)
    writer.write_minute("ES", "20260717", other_day, snapshot_rows(0))
    # Duplicitní den ve druhé expiraci — vyhrává nejbližší (nejmenší) expirace
    writer.write_minute("ES", "20260718", other_day, snapshot_rows(0))
    client = TestClient(create_app(settings))

    assert client.get("/instruments/ES/days").json() == {
        "days": [
            {"date": "2026-07-16", "expiry": "20260716"},
            {"date": "2026-07-17", "expiry": "20260717"},
        ]
    }
    assert client.get("/instruments/SPY/days").status_code == 404


def test_snapshots_arrow_matrix_oi_mode(client: TestClient) -> None:
    response = client.get(
        "/snapshots/ES/20260716", params={"date": DAY.isoformat(), "mode": "oi", "norm": "max"}
    )
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/vnd.apache.arrow")
    frame = read_arrow(response.content)
    assert len(frame) == MINUTES
    assert "call:7590" in frame.columns
    assert "put:7610" in frame.columns
    # OI je konstantní; norm=max → maximum vrstvy = 1.0 (put 7610: 350 = max)
    assert frame["put:7610"].iloc[0] == pytest.approx(1.0)
    assert frame["call:7590"].iloc[0] == pytest.approx(100.0 / 350.0)


def test_snapshots_matches_reference_implementation(client: TestClient, settings: Settings) -> None:
    """Vektorizovaná matice se musí shodovat s referenční per-snapshot implementací."""
    # Normalizační okno = jen první minuta (from/to), aby se dalo srovnat s referencí
    response = client.get(
        "/snapshots/ES/20260716",
        params={
            "date": DAY.isoformat(),
            "mode": "vol_otm",
            "norm": "max",
            "from": ts(0).isoformat(),
            "to": ts(0).isoformat(),
        },
    )
    frame = read_arrow(response.content)

    # Referenční výpočet: compute_mode nad buňkami první minuty, spot z barů (7600.0)
    cells = [
        HeatmapCell(
            strike=row.strike,
            right=row.right,
            oi=row.oi if row.oi is not None else 0.0,
            volume=row.volume if row.volume is not None else 0.0,
        )
        for row in snapshot_rows(0)
    ]
    reference = compute_mode(cells, HeatmapMode.VOL_OTM, spot=7600.0)
    all_values = [v for layer in reference.values() for v in layer.values()]
    denominator = max(abs(v) for v in all_values)
    for strike in STRIKES:
        expected_call = reference["call"][strike] / denominator
        assert frame[f"call:{strike:g}"].iloc[0] == pytest.approx(expected_call)


def test_snapshots_invalid_mode_and_missing_day(client: TestClient) -> None:
    assert (
        client.get(
            "/snapshots/ES/20260716", params={"date": DAY.isoformat(), "mode": "nope"}
        ).status_code
        == 422
    )
    assert client.get("/snapshots/ES/20260716", params={"date": "2026-07-01"}).status_code == 404


def test_snapshots_raw_returns_full_columns(client: TestClient) -> None:
    response = client.get("/snapshots/ES/20260716", params={"date": DAY.isoformat(), "raw": "true"})
    frame = read_arrow(response.content)
    assert {"ts_min", "strike", "right", "bid", "gamma", "oi", "stale_age"} <= set(frame.columns)
    assert len(frame) == MINUTES * len(STRIKES) * 2


def test_levels_json_with_none(client: TestClient) -> None:
    payload = client.get("/levels/ES/20260716", params={"date": DAY.isoformat()}).json()
    rows = payload["levels"]
    assert len(rows) == MINUTES
    assert rows[0]["flip"] == pytest.approx(7660.0)
    assert rows[1]["flip"] is None  # NaN → None v JSON


def test_profile_endpoint(client: TestClient) -> None:
    response = client.get(
        "/profile/ES/20260716",
        params={"date": DAY.isoformat(), "ts": ts(1).isoformat(), "variant": "vol"},
    )
    assert response.status_code == 200
    payload = response.json()
    assert payload["spot"] == pytest.approx(7601.0)  # close baru minuty 1
    row = next(r for r in payload["profile"] if r["strike"] == 7590.0)
    # minuta 1: call vol 25 × |0.5| = 12.5; put vol 20 × |−0.4| = 8 → net 4.5
    assert row["call_vol_component"] == pytest.approx(12.5)
    assert row["net"] == pytest.approx(4.5)
    assert row["distance_from_spot"] == pytest.approx(7590.0 - 7601.0)


def test_flow_endpoint_series(client: TestClient) -> None:
    payload = client.get("/flow/ES", params={"date": DAY.isoformat()}).json()
    assert [row["cum_delta"] for row in payload["flow"]] == [50.0, 100.0, 150.0]
    opt_vol = payload["opt_vol"]
    assert len(opt_vol) == MINUTES
    assert opt_vol[0]["opt_vol"] == 0.0  # první minuta bez přírůstku
    # Minutový přírůstek: Σ volume roste o 10*(i+1) na C i P → 10+10+20+20+30+30 = 120
    assert opt_vol[1]["opt_vol"] == pytest.approx(120.0)
    assert [row["vol"] for row in payload["vol"]] == [1000.0, 1000.0, 1000.0]


def test_flow_endpoint_prezije_extended_partici_bez_volume(
    settings: Settings, client: TestClient
) -> None:
    """#827: extended expirace (#616) mají volume=None — nesmí shodit celý endpoint.

    Pivot nad samými NaN je prázdný a `iloc[0]` na něm padal IndexErrorem,
    takže jediná extended partice vzala i data z IBKR expirací.
    """
    writer = SnapshotWriter(settings)
    for minute in range(MINUTES):
        rows = [
            replace(row, volume=None)  # přesně tvar zápisu extended snímku
            for row in snapshot_rows(minute)
        ]
        writer.write_minute("ES", "20260918", DAY, rows)

    response = client.get("/flow/ES", params={"date": DAY.isoformat()})

    assert response.status_code == 200
    payload = response.json()
    # Řada z IBKR expirace zůstává nedotčená — extended partice se jen přeskočí
    assert payload["opt_vol"][1]["opt_vol"] == pytest.approx(120.0)
    assert [row["cum_delta"] for row in payload["flow"]] == [50.0, 100.0, 150.0]


def test_replay_bundle(client: TestClient) -> None:
    payload = client.get(f"/replay/ES/20260716/{DAY.isoformat()}").json()
    assert payload["date"] == DAY.isoformat()
    assert len(payload["levels"]) == MINUTES
    assert len(payload["bars"]) == MINUTES
    raw = read_arrow(base64.b64decode(payload["snapshots_arrow_base64"]))
    assert len(raw) == MINUTES * len(STRIKES) * 2  # surová data pro lokální přepínání módů
    assert payload["oi_prev"] == []  # bez archivu předchozího dne balík drží tvar
    assert payload["catchup"] == []  # engine běžel celý den — řada neexistuje (#518)
    # Flow-adjusted zdroj (#232): klíče drží tvar, i když řady (zatím) neexistují
    assert payload["oiest"] == []
    assert payload["gexprofilefa"] == []
    assert payload["gexfieldfa"] == []


def _naive_daily_totals(rows: list[SnapshotRow]) -> dict[str, float]:
    """Referenční smyčka = algoritmus frontendu `ensureDerived` (#1206, #1602):
    přírůstek proti průběžnému maximu kontraktu, řádek bez objemu referenci
    nemění, první výskyt kontraktu jen založí stav. Duplicitní řádek ze sešití
    partic se nepočítá dvakrát: tady a v API vyhrává první, frontend v plném
    balíku přepíše buňku posledním — u shodných řádků (fixture) bez rozdílu."""
    totals = {
        "opt_vol_call": 0.0,
        "opt_vol_put": 0.0,
        "delta_flow_call": 0.0,
        "delta_flow_put": 0.0,
    }
    seen: set[tuple[dt.datetime, float, str]] = set()
    reference: dict[tuple[float, str], float] = {}
    for row in sorted(rows, key=lambda r: r.ts_min):
        cell = (row.ts_min, row.strike, row.right)
        if cell in seen:
            continue
        seen.add(cell)
        if row.volume is None:
            continue
        key = (row.strike, row.right)
        previous = reference.get(key)
        reference[key] = row.volume if previous is None else max(previous, row.volume)
        if previous is not None and row.volume > previous:
            increment = row.volume - previous
            side = "call" if row.right == "C" else "put"
            totals[f"opt_vol_{side}"] += increment
            totals[f"delta_flow_{side}"] += increment * abs(row.delta or 0.0)
    return totals


def test_daily_totals_ridka_data_jako_frontend() -> None:
    """Řídká matice (strike chybí uprostřed dne, NaN volume, duplicitní minuta ze sešití):
    součty musí sedět s referenční smyčkou — `pivot_table` tu dával jiné hodnoty."""
    from gexlens_api.main import daily_totals

    rows: list[SnapshotRow] = []
    for minute in range(4):
        for row in snapshot_rows(minute):
            if minute == 1 and row.strike == STRIKES[1]:
                continue  # strike v minutě 1 chybí → v minutě 2 přírůstek za 2 minuty
            if minute == 2 and row.strike == STRIKES[0] and row.right == "P":
                row = replace(row, volume=None)  # NULL volume (tasty fallback) není 0
            rows.append(row)
    rows.append(rows[-1])  # duplicitní řádek (sešití partic) nesmí nic přičíst
    frame = pd.DataFrame([r.__dict__ for r in rows])
    totals, last_ts = daily_totals(frame)
    reference = _naive_daily_totals(rows)
    assert last_ts == ts(3)
    for key, expected in reference.items():
        assert totals[key] == pytest.approx(expected), key
    # Volume roste per strike o 10·(i+1) za minutu, 3 přírůstky → Σ 30·(1+2+3) na stranu.
    # Mezera ani NULL nic nepřidají (dřív strike po mezeře a NULL nesly celý kumulativ).
    assert totals["opt_vol_call"] == pytest.approx(180.0)
    assert totals["opt_vol_put"] == pytest.approx(180.0)
    assert totals["delta_flow_call"] == pytest.approx(180.0 * 0.5)
    assert totals["delta_flow_put"] == pytest.approx(180.0 * 0.4)
    assert totals["evo_oi_call"] == pytest.approx(600.0)


#: Řady z #1602: propad a návrat k maximu, kmitání IBKR o 1 kontrakt, NULL
#: uprostřed seance a první výskyt kontraktu až v průběhu seance
VOLUME_SERIES: list[tuple[list[float | None], list[float]]] = [
    ([1000.0, 800.0, 760.0, 1000.0, 1010.0], [0.0, 0.0, 0.0, 0.0, 10.0]),
    ([862.0, 863.0, 862.0, 863.0, 864.0], [0.0, 1.0, 0.0, 0.0, 1.0]),
    ([100.0, None, 130.0], [0.0, 0.0, 30.0]),
    ([None, None, 500.0, 510.0], [0.0, 0.0, 0.0, 10.0]),
]


@pytest.mark.parametrize(("series", "expected"), VOLUME_SERIES)
def test_volume_increments_proti_prubeznemu_maximu(
    series: list[float | None], expected: list[float]
) -> None:
    """#1602: reference přírůstku je průběžné maximum seance, ne poslední hodnota."""
    from gexlens_api.main import volume_increments

    volume = pd.DataFrame(
        [series],
        index=pd.MultiIndex.from_tuples([(7600.0, "C")], names=["strike", "right"]),
        columns=[ts(m) for m in range(len(series))],
        dtype=float,
    )
    assert volume_increments(volume).iloc[0].tolist() == expected


@pytest.mark.parametrize(("series", "expected"), VOLUME_SERIES)
def test_daily_totals_kmitani_a_null(series: list[float | None], expected: list[float]) -> None:
    """Daily (#1602): kmitání, propad ani NULL se do Opt Vol a Δ Flow nezapočtou znovu."""
    from gexlens_api.main import daily_totals

    template = snapshot_rows(0)[0]
    rows = [
        replace(template, ts_min=ts(m), strike=7600.0, right="C", volume=v, delta=0.5)
        for m, v in enumerate(series)
    ]
    totals, _ = daily_totals(pd.DataFrame([r.__dict__ for r in rows]))
    assert totals["opt_vol_call"] == pytest.approx(sum(expected))
    assert totals["delta_flow_call"] == pytest.approx(sum(expected) * 0.5)
    assert totals["opt_vol_put"] == 0.0


def test_flow_opt_vol_proti_prubeznemu_maximu(settings: Settings) -> None:
    """`/flow` OptVol (#1602): tentýž vzorec jako Daily — kmitání a propad se
    nezapočtou znovu a NULL uprostřed seance nespolkne přírůstek za mezeru."""
    writer = SnapshotWriter(settings)
    template = snapshot_rows(0)[0]
    falling, null_gap = VOLUME_SERIES[0][0], VOLUME_SERIES[2][0]
    for minute, volume in enumerate(falling):
        rows = [replace(template, ts_min=ts(minute), strike=7600.0, right="C", volume=volume)]
        if minute < len(null_gap):
            rows.append(
                replace(
                    template, ts_min=ts(minute), strike=7610.0, right="P", volume=null_gap[minute]
                )
            )
        writer.write_minute("ES", "20260717", DAY, rows)

    payload = TestClient(create_app(settings)).get("/flow/ES", params={"date": DAY.isoformat()})
    opt_vol = [row["opt_vol"] for row in payload.json()["opt_vol"]]
    # Fixture 20260716 dává 120 v minutách 1 a 2; 20260717 jen +30 za NULL
    # v minutě 2 a +10 nad maximem v minutě 4
    assert opt_vol == pytest.approx([0.0, 120.0, 150.0, 0.0, 10.0])


def test_replay_bundle_daily_resolution(client: TestClient) -> None:
    """Daily pohled (#1206): jen poslední minuta + denní součty stejným vzorcem jako UI."""
    full = client.get(f"/replay/ES/20260716/{DAY.isoformat()}").json()
    payload = client.get(f"/replay/ES/20260716/{DAY.isoformat()}?resolution=daily").json()
    raw = read_arrow(base64.b64decode(payload["snapshots_arrow_base64"]))
    assert len(raw) == len(STRIKES) * 2  # jen poslední minuta
    assert len(payload["levels"]) == 1 and len(payload["bars"]) == 1
    daily = payload["daily"]
    assert daily["ts_min"].startswith("2026-07-16T15:02")
    # Přírůstky volume: per strike 10·(i+1) za minutu, 2 měřené přírůstky → Σ 120 na stranu
    assert daily["opt_vol_call"] == pytest.approx(120.0)
    assert daily["opt_vol_put"] == pytest.approx(120.0)
    assert daily["delta_flow_call"] == pytest.approx(120.0 * 0.5)
    assert daily["delta_flow_put"] == pytest.approx(120.0 * 0.4)
    assert daily["evo_oi_call"] == pytest.approx(600.0)
    assert daily["evo_oi_put"] == pytest.approx(750.0)
    assert daily["cum_delta"] == pytest.approx(150.0)
    assert daily["futures_cvd"] is None  # fixture bez tasty větve
    bars = full["bars"]
    assert daily["bar"]["open"] == bars[0]["open"] and daily["bar"]["close"] == bars[-1]["close"]
    assert daily["vol"] == pytest.approx(sum(bar["volume"] for bar in bars))
    # Plný balík se nemění
    assert "daily" not in full and len(full["bars"]) == MINUTES


def test_daily_futures_cvd_z_konce_obchodovani() -> None:
    """#1633: Daily CVD = tok seance (součet přírůstků) = úroveň z konce obchodování;
    nula v pauze ani restart enginu uprostřed seance (do #1603) ji neposunou."""
    from gexlens_api.main import daily_futures_cvd

    close = dt.datetime(2026, 7, 16, 21, 0, tzinfo=dt.UTC)  # 16:00 CDT
    minutes = (-3, -2, -1, 0, 20, 30, 59)
    flow = pd.DataFrame(
        {
            "ts_min": [close + dt.timedelta(minutes=m) for m in minutes],
            # Restart ve 20:58: kumulativ 4 340 → 0; minuta bez streameru NULL;
            # pauza po restartu v ní nese 0 / NULL
            "futures_cvd_delta": [12.0, 3.0, None, 20.0, 0.0, None, 0.0],
            "futures_cvd": [4340.0, 3.0, None, 23.0, 0.0, None, 0.0],
        }
    )
    assert daily_futures_cvd(flow) == pytest.approx(35.0)
    assert daily_futures_cvd(flow.assign(futures_cvd_delta=None)) is None
    assert daily_futures_cvd(pd.DataFrame()) is None


def test_daily_balik_nese_futures_cvd(settings: Settings) -> None:
    """#1633: `?resolution=daily` nese `daily.futures_cvd` z flow partice dne."""
    from gexlens_api import main as api_main

    api_main._DAILY_BUNDLE_CACHE.clear()  # uzavřený den z jiného testu by vrátila cache
    rows = [_Flow(ts(m), 50.0, 50.0 * (m + 1)) for m in range(MINUTES)]
    for row, delta in zip(rows, (12.0, None, 18.0), strict=True):
        row.futures_cvd_delta = delta
        row.futures_cvd = None if delta is None else 30.0
    SnapshotWriter(settings).write_flow("ES", DAY, rows)
    url = (
        f"/replay/ES/20260716/{DAY.isoformat()}?resolution=daily&v={api_main.DAILY_BUNDLE_VERSION}"
    )

    daily = TestClient(create_app(settings)).get(url).json()["daily"]

    assert daily["futures_cvd"] == pytest.approx(30.0)


def test_daily_and_flow_window_with_print_gap(settings: Settings) -> None:
    """Mezera trade větve = NULL minuta (ADR-0057 bod 3, #1588): Daily i okno /flow
    vrací 200 — CumΔ dne je poslední měřená úroveň, okno přes mezeru je null."""
    from gexlens_api import main as api_main

    api_main._DAILY_BUNDLE_CACHE.clear()  # uzavřený den z jiného testu by vrátila cache
    # Za minutou 2 (CumΔ 150): mezera uprostřed (3), měření (4) pokračuje od 150,
    # mezera na konci (5)
    SnapshotWriter(settings).write_flow(
        "ES",
        DAY,
        [_Flow(ts(3), None, None), _Flow(ts(4), 20.0, 170.0), _Flow(ts(5), None, None)],
    )
    client = TestClient(create_app(settings))
    url = (
        f"/replay/ES/20260716/{DAY.isoformat()}?resolution=daily&v={api_main.DAILY_BUNDLE_VERSION}"
    )
    for _ in range(2):  # druhé čtení jde z cache uzavřeného dne
        response = client.get(url)
        assert response.status_code == 200
        daily = response.json()["daily"]
        assert daily["cum_delta"] == pytest.approx(170.0)
        assert daily["cum_delta_gap_minutes"] == 2

    def window(start: int, end: int) -> float | None:
        params = {"date": DAY.isoformat(), "from": ts(start).isoformat(), "to": ts(end).isoformat()}
        response = client.get("/flow/ES", params=params)
        assert response.status_code == 200
        value: float | None = response.json()["window"]["cum_delta"]
        return value

    assert window(0, 2) == pytest.approx(100.0)  # bez mezery beze změny
    assert window(2, 4) is None  # mezera v minutě 3
    assert window(4, 5) is None  # mezera na konci okna
    # Hranice okna v mezeře: úroveň k minutě 3 je poslední měřená (150), ne 0
    assert window(3, 4) == pytest.approx(20.0)
    assert window(5, 5) == pytest.approx(0.0)  # prázdné okno


def test_replay_bundle_oiest(settings: Settings) -> None:
    """OI odhad z toku (#232): /replay nese řadu oiest + FA Dyn GEX profil."""
    from gexlens_engine.storage.parquet_store import GexProfileRow, OiEstRow

    writer = SnapshotWriter(settings)
    writer.write_oiest(
        "ES", "20260716", DAY, [OiEstRow(ts_min=ts(1), strike=7600.0, right="C", oi_est=140.0)]
    )
    writer.write_gexprofile(
        "ES",
        "20260716",
        DAY,
        [GexProfileRow(ts_min=ts(1), grid_start=7590.0, grid_step=5.0, values=[1.0, 2.0])],
        subdir="gexprofilefa",
    )
    client = TestClient(create_app(settings))

    payload = client.get(f"/replay/ES/20260716/{DAY.isoformat()}").json()
    assert payload["oiest"] == [
        {"ts_min": ts(1).isoformat(), "strike": 7600.0, "right": "C", "oi_est": 140.0}
    ]
    assert payload["gexprofilefa"][0]["values"] == [1.0, 2.0]


def test_replay_bundle_levelsband(settings: Settings, client: TestClient) -> None:
    """Obálka striků (#1940): /replay nese řadu levelsband; den bez ní má prázdný seznam."""
    from gexlens_engine.storage.parquet_store import LevelsBandRow

    assert client.get(f"/replay/ES/20260716/{DAY.isoformat()}").json()["levelsband"] == []
    SnapshotWriter(settings).write_levelsband(
        "ES", "20260716", DAY, [LevelsBandRow(ts_min=ts(1), band_lo=7215.0, band_hi=7615.0)]
    )
    payload = TestClient(create_app(settings)).get(f"/replay/ES/20260716/{DAY.isoformat()}").json()
    assert payload["levelsband"] == [
        {"ts_min": ts(1).isoformat(), "band_lo": 7215.0, "band_hi": 7615.0}
    ]


def test_replay_bundle_catchup(settings: Settings) -> None:
    """Catch-up minuty (#518, ADR-0024): /replay nese minutu prvního sweepu po startu."""
    from gexlens_engine.storage.parquet_store import CatchUpRow

    writer = SnapshotWriter(settings)
    writer.write_catch_up("ES", "20260716", DAY, [CatchUpRow(ts_min=ts(1))])
    client = TestClient(create_app(settings))

    payload = client.get(f"/replay/ES/20260716/{DAY.isoformat()}").json()
    assert [row["ts_min"] for row in payload["catchup"]] == [ts(1).isoformat()]


def test_replay_bundle_oi_prev(settings: Settings) -> None:
    """ΔOI vs. včera: /replay nese OI téže expirace z předchozího archivovaného dne."""
    from sqlalchemy import create_engine as sa_create_engine

    from gexlens_engine.storage.oi_archive import OIEodRepository, OIRecord

    oi_repo = OIEodRepository(sa_create_engine(settings.database_url))
    oi_repo.ensure_schema()
    previous_day = DAY - dt.timedelta(days=1)
    oi_repo.upsert_many(
        [
            OIRecord("ES", "20260716", 7600.0, "P", previous_day, 1234.0),
            OIRecord("ES", "20260716", 7600.0, "C", previous_day, 456.0),
        ]
    )
    client = TestClient(create_app(settings))

    payload = client.get(f"/replay/ES/20260716/{DAY.isoformat()}").json()
    assert payload["oi_prev_date"] == previous_day.isoformat()
    by_key = {(row["strike"], row["right"]): row["oi"] for row in payload["oi_prev"]}
    assert by_key[(7600.0, "P")] == 1234.0
    assert by_key[(7600.0, "C")] == 456.0


def test_fa_alpha_endpoint(settings: Settings) -> None:
    """Kalibrovaná FA α (#232 fáze 2): prázdný stav drží tvar, pak per-symbol záznam."""
    from sqlalchemy import create_engine as sa_create_engine

    from gexlens_engine.compute.facalibration import AlphaCalibrationPoint
    from gexlens_engine.storage.fa_calibration import FaAlphaRepository, fa_alpha_table

    client = TestClient(create_app(settings))
    assert client.get("/fa/alpha").json() == {"min_days": 5, "alphas": []}

    repo_engine = sa_create_engine(settings.database_url)
    repo = FaAlphaRepository(repo_engine)
    repo.ensure_schema()
    point = AlphaCalibrationPoint(samples=8, ratio_median=0.34, ratio_buy=0.4, ratio_sell=0.31)
    repo.record(
        "ES",
        DAY,
        "20260716",
        point,
        alpha_after=0.34,
        days=5,
        now=dt.datetime(2026, 8, 6, 12, 0, tzinfo=dt.UTC),
        source="midpoint",
    )

    payload = client.get("/fa/alpha").json()
    assert len(payload["alphas"]) == 1
    row = payload["alphas"][0]
    assert row["symbol"] == "ES"
    assert row["alpha"] == 0.34
    assert row["days"] == 5
    assert row["source"] == "midpoint"
    # Stav před #1460 nemá zdroj (NULL) — čte se jako midpoint (ADR-0057 bod 8, #1588)
    repo.record(
        "NQ",
        DAY,
        "20260716",
        point,
        alpha_after=0.3,
        days=2,
        now=dt.datetime(2026, 8, 6, 12, 0, tzinfo=dt.UTC),
        source="midpoint",
    )
    with repo_engine.begin() as conn:
        conn.execute(
            fa_alpha_table.update().where(fa_alpha_table.c.symbol == "NQ").values(source=None)
        )
    sources = {row["symbol"]: row["source"] for row in client.get("/fa/alpha").json()["alphas"]}
    assert sources == {"ES": "midpoint", "NQ": "midpoint"}


def test_profile_aggregate_sums_expiries(settings: Settings) -> None:
    """Σ profil: OI/volume se sčítají přes všechny expirace dne per strike a strana."""
    writer = SnapshotWriter(settings)
    writer.write_minute("ES", "20260717", DAY, snapshot_rows(0))  # druhá expirace, stejné hodnoty
    client = TestClient(create_app(settings))

    payload = client.get(f"/profile/ES/aggregate?date={DAY.isoformat()}").json()
    assert sorted(payload["expiries"]) == ["20260716", "20260717"]
    rows = {row["strike"]: row for row in payload["rows"]}
    # Fixture: strike 7590 (i=0) má call OI 100/expiraci; poslední minuta obou expirací
    # se liší (základní má 3 minuty, druhá 1) — OI je konstantní, volume z poslední minuty
    assert rows[7590.0]["callOi"] == 200.0  # 100 + 100 přes dvě expirace
    assert rows[7590.0]["putOi"] == 300.0  # 150 + 150
    # Volume: základní expirace poslední minuta (m=2): 10*3*1+5=35; druhá (m=0): 10*1*1+5=15
    assert rows[7590.0]["callVolume"] == 50.0


def test_setups_list_and_review(settings: Settings) -> None:
    """Setupy (ADR-0004): výpis historie a ruční hodnocení; predikce je jinak neměnná."""
    from sqlalchemy import create_engine as sa_create_engine

    from gexlens_engine.storage.setups_store import SetupsRepository

    repo = SetupsRepository(sa_create_engine(settings.database_url))
    repo.ensure_schema()
    setup_id = repo.create(
        symbol="ES",
        expiry="20260716",
        template="failed_break",
        direction="long",
        created_ts=dt.datetime.combine(DAY, dt.time(15, 0), tzinfo=dt.UTC),
        entry=7501.0,
        target=7515.0,
        stop=7472.0,
        confidence=55,
        reason="Neúspěšný průraz 7500 dolů a reclaim — spring.",
        context={"level": 7500.0},
    )
    client = TestClient(create_app(settings))

    payload = client.get(f"/setups/ES?date={DAY.isoformat()}").json()
    assert len(payload["setups"]) == 1
    row = payload["setups"][0]
    assert row["id"] == setup_id
    assert row["template"] == "failed_break"
    assert row["status"] == "active"
    assert row["after_settle"] is False  # vznik 15:00 UTC < settle 20:00 UTC (#1324)
    assert row["excluded"] is None  # bez značky vyřazení (#1346)
    assert client.get("/setups/ES?status=closed_target").json()["setups"] == []
    assert client.get("/setups/NQ").json()["setups"] == []

    assert (
        client.patch(
            f"/setups/ES/{setup_id}/review", json={"rating": 1, "note": "vyšlo dle predikce"}
        ).status_code
        == 200
    )
    reviewed = client.get("/setups/ES").json()["setups"][0]
    assert reviewed["user_rating"] == 1
    assert reviewed["user_note"] == "vyšlo dle predikce"

    assert client.patch("/setups/ES/99999/review", json={"rating": 1}).status_code == 404
    assert client.patch(f"/setups/ES/{setup_id}/review", json={"rating": 5}).status_code == 422


def test_setups_summary_z_cele_historie(settings: Settings) -> None:
    """#1319: souhrn počítá server nad VŠEMI setupy, stránka tabulky nese total_count."""
    from sqlalchemy import create_engine as sa_create_engine

    from gexlens_engine.compute.setups import SETUP_MECHANICS_VERSION
    from gexlens_engine.storage.setups_store import SetupsRepository

    repo = SetupsRepository(sa_create_engine(settings.database_url))
    repo.ensure_schema()
    start = dt.datetime.combine(DAY, dt.time(14, 0), tzinfo=dt.UTC)
    for i in range(210):
        tradeable = i % 2 == 0
        risk = {
            "tradeable": tradeable,
            "contracts": 1,
            "max_loss_usd": 250.0,
            "fee_usd": 10.0,
            "trade_block": None if tradeable else "gate",
        }
        setup_id = repo.create(
            symbol="ES",
            expiry="20260716",
            template="failed_break",
            direction="long",
            created_ts=start + dt.timedelta(minutes=i),
            entry=7500.0,
            target=7510.0,
            stop=7495.0,  # 5 b × 50 $ = 250 $ na 1 kontrakt
            confidence=50,
            reason="test",
            context=risk,
        )
        repo.close(
            setup_id,
            status="closed_stop",
            closed_ts=start + dt.timedelta(minutes=i + 1),
            outcome_r=-1.0,
            mfe=0.0,
            mae=5.0,
        )
    client = TestClient(create_app(settings))

    page = client.get("/setups/ES").json()
    assert len(page["setups"]) == 200
    assert page["total_count"] == 210

    summary = client.get("/setups/summary?symbols=ES").json()
    assert summary["symbols"] == ["ES"]
    assert summary["mechanics_version"] == SETUP_MECHANICS_VERSION
    assert summary["after_settle_count"] == 0  # vznik po settle (#1324) žádný
    assert summary["excluded_count"] == 0  # značka vyřazení (#1346) žádná
    assert summary["all"]["closed"] == 210  # ne 200 ze stránky
    assert summary["all"]["sum_r"] == -210.0
    assert summary["all"]["gross_usd"] == -210 * 250.0
    # Default poplatek parametrů pro ES: reálně 2 × 2,24 $, bez × 10 (#1402)
    assert summary["all"]["fees_usd"] == pytest.approx(210 * 4.48)
    assert summary["fee_per_micro_contract_usd"] == 1.22
    assert summary["tradeable"]["closed"] == 105
    assert summary["shadow_reasons"] == {"gate": 105}
    assert summary["account"]["trades"] == 105
    assert summary["account"]["net_usd"] == -105 * 260.0
    assert summary["performance"]["daily"][0]["trades"] == 210
    assert summary["performance"]["simulation"] is None
    simulated = client.get(
        "/setups/summary?symbols=ES,NQ&sim_account_usd=5000&sim_risk_pct=1"
    ).json()
    assert simulated["symbols"] == ["ES", "NQ"]
    assert simulated["performance"]["simulation"]["traded"] == 210
    assert client.get("/setups/summary?symbols=%20,").status_code == 422


def test_status_store(client: TestClient) -> None:
    assert client.get("/status").json()["engine"] == "offline"
    client.app.state.status_store.update(engine="online", greeks_complete=350, greeks_total=360)  # type: ignore[attr-defined]
    payload = client.get("/status").json()
    assert payload["engine"] == "online"
    assert payload["greeks_complete"] == 350
    assert payload["updated_at"] is not None


def test_heatmap_180x1440_under_300ms(tmp_path: Path) -> None:
    """AC: heatmap odpověď pro 180 strikes × 1440 minut < 300 ms.

    Měří se MINIMUM z několika volání, ne jedno (#955). Jednorázové měření
    kolísalo kolem prahu (ustálený stav 0,21–0,24 s, ojedinělý výskyt 0,310 s),
    takže test padal nahodile a přestalo se mu věřit. Minimum je standardní
    odhad pro časování pod šumem: odfiltruje plánovač OS a zbytky líné
    inicializace, ale skutečné zpomalení kódu neschová — to spadne ve všech
    vzorcích. Do #955 byl test navíc v CI přeskakovaný, takže nehlídal nic.
    """
    settings = Settings(data_dir=tmp_path)
    strikes = [7000.0 + 5 * i for i in range(180)]
    minutes = pd.date_range("2026-07-16 00:00", periods=1440, freq="min", tz="UTC")
    frame = pd.DataFrame(
        {
            "ts_min": [m for m in minutes for _ in strikes for _ in range(2)],
            "strike": [s for _ in minutes for s in strikes for _ in range(2)],
            "right": ["C", "P"] * (len(minutes) * len(strikes)),
            "bid": 10.0,
            "ask": 10.5,
            "last": 10.25,
            "volume": 100.0,
            "iv": 0.15,
            "delta": 0.5,
            "gamma": 0.01,
            "theta": -0.5,
            "vega": 1.2,
            "oi": 1000.0,
            "stale_age": 0.0,
        }
    )
    partition = settings.snapshots_dir / "ES" / "20260716"
    partition.mkdir(parents=True)
    frame.to_parquet(partition / "2026-07-16.parquet")

    client = TestClient(create_app(settings))
    params = {"date": "2026-07-16", "mode": "oi_signed_all", "scale": "sqrt"}
    # Zahřátí MĚŘENOU větví — původní zahřátí jelo s výchozími parametry, takže
    # se líná inicializace `oi_signed_all`/`sqrt` propsala do měřeného volání
    client.get("/snapshots/ES/20260716", params=params)

    elapsed = []
    for _ in range(3):
        start = time.perf_counter()
        response = client.get("/snapshots/ES/20260716", params=params)
        elapsed.append(time.perf_counter() - start)
        assert response.status_code == 200

    best = min(elapsed)
    vzorky = ", ".join(f"{value:.3f}" for value in elapsed)
    assert best < 0.3, f"heatmap odpověď trvala nejméně {best:.3f}s (vzorky: {vzorky})"


def test_chain_endpoint_last_minute_with_delta_oi(settings: Settings) -> None:
    """#202: řetěz z poslední minuty, strany C/P per strike, ΔOI vs. archiv."""
    from sqlalchemy import create_engine

    from gexlens_engine.storage.oi_archive import OIEodRepository, OIRecord

    repo = OIEodRepository(create_engine(settings.database_url))
    repo.ensure_schema()
    previous = DAY - dt.timedelta(days=1)
    repo.upsert_many(
        [OIRecord("ES", "20260716", strike, "C", previous, 80.0) for strike in STRIKES]
    )
    client = TestClient(create_app(settings))

    payload = client.get(f"/chain/ES/20260716?date={DAY.isoformat()}").json()

    assert payload["ts"] == ts(MINUTES - 1).isoformat()
    rows = payload["rows"]
    assert [row["strike"] for row in rows] == sorted(STRIKES)
    first = rows[0]
    assert first["call"]["bid"] == 10.0 and first["put"]["ask"] == 10.5
    assert first["call"]["delta"] == 0.5 and first["put"]["delta"] == -0.4
    assert first["call"]["oi"] == 100.0  # z fixture: 100·(i+1)
    assert first["call"]["oi_change"] == 20.0  # 100 − 80 z archivu
    assert first["put"]["oi_change"] is None  # put v archivu není
    assert first["call"]["stale"] is False


def test_chain_endpoint_missing_day_404(client: TestClient) -> None:
    response = client.get("/chain/ES/20260716?date=2026-07-01")
    assert response.status_code == 404


def test_replay_transport_f32_and_gzip(client: TestClient) -> None:
    """#247: snapshot matice jde po drátě jako float32, odpovědi se gzipují."""
    import pyarrow as pyarrow_types

    payload = client.get(f"/replay/ES/20260716/{DAY.isoformat()}").json()
    frame = read_arrow(base64.b64decode(payload["snapshots_arrow_base64"]))
    # Hodnoty sedí (f32 stačí na tick 0,25 exaktně)…
    assert float(frame[frame["right"] == "C"]["bid"].iloc[0]) == 10.0
    # …a typ na drátě je float32 (poloviční přenos)
    table = pyarrow.ipc.open_stream(
        io.BytesIO(base64.b64decode(payload["snapshots_arrow_base64"]))
    ).read_all()
    assert table.schema.field("bid").type == pyarrow_types.float32()
    assert table.schema.field("oi").type == pyarrow_types.float32()

    # GZip middleware: velká odpověď s Accept-Encoding chodí komprimovaná
    response = client.get(
        f"/replay/ES/20260716/{DAY.isoformat()}", headers={"accept-encoding": "gzip"}
    )
    assert response.headers.get("content-encoding") == "gzip"


def test_gammacliff_endpoint(settings: Settings) -> None:
    """#576: /gammacliff vrací živý podíl (z levels) + historii (tabulka může chybět)."""
    from gexlens_engine.storage.parquet_store import LevelsRow

    writer = SnapshotWriter(settings)
    today = dt.datetime.now(dt.UTC)
    from gexlens_engine.compute.settle import trading_session_date

    session = trading_session_date(today)
    key = session.strftime("%Y%m%d")
    next_key = (session + dt.timedelta(days=1)).strftime("%Y%m%d")

    def row(gex: float) -> LevelsRow:
        return LevelsRow(today - dt.timedelta(minutes=5), 7600.0, 7650.0, 7550.0, 7590.0, gex)

    writer.write_levels("ES", key, session, [row(-600.0)])
    writer.write_levels("ES", next_key, session, [row(400.0)])
    client = TestClient(create_app(settings))

    payload = client.get("/gammacliff/ES").json()
    assert payload["today"] is not None
    assert payload["today"]["cliff_share"] == pytest.approx(0.6)
    assert payload["rows"] == []  # engine tabulku ještě nezaložil — tvar drží

    # Historie nese i osu 2 fáze 2 — podíl minut mimo tlumící zónu (#1115)
    from sqlalchemy import create_engine as sa_create_engine

    from gexlens_engine.compute.gammacliff import CliffRecord
    from gexlens_engine.storage.gammacliff_store import GammaCliffRepository

    repo = GammaCliffRepository(sa_create_engine(settings.database_url))
    repo.ensure_schema()
    previous = session - dt.timedelta(days=7)
    repo.upsert(CliffRecord(previous, "ES", 1000.0, 600.0, 0.6, False, None, None, None), today)
    repo.update_next_metrics(
        previous, "ES", next_range_atr=1.4, next_setups=None, next_outside_share=0.25
    )
    rows = client.get("/gammacliff/ES").json()["rows"]
    assert rows[0]["session_date"] == previous.isoformat()
    assert rows[0]["next_range_atr"] == pytest.approx(1.4)
    assert rows[0]["next_outside_share"] == pytest.approx(0.25)


def test_gexforward_endpoint(settings: Settings) -> None:
    """Forward GEX (#519): bloky per den z partice; NaN dropped_share → None."""
    writer = SnapshotWriter(settings)
    computed = dt.datetime(2026, 7, 16, 12, 0, tzinfo=dt.UTC)
    writer.write_gexforward(
        "ES",
        DAY,
        [
            {
                "day": "2026-07-16",
                "grid_start": 7400.0,
                "grid_step": 50.0,
                "values": [1.0, 2.0, 3.0],
                "dropped_expiries": [],
                "dropped_share": float("nan"),
                "iv_fallback_share": 0.1,
                "computed_ts": computed,
            },
            {
                "day": "2026-07-17",
                "grid_start": 7400.0,
                "grid_step": 50.0,
                "values": [0.5, 1.0, 1.5],
                "dropped_expiries": ["20260716"],
                "dropped_share": 0.38,
                "iv_fallback_share": 0.1,
                "computed_ts": computed,
            },
        ],
    )
    client = TestClient(create_app(settings))
    payload = client.get("/gexforward/ES", params={"date": DAY.isoformat()}).json()
    assert payload["symbol"] == "ES"
    days = payload["days"]
    assert [d["day"] for d in days] == ["2026-07-16", "2026-07-17"]
    assert days[0]["dropped_share"] is None
    assert days[1]["dropped_share"] == 0.38
    assert days[1]["dropped_expiries"] == ["20260716"]
    assert days[1]["values"] == [0.5, 1.0, 1.5]
    # Den bez partice = prázdné days, ne chyba
    empty = client.get("/gexforward/ES", params={"date": "2020-01-01"}).json()
    assert empty["days"] == []


def test_journal_crud_a_validace(client: TestClient) -> None:
    """Deník (#673 fáze A): CRUD, filtry, zákaz ručního typu obchod."""
    entry = {
        "ts_ref": "2026-07-16T14:30:00Z",
        "symbol": "ES",
        "entry_type": "pozorovani",
        "text": "Cena respektuje flip, odrazy drží.",
        "tags": ["flip", "fade"],
    }
    created = client.post("/journal", json=entry)
    assert created.status_code == 201
    entry_id = created.json()["id"]

    listed = client.get("/journal", params={"symbol": "ES", "date": "2026-07-16"}).json()
    assert [e["id"] for e in listed["journal"]] == [entry_id]
    assert listed["journal"][0]["tags"] == ["flip", "fade"]
    # Jiný den = prázdno
    assert client.get("/journal", params={"date": "2026-07-17"}).json()["journal"] == []

    patched = client.patch(f"/journal/{entry_id}", json={"text": "Upřesnění: drží jen do 16:00."})
    assert patched.status_code == 200
    assert patched.json()["updated_ts"] is not None

    # Typ obchod je od #709 povolený, ale bez objektu trade nedává smysl
    assert client.post("/journal", json={**entry, "entry_type": "obchod"}).status_code == 422
    assert client.post("/journal", json={**entry, "entry_type": "blbost"}).status_code == 422
    # Symbol validace (stejné pravidlo jako persist reviver #554)
    assert client.post("/journal", json={**entry, "symbol": "../x"}).status_code == 422

    assert client.delete(f"/journal/{entry_id}").status_code == 204
    assert client.get("/journal").json()["journal"] == []


def test_journal_profil_a_obchod(client: TestClient) -> None:
    """Profil SMB/Futures a strukturovaný obchod (#709)."""
    base = {
        "ts_ref": "2026-07-16T14:30:00Z",
        "symbol": "ES",
        "text": "Fade do call wall, plán 3 body risk.",
    }

    # Profil se předvyplní podle symbolu: ES → futures, akcie → smb
    es = client.post("/journal", json={**base, "entry_type": "pozorovani"}).json()
    assert es["profile"] == "futures"
    aapl = client.post(
        "/journal", json={**base, "symbol": "AAPL", "entry_type": "pozorovani"}
    ).json()
    assert aapl["profile"] == "smb"
    # Výslovná volba přebíjí odvození
    forced = client.post(
        "/journal", json={**base, "entry_type": "pozorovani", "profile": "smb"}
    ).json()
    assert forced["profile"] == "smb"
    assert (
        client.post(
            "/journal", json={**base, "entry_type": "pozorovani", "profile": "nesmysl"}
        ).status_code
        == 422
    )

    trade = {
        "direction": "short",
        "planned_entry": 6810.0,
        "planned_stop": 6813.0,
        "planned_target": 6798.0,
        "setup_key": "wall_bounce",  # povinné od #710
        "setup_grade": "A",
        "execution_grade": "B",
        "mistake_tags": ["late_exit"],
        "emotion": 3,
    }
    created = client.post("/journal", json={**base, "entry_type": "obchod", "trade": trade})
    assert created.status_code == 201
    body = created.json()
    trade_id = body["id"]
    assert body["trade"]["direction"] == "short"
    assert body["trade"]["setup_grade"] == "A"
    assert body["trade"]["mistake_tags"] == ["late_exit"]
    # Odvozené hodnoty se neukládají — R:R si spočítá čtenář
    assert "planned_rr" not in body["trade"]

    # Číselníky se drží na serveru; volný text chyby by znemožnil Σ P/L per tag
    assert (
        client.post(
            "/journal",
            json={**base, "entry_type": "obchod", "trade": {**trade, "mistake_tags": ["vymysl"]}},
        ).status_code
        == 422
    )
    assert (
        client.post(
            "/journal",
            json={**base, "entry_type": "obchod", "trade": {**trade, "direction": "sideways"}},
        ).status_code
        == 422
    )
    assert (
        client.post(
            "/journal",
            json={**base, "entry_type": "obchod", "trade": {**trade, "setup_grade": "F"}},
        ).status_code
        == 422
    )
    # Obchod patří jen k typu obchod
    assert (
        client.post(
            "/journal", json={**base, "entry_type": "pozorovani", "trade": trade}
        ).status_code
        == 422
    )

    # Doplnění exekuce po výstupu
    patched = client.patch(
        f"/journal/{trade_id}",
        json={"trade": {**trade, "actual_entry": 6809.5, "actual_exit": 6799.0}},
    )
    assert patched.status_code == 200
    assert patched.json()["trade"]["actual_exit"] == 6799.0

    # Filtr profilu
    futures = client.get("/journal", params={"profile": "futures"}).json()["journal"]
    assert all(e["profile"] == "futures" for e in futures)
    assert trade_id in [e["id"] for e in futures]
    assert client.get("/journal", params={"profile": "nesmysl"}).status_code == 422

    meta = client.get("/journal/meta").json()
    assert "futures" in meta["profiles"]
    assert "late_exit" in meta["mistake_tags"]
    assert set(meta["symbols"]) >= {"AAPL", "ES"}

    # Smazání záznamu odstraní i navázaný obchod
    assert client.delete(f"/journal/{trade_id}").status_code == 204
    assert trade_id not in [e["id"] for e in client.get("/journal").json()["journal"]]


def test_journal_neexistujici_id_vraci_404(client: TestClient) -> None:
    """PATCH/DELETE nad chybějícím id vracely 500 (#707) — sousední routy 404."""
    assert client.patch("/journal/424242", json={"text": "nic"}).status_code == 404
    assert client.delete("/journal/424242").status_code == 404


def test_journal_kontext_a_failure_mode(client: TestClient) -> None:
    """Snímek kontextu k ts_ref a taxonomie selhání teze (#711)."""
    context = {
        "version": 1,
        "ts_ref": "2026-07-16T14:30:00+00:00",
        "symbol": "ES",
        "expiry": "20260716",
        "regime": "negativní gamma (pohyb se zesiluje), cena nad flipem",
        "flip": 6805.0,
        "spot": 6810.0,
        "dist_to_flip": 5.0,
        # Chybějící zdroj zůstává null — nikdy se nedosazuje nula
        "cliff_share": None,
        "tendency_band": None,
    }
    created = client.post(
        "/journal",
        json={
            "ts_ref": "2026-07-16T14:30:00Z",
            "symbol": "ES",
            "entry_type": "pozorovani",
            "text": "Nad flipem, brzdy pryč.",
            "context": context,
        },
    )
    assert created.status_code == 201
    entry_id = created.json()["id"]
    # Snímek se ukládá jako HODNOTA — server ho nepřepočítává
    assert created.json()["context"] == context
    assert client.get("/journal").json()["journal"][0]["context"]["flip"] == 6805.0

    # Záznam bez kontextu je platný (starší data, výpadek zdrojů)
    plain = client.post(
        "/journal",
        json={
            "ts_ref": "2026-07-16T15:00:00Z",
            "symbol": "ES",
            "entry_type": "pozorovani",
            "text": "Bez kontextu.",
        },
    )
    assert plain.status_code == 201
    assert plain.json()["context"] is None

    client.delete(f"/journal/{entry_id}")

    base = {
        "ts_ref": "2026-07-16T14:30:00Z",
        "symbol": "ES",
        "entry_type": "obchod",
        "text": "Nevyšlo.",
    }
    trade = {"direction": "short", "setup_key": "wall_bounce", "net_pnl": -120.0}
    ok = client.post("/journal", json={**base, "trade": {**trade, "failure_mode": "map_moved"}})
    assert ok.status_code == 201
    assert ok.json()["trade"]["failure_mode"] == "map_moved"
    assert (
        client.post(
            "/journal", json={**base, "trade": {**trade, "failure_mode": "smula"}}
        ).status_code
        == 422
    )


def test_journal_denni_ritual(client: TestClient) -> None:
    """Ranní plán a Daily Report Card (#712)."""
    plan = {
        "plan": {
            "scenarios": [{"condition": "nad flipem", "action": "long k call wall"}],
            "process_goal": "max 3 obchody",
            "mental_state": 4,
            "locked_ts": "2026-07-16T12:00:00+00:00",
            "prev_goal": "držet stop",
        }
    }
    created = client.post(
        "/journal",
        json={
            "ts_ref": "2026-07-16T12:00:00Z",
            "symbol": "ES",
            "entry_type": "retro_dne",
            "text": "Plán dne.",
            "tags": ["plan"],
            "daily": plan,
        },
    )
    assert created.status_code == 201
    assert created.json()["daily"]["plan"]["process_goal"] == "max 3 obchody"

    review = {
        "review": {
            "segments": [{"key": "open30", "grade": "B", "note": "nečekal jsem"}],
            "lesson": "čekat na potvrzení",
            "tomorrow_goal": "držet stop",
            "plan_entry_id": created.json()["id"],
        }
    }
    done = client.post(
        "/journal",
        json={
            "ts_ref": "2026-07-16T20:00:00Z",
            "symbol": "ES",
            "entry_type": "retro_dne",
            "text": "Vyhodnocení.",
            "tags": ["vyhodnoceni"],
            "daily": review,
        },
    )
    assert done.status_code == 201
    assert done.json()["daily"]["review"]["segments"][0]["grade"] == "B"

    # Známka je z A–F (proces), ne libovolný text
    bad = {"review": {"segments": [{"key": "open30", "grade": "Z"}]}}
    assert (
        client.post(
            "/journal",
            json={
                "ts_ref": "2026-07-16T20:00:00Z",
                "symbol": "ES",
                "entry_type": "retro_dne",
                "text": "x",
                "daily": bad,
            },
        ).status_code
        == 422
    )
    # Rituál patří jen k retro_dne
    assert (
        client.post(
            "/journal",
            json={
                "ts_ref": "2026-07-16T20:00:00Z",
                "symbol": "ES",
                "entry_type": "pozorovani",
                "text": "x",
                "daily": plan,
            },
        ).status_code
        == 422
    )


def test_journal_promeskane_a_fulltext(client: TestClient) -> None:
    """Promeškaný setup a hledání v textu (#715)."""
    base = {"ts_ref": "2026-07-16T14:30:00Z", "symbol": "ES"}

    missed = client.post(
        "/journal",
        json={
            **base,
            "entry_type": "promeskane",
            "text": "Odraz od zdi jsem viděl, ale nevzal.",
            "missed_reason": "nedovera",
            "setup_id": 42,
        },
    )
    assert missed.status_code == 201
    assert missed.json()["missed_reason"] == "nedovera"
    # Vazba na detekovaný setup jde uložit i u promeškaného
    assert missed.json()["setup_id"] == 42

    # Bez důvodu se z promeškaného setupu nedá poučit
    assert (
        client.post("/journal", json={**base, "entry_type": "promeskane", "text": "x"}).status_code
        == 422
    )
    assert (
        client.post(
            "/journal",
            json={**base, "entry_type": "promeskane", "text": "x", "missed_reason": "protoze"},
        ).status_code
        == 422
    )
    # Důvod patří jen k promeškanému
    assert (
        client.post(
            "/journal",
            json={**base, "entry_type": "pozorovani", "text": "x", "missed_reason": "nedovera"},
        ).status_code
        == 422
    )

    client.post(
        "/journal",
        json={**base, "entry_type": "pozorovani", "text": "Flip drží, cena se odráží."},
    )
    # Timeline je po půl roce bez hledání nepoužitelná
    found = client.get("/journal", params={"q": "zdi"}).json()["journal"]
    assert [entry["entry_type"] for entry in found] == ["promeskane"]
    assert client.get("/journal", params={"q": "flip"}).json()["journal"] != []
    assert client.get("/journal", params={"q": "nikde-neni"}).json()["journal"] == []

    meta = client.get("/journal/meta").json()
    assert "nedovera" in meta["missed_reasons"]
    assert "promeskane" in meta["types"]


def test_playbook_setupu(client: TestClient) -> None:
    """PlayBook (#710): výchozí sada, CRUD, vyřazení místo mazání."""
    listed = client.get("/playbook").json()["playbook"]
    keys = {item["key"] for item in listed}
    # Prázdný playbook by znamenal, že obchod nejde uložit (setup je povinný)
    assert "wall_bounce" in keys
    assert all(item["active"] for item in listed)
    # Klíče se kryjí se šablonami detektoru, ať jde srovnat nabídnuté vs. vzaté
    assert {"failed_break", "max_pain_pin", "gamma_momentum"} <= keys

    created = client.post(
        "/playbook",
        json={
            "key": "vwap_reclaim",
            "name": "Návrat nad VWAP",
            "profile": "futures",
            "thesis": "Znovudobytí VWAP obrací intradenní bias.",
        },
    )
    assert created.status_code == 201
    item_id = created.json()["id"]
    # Klíč je unikátní
    assert (
        client.post("/playbook", json={"key": "vwap_reclaim", "name": "Duplicita"}).status_code
        == 409
    )
    assert client.post("/playbook", json={"key": "Velké Písmeno", "name": "x"}).status_code == 422
    assert (
        client.post("/playbook", json={"key": "ok_key", "name": "x", "profile": "nic"}).status_code
        == 422
    )

    patched = client.patch(f"/playbook/{item_id}", json={"name": "VWAP reclaim"})
    assert patched.status_code == 200
    assert patched.json()["name"] == "VWAP reclaim"
    assert client.patch("/playbook/424242", json={"name": "x"}).status_code == 404

    # Vyřazení = active=false, ne DELETE — historické záznamy na setup odkazují
    assert client.patch(f"/playbook/{item_id}", json={"active": False}).status_code == 200
    active_keys = {item["key"] for item in client.get("/playbook").json()["playbook"]}
    assert "vwap_reclaim" not in active_keys
    all_keys = {
        item["key"]
        for item in client.get("/playbook", params={"include_inactive": True}).json()["playbook"]
    }
    assert "vwap_reclaim" in all_keys


def test_obchod_vyzaduje_setup_z_playbooku(client: TestClient) -> None:
    """Bez pojmenovaného setupu není co agregovat (#710)."""
    base = {
        "ts_ref": "2026-07-16T14:30:00Z",
        "symbol": "ES",
        "entry_type": "obchod",
        "text": "Fade zdi.",
    }
    trade = {"direction": "short", "planned_entry": 6810.0, "planned_stop": 6813.0}

    assert client.post("/journal", json={**base, "trade": trade}).status_code == 422
    assert (
        client.post(
            "/journal", json={**base, "trade": {**trade, "setup_key": "vymyslene"}}
        ).status_code
        == 422
    )
    ok = client.post("/journal", json={**base, "trade": {**trade, "setup_key": "wall_bounce"}})
    assert ok.status_code == 201
    assert ok.json()["trade"]["setup_key"] == "wall_bounce"

    # Vyřazený setup se k novému obchodu už použít nedá
    items = client.get("/playbook").json()["playbook"]
    wall = next(item for item in items if item["key"] == "wall_bounce")
    client.patch(f"/playbook/{wall['id']}", json={"active": False})
    assert (
        client.post(
            "/journal", json={**base, "trade": {**trade, "setup_key": "wall_bounce"}}
        ).status_code
        == 422
    )


def test_bars_endpoint(client: TestClient) -> None:
    """Lehké OHLCV bary (#674/#678): JSON alternativa k /replay jen pro cenu."""
    payload = client.get(f"/bars/ES?date={DAY.isoformat()}").json()
    assert payload["symbol"] == "ES"
    assert len(payload["bars"]) == MINUTES
    first = payload["bars"][0]
    assert {"ts_min", "open", "high", "low", "close", "volume"} <= set(first)
    assert client.get("/bars/NEZNAMY?date=2026-07-16").status_code == 404


def test_oidelta_endpoint(settings: Settings) -> None:
    """ΔOI přes noc (#674): souhrn posledních dvou archivovaných dnů expirace."""
    from sqlalchemy import create_engine as sa_create_engine

    from gexlens_engine.storage.oi_archive import OIEodRepository, OIRecord

    oi_repo = OIEodRepository(sa_create_engine(settings.database_url))
    oi_repo.ensure_schema()
    previous_day = DAY - dt.timedelta(days=1)
    oi_repo.upsert_many(
        [
            OIRecord("ES", "20260716", 7600.0, "C", previous_day, 100.0),
            OIRecord("ES", "20260716", 7600.0, "P", previous_day, 200.0),
            OIRecord("ES", "20260716", 7600.0, "C", DAY, 150.0),
            OIRecord("ES", "20260716", 7600.0, "P", DAY, 180.0),
            OIRecord("ES", "20260716", 7650.0, "C", DAY, 40.0),  # nový strike bez včerejška
        ]
    )
    client = TestClient(create_app(settings))

    payload = client.get("/oidelta/ES/20260716").json()
    assert payload["days"] == {
        "current": DAY.isoformat(),
        "previous": previous_day.isoformat(),
    }
    assert payload["call_total"] == 190.0  # součet celého dnešního archivu vč. nového striku
    assert payload["put_total"] == 180.0
    # Strike bez včerejšího archivu je neměřený, ne „+40 nového OI" (#1309):
    # obálka se mezi dny liší (sekundární 160 striků, aktivní ~560)
    assert payload["call_delta"] == 50.0
    assert payload["put_delta"] == -20.0
    movers = payload["movers"]
    assert movers[0]["strike"] == 7600.0 and movers[0]["right"] == "C"  # |Δ| 50 největší
    assert all(row["strike"] != 7650.0 for row in movers)

    # Bez archivu drží tvar (days: None) — briefing sekci skryje
    empty = client.get("/oidelta/ES/20991231").json()
    assert empty["days"] is None


def test_oidelta_pondeli_proti_patku(settings: Settings) -> None:
    """#1309: OI archiv má klíče podle UTC dne včetně víkendu. Neděle po otevření
    Globexu nese už pondělní čísla, takže pondělí proti neděli dávalo ΔOI = 0
    (21. 9. 2026 u většiny expirací). Základ je poslední OBCHODNÍ den — pátek."""
    from sqlalchemy import create_engine as sa_create_engine

    from gexlens_engine.storage.oi_archive import OIEodRepository, OIRecord

    oi_repo = OIEodRepository(sa_create_engine(settings.database_url))
    oi_repo.ensure_schema()
    friday, saturday = dt.date(2026, 9, 18), dt.date(2026, 9, 19)
    sunday, monday = dt.date(2026, 9, 20), dt.date(2026, 9, 21)
    exp = "20260925"
    oi_repo.upsert_many(
        [
            # Pátek a sobota (kopie pátku, pořízená po uzávěrce)
            *(OIRecord("ES", exp, 6700.0, "P", day, 100.0) for day in (friday, saturday)),
            *(OIRecord("ES", exp, 6700.0, "C", day, 100.0) for day in (friday, saturday)),
            # Neděle po otevření Globexu = už pondělní čísla
            OIRecord("ES", exp, 6700.0, "P", sunday, 160.0),
            OIRecord("ES", exp, 6700.0, "C", sunday, 90.0),
            OIRecord("ES", exp, 6700.0, "P", monday, 160.0),
            OIRecord("ES", exp, 6700.0, "C", monday, 90.0),
            OIRecord("ES", exp, 6750.0, "C", monday, 30.0),  # mimo páteční obálku
        ]
    )
    client = TestClient(create_app(settings))

    payload = client.get(f"/oidelta/ES/{exp}").json()
    assert payload["days"] == {"current": monday.isoformat(), "previous": friday.isoformat()}
    assert payload["put_delta"] == 60.0 and payload["call_delta"] == -10.0
    assert payload["call_total"] == 120.0 and payload["put_total"] == 160.0
    assert [(row["strike"], row["right"]) for row in payload["movers"]] == [
        (6700.0, "P"),
        (6700.0, "C"),
    ]


def test_profile_window_full_day_equals_daily_cumulative(client: TestClient) -> None:
    """AC #483: okno přes celý den == denní kumulativ (baseline před prvním snapshotem = 0)."""
    window = client.get(
        "/profile/ES/20260716",
        params={
            "date": DAY.isoformat(),
            "from": (ts(0) - dt.timedelta(minutes=5)).isoformat(),
            "to": ts(MINUTES - 1).isoformat(),
            "variant": "vol",
        },
    ).json()
    point = client.get(
        "/profile/ES/20260716",
        params={"date": DAY.isoformat(), "ts": ts(MINUTES - 1).isoformat(), "variant": "vol"},
    ).json()
    assert window["profile"] == point["profile"]
    assert window["oi_static"] is True
    assert window["from_ts"] is None  # nic před from → od začátku seance
    assert window["to_ts"] == ts(MINUTES - 1).isoformat()
    assert window["stale_count"] == 0


def test_profile_window_zero_length_is_zero(client: TestClient) -> None:
    """AC #483: okno nulové délky == nulové volume složky (OI zůstává statické)."""
    payload = client.get(
        "/profile/ES/20260716",
        params={
            "date": DAY.isoformat(),
            "from": ts(1).isoformat(),
            "to": ts(1).isoformat(),
            "variant": "vol",
        },
    ).json()
    for row in payload["profile"]:
        assert row["call_vol_component"] == 0.0
        assert row["put_vol_component"] == 0.0
        assert row["call_volume"] == 0.0
    # OI je statické k t2, ne nulové
    assert payload["profile"][0]["call_oi"] == 100.0


def test_profile_window_diff_values(client: TestClient) -> None:
    """Okno (t0, t2]: volume = kumulativ(t2) − kumulativ(t0) per strike a strana."""
    payload = client.get(
        "/profile/ES/20260716",
        params={
            "date": DAY.isoformat(),
            "from": ts(0).isoformat(),
            "to": ts(2).isoformat(),
            "variant": "vol",
        },
    ).json()
    row = next(r for r in payload["profile"] if r["strike"] == 7590.0)
    # vol okna = 10·(3−1)·1 = 20 na obou stranách (+5 za C se odečte)
    assert row["call_volume"] == pytest.approx(20.0)
    assert row["put_volume"] == pytest.approx(20.0)
    assert row["call_vol_component"] == pytest.approx(20.0 * 0.5)
    assert row["net"] == pytest.approx(10.0 - 8.0)
    assert payload["from_ts"] == ts(0).isoformat()


@pytest.mark.parametrize(
    ("series", "after", "expected"),
    [
        # Propad IBKR v t1 (800 pod maximem 1000): okno nese jen objem nad maximem,
        # ne návrat 800 → 1010 (dřív 210)
        ([1000.0, 800.0, 760.0, 1000.0, 1010.0], 1, 10.0),
        # t2 v propadu: okno nese jen přírůstek 1005 (5), ne záporný rozdíl 760 − 1000
        ([1000.0, 1005.0, 760.0], 0, 5.0),
        # t1 = minuta 1 s NULL: při volání s touto bází nese okno přírůstky (1, 3]
        # (posun báze řeší `profile`, rozhodnutí B — test_profile_window_t1_ve_fallbacku)
        ([100.0, None, 130.0, 150.0], 1, 50.0),
        # Kontrakt bez měření do t1: první hodnota v okně jen založí stav (dřív 510)
        ([None, None, 500.0, 510.0], 1, 10.0),
        # Okno od začátku seance nese celý kumulativ do t2
        ([100.0, None, 130.0, 150.0], None, 150.0),
    ],
)
def test_window_volumes_proti_prubeznemu_maximu(
    series: list[float | None], after: int | None, expected: float
) -> None:
    """#1631: objem okna = Σ přírůstků proti průběžnému maximu přes (t1, t2]."""
    from gexlens_api.main import window_volumes

    template = snapshot_rows(0)[0]
    rows = [
        replace(template, ts_min=ts(m), strike=7600.0, right="C", volume=v)
        for m, v in enumerate(series)
    ]
    frame = pd.DataFrame([r.__dict__ for r in rows])
    frame["ts_min"] = pd.to_datetime(frame["ts_min"], utc=True)
    bound = None if after is None else pd.Timestamp(ts(after))
    assert window_volumes(frame, bound) == {(7600.0, "C"): pytest.approx(expected)}


def _window_profile(
    settings: Settings, series: list[float | None], start: int, end: int
) -> dict[str, Any]:
    writer = SnapshotWriter(settings)
    template = snapshot_rows(0)[0]
    for minute, volume in enumerate(series):
        writer.write_minute(
            "ES",
            "20260717",
            DAY,
            [replace(template, ts_min=ts(minute), strike=7600.0, right="C", volume=volume)],
        )
    payload: dict[str, Any] = (
        TestClient(create_app(settings))
        .get(
            "/profile/ES/20260717",
            params={
                "date": DAY.isoformat(),
                "from": ts(start).isoformat(),
                "to": ts(end).isoformat(),
                "variant": "vol",
                "spot": 7600.0,
            },
        )
        .json()
    )
    return payload


def test_profile_window_t1_ve_fallbacku(settings: Settings) -> None:
    """#1631 = B: báze v minutě s NULL volume se posune na první měřenou minutu
    okna — ne báze 0 (celý den, dřív 150) ani zastaralé maximum (50)."""
    payload = _window_profile(settings, [100.0, None, 130.0, 150.0], 1, 3)
    row = next(r for r in payload["profile"] if r["strike"] == 7600.0)
    assert row["call_volume"] == pytest.approx(20.0)
    assert payload["window_summary"]["call_volume"] == pytest.approx(20.0)
    assert payload["from_ts"] == ts(2).isoformat()  # měřená báze
    assert payload["to_ts"] == ts(3).isoformat()
    assert payload["volume_measured"] is True


def test_profile_window_t2_ve_fallbacku_a_okno_bez_mereni(settings: Settings) -> None:
    """#1631 = B: konec v NULL minutě se zkrátí na poslední měřenou minutu; okno
    celé v mezeře má `volume_measured: false`."""
    payload = _window_profile(settings, [100.0, 120.0, None, None], 0, 3)
    row = next(r for r in payload["profile"] if r["strike"] == 7600.0)
    assert row["call_volume"] == pytest.approx(20.0)
    assert payload["to_ts"] == ts(1).isoformat()
    assert payload["volume_measured"] is True
    gap = (
        TestClient(create_app(settings))
        .get(
            "/profile/ES/20260717",
            params={
                "date": DAY.isoformat(),
                "from": ts(2).isoformat(),
                "to": ts(3).isoformat(),
                "variant": "vol",
                "spot": 7600.0,
            },
        )
        .json()
    )
    assert gap["volume_measured"] is False
    assert gap["window_summary"]["call_volume"] == 0.0


def test_measured_bounds() -> None:
    """#1631 = B: báze v mezeře → první měřená minuta okna, konec → poslední měřená."""
    from gexlens_api.main import measured_bounds

    def at(minute: int) -> pd.Timestamp:
        return pd.Timestamp(ts(minute))

    stamps = [at(m) for m in (0, 3, 4)]
    assert measured_bounds(stamps, at(0), at(4)) == (at(0), at(4))  # celé měřené
    assert measured_bounds(stamps, at(1), at(4)) == (at(3), at(4))  # báze v mezeře
    assert measured_bounds(stamps, at(0), at(2)) == (at(0), None)  # nic měřeného v (0, 2]
    assert measured_bounds(stamps, None, at(2)) == (None, at(0))  # od začátku seance
    assert measured_bounds(stamps, at(1), at(2)) == (at(2), None)  # celé v mezeře


def test_flow_window_opt_vol_bez_catch_up(settings: Settings) -> None:
    """#1631: catch-up minuta (#518) do OptVol okna nejde, řada `opt_vol` beze změny."""
    from gexlens_engine.storage.parquet_store import CatchUpRow

    SnapshotWriter(settings).write_catch_up("ES", "20260716", DAY, [CatchUpRow(ts_min=ts(1))])
    payload = (
        TestClient(create_app(settings))
        .get(
            "/flow/ES",
            params={"date": DAY.isoformat(), "from": ts(0).isoformat(), "to": ts(2).isoformat()},
        )
        .json()
    )
    assert payload["window"]["opt_vol"] == pytest.approx(120.0)  # jen minuta 2
    assert [row["opt_vol"] for row in payload["opt_vol"]] == pytest.approx([0.0, 120.0, 120.0])


def test_okno_s_hranici_v_dire_sberu(settings: Settings) -> None:
    """#1631 = B: minuta bez řádku (díra ve sběru, #1646) posune bázi okna stejně
    jako minuta s NULL, v `/profile` i ve `/flow`; from uvnitř minuty ji nevynechá."""
    writer = SnapshotWriter(settings)
    for minute in (3, 5, 6):  # minuta 4 bez řádku
        writer.write_minute("ES", "20260716", DAY, snapshot_rows(minute))
    client = TestClient(create_app(settings))
    for start, base in ((ts(4), ts(5)), (ts(5) + dt.timedelta(seconds=30), ts(5))):
        params = {"date": DAY.isoformat(), "from": start.isoformat(), "to": ts(6).isoformat()}
        window = client.get("/flow/ES", params=params).json()["window"]
        assert window["opt_vol"] == pytest.approx(120.0)  # jen přírůstek minuty 6
        assert window["opt_vol_from_ts"] == base.isoformat()
        assert window["opt_vol_to_ts"] == ts(6).isoformat()
        profile = client.get(
            "/profile/ES/20260716", params={**params, "variant": "vol", "spot": 7600.0}
        ).json()
        row = next(r for r in profile["profile"] if r["strike"] == 7600.0)
        assert row["call_volume"] == pytest.approx(20.0)  # 10 · 2 za minutu 6
        assert profile["from_ts"] == base.isoformat()
        assert profile["to_ts"] == ts(6).isoformat()


def test_profile_window_param_validation(client: TestClient) -> None:
    """ts × from/to se vylučují; from ≤ to; něco z toho musí přijít."""
    base = {"date": DAY.isoformat()}
    assert client.get("/profile/ES/20260716", params=base).status_code == 422
    assert (
        client.get(
            "/profile/ES/20260716",
            params={
                **base,
                "ts": ts(1).isoformat(),
                "from": ts(0).isoformat(),
                "to": ts(1).isoformat(),
            },
        ).status_code
        == 422
    )
    assert (
        client.get(
            "/profile/ES/20260716",
            params={**base, "from": ts(2).isoformat(), "to": ts(0).isoformat()},
        ).status_code
        == 422
    )
    assert (
        client.get("/profile/ES/20260716", params={**base, "from": ts(0).isoformat()}).status_code
        == 422
    )


def test_flow_window_summary(client: TestClient) -> None:
    """Okno /flow (#483): CumΔ diff + součty Vol/OptVol přes minuty (t1, t2]."""
    payload = client.get(
        "/flow/ES",
        params={"date": DAY.isoformat(), "from": ts(0).isoformat(), "to": ts(2).isoformat()},
    ).json()
    window = payload["window"]
    assert window["cum_delta"] == pytest.approx(100.0)  # 150 − 50
    assert window["vol"] == pytest.approx(2000.0)  # bary minut 1 a 2
    assert window["opt_vol"] == pytest.approx(240.0)  # 120 + 120
    # Řady zůstávají v odpovědi beze změny (regresní chování)
    assert [row["cum_delta"] for row in payload["flow"]] == [50.0, 100.0, 150.0]

    assert (
        client.get(
            "/flow/ES", params={"date": DAY.isoformat(), "from": ts(2).isoformat()}
        ).status_code
        == 422
    )


def test_profile_window_pc_summary_golden(client: TestClient) -> None:
    """Golden #486: ručně spočítaný P/C souhrn okna (3 strikes) == výstup API.

    Fixture: vol(t,i,strana) = 10·(t+1)·(i+1) + 5 pro C; bid 10, ask 10.5
    → mid 10.25. Okno (t0, t2]: vol_okna = 20·(i+1) na obou stranách.
      volume/strana  = 20·(1+2+3) = 120
      premium/strana = 120 × 10.25 = 1230 (v bodech; multiplikátor řeší klient)
    """
    payload = client.get(
        "/profile/ES/20260716",
        params={
            "date": DAY.isoformat(),
            "from": ts(0).isoformat(),
            "to": ts(2).isoformat(),
            "variant": "vol",
        },
    ).json()
    summary = payload["window_summary"]
    assert summary["call_volume"] == pytest.approx(120.0)
    assert summary["put_volume"] == pytest.approx(120.0)
    assert summary["call_premium_points"] == pytest.approx(1230.0)
    assert summary["put_premium_points"] == pytest.approx(1230.0)
    assert summary["ratio_volume"] == pytest.approx(1.0)
    assert summary["ratio_premium"] == pytest.approx(1.0)


def test_chain_nese_i_striky_jen_z_archivu(settings: Settings, client: TestClient) -> None:
    """#849: široký OI z tasty (#828) leží mimo snapshoty — bez něj čte P/C
    useknutý řetěz a put strana vychází podhodnocená."""
    from sqlalchemy import create_engine

    from gexlens_engine.storage.oi_archive import OIEodRepository, OIRecord

    repo = OIEodRepository(create_engine(settings.database_url))
    repo.ensure_schema()
    # Strike hluboko pod obálkou snapshotů (STRIKES jsou 7595–7605)
    repo.upsert_many(
        [OIRecord("ES", "20260716", 7000.0, "P", DAY, 4200.0)],
        tasty_captured_ts=dt.datetime(2026, 7, 16, 15, 0, tzinfo=dt.UTC),
    )

    payload = client.get("/chain/ES/20260716", params={"date": DAY.isoformat()}).json()
    by_strike = {row["strike"]: row for row in payload["rows"]}

    wide = by_strike[7000.0]["put"]
    assert wide["oi"] == 4200.0
    # Minutová data tenhle řádek nemá a mít nemůže — musí to říct nahlas
    assert wide["archive_only"] is True
    assert wide["bid"] is None and wide["volume"] is None

    # Řádky ze snapshotů zůstávají nedotčené a bez příznaku
    measured = by_strike[7600.0]["call"]
    assert measured["oi"] > 0  # hodnota z fixture, roste s indexem striku
    assert measured["bid"] is not None  # nese i kotace, na rozdíl od archivních
    assert "archive_only" not in measured
