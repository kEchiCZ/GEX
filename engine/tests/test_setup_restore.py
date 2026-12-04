"""Navázání stavu setupů při založení pipeline uprostřed seance (#1943, F17b).

Historie detektorů z feature logu téže seance a expirace, cooldown šablon,
série stopů a blokace směru, cooldown po stopu kontra-režimu a příznaky
obnovených otevřených setupů z tabulky setups. Dnešní partice a PG jsou
checkpoint (dodatek ADR-0024 2026-12-03).
"""

import datetime as dt
import logging
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path
from typing import cast
from zoneinfo import ZoneInfo

import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from sqlalchemy import create_engine
from test_setups import FakeFlow, FakeRuntime, RecordingPublisher

from gexlens_engine import setups as setups_module
from gexlens_engine.compute.setups import (
    Direction,
    MinuteInputs,
    SetupCandidate,
    SetupParams,
    SetupTemplate,
    average_true_range,
    detect_all,
)
from gexlens_engine.config import Settings
from gexlens_engine.ibkr.underlying import Bar
from gexlens_engine.runtime import EngineRuntime
from gexlens_engine.setups import SetupEngine, history_from_features
from gexlens_engine.storage.oi_archive import OIEodRepository
from gexlens_engine.storage.parquet_store import (
    FEATURES_SCHEMA,
    FeatureRow,
    SnapshotWriter,
    read_session_features,
)
from gexlens_engine.storage.setups_store import SetupsRepository

ET = ZoneInfo("America/New_York")
EXPIRY = FakeRuntime().expiry
#: Expirace pipeline po rollu v settle (Rozhodnuto 4. 12. A v #1094)
NEXT_EXPIRY = "21000104"


def et(day: int, hour: int, minute: int, *, month: int = 12) -> dt.datetime:
    """Čas v New Yorku → UTC (prosinec 2026: ET = UTC−5, CT = UTC−6)."""
    return dt.datetime(2026, month, day, hour, minute, tzinfo=ET).astimezone(dt.UTC)


class Env:
    """Sdílené úložiště dvou procesů enginu: partice (feature log) a tabulka setups."""

    def __init__(self, tmp_path: Path) -> None:
        self.settings = Settings(data_dir=tmp_path / "data")
        self.repository = SetupsRepository(
            create_engine(f"sqlite+pysqlite:///{tmp_path / 's.sqlite'}")
        )
        self.repository.ensure_schema()
        self.oi = OIEodRepository(create_engine(f"sqlite+pysqlite:///{tmp_path / 'oi.sqlite'}"))
        self.oi.ensure_schema()
        self.writer = SnapshotWriter(self.settings)

    def engine(self, params: SetupParams | None = None) -> SetupEngine:
        return SetupEngine(
            symbol="ES",
            repository=self.repository,
            oi_repository=self.oi,
            publisher=RecordingPublisher(),
            params=params or SetupParams(),
            feature_writer=self.writer,
        )

    def read_features(
        self, expiry: str, start: dt.datetime, end: dt.datetime
    ) -> Sequence[FeatureRow]:
        """Táž čtečka jako `create_pipeline` (`read_session_features`)."""
        return read_session_features(self.settings.derived_dir, "ES", expiry, start=start, end=end)

    async def restart(
        self, now: dt.datetime, params: SetupParams | None = None, *, expiry: str = EXPIRY
    ) -> SetupEngine:
        """Nový proces: SetupEngine nad týmiž daty + navázání jako v `create_pipeline`."""
        engine = self.engine(params)
        await engine.restore_session(now, expiry, self.read_features)
        return engine

    def setup_row(
        self,
        *,
        created: dt.datetime,
        closed: dt.datetime | None,
        status: str,
        direction: str = "long",
        template: str = "failed_break",
        outcome_r: float = -1.0,
        context: dict[str, object] | None = None,
        symbol: str = "ES",
        expiry: str = EXPIRY,
    ) -> int:
        setup_id = self.repository.create(
            symbol=symbol,
            expiry=expiry,
            template=template,
            direction=direction,
            created_ts=created,
            entry=7500.0,
            target=7510.0,
            stop=7495.0,
            confidence=50,
            reason="před restartem",
            context={"tradeable": True, **(context or {})},
        )
        if closed is not None:
            self.repository.close(
                setup_id, status=status, closed_ts=closed, outcome_r=outcome_r, mfe=1.0, mae=1.0
            )
        return setup_id


def bar_at(ts: dt.datetime, close: float = 7505.0) -> Bar:
    """Bar minuty před cyklem (cyklus minuty N nese dokončený bar N−1, jako produkce)."""
    return Bar(
        ts=ts - dt.timedelta(minutes=1),
        open=close,
        high=close + 1,
        low=close - 1,
        close=close,
        volume=100.0,
    )


async def run_minutes(
    engine: SetupEngine, fake: FakeRuntime, first: dt.datetime, count: int
) -> None:
    runtime = cast(EngineRuntime, fake)
    for i in range(count):
        now = first + dt.timedelta(minutes=i)
        fake.last_flow = FakeFlow(float(i * 10))
        await engine.on_minute(now, 7505.0, [bar_at(now)], runtime)


def candidate(direction: Direction = Direction.LONG) -> SetupCandidate:
    """Kandidát T2 se širokým stopem: neobchodovatelný (brána bez vzorku), ale vzniká."""
    if direction is Direction.LONG:
        return SetupCandidate(
            SetupTemplate.FAILED_BREAK, direction, 7501.0, 7515.0, 7493.0, 55, "reclaim"
        )
    return SetupCandidate(
        SetupTemplate.FAILED_BREAK, direction, 7501.0, 7487.0, 7509.0, 55, "reclaim"
    )


def brake_alerts(engine: SetupEngine) -> list[dict[str, object]]:
    publisher = cast(RecordingPublisher, engine.publisher)
    return [d for ch, d in publisher.messages if ch == "alerts" and d.get("kind") == "risk_brake"]


# ── Historie detektorů z feature logu ────────────────────────────────


async def test_restart_v_1510_et_navaze_historii_seance_dira_zustava(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """AC 1: restart v 15:10 ET s feature logem do 15:07 → první živá minuta vidí
    historii seance, detektor s lookbackem ≤ historie vyhodnotí hned; díra
    15:08–15:09 se nedokresluje a CumΔ přes ni nic nepotvrdí (`cum_gap_before`)."""
    env = Env(tmp_path)
    fake = FakeRuntime()
    first = et(2, 13, 0)
    await run_minutes(env.engine(), fake, first, 128)  # 13:00–15:07 ET

    engine = await env.restart(et(2, 15, 10))
    restored = list(engine._history)  # noqa: SLF001 — stav, který navázání plní
    assert len(restored) == 128
    assert restored[0].ts == first
    assert restored[-1].ts == et(2, 15, 7)
    assert not any(item.cum_gap_before for item in restored)

    seen: list[list[MinuteInputs]] = []
    real_detect = detect_all

    def spy(history: Sequence[MinuteInputs], params: SetupParams) -> list[SetupCandidate]:
        seen.append(list(history))
        return real_detect(history, params)

    monkeypatch.setattr(setups_module, "detect_all", spy)
    now = et(2, 15, 10)
    fake.last_flow = FakeFlow(5000.0)
    await engine.on_minute(now, 7505.0, [bar_at(now)], cast(EngineRuntime, fake))

    assert len(seen) == 1
    history = seen[0]
    assert len(history) == 129
    assert [item.ts for item in history[-2:]] == [et(2, 15, 7), now]
    assert history[-1].cum_gap_before is True  # díra 15:08–15:09
    assert average_true_range(history, SetupParams().atr_lookback) is not None


@pytest.mark.parametrize(
    ("flip", "expected"),
    [
        # Bez flipu je režim z kladného TotalGEX pozitivní, long po směru
        (None, [("failed_break", "long")]),
        # Close pod flipem = negativní gamma, long je kontra (#252 B) a čeká na
        # 30 min CumΔ bez mezery — restart mezera je, takže v první minutě nic
        (7515.0, []),
    ],
)
async def test_restart_vytvori_setup_hned_v_prvni_minute(
    tmp_path: Path, flip: float | None, expected: list[tuple[str, str]]
) -> None:
    """Reclaim T2 stojí na průrazu z minulých minut: navázaná historie ho pustí
    v první minutě po startu, prázdná (stav před #1943) ne. Podmínka nad CumΔ
    přes restart nic nepotvrdí (`cum_gap_before`, ADR-0057)."""
    env = Env(tmp_path)
    fake = FakeRuntime()
    fake.last_levels = replace(fake.last_levels, flip=flip)
    runtime = cast(EngineRuntime, fake)
    first = et(2, 13, 0)

    def bar(now: dt.datetime, o: float, h: float, low: float, c: float) -> Bar:
        return Bar(ts=now - dt.timedelta(minutes=1), open=o, high=h, low=low, close=c, volume=1.0)

    before = env.engine()
    for i in range(30):
        now = first + dt.timedelta(minutes=i)
        fake.last_flow = FakeFlow(float(i * 10))
        await before.on_minute(now, 7505.0, [bar(now, 7505, 7506, 7504, 7505)], runtime)
    breakdown = first + dt.timedelta(minutes=30)
    fake.last_flow = FakeFlow(310.0)
    await before.on_minute(breakdown, 7496.0, [bar(breakdown, 7500, 7500, 7494, 7496)], runtime)
    assert env.repository.active_for("ES") == []

    reclaim = breakdown + dt.timedelta(minutes=1)
    fake.last_flow = FakeFlow(320.0)
    cold = env.engine()  # bez navázání: historie z jediné minuty
    cold.feature_writer = None  # kontrola nesmí psát do feature logu teplého startu
    await cold.on_minute(reclaim, 7501.0, [bar(reclaim, 7496, 7502, 7495, 7501)], runtime)
    assert env.repository.active_for("ES") == []

    warm = await env.restart(reclaim)
    await warm.on_minute(reclaim, 7501.0, [bar(reclaim, 7496, 7502, 7495, 7501)], runtime)
    active = env.repository.active_for("ES")
    assert [(item.template, item.direction) for item in active] == expected


def _feature(ts: dt.datetime, *, expiry: str = EXPIRY, cum: float | None = 1.0) -> FeatureRow:
    return FeatureRow(
        ts=ts,
        expiry=expiry,
        open=7505.0,
        high=7506.0,
        low=7504.0,
        close=7505.0,
        flip=7515.0,
        call_wall=7530.0,
        put_wall=7500.0,
        max_pain=None,
        cum_delta=cum,
        call_flow=1.0,
        put_flow=2.0,
        opt_vol=3.0,
        minutes_to_expiry=600.0,
        call_wall_dom=0.2,
        put_wall_dom=0.3,
        gex_regime="negative",
        gamma_edge_up=7540.0,
        gamma_edge_dn=7490.0,
        atr=1.5,
        band_sharpness=None,
        band_sharpness_pct=None,
        band_depth=None,
        band_metrics_version=None,
        thin_map=None,
    )


def test_read_session_features_okno_seance_expirace_a_dve_partice(tmp_path: Path) -> None:
    """Seance 2. 12. = [1. 12. 23:00, 2. 12. 23:00) UTC leží ve dvou UTC particích;
    minuty jiné seance a jiné expirace (před rollem) se nevrátí."""
    settings = Settings(data_dir=tmp_path / "data")
    writer = SnapshotWriter(settings)
    yesterday = et(1, 16, 59)  # seance 1. 12.
    evening = et(1, 18, 0)  # 23:00 UTC 1. 12. = open seance 2. 12.
    morning = et(2, 9, 0)
    other = et(2, 9, 1)
    for ts, expiry in ((yesterday, EXPIRY), (evening, EXPIRY), (morning, EXPIRY), (other, "X")):
        writer.write_features("ES", ts.date(), [_feature(ts, expiry=expiry)])

    start, end = (et(1, 18, 0), et(2, 18, 0))
    rows = read_session_features(settings.derived_dir, "ES", EXPIRY, start=start, end=end)
    assert [row.ts for row in rows] == [evening, morning]
    assert read_session_features(settings.derived_dir, "NQ", EXPIRY, start=start, end=end) == []


def test_read_session_features_stara_partice_bez_sloupce(tmp_path: Path) -> None:
    """Partice z doby před `thin_map` (#1245) se čte se schématem — sloupec = NULL (#1390)."""
    ts = et(2, 9, 0)
    row = _feature(ts).__dict__ | {}
    del row["thin_map"]
    old_schema = pa.schema([field for field in FEATURES_SCHEMA if field.name != "thin_map"])
    path = tmp_path / "ES" / "features" / f"{ts.date().isoformat()}.parquet"
    path.parent.mkdir(parents=True)
    pq.write_table(pa.Table.from_pylist([row], schema=old_schema), path)

    rows = read_session_features(tmp_path, "ES", EXPIRY, start=et(1, 18, 0), end=et(2, 18, 0))
    assert len(rows) == 1
    assert rows[0].thin_map is None
    assert rows[0].cum_delta == 1.0


@pytest.mark.parametrize("prints", [True, False])
def test_history_from_features_mezera_cumdelta(prints: bool) -> None:
    """`cum_gap_before` jako v živém `on_minute`: pod CumΔ z tisků časová díra
    i hranice seance (17:00 CT); pod v5 (midpoint) se mezera z času neodvozuje."""
    rows = [
        _feature(et(2, 16, 58)),
        _feature(et(2, 16, 59)),
        _feature(et(2, 18, 0)),  # nová seance 3. 12. (17:00 CT)
        _feature(et(2, 18, 1), cum=None),
        _feature(et(2, 18, 4)),  # díra 18:02–18:03
        _feature(et(2, 18, 5)),
    ]
    history = history_from_features(rows, cumdelta_prints=prints)
    assert [item.cum_gap_before for item in history] == [
        False,
        False,
        prints,
        False,
        prints,
        False,
    ]
    assert history[3].cum_delta is None
    assert history[0].gex_regime == "negative"
    assert history[0].call_wall_dom == 0.2
    assert history[0].gamma_edge_dn == 7490.0


async def test_historie_omezena_na_history_minutes(tmp_path: Path) -> None:
    """Delší seance než `HISTORY_MINUTES` naváže jen posledních N minut."""
    env = Env(tmp_path)
    first = et(2, 0, 0)
    rows = [_feature(first + dt.timedelta(minutes=i)) for i in range(450)]
    env.writer.write_features("ES", first.date(), rows)
    engine = await env.restart(et(2, 9, 0))
    history = list(engine._history)  # noqa: SLF001
    assert len(history) == setups_module.HISTORY_MINUTES
    assert history[-1].ts == rows[-1].ts


# ── Stav z tabulky setups ─────────────────────────────────────────────


async def test_cooldown_sablony_plati_pres_restart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """AC 2: setup šablony X vytvořený v 15:00 + restart v 15:05 → do konce
    cooldownu (10 min) nový setup X nevznikne, potom ano."""
    env = Env(tmp_path)
    env.setup_row(created=et(2, 15, 0), closed=et(2, 15, 2), status="closed_target", outcome_r=2.0)
    monkeypatch.setattr(setups_module, "detect_all", lambda history, params: [candidate()])
    fake = FakeRuntime()
    runtime = cast(EngineRuntime, fake)

    engine = await env.restart(et(2, 15, 5))
    for minute in (6, 9):
        now = et(2, 15, minute)
        await engine.on_minute(now, 7501.0, [bar_at(now, 7501.0)], runtime)
    assert len(env.repository.list_for("ES")) == 1

    now = et(2, 15, 10)
    await engine.on_minute(now, 7501.0, [bar_at(now, 7501.0)], runtime)
    assert len(env.repository.list_for("ES")) == 2


async def test_tri_stopy_long_blokace_plati_a_brzda_se_neohlasi_znovu(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """AC 3: tři obchodovatelné stopy long (−3 R = denní brzda) před restartem →
    blokace long platí i po něm a upozornění na brzdu se znovu nepošle."""
    env = Env(tmp_path)
    for created, closed in ((et(2, 14, 0), et(2, 14, 20)), (et(2, 14, 30), et(2, 14, 40))):
        env.setup_row(created=created, closed=closed, status="closed_stop")
    env.setup_row(
        created=et(2, 14, 50),
        closed=et(2, 15, 0),
        status="closed_stop",
        template="wall_bounce",
    )
    produced: list[SetupCandidate] = [candidate(Direction.LONG)]
    monkeypatch.setattr(setups_module, "detect_all", lambda history, params: list(produced))
    runtime = cast(EngineRuntime, FakeRuntime())

    engine = await env.restart(et(2, 15, 12))
    now = et(2, 15, 13)
    await engine.on_minute(now, 7501.0, [bar_at(now, 7501.0)], runtime)
    assert [r["direction"] for r in env.repository.list_for("ES") if r["status"] == "active"] == []

    produced[:] = [candidate(Direction.SHORT)]
    now = et(2, 15, 14)
    await engine.on_minute(now, 7501.0, [bar_at(now, 7501.0)], runtime)
    active = [r for r in env.repository.list_for("ES") if r["status"] == "active"]
    assert [r["direction"] for r in active] == ["short"]
    assert active[0]["context"]["trade_block"] == "daily_brake"
    assert brake_alerts(engine) == []

    # Blokace končí 90 min po třetím stopu (15:00 + 90 min = 16:30 ET)
    produced[:] = [candidate(Direction.LONG)]
    await engine.on_minute(et(2, 16, 29), 7501.0, [bar_at(et(2, 16, 29), 7501.0)], runtime)
    assert not any(
        r["direction"] == "long" and r["status"] == "active" for r in env.repository.list_for("ES")
    )
    monkeypatch.setattr(
        setups_module,
        "detect_all",
        lambda history, params: [
            SetupCandidate(
                SetupTemplate.WALL_BOUNCE, Direction.LONG, 7501.0, 7515.0, 7493.0, 55, "x"
            )
        ],
    )
    await engine.on_minute(et(2, 16, 31), 7501.0, [bar_at(et(2, 16, 31), 7501.0)], runtime)
    assert any(
        r["direction"] == "long" and r["status"] == "active" for r in env.repository.list_for("ES")
    )


async def test_tydenni_brzda_z_vcerejska_se_po_restartu_pripomene(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Rozhodnuto 4. 12. B (#1094): týdenní brzda (−6 R) z předchozí seance platí,
    ale dnes před restartem ES nemělo žádnou událost → připomínka dne odejde
    u prvního setupu po restartu, jako bez restartu. Pravidlo „platila před
    startem = ohlášená“ (varianta A) by ji spolklo."""
    env = Env(tmp_path)
    for minute in range(6):
        env.setup_row(
            created=et(1, 10, minute * 5),
            closed=et(1, 10, minute * 5 + 2),
            status="closed_stop",
            template="wall_bounce" if minute % 2 else "failed_break",
            direction="short" if minute % 2 else "long",
        )
    produced: list[SetupCandidate] = [candidate(Direction.LONG)]
    monkeypatch.setattr(setups_module, "detect_all", lambda history, params: list(produced))

    engine = await env.restart(et(2, 9, 0))
    assert engine._brake_alerted == {}  # noqa: SLF001
    now = et(2, 9, 1)
    await engine.on_minute(now, 7501.0, [bar_at(now, 7501.0)], cast(EngineRuntime, FakeRuntime()))
    assert [alert["event"] for alert in brake_alerts(engine)] == ["weekly_brake"]

    # Druhý restart téže seance: připomínka už odešla u setupu 9:01 → znovu ne
    again = await env.restart(et(2, 9, 30))
    produced[:] = [candidate(Direction.SHORT)]
    now = et(2, 9, 31)
    await again.on_minute(now, 7501.0, [bar_at(now, 7501.0)], cast(EngineRuntime, FakeRuntime()))
    assert any(r["direction"] == "short" for r in env.repository.list_for("ES"))
    assert brake_alerts(again) == []


async def test_brzda_od_druheho_symbolu_po_posledni_udalosti_se_ohlasi(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Denní brzdu dokončil stop NQ až po poslední události ES → ES ji ještě
    neohlásilo a po restartu ji ohlásí u prvního setupu; ohlášená brzda NQ
    (vlastní engine NQ) se do ES nepřenáší."""
    env = Env(tmp_path)
    env.setup_row(created=et(2, 9, 0), closed=et(2, 9, 10), status="closed_stop")
    env.setup_row(
        created=et(2, 9, 20), closed=et(2, 9, 30), status="closed_stop", template="wall_bounce"
    )
    env.setup_row(created=et(2, 9, 40), closed=et(2, 9, 50), status="closed_stop", symbol="NQ")
    produced: list[SetupCandidate] = [candidate(Direction.SHORT)]
    monkeypatch.setattr(setups_module, "detect_all", lambda history, params: list(produced))

    engine = await env.restart(et(2, 10, 0))
    assert engine._brake_alerted == {}  # noqa: SLF001
    now = et(2, 10, 1)
    await engine.on_minute(now, 7501.0, [bar_at(now, 7501.0)], cast(EngineRuntime, FakeRuntime()))
    assert [alert["event"] for alert in brake_alerts(engine)] == ["daily_brake"]


async def test_chyba_cteni_uzavrenych_setupu_brzdu_jen_ohlasi(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Uzavřené setupy týdne nejdou přečíst → chyba v logu, deduplikace brzdy
    začíná prázdná (nejvýš jedno upozornění navíc); cooldowny a série stopů
    zůstanou navázané."""
    env = Env(tmp_path)
    for minute in (0, 10, 20):
        env.setup_row(created=et(2, 13, minute), closed=et(2, 13, minute + 5), status="closed_stop")

    def broken(since: dt.datetime, *, mechanics_version: int) -> list[object]:
        raise OSError("PG nedostupná")

    engine = env.engine()
    monkeypatch.setattr(engine.repository, "realized_since", broken)
    with caplog.at_level(logging.ERROR):
        await engine.restore_session(et(2, 14, 0), EXPIRY, env.read_features)
    assert "upozornění na brzdu se po startu může zopakovat" in caplog.text
    assert engine._brake_alerted == {}  # noqa: SLF001
    assert engine._direction_blocked("long", et(2, 14, 1)) is True  # noqa: SLF001


async def test_roll_zacina_stav_detektoru_od_nuly_brzdu_nezopakuje(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Rozhodnuto 4. 12. A (#1094): roll v settle (15:00 CT) zakládá pipeline nové
    expirace a stav detektoru (cooldown, série stopů, blokace směru) začíná od nuly
    jako bez restartu a jako přehrání backtestu; brzda patří seanci, takže ohlášená
    denní brzda se po rollu znovu nepošle."""
    env = Env(tmp_path)
    for minute in (0, 10, 20):
        env.setup_row(created=et(2, 15, minute), closed=et(2, 15, minute + 5), status="closed_stop")
    produced: list[SetupCandidate] = [candidate(Direction.LONG)]
    monkeypatch.setattr(setups_module, "detect_all", lambda history, params: list(produced))

    engine = await env.restart(et(2, 16, 1), expiry=NEXT_EXPIRY)
    assert engine._last_created == {}  # noqa: SLF001
    assert engine._direction_stops == {}  # noqa: SLF001
    assert engine._direction_blocked("long", et(2, 16, 2)) is False  # noqa: SLF001
    fake = FakeRuntime()
    fake.expiry = NEXT_EXPIRY
    now = et(2, 16, 2)
    await engine.on_minute(now, 7501.0, [bar_at(now, 7501.0)], cast(EngineRuntime, fake))
    created = [r for r in env.repository.list_for("ES") if r["status"] == "active"]
    assert [(r["expiry"], r["direction"]) for r in created] == [(NEXT_EXPIRY, "long")]
    assert created[0]["context"]["trade_block"] == "daily_brake"
    assert brake_alerts(engine) == []


async def test_restart_v_pauze_navaze_setupy_nove_expirace(tmp_path: Path) -> None:
    """Restart v pauze Globexu (17:30 ET) po rollu v 16:00 ET: navážou se stopy nové
    expirace z 16:00–17:00 ET, které by engine bez restartu nesl i do další seance;
    stopy staré expirace z dopoledne ne."""
    env = Env(tmp_path)
    for minute in (0, 10):
        env.setup_row(
            created=et(2, 10, minute),
            closed=et(2, 10, minute + 5),
            status="closed_stop",
            direction="short",
        )
    for minute in (5, 20, 35):
        env.setup_row(
            created=et(2, 16, minute),
            closed=et(2, 16, minute + 5),
            status="closed_stop",
            expiry=NEXT_EXPIRY,
        )
    engine = await env.restart(et(2, 17, 30), expiry=NEXT_EXPIRY)
    assert engine._direction_stops == {"long": 3}  # noqa: SLF001
    assert engine._last_created == {"failed_break": et(2, 16, 35)}  # noqa: SLF001
    # Blokace do 16:40 + 90 min = 18:10 ET platí i v nové seanci (otevření 18:00 ET)
    assert engine._direction_blocked("long", et(2, 18, 5)) is True  # noqa: SLF001
    assert engine._direction_blocked("long", et(2, 18, 10)) is False  # noqa: SLF001


async def test_vyhra_po_serii_stopu_blokaci_zrusi(tmp_path: Path) -> None:
    """Přehrání v časovém pořadí uzavření: výhra po sérii sérii smaže (#302)."""
    env = Env(tmp_path)
    for minute in (0, 10, 20):
        env.setup_row(created=et(2, 13, minute), closed=et(2, 13, minute + 5), status="closed_stop")
    env.setup_row(
        created=et(2, 13, 40), closed=et(2, 13, 50), status="closed_target", outcome_r=3.0
    )
    engine = await env.restart(et(2, 14, 0))
    assert engine._direction_blocked("long", et(2, 14, 1)) is False  # noqa: SLF001
    assert engine._direction_stops == {}  # noqa: SLF001


@pytest.mark.parametrize(
    ("template", "context"),
    [
        # T2 nese klíč `counter_regime` i režim, jako živý řádek
        (SetupTemplate.FAILED_BREAK, {"counter_regime": True, "gex_regime": "negative"}),
        # pin klíč nenese: kontra-režim se určí z `gex_regime` jako při vzniku
        (SetupTemplate.MAX_PAIN_PIN, {"gex_regime": "negative"}),
    ],
)
async def test_cooldown_po_stopu_kontra_rezimu_pres_restart(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    template: SetupTemplate,
    context: dict[str, object],
) -> None:
    """#252 C: stop kontra-režimového setupu drží 45 min cooldown kontra pokusů
    šablony i přes restart (dřív se žebřík hlídal až od prvního nového setupu)."""
    env = Env(tmp_path)
    env.setup_row(
        created=et(2, 14, 0),
        closed=et(2, 14, 10),
        status="closed_stop",
        template=template.value,
        context=context,
    )
    counter = SetupCandidate(template, Direction.LONG, 7501.0, 7515.0, 7493.0, 55, "kontra")
    counter.context["gex_regime"] = "negative"  # long v negativní gammě = kontra
    monkeypatch.setattr(setups_module, "detect_all", lambda history, params: [counter])
    runtime = cast(EngineRuntime, FakeRuntime())

    engine = await env.restart(et(2, 14, 30))
    now = et(2, 14, 31)
    await engine.on_minute(now, 7501.0, [bar_at(now, 7501.0)], runtime)
    assert len(env.repository.list_for("ES")) == 1
    now = et(2, 14, 56)  # 14:10 + 45 min
    await engine.on_minute(now, 7501.0, [bar_at(now, 7501.0)], runtime)
    assert len(env.repository.list_for("ES")) == 2


async def test_obnoveny_otevreny_setup_nese_tradeable_a_kontra(tmp_path: Path) -> None:
    """Otevřený setup z DB má po restartu `tradeable` a `counter` z kontextu:
    jeho uzavření zkontroluje brzdy a stop spustí cooldown kontra-režimu."""
    env = Env(tmp_path)
    for minute in (0, 10):
        env.setup_row(created=et(2, 13, minute), closed=et(2, 13, minute + 5), status="closed_stop")
    # Vstup = close baru 13:59; restart před první minutou, cesta ceny bez díry
    open_id = env.setup_row(
        created=et(2, 14, 0),
        closed=None,
        status="active",
        context={"gex_regime": "negative", "entry_bar_ts": et(2, 13, 59).isoformat()},
    )
    engine = await env.restart(et(2, 14, 0))
    restored = engine._open  # noqa: SLF001
    assert [(item.stored.id, item.tradeable, item.counter) for item in restored] == [
        (open_id, True, True)
    ]

    now = et(2, 14, 1)  # bar 14:00 prorazí stop 7495
    stop_bar = Bar(
        ts=now - dt.timedelta(minutes=1), open=7499, high=7500, low=7490, close=7491, volume=1.0
    )
    await engine.on_minute(now, 7491.0, [stop_bar], cast(EngineRuntime, FakeRuntime()))
    assert env.repository.active_for("ES") == []
    alerts = brake_alerts(engine)
    assert [a["event"] for a in alerts] == ["daily_brake"]
    assert engine._last_counter_stop["failed_break"] == stop_bar.ts  # noqa: SLF001


# ── Hranice seance ────────────────────────────────────────────────────


async def test_vcerejsi_seance_se_nenacte(tmp_path: Path) -> None:
    """AC 4: features, setupy a stopy včerejší seance se nenačtou (restart v pátek
    15:10 ET; čtvrteční seance skončila v 17:00 CT čtvrtka)."""
    env = Env(tmp_path)
    thursday = et(3, 15, 0)
    env.writer.write_features("ES", thursday.date(), [_feature(thursday)])
    for minute in (0, 10, 20):
        env.setup_row(created=et(3, 14, minute), closed=et(3, 14, minute + 5), status="closed_stop")
    friday = et(4, 9, 0)
    env.writer.write_features("ES", friday.date(), [_feature(friday)])

    engine = await env.restart(et(4, 15, 10))
    assert [item.ts for item in engine._history] == [friday]  # noqa: SLF001
    assert engine._last_created == {}  # noqa: SLF001
    assert engine._direction_stops == {}  # noqa: SLF001
    assert engine._direction_blocked("long", et(4, 15, 11)) is False  # noqa: SLF001


@pytest.mark.parametrize(
    ("restart", "expected"),
    [
        # Neděle 17:00 CT = otevření seance pondělí 7. 12.: páteční, sobotní ani
        # nedělní minuty a setupy se nenačtou, začíná se prázdný
        (et(6, 18, 0), 0),
        # Pondělí 10:00 ET: jen minuty od nedělního otevření
        (et(7, 10, 0), 1),
    ],
)
async def test_sobotni_a_nedelni_seance_se_nenacte(
    tmp_path: Path, restart: dt.datetime, expected: int
) -> None:
    env = Env(tmp_path)
    stamps = [et(4, 15, 0), et(5, 10, 0), et(6, 17, 59)]  # pátek, sobota, neděle 16:59 CT
    for ts in stamps:
        env.writer.write_features("ES", ts.date(), [_feature(ts)])
        env.setup_row(
            created=ts - dt.timedelta(minutes=10),
            closed=ts - dt.timedelta(minutes=5),
            status="closed_stop",
        )
    monday_open = et(6, 18, 1)
    if expected:
        env.writer.write_features("ES", monday_open.date(), [_feature(monday_open)])

    engine = await env.restart(restart)
    assert len(engine._history) == expected  # noqa: SLF001
    assert engine._last_created == {}  # noqa: SLF001
    assert engine._direction_stops == {}  # noqa: SLF001


# ── Chyby čtení ───────────────────────────────────────────────────────


async def test_chyba_cteni_features_ohlasi_a_stav_z_db_navaze(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """AC 5: nečitelný feature log = chyba v logu, historie prázdná, start jede
    a stav ze setupů se naváže; nic se nevymýšlí."""
    env = Env(tmp_path)
    env.setup_row(created=et(2, 15, 0), closed=et(2, 15, 2), status="closed_target", outcome_r=2.0)

    def broken(expiry: str, start: dt.datetime, end: dt.datetime) -> Sequence[FeatureRow]:
        raise OSError("partice nejde přečíst")

    engine = env.engine()
    with caplog.at_level(logging.ERROR, logger="gexlens_engine.setups"):
        await engine.restore_session(et(2, 15, 5), EXPIRY, broken)
    assert "feature log seance nejde přečíst" in caplog.text
    assert len(engine._history) == 0  # noqa: SLF001
    assert engine._last_created == {"failed_break": et(2, 15, 0)}  # noqa: SLF001


async def test_chyba_cteni_db_ohlasi_a_historie_navaze(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = Env(tmp_path)
    ts = et(2, 15, 0)
    env.writer.write_features("ES", ts.date(), [_feature(ts)])

    def broken(symbol: str, since: dt.datetime) -> list[object]:
        raise RuntimeError("PG nedostupná")

    engine = env.engine()
    monkeypatch.setattr(engine.repository, "session_rows", broken)
    with caplog.at_level(logging.ERROR, logger="gexlens_engine.setups"):
        await engine.restore_session(et(2, 15, 5), EXPIRY, env.read_features)
    assert "setupy seance nejde přečíst" in caplog.text
    assert [item.ts for item in engine._history] == [ts]  # noqa: SLF001
    assert engine._last_created == {}  # noqa: SLF001


async def test_restart_v_teze_minute_radek_historie_nahradi(tmp_path: Path) -> None:
    """Restart v minutě, kterou předchozí proces už zapsal: živý řádek ji v historii
    nahradí (upsert feature logu per `ts`), dvě minuty téhož času nevzniknou."""
    env = Env(tmp_path)
    fake = FakeRuntime()
    first = et(2, 15, 0)
    await run_minutes(env.engine(), fake, first, 3)  # 15:00–15:02

    engine = await env.restart(et(2, 15, 2))
    now = et(2, 15, 2)
    await engine.on_minute(now, 7505.0, [bar_at(now)], cast(EngineRuntime, fake))
    history = list(engine._history)  # noqa: SLF001
    assert [item.ts for item in history] == [first + dt.timedelta(minutes=i) for i in range(3)]
    # Tisky okna restartu chybí i bez vypadlé minuty → CumΔ přes restart je mezera
    assert history[-1].cum_gap_before is True
    assert history[-2].cum_gap_before is False
