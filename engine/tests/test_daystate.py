"""Navázání denního stavu pipeline uprostřed seance (F17c #1944).

Seance čtvrtka 3. 12. 2026 (zimní čas: ET = UTC−5, CT = UTC−6) leží
v particích 2. 12. večer a 3. 12.; settle 21:00 UTC, US RTH od 14:30 UTC.
"""

import datetime as dt
import logging
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from sqlalchemy import create_engine
from test_setups import RecordingPublisher

from gexlens_engine.compute.cumdelta import SOURCE_AGGRESSOR, CumDeltaTracker, FlowRow
from gexlens_engine.compute.levels import GexLevels
from gexlens_engine.compute.settle import settle_ts
from gexlens_engine.compute.tendency import (
    BandHysteresis,
    TendencyResult,
    restore_hysteresis,
)
from gexlens_engine.daystate import pipeline_window, read_day_state, restore_day_state
from gexlens_engine.ibkr.discovery import OptionContractSpec
from gexlens_engine.mapstate import MapStateCollector
from gexlens_engine.probes import T9ProbeCollector
from gexlens_engine.runtime import EngineRuntime
from gexlens_engine.setups import SetupEngine
from gexlens_engine.storage.mapstate_store import MapStateRepository
from gexlens_engine.storage.oi_archive import OIEodRepository
from gexlens_engine.storage.parquet_store import (
    BARS_SCHEMA,
    FEATURES_SCHEMA,
    FLOW_SCHEMA,
    GEXPROFILE_SCHEMA,
    LEVELS_SCHEMA,
    SNAPSHOT_SCHEMA,
    WALLDOM_SCHEMA,
)
from gexlens_engine.storage.probes_store import ProbeRepository
from gexlens_engine.storage.setups_store import SetupsRepository
from gexlens_engine.storage.tendency_store import TendencyRepository
from gexlens_engine.tendency import TendencyEngine, TendencySeed

UTC = dt.UTC
MINUTE = dt.timedelta(minutes=1)
SESSION = dt.date(2026, 12, 3)
SESSION_START = dt.datetime(2026, 12, 2, 23, 0, tzinfo=UTC)
RESTART = dt.datetime(2026, 12, 3, 20, 10, 30, tzinfo=UTC)  # 15:10 ET
EXPIRY = "20261203"


def at(hour: int, minute: int, day: int = 3) -> dt.datetime:
    return dt.datetime(2026, 12, day, hour, minute, tzinfo=UTC)


def span(start: dt.datetime, end: dt.datetime, step: int = 1) -> list[dt.datetime]:
    out: list[dt.datetime] = []
    ts = start
    while ts < end:
        out.append(ts)
        ts += step * MINUTE
    return out


def write(path: Path, schema: pa.Schema, rows: list[dict[str, Any]]) -> None:
    """Partice po vzoru enginu; neuvedené sloupce NULL."""
    path.parent.mkdir(parents=True, exist_ok=True)
    columns = {name: [row.get(name) for row in rows] for name in schema.names}
    pq.write_table(pa.table(columns, schema=schema), path)


def write_chain(
    root: Path,
    expiry: str,
    day: dt.date,
    minutes: list[dt.datetime],
    volume: Any,
    call_wall: Any = lambda i: 7000.0 + i,
) -> None:
    """Levels a snímky expirace: striky 6990/7000/7010 obě strany, IV 7000 = 0,2."""
    derived = root / "derived" / "ES" / expiry
    write(
        derived / "levels" / f"{day.isoformat()}.parquet",
        LEVELS_SCHEMA,
        [
            {"ts_min": ts, "call_wall": call_wall(i), "put_wall": 6900.0, "total_gex": -100.0}
            for i, ts in enumerate(minutes)
        ],
    )
    write(
        root / "snapshots" / "ES" / expiry / f"{day.isoformat()}.parquet",
        SNAPSHOT_SCHEMA,
        [
            {
                "ts_min": ts,
                "strike": strike,
                "right": right,
                "volume": volume(i) if (strike, right) == (7000.0, "C") else 10.0,
                "iv": 0.2 if strike == 7000.0 else 0.3,
            }
            for i, ts in enumerate(minutes)
            for strike in (6990.0, 7000.0, 7010.0)
            for right in ("C", "P")
        ],
    )


def write_bars(root: Path, day: dt.date, minutes: list[dt.datetime]) -> None:
    write(
        root / "derived" / "ES" / "bars" / f"{day.isoformat()}.parquet",
        BARS_SCHEMA,
        [
            {"ts_min": ts, "open": 7000.0, "high": 7001.0, "low": 6999.0, "close": 7000.0 + i / 100}
            for i, ts in enumerate(minutes)
        ],
    )


def write_session_day(root: Path) -> None:
    """Seance 3. 12. do restartu v 15:10 ET a řádky, které se navázat nesmí."""
    # Včerejší seance (2. 12. 22:30 UTC = 16:30 CT, před 17:00 CT) — jiná seance
    write_chain(root, EXPIRY, dt.date(2026, 12, 2), [at(22, 30, day=2)], lambda i: 88_888.0)
    # 20:11 a 20:12 zapíše až nový proces (po restartu v 20:10:30)
    pipeline = [*span(at(19, 30), at(20, 10)), at(20, 11), at(20, 12)]
    write_chain(
        root,
        EXPIRY,
        SESSION,
        pipeline,
        # Propad feedu v 20:00 (3 000 → 150) a minuty po restartu (99 999)
        lambda i: 99_999.0 if pipeline[i] > RESTART else (150.0 if i == 30 else 3000.0 + i),
    )
    # Snímek minuty bez levels (není minuta pipeline) se nenaváže
    snapshots = root / "snapshots" / "ES" / EXPIRY / f"{SESSION.isoformat()}.parquet"
    rows = pq.read_table(snapshots).to_pylist()
    rows.append({"ts_min": at(19, 0), "strike": 7000.0, "right": "C", "volume": 77_777.0})
    write(snapshots, SNAPSHOT_SCHEMA, rows)
    write_bars(root, SESSION, span(at(19, 0), at(20, 10)))
    write(
        root / "derived" / "ES" / "flow" / f"{SESSION.isoformat()}.parquet",
        FLOW_SCHEMA,
        [
            {"ts_min": ts, "flow_delta": 5.0, "cum_delta": 0.0, "source": SOURCE_AGGRESSOR}
            for ts in span(at(19, 50), at(20, 10))
        ]
        + [{"ts_min": at(20, 5), "flow_delta": 999.0, "source": "midpoint"}],
    )
    derived = root / "derived" / "ES" / EXPIRY
    rth = span(at(19, 30), at(20, 10))
    write(
        derived / "walldom" / f"{SESSION.isoformat()}.parquet",
        WALLDOM_SCHEMA,
        [{"ts_min": ts, "call_wall_dom": 0.4, "put_wall_dom": 0.2} for ts in rth],
    )
    write(
        derived / "gexprofile" / f"{SESSION.isoformat()}.parquet",
        GEXPROFILE_SCHEMA,
        [
            {"ts_min": ts, "grid_start": 6990.0, "grid_step": 10.0, "values": [1.0, 3.0, 5.0]}
            for ts in rth
        ],
    )
    write(
        root / "derived" / "ES" / "features" / f"{SESSION.isoformat()}.parquet",
        FEATURES_SCHEMA,
        [
            {"ts": ts, "expiry": EXPIRY, "thin_map": None if i == 0 else i % 2 == 0}
            for i, ts in enumerate(rth)
        ]
        + [{"ts": at(19, 45), "expiry": "20261204", "thin_map": True}],
    )


def test_okno_pipeline_seance_a_rollu() -> None:
    window = pipeline_window(RESTART)
    assert (window.session, window.session_start, window.start) == (
        SESSION,
        SESSION_START,
        SESSION_START,
    )
    assert window.days == [dt.date(2026, 12, 2), SESSION]
    # Po settle (roll, #1331): nová expirace od minuty po settle
    after = pipeline_window(at(21, 30))
    assert after.session == SESSION and after.start == settle_ts(SESSION) + MINUTE
    # Nedělní otevření 17:00 CT = pondělní seance od nuly; sobota je vlastní „seance“
    sunday = pipeline_window(dt.datetime(2026, 12, 6, 23, 0, 30, tzinfo=UTC))
    assert sunday.session == dt.date(2026, 12, 7)
    assert sunday.start == dt.datetime(2026, 12, 6, 23, 0, tzinfo=UTC)
    saturday = pipeline_window(dt.datetime(2026, 12, 5, 15, 0, tzinfo=UTC))
    assert saturday.start == dt.datetime(2026, 12, 4, 23, 0, tzinfo=UTC)


def test_restart_1510_et_navaze_maximum_okna_a_vzorky(tmp_path: Path) -> None:
    write_session_day(tmp_path)
    state = read_day_state(
        tmp_path, "ES", EXPIRY, RESTART, flow_sources=frozenset({SOURCE_AGGRESSOR})
    )
    # Maximum seance před propadem (3 029 v 20:09 > 150 propadu); minuta bez levels,
    # minuty po restartu ani včerejší seance se nečtou
    assert state.volume_max[(7000.0, "C")] == 3039.0
    assert state.volume_max[(6990.0, "P")] == 10.0
    # Zdi: 31 minut pipeline do 20:09, nejstarší 30 min zpět
    assert [row[0] for row in state.walls] == span(at(19, 39), at(20, 10))
    assert state.walls[-1] == (at(20, 9), 7039.0, 6900.0)
    # ATM IV z kotací strike nejblíž ceně minuty (close baru minuty před ní)
    assert [ts for ts, _ in state.ivs] == span(at(19, 39), at(20, 10))
    assert all(value == pytest.approx(0.2) for _, value in state.ivs)
    # Tok 10 min: jen zdroj trackeru, od hraniční minuty okna první živé minuty
    assert [ts for ts, _ in state.flow_rows] == span(at(19, 59), at(20, 10))
    assert {value for _, value in state.flow_rows} == {5.0}
    # Cena minuty t = close baru t − 1
    assert state.prices[0][0] == at(19, 59)
    assert state.prices[0][1] == pytest.approx(7000.0 + 58 / 100)
    assert state.prices[-1][0] == at(20, 10)  # bar 20:09 se uzavřel před restartem
    # Stav mapy: minuty RTH 19:30–20:09, tenká mapa z feature logu expirace
    samples = state.map_samples
    assert samples is not None
    assert len(samples.gex_abs) == 40 and set(samples.gex_abs) == {100.0}
    assert samples.dominance == [0.4] * 40
    assert len(samples.gamma_abs) == 40
    assert len(samples.thin_flags) == 39 and sum(samples.thin_flags) == 19


def test_vypadek_delsi_nez_okno_zdi_a_iv_nenavaze(tmp_path: Path) -> None:
    """Pipeline běžela 16:00–16:30 UTC, pak výpadek do 20:10: hodnota „před 30 min“
    nesmí vzniknout ze zdí a IV z doby před výpadkem (živě by deque držela jiné minuty)."""
    minutes = span(at(16, 0), at(16, 30))
    write_chain(tmp_path, EXPIRY, SESSION, minutes, lambda i: 100.0 + i)
    write_bars(tmp_path, SESSION, span(at(15, 58), at(16, 30)))
    state = read_day_state(
        tmp_path, "ES", EXPIRY, RESTART, flow_sources=frozenset({SOURCE_AGGRESSOR})
    )
    assert state.walls == () and state.ivs == ()
    assert state.volume_max[(7000.0, "C")] == 129.0  # maximum seance platí dál


def test_roll_bere_jen_minuty_pipeline_ne_sekundar(tmp_path: Path) -> None:
    """Po settle je aktivní nová expirace; její minuty před rollem psal sekundár (kadence 3)."""
    secondary = span(at(20, 0), at(21, 1), step=3)  # do minuty settle včetně
    primary = span(at(21, 1), at(21, 30))
    minutes = sorted({*secondary, *primary})
    write_chain(
        tmp_path,
        "20261204",
        SESSION,
        minutes,
        lambda i: 5000.0 if minutes[i] <= at(21, 0) else 100.0 + i,
    )
    state = read_day_state(
        tmp_path, "ES", "20261204", at(21, 30), flow_sources=frozenset({SOURCE_AGGRESSOR})
    )
    assert state.window.start == at(21, 1)
    assert state.volume_max[(7000.0, "C")] == 100.0 + len(minutes) - 1
    assert [row[0] for row in state.walls] == primary
    assert state.map_samples is None  # po settle se vzorky seance nesbírají


def test_vikend_a_nedelni_otevreni_zacina_od_nuly(tmp_path: Path) -> None:
    """Páteční seance se v sobotu ani po nedělním otevření nenačte."""
    friday = dt.date(2026, 12, 4)
    write_chain(tmp_path, "20261207", friday, span(at(20, 0, day=4), at(21, 0, day=4)), float)
    write_bars(tmp_path, friday, span(at(20, 0, day=4), at(21, 0, day=4)))
    for now in (
        dt.datetime(2026, 12, 5, 15, 0, tzinfo=UTC),  # sobota
        dt.datetime(2026, 12, 6, 23, 0, 30, tzinfo=UTC),  # neděle 17:00 CT
    ):
        state = read_day_state(
            tmp_path, "ES", "20261207", now, flow_sources=frozenset({SOURCE_AGGRESSOR})
        )
        assert state.volume_max == {} and state.walls == () and state.prices == ()
        assert state.map_samples is None


# ── Tendence: hystereze a okna ───────────────────────────────────


def tendency_engine() -> TendencyEngine:
    return TendencyEngine(
        symbol="ES",
        repository=None,  # type: ignore[arg-type]
        oi_repository=None,  # type: ignore[arg-type]
        publisher=None,  # type: ignore[arg-type]
        cumdelta_prints=True,
    )


#: Skóre minut 14:50–15:07 ET: long, od 15:06 rozpracované přepnutí na neutral (2 ze 3)
SCORES = [(at(19, 50) + i * MINUTE, 0.3) for i in range(16)] + [
    (at(20, 6), 0.0),
    (at(20, 7), 0.0),
]


def test_hystereze_po_restartu_v_1510_et_jako_bez_restartu() -> None:
    uninterrupted = BandHysteresis()
    stored = [(ts, score, uninterrupted.update(score)) for ts, score in SCORES]
    assert (uninterrupted.band, uninterrupted._pending, uninterrupted._pending_count) == (
        "long",
        "neutral",
        2,
    )
    engine = tendency_engine()
    # Řádek minuty restartu zapsal ještě starý proces — živá ho přepočítá
    engine.seed(TendencySeed(session=SESSION, scores=(*stored, (at(20, 10), -0.9, "short"))))
    now = at(20, 10)
    engine._apply_seed(now)
    restored = engine._hysteresis_for(now)
    assert (restored.band, restored._pending, restored._pending_count) == ("long", "neutral", 2)
    # 0,12 je neutral, ale ne za marží: pásmo drží long a rozpracované přepnutí padá
    assert restored.update(0.12) == uninterrupted.update(0.12) == "long"
    assert BandHysteresis().update(0.12) == "neutral"  # bez navázání by pásmo skočilo


def test_hystereze_prevezme_ulozene_pasmo_pri_rozchodu() -> None:
    """Dřívější restart bez navázání uložil jiné pásmo — platí uložené."""
    restored = restore_hysteresis([(0.3, "long"), (0.12, "neutral"), (0.12, "neutral")])
    assert (restored.band, restored._pending, restored._pending_count) == ("neutral", None, 0)


def test_seed_jine_seance_ani_v4_se_nenavaze() -> None:
    engine = tendency_engine()
    engine.seed(TendencySeed(session=SESSION, scores=tuple((*s, "long") for s in SCORES)))
    engine._apply_seed(dt.datetime(2026, 12, 3, 23, 0, tzinfo=UTC))  # 17:00 CT = nová seance
    assert engine._hysteresis_day is None and not engine._wall_history
    v4 = TendencyEngine(
        symbol="ES",
        repository=None,  # type: ignore[arg-type]
        oi_repository=None,  # type: ignore[arg-type]
        publisher=None,  # type: ignore[arg-type]
        cumdelta_prints=False,
    )
    v4.seed(TendencySeed(session=SESSION, walls=((at(19, 40), 7000.0, 6900.0),)))
    assert v4._seed is None


def test_okna_10_a_30_min_v_prvni_minute_po_restartu(tmp_path: Path) -> None:
    write_session_day(tmp_path)
    state = read_day_state(
        tmp_path, "ES", EXPIRY, RESTART, flow_sources=frozenset({SOURCE_AGGRESSOR})
    )
    engine = tendency_engine()
    engine.seed(
        TendencySeed(
            session=SESSION,
            flow_rows=state.flow_rows,
            prices=state.prices,
            walls=state.walls,
            ivs=state.ivs,
        )
    )
    now = at(20, 10)
    engine._apply_seed(now)
    slope, price_then = engine._slope_inputs(
        now, 7000.5, FlowRow(ts_min=now, flow_delta=5.0, cum_delta=0.0)
    )
    assert slope == pytest.approx(50.0)  # (20:00, 20:10]: 9 navázaných řádků + živý
    assert price_then == pytest.approx(7000.0 + 59 / 100)  # cena minuty 20:00
    # Deque 31 minut jako bez restartu: před živým zápisem je nejstarší 31 min zpět
    assert now - engine._wall_history[0][0] == dt.timedelta(minutes=31)
    assert now - engine._iv_history[0][0] == dt.timedelta(minutes=31)
    assert engine._wall_history[0][1] == 7009.0


# ── Stav mapy ────────────────────────────────────────────────────


class FakeRuntime:
    def __init__(self) -> None:
        self.last_gex_levels = GexLevels(
            flip=6950.0, call_wall=7050.0, put_wall=6900.0, centroid=7000.0, total_gex=-100.0,
            call_wall_dom=0.4, put_wall_dom=0.2,
        )  # fmt: skip
        self.last_profile = None
        self.thin_map: bool | None = None


async def test_agregat_stavu_mapy_po_settle_nese_cely_den(tmp_path: Path) -> None:
    write_session_day(tmp_path)
    repo = MapStateRepository(create_engine(f"sqlite+pysqlite:///{tmp_path / 'm.sqlite'}"))
    repo.ensure_schema()
    collector = MapStateCollector(symbol="ES", repository=repo, data_dir=tmp_path, backfill=False)
    state = read_day_state(
        tmp_path, "ES", EXPIRY, RESTART, flow_sources=frozenset({SOURCE_AGGRESSOR})
    )
    assert state.map_samples is not None
    samples = state.map_samples
    collector.seed(
        SESSION, samples.gex_abs, samples.gamma_abs, samples.dominance, samples.thin_flags
    )
    runtime = cast(EngineRuntime, FakeRuntime())
    await collector.on_minute(at(20, 11), 7000.5, runtime, None)
    await collector.on_minute(settle_ts(SESSION), 7000.5, runtime, None)
    row = repo.history_before("ES", SESSION + dt.timedelta(days=1), window=1)[0]
    assert row.session_date == SESSION
    assert row.sample_minutes == 41  # 40 navázaných minut + živá 20:11


async def test_vzorky_mapy_jine_seance_se_zahodi(tmp_path: Path) -> None:
    repo = MapStateRepository(create_engine(f"sqlite+pysqlite:///{tmp_path / 'm.sqlite'}"))
    repo.ensure_schema()
    collector = MapStateCollector(symbol="ES", repository=repo, data_dir=tmp_path, backfill=False)
    collector.seed(SESSION, [100.0] * 5, [], [0.4] * 5, [True] * 5)
    runtime = cast(EngineRuntime, FakeRuntime())
    next_session = dt.date(2026, 12, 4)
    await collector.on_minute(at(15, 0, day=4), 7000.5, runtime, None)
    await collector.on_minute(settle_ts(next_session), 7000.5, runtime, None)
    row = repo.history_before("ES", next_session + dt.timedelta(days=1), window=1)[0]
    assert row.session_date == next_session and row.sample_minutes == 1


# ── Orchestrace při založení pipeline ────────────────────────────


def spec(strike: float, right: str) -> OptionContractSpec:
    return OptionContractSpec("ES", "FOP", EXPIRY, strike, right, "CME", "E3A", "50")


async def test_restore_day_state_naplni_konzumenty_a_hysterezi(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    write_session_day(tmp_path)
    setups_repo = SetupsRepository(create_engine(f"sqlite+pysqlite:///{tmp_path / 's.db'}"))
    setups_repo.ensure_schema()
    setup_engine = SetupEngine(
        symbol="ES",
        repository=setups_repo,
        oi_repository=OIEodRepository(create_engine(f"sqlite+pysqlite:///{tmp_path / 'o.db'}")),
        publisher=RecordingPublisher(),
        cumdelta_prints=True,
    )
    map_repo = MapStateRepository(create_engine(f"sqlite+pysqlite:///{tmp_path / 'm.db'}"))
    map_repo.ensure_schema()
    map_state = MapStateCollector(symbol="ES", repository=map_repo, data_dir=tmp_path)
    probe_repo = ProbeRepository(create_engine(f"sqlite+pysqlite:///{tmp_path / 'p.db'}"))
    probe_repo.ensure_schema()
    probe_repo.insert(
        template="t9_ceiling",
        symbol="ES",
        session_date=SESSION,
        created_ts=at(19, 45),
        direction="long",
        entry=7000.0,
        target=7010.0,
        stop=6995.0,
        context={"expiry": EXPIRY, "entry_bar_ts": at(19, 44).isoformat()},
    )
    probes = T9ProbeCollector(symbol="ES", repository=probe_repo)
    tendency_repo = TendencyRepository(create_engine(f"sqlite+pysqlite:///{tmp_path / 't.db'}"))
    tendency_repo.ensure_schema()
    engine = tendency_engine()
    for ts, score, band in [(ts, s, "long") for ts, s in SCORES[:16]]:
        tendency_repo.upsert(
            "ES",
            TendencyResult(
                ts_min=ts, score=score, band=band, votes=(), weights_version=engine.version
            ),
        )
    tracker = CumDeltaTracker(multiplier=50.0, source=SOURCE_AGGRESSOR)
    call = spec(7000.0, "C")
    runtime = SimpleNamespace(
        symbol="ES", expiry=EXPIRY, cum_delta=tracker, contracts=[call, spec(7010.0, "P")]
    )
    with caplog.at_level(logging.INFO, logger="gexlens_engine.daystate"):
        await restore_day_state(
            RESTART,
            tmp_path,
            cast(EngineRuntime, runtime),
            setup_engine=setup_engine,
            tendency_engine=engine,
            tendency_repository=tendency_repo,
            map_state=map_state,
            t9_probes=probes,
        )
    assert tracker.session_volume(call) == 3039.0
    assert setup_engine._volumes.maximum(call) == 3039.0
    assert engine._volumes.maximum(call) == 3039.0
    assert map_state._samples_for == SESSION and len(map_state._gex_abs) == 40
    assert [probe.probe_id for probe in probes._active] == [1]
    # Propad feedu po restartu (#1602): první hodnota jen založí stav, návrat pod maximum 0
    assert engine._volumes.add(call, 150.0).increment is None
    assert engine._volumes.add(call, 3000.0).increment == 0.0
    assert engine._volumes.add(call, 3045.0).increment == 6.0
    assert engine._seed is not None and len(engine._seed.scores) == 16
    assert "navázán z partic a PG" in caplog.text


async def test_restore_day_state_chyba_cteni_start_nezastavi(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    broken = tmp_path / "derived" / "ES" / EXPIRY / "levels" / f"{SESSION.isoformat()}.parquet"
    broken.parent.mkdir(parents=True)
    broken.write_bytes(b"neni parquet")
    tracker = CumDeltaTracker(multiplier=50.0, source=SOURCE_AGGRESSOR)
    runtime = SimpleNamespace(symbol="ES", expiry=EXPIRY, cum_delta=tracker, contracts=[])
    engine = tendency_engine()

    class Broken:
        def session_scores(self, *args: object) -> list[object]:
            raise OSError("PG nedostupná")

        def active_for(self, symbol: str) -> list[object]:
            raise OSError("PG nedostupná")

    with caplog.at_level(logging.ERROR, logger="gexlens_engine.daystate"):
        await restore_day_state(
            RESTART,
            tmp_path,
            cast(EngineRuntime, runtime),
            tendency_engine=engine,
            tendency_repository=cast(TendencyRepository, Broken()),
            t9_probes=T9ProbeCollector(symbol="ES", repository=cast(ProbeRepository, Broken())),
        )
    assert "denní stav z partic seance nejde přečíst" in caplog.text
    assert "tendence seance nejde přečíst" in caplog.text
    assert "aktivní sondy nejde převzít" in caplog.text
    assert engine._seed is not None and engine._seed.walls == () and engine._seed.scores == ()


def test_tracker_navazane_maximum_drzi_seanci() -> None:
    """Tracker procesu si seanci navázání zafixuje: první cyklus jiné seance ho smaže."""
    call = spec(7000.0, "C")
    tracker = CumDeltaTracker(multiplier=50.0, source=SOURCE_AGGRESSOR)
    tracker.restore_volumes(SESSION, {call: 500.0})
    assert not tracker.roll_session(SESSION)
    assert tracker.session_volume(call) == 500.0
    late = CumDeltaTracker(multiplier=50.0, source=SOURCE_AGGRESSOR)
    late.restore_volumes(SESSION, {call: 500.0})  # start těsně před 17:00 CT
    assert late.roll_session(SESSION + dt.timedelta(days=1))
    assert late.session_volume(call) == 0.0
    # Tracker jiné seance se nemění
    other = CumDeltaTracker(multiplier=50.0, source=SOURCE_AGGRESSOR)
    other.roll_session(SESSION - dt.timedelta(days=1))
    other.restore_volumes(SESSION, {call: 500.0})
    assert other.session_volume(call) == 0.0
