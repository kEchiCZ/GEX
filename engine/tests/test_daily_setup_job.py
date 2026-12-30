"""Denní setup „Slabý závěr“ — úložiště a úloha na pozadí (#2055, ADR-0064 body 5, 7 a 9).

Jen syntetické minuty v particích `derived/{symbol}/bars` a sqlite místo PG: z dat po
25. 11. 2026 se před prvním výpočtem (fáze 5, #2060) nic nepočítá. Čisté funkce ověřuje
`test_daily_setups.py`.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import logging
import threading
import time
from collections.abc import Iterable, Sequence
from dataclasses import replace
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from sqlalchemy import create_engine, insert, select, update
from sqlalchemy.engine import Engine
from test_daily_setups import M, et, flat

from gexlens_engine.background import BackgroundJob
from gexlens_engine.compute import daily_setup_positioning as dp
from gexlens_engine.compute import daily_setups as ds
from gexlens_engine.compute.marketclock import is_market_closed
from gexlens_engine.compute.settle import (
    next_trading_session,
    session_bounds,
    settle_ts,
)
from gexlens_engine.compute.setups import SetupParams
from gexlens_engine.config import Settings
from gexlens_engine.daily_setups import (
    HALT_ERROR,
    HALT_ROLL,
    PREVIEW_INTERVAL,
    WAIT_BACKFILL,
    WAIT_NO_CONTRACT,
    WAIT_NO_PIPELINE,
    WAIT_ROLL,
    DailySetupJob,
    MinuteReader,
    PipelineView,
    PositioningInputs,
    another_pass_before,
    micro_fee_at,
    partition_reader,
    pipeline_views,
    roll_inputs,
)
from gexlens_engine.ibkr.contract_history import HistoryNeed
from gexlens_engine.storage.daily_setups_store import (
    DailySetupConflict,
    DailySetupRepository,
    RollRow,
    TradeRow,
    daily_setup_bars,
    daily_setup_rolls,
    daily_setup_state,
    daily_setup_trades,
    state_from_json,
    state_to_json,
)
from gexlens_engine.storage.parquet_store import BARS_SCHEMA, bar_partition_day
from gexlens_engine.storage.setup_params_store import SetupParamsRepository, setup_params_table

MINUTE = dt.timedelta(minutes=1)


def utc(year: int, month: int, day: int, hour: int = 0, minute: int = 0) -> dt.datetime:
    return dt.datetime(year, month, day, hour, minute, tzinfo=dt.UTC)


FEE = 1.22  # poplatek mikra → náklad 1 MES 3,72 $

#: Denní bary (open, maximum, minimum, závěr)
BASE = (5000.0, 5020.0, 4980.0, 5000.0)
WEAK = (5000.0, 5010.0, 4950.0, 4955.0)  # IBS = 5 / 60

HISTORY = ds.trading_days(ds.history_start(), dt.date(2026, 11, 25))
FRI_27 = dt.date(2026, 11, 27)  # první den s rozhodnutím: zkrácená seance po Dni díkůvzdání
MON_30 = dt.date(2026, 11, 30)
TUE_1 = dt.date(2026, 12, 1)
WED_2 = dt.date(2026, 12, 2)
THU_3 = dt.date(2026, 12, 3)
FRI_4 = dt.date(2026, 12, 4)
MON_7 = dt.date(2026, 12, 7)
ROLL_TS = utc(2026, 12, 10, 21, 1)  # 16:01 ET, minutu po settle
ROLL_GAP = 60.0
#: Kontrakt, který pipeline v testech sleduje: stejný jako poslední řádek z `add_roll`
CONTRACT = "202703"


def views(**done: bool) -> dict[str, PipelineView]:
    """Snímek běžících pipeline: symbol → skončilo startovní doplnění barů."""
    return {
        symbol: PipelineView(backfill_done=flag, contract=CONTRACT) for symbol, flag in done.items()
    }


class Clock:
    """Hodiny úlohy, které test posouvá."""

    def __init__(self, now: dt.datetime) -> None:
        self.now = now

    def __call__(self) -> dt.datetime:
        return self.now


def day_minutes(
    day: dt.date, o: float, h: float, lo: float, c: float, *, shift: float = 0.0
) -> list[M]:
    """Minuty baru dne s daným open, maximem, minimem a závěrem; bar vyjde úplný.

    První minuta baru (i po svátku), první minuta vlastní seance, maximum, minimum, poslední
    minuta před settle a minuta po settle. `shift` posune skutečné ceny (jiný kontrakt).
    """
    settle = settle_ts(day)
    points = {
        ds.bar_start(day): o,
        session_bounds(day)[0]: o,
        settle - 180 * MINUTE: h,
        settle - 120 * MINUTE: lo,
        settle - MINUTE: c,
        settle + 10 * MINUTE: c,
    }
    return [flat(ts, price + shift) for ts, price in sorted(points.items())]


def write_minutes(derived: Path, symbol: str, minutes: Iterable[M]) -> None:
    """Zapíše minuty do partic barů podle UTC dne; minuta téhož času nahradí starší."""
    by_day: dict[dt.date, dict[dt.datetime, M]] = {}
    for minute in minutes:
        by_day.setdefault(bar_partition_day(minute.ts), {})[minute.ts] = minute
    for day, fresh in by_day.items():
        path = derived / symbol / "bars" / f"{day.isoformat()}.parquet"
        path.parent.mkdir(parents=True, exist_ok=True)
        rows: dict[dt.datetime, dict[str, object]] = {}
        if path.exists():
            for row in pq.read_table(path, schema=BARS_SCHEMA).to_pylist():
                rows[row["ts_min"]] = row
        for ts, minute in fresh.items():
            rows[ts] = {
                "ts_min": ts,
                "open": minute.open,
                "high": minute.high,
                "low": minute.low,
                "close": minute.close,
                "volume": 1.0,
                "source": minute.source,
            }
        table = pa.Table.from_pylist([rows[ts] for ts in sorted(rows)], schema=BARS_SCHEMA)
        pq.write_table(table, path)


def write_history(derived: Path, symbol: str = "ES") -> None:
    for day in HISTORY:
        write_minutes(derived, symbol, day_minutes(day, *BASE))


def make_db(tmp_path: Path, name: str = "daily.sqlite") -> Engine:
    return create_engine(f"sqlite+pysqlite:///{tmp_path / name}")


def make_repository(db: Engine) -> DailySetupRepository:
    repository = DailySetupRepository(db)
    repository.ensure_schema()
    return repository


def add_roll(db: Engine, symbol: str = "ES", **values: object) -> None:
    """Řádek přepnutí, jak ho zapíše fáze 2c; výchozí je ověřené prosincové přepnutí bez mezery."""
    row: dict[str, object] = {
        "symbol": symbol,
        "new_contract": "202703",
        "old_contract": "202612",
        "detected_at": utc(2026, 12, 10, 21, 1),
        "boundary_ts": ROLL_TS,
        "gap": 0.0,
        "excluded": [],
        "assigned": [],
        "verified_through": None,
        "verified_at": utc(2026, 12, 11, 22, 20),
        "halt_reason": None,
    }
    row.update(values)
    with db.begin() as conn:
        conn.execute(insert(daily_setup_rolls).values(**row))


class NoPositioning:
    """Vstupy pravidel v2, které nic nenesou: žádný řetěz, žádný log, prázdný archiv OI."""

    def levels(self, symbol: str, expiry: dt.date, utc_day: dt.date) -> dp.MissingSource:
        return "no_chain"

    def max_pain_log(self, symbol: str, expiry: dt.date, utc_day: dt.date) -> dp.MissingSource:
        return "no_partition"

    def oi(self, symbol: str, expiry: dt.date, day: dt.date) -> dict[tuple[float, str], float]:
        return {}


def make_job(
    tmp_path: Path,
    clock: Clock,
    db: Engine,
    *,
    reader: MinuteReader | None = None,
    symbols: Sequence[str] = ("ES",),
    positioning: PositioningInputs | None = None,
) -> DailySetupJob:
    return DailySetupJob(
        make_repository(db),
        read_minutes=reader or partition_reader(tmp_path),
        positioning=positioning or NoPositioning(),
        fee_at=lambda _ts: FEE,
        clock=clock,
        symbols=symbols,
    )


def after_decision(day: dt.date) -> dt.datetime:
    """Půl minuty po nejdřívějším čase uzavření dne."""
    return ds.decision_time(day) + dt.timedelta(seconds=30)


def bars_of(db: Engine, symbol: str = "ES") -> list[dict[str, object]]:
    return DailySetupRepository(db).list_bars(symbol)


def trades_of(db: Engine, symbol: str = "ES") -> list[TradeRow]:
    return DailySetupRepository(db).list_trades(symbol)


def status_of(db: Engine, symbol: str = "ES") -> tuple[str, str | None]:
    row = DailySetupRepository(db).status(symbol)
    assert row is not None
    return row.status, row.reason


def without_times(rows: Sequence[dict[str, object]]) -> list[dict[str, object]]:
    return [{key: value for key, value in row.items() if key != "computed_at"} for row in rows]


# ── scénář: historie a týden po začátku měření ───────────────────────────────
#: Bary od 27. 11. 2026: slabý závěr → vstup → výstup pravidlem, časem i stopem, neprovedený
#: signál (open pod stopem, chybějící vstupní minuta) a obchod přes hranici rollu
SCRIPT: dict[dt.date, tuple[float, float, float, float]] = {
    FRI_27: WEAK,  # signál
    MON_30: (4960.0, 5010.0, 4955.0, 5005.0),  # vstup 4960, IBS 0,91 → výstup pravidlem
    TUE_1: (5005.0, 5010.0, 4950.0, 4955.0),  # výstup 5005; slabý závěr → signál
    WED_2: (4960.0, 4990.0, 4940.0, 4955.0),  # vstup 4960, IBS 0,30
    THU_3: (4955.0, 4985.0, 4945.0, 4960.0),  # IBS 0,375, druhý den → výstup časem
    FRI_4: (4960.0, 4970.0, 4900.0, 4905.0),  # výstup 4960; slabý závěr → signál
    MON_7: (4910.0, 4915.0, 4700.0, 4720.0),  # vstup 4910, minimum pod stopem → stop; signál
    dt.date(2026, 12, 8): (4500.0, 4760.0, 4490.0, 4750.0),  # open pod stopem → neprovedený
    dt.date(2026, 12, 9): (4750.0, 4760.0, 4690.0, 4695.0),  # signál
    dt.date(2026, 12, 10): (4700.0, 4730.0, 4680.0, 4700.0),  # vstup 4700; po settle roll
    dt.date(2026, 12, 11): (4700.0, 4720.0, 4660.0, 4690.0),  # druhý den → výstup časem
    dt.date(2026, 12, 14): (4690.0, 4700.0, 4640.0, 4645.0),  # výstup; signál
    dt.date(2026, 12, 15): (4650.0, 4700.0, 4640.0, 4690.0),  # vstupní minuta chybí
    dt.date(2026, 12, 16): (4690.0, 4700.0, 4650.0, 4655.0),  # signál čeká
}
LAST = dt.date(2026, 12, 16)


def script_minutes(day: dt.date) -> list[M]:
    """Minuty dne ze scénáře ve skutečných cenách: od hranice rollu o mezeru výš."""
    minutes = [
        flat(m.ts, m.open + (ROLL_GAP if m.ts >= ROLL_TS else 0.0))
        for m in day_minutes(day, *SCRIPT[day])
    ]
    if day == dt.date(2026, 12, 15):
        # Vstupní minuta chybí: bar začíná o minutu později
        entry = ds.first_scheduled_minute(day)
        minutes = [flat(entry + MINUTE, minutes[0].open), *minutes[1:]]
    return minutes


def run_retro(tmp_path: Path, name: str = "retro") -> Engine:
    """Všechny partice hotové, jeden běh po posledním dni scénáře."""
    derived = tmp_path / name
    write_history(derived)
    for day in SCRIPT:
        write_minutes(derived, "ES", script_minutes(day))
    db = make_db(tmp_path, f"{name}.sqlite")
    make_repository(db)
    add_roll(db, gap=ROLL_GAP)
    job = make_job(derived, Clock(after_decision(LAST)), db)
    job.run(views(ES=True))
    return db


# ── úložiště ─────────────────────────────────────────────────────────────────
def test_stav_rady_projde_jsonem_beze_zmeny() -> None:
    signal = ds.Signal(
        FRI_27, 1 / 12, 41.0 / 3, 4852.5, utc(2026, 11, 27, 18, 30) + dt.timedelta(seconds=1)
    )
    boundary = ds.RollBoundary(ROLL_TS, 63.123456789012345)
    trade = ds.Trade(signal, utc(2026, 11, 29, 23), 4960.1, 3.72, (boundary,))
    for state in (
        ds.State(),
        ds.State(signal=signal, fill_from=utc(2026, 11, 29, 23), closed=FRI_27),
        ds.State(
            trade=trade,
            exit_reason="time",
            fill_from=utc(2026, 11, 30, 23),
            evaluated_to=utc(2026, 11, 30, 21, 59),
            closed=MON_30,
        ),
    ):
        assert state_from_json(state_to_json(state)) == state


def test_uzavreny_den_nejde_zapsat_podruhe_a_skonceny_radek_nejde_zmenit(tmp_path: Path) -> None:
    db = run_retro(tmp_path)
    repository = DailySetupRepository(db)
    state = repository.checkpoint("ES")
    assert state is not None and state.closed == LAST
    stamp = utc(2027, 1, 1)
    bars, trades = bars_of(db), trades_of(db)

    # Den, který v záznamu už je: výpočet vyšel ze staršího stavu
    stale = ds.State(closed=dt.date(2026, 12, 14))
    result = ds.DayResult(ds.State(closed=dt.date(2026, 12, 15)), None, [])
    with pytest.raises(DailySetupConflict, match="uzavřený do 2026-12-16"):
        repository.close_day(
            "ES",
            dt.date(2026, 12, 15),
            before=stale,
            result=result,
            computed_at=stamp,
            started_at=stamp,
        )
    # Skončený obchod: řádek není čekající ani otevřený, zápis dalšího dne se celý vrátí
    closed = next(row for row in trades if row.status == "closed")
    signal = ds.Signal(closed.signal_day, closed.ibs, closed.atr, closed.stop)
    reopened = ds.State(
        trade=ds.Trade(signal, utc(2026, 12, 17, 23), 1.0, 3.72), closed=dt.date(2026, 12, 17)
    )
    before = ds.State(signal=signal, closed=LAST)
    with pytest.raises(DailySetupConflict, match="není čekající ani otevřený"):
        repository.close_day(
            "ES",
            dt.date(2026, 12, 17),
            before=before,
            result=ds.DayResult(reopened, None, []),
            computed_at=stamp,
            started_at=stamp,
        )
    assert bars_of(db) == bars and trades_of(db) == trades
    assert repository.checkpoint("ES") == state


def test_verze_parametru_platna_v_case_vstupu(tmp_path: Path) -> None:
    db = make_db(tmp_path)
    repository = SetupParamsRepository(db)
    repository.ensure_schema()
    fallback = SetupParams(fee_per_micro_contract_usd=9.0)
    assert micro_fee_at(None, fallback)(utc(2026, 12, 1)) == 9.0
    assert micro_fee_at(repository, fallback)(utc(2026, 12, 1)) == 9.0  # prázdná tabulka

    first = repository.save(SetupParams(fee_per_micro_contract_usd=1.22), note="a", created_by="t")
    second = repository.save(SetupParams(fee_per_micro_contract_usd=2.0), note="b", created_by="t")
    with db.begin() as conn:
        table = setup_params_table
        conn.execute(
            update(table).where(table.c.id == first.version).values(created_ts=utc(2026, 9, 1))
        )
        conn.execute(
            update(table).where(table.c.id == second.version).values(created_ts=utc(2026, 12, 5))
        )
    fee = micro_fee_at(repository, fallback)
    assert fee(utc(2026, 11, 29, 23)) == 1.22  # platí verze založená před vstupem
    assert fee(utc(2026, 12, 5)) == 2.0
    assert fee(utc(2026, 8, 1)) == 1.22  # před první verzí platí první
    assert ds.trade_cost_usd("ES", fee(utc(2026, 11, 29, 23))) == pytest.approx(3.72)


# ── tabulka přepnutí ─────────────────────────────────────────────────────────
#: Ověřené prosincové přepnutí s mezerou
VERIFIED = RollRow(
    symbol="ES",
    new_contract="202703",
    old_contract="202612",
    detected_at=utc(2026, 12, 10, 21, 1),
    boundary_ts=ROLL_TS,
    gap=ROLL_GAP,
    excluded=(),
    verified_through=None,
    verified_at=utc(2026, 12, 11, 22, 20),
    halt_reason=None,
)


def test_radky_prepnuti_davaji_hranice_vyrazene_minuty_a_meze() -> None:
    assert roll_inputs([]).start is None

    verified = roll_inputs([replace(VERIFIED, excluded=(utc(2026, 11, 29, 23),))])
    assert verified.boundaries == (ds.RollBoundary(ROLL_TS, ROLL_GAP),)
    assert verified.excluded == frozenset({utc(2026, 11, 29, 23)})
    assert verified.start == ds.history_start() == dt.date(2026, 10, 29)
    assert not verified.verifying and verified.halt is None

    # Ověřování běží: smí se jen dny, které prošly; hranice do té doby nenastala
    unverified = replace(VERIFIED, boundary_ts=None, gap=None, verified_at=None)
    waiting = roll_inputs([replace(unverified, verified_through=MON_30)])
    assert waiting.verifying and waiting.verified_through == MON_30 and waiting.boundaries == ()
    assert roll_inputs([unverified]).verified_through is None

    # První řádek bez starého kontraktu je výchozí stav: dny před ním se nedopočítávají
    first = replace(unverified, old_contract=None, detected_at=utc(2027, 1, 5, 15))
    initial = roll_inputs([first])
    assert initial.start == dt.date(2027, 1, 5) and initial.boundaries == ()
    assert not initial.verifying

    halted = roll_inputs([replace(VERIFIED, halt_reason="mezeru nejde změřit")])
    assert halted.halt == "mezeru nejde změřit"
    with pytest.raises(ValueError, match="hranice a mezera"):
        roll_inputs([replace(VERIFIED, gap=None)])


# ── zpětný dopočet a výpočet den po dni ──────────────────────────────────────
def test_zpetny_dopocet_da_stejne_bary_a_obchody_jako_vypocet_den_po_dni(tmp_path: Path) -> None:
    retro = run_retro(tmp_path)

    derived = tmp_path / "live"
    write_history(derived)
    live = make_db(tmp_path, "live.sqlite")
    make_repository(live)
    add_roll(live, gap=ROLL_GAP)
    clock = Clock(after_decision(HISTORY[0]))
    job = make_job(derived, clock, live)
    for day in [*HISTORY, *SCRIPT]:
        if day in SCRIPT:
            write_minutes(derived, "ES", script_minutes(day))
        clock.now = after_decision(day)
        job.run(views(ES=True))

    retro_bars, live_bars = bars_of(retro), bars_of(live)
    assert [row["day"] for row in retro_bars] == [*HISTORY, *SCRIPT]
    assert without_times(retro_bars) == without_times(live_bars)
    retro_trades = trades_of(retro)
    assert [(r.signal_day, r.status, r.reason) for r in retro_trades] == [
        (FRI_27, "closed", "rule"),
        (TUE_1, "closed", "time"),
        (FRI_4, "closed", "stop"),
        (MON_7, "unfilled", "stop"),
        (dt.date(2026, 12, 9), "closed", "time"),
        (dt.date(2026, 12, 14), "unfilled", "missing"),
        (LAST, "pending", None),
    ]
    # Zpětný dopočet čas uzavření nemá, výpočet den po dni ano; jinak jsou řádky stejné
    assert all(row.decided_at is None for row in retro_trades)
    live_trades = trades_of(live)
    assert [row.decided_at for row in live_trades] == [
        after_decision(row.signal_day) for row in live_trades
    ]
    assert [replace(row, decided_at=None) for row in live_trades] == retro_trades

    # Zkrácená seance po svátku, víkend a hranice rollu ze zapsaného řádku
    first = retro_trades[0]
    assert first.entry_ts == utc(2026, 11, 29, 23) and first.entry == 4960.0  # neděle 18:00 ET
    assert first.exit_ts == utc(2026, 11, 30, 23) and first.exit == 5005.0
    assert first.cost == pytest.approx(3.72) and first.rolls == ()
    stopped = retro_trades[2]
    assert stopped.exit == 4700.0 and stopped.exit_ts == settle_ts(MON_7) - 120 * MINUTE
    across = retro_trades[4]
    assert across.rolls == (ds.RollBoundary(ROLL_TS, ROLL_GAP),)
    # Ceny jsou upravené: bar po hranici rollu je o mezeru níž než uložené minuty
    after_roll = next(row for row in retro_bars if row["day"] == dt.date(2026, 12, 11))
    assert (after_roll["open"], after_roll["close"]) == (4700.0, 4690.0)
    assert after_roll["gap_sum"] == ROLL_GAP
    early = next(row for row in retro_bars if row["day"] == FRI_27)
    assert early["close_ts"] == et(2026, 11, 27, 12, 59) and early["incomplete"] is False


def test_opakovany_beh_nic_nezdvoji_ani_neprepise(tmp_path: Path) -> None:
    db = run_retro(tmp_path)
    bars, trades = bars_of(db), trades_of(db)
    status = DailySetupRepository(db).status("ES")
    derived = tmp_path / "retro"

    # Týž běh znovu, nová instance úlohy (restart enginu) a o dvě minuty později
    clock = Clock(after_decision(LAST))
    for _ in range(2):
        job = make_job(derived, clock, db)
        job.run(views(ES=True))
        job.run(views(ES=True))
        clock.now += 2 * MINUTE
    assert bars_of(db) == bars and trades_of(db) == trades

    # Minuta doplněná do uzavřeného dne záznam nezmění (nižší minimum, jiný závěr)
    write_minutes(derived, "ES", [flat(settle_ts(MON_30) - MINUTE, 4000.0)])
    make_job(derived, clock, db).run(views(ES=True))
    assert bars_of(db) == bars and trades_of(db) == trades
    again = DailySetupRepository(db).status("ES")
    assert again is not None and status is not None
    assert (again.status, again.evaluated_to) == (status.status, status.evaluated_to)


def test_zpetny_dopocet_po_restartu_uprostred_zustava_bez_casu(tmp_path: Path) -> None:
    derived = tmp_path / "restart"
    write_history(derived)
    for day in SCRIPT:
        write_minutes(derived, "ES", script_minutes(day))
    db = make_db(tmp_path)
    make_repository(db)
    add_roll(db, gap=ROLL_GAP)
    clock = Clock(after_decision(LAST))
    read = partition_reader(derived)

    def crashing(symbol: str, start: dt.datetime, end: dt.datetime) -> Sequence[ds.StoredMinute]:
        if end == ds.bar_end(WED_2):
            raise OSError("partice nejde přečíst")
        return read(symbol, start, end)

    make_job(derived, clock, db, reader=crashing).run(views(ES=True))
    assert [row["day"] for row in bars_of(db)][-1] == TUE_1
    assert status_of(db) == ("halted", HALT_ERROR)

    # Restart o den později: dny skončily před prvním během, čas uzavření nemají
    clock.now = after_decision(dt.date(2026, 12, 17)) - dt.timedelta(hours=2)
    make_job(derived, clock, db).run(views(ES=True))
    reference = run_retro(tmp_path, "reference")
    assert without_times(bars_of(db)) == without_times(bars_of(reference))
    assert trades_of(db) == trades_of(reference)
    assert all(row.decided_at is None for row in trades_of(db))
    assert status_of(db) == ("running", None)


# ── bar po svátku ────────────────────────────────────────────────────────────
def test_bar_po_svatku_cte_tri_partice_utc_a_pauzu_vynecha(tmp_path: Path) -> None:
    write_history(tmp_path)
    start = ds.bar_start(FRI_27)
    assert start == utc(2026, 11, 25, 23)  # středa 18:00 ET: open sváteční seance
    assert ds.bar_end(FRI_27) == utc(2026, 11, 27, 18, 15)
    minutes = [
        flat(start - 30 * MINUTE, 6000.0),  # denní pauza před barem: do baru nepatří
        flat(start, 5001.0),  # partice 25. 11.
        flat(utc(2026, 11, 26, 15), 5030.0),  # sváteční seance, partice 26. 11.
        flat(session_bounds(FRI_27)[0], 5002.0),
        flat(utc(2026, 11, 27, 14), 4990.0),  # partice 27. 11.
        flat(settle_ts(FRI_27) - MINUTE, 4995.0),
        flat(ds.bar_end(FRI_27) + 5 * MINUTE, 3000.0),  # po konci obchodování: další den
    ]
    write_minutes(tmp_path, "ES", minutes)
    days = sorted({bar_partition_day(minute.ts) for minute in minutes[1:6]})
    assert days == [dt.date(2026, 11, 25), dt.date(2026, 11, 26), FRI_27]

    db = make_db(tmp_path)
    make_repository(db)
    add_roll(db)
    make_job(tmp_path, Clock(after_decision(FRI_27)), db).run(views(ES=True))
    bar = bars_of(db)[-1]
    assert bar["day"] == FRI_27
    assert (bar["open"], bar["high"], bar["low"], bar["close"]) == (5001.0, 5030.0, 4990.0, 4995.0)
    assert bar["minutes"] == 5 and bar["first_ts"] == start and bar["incomplete"] is False


# ── tabulka přepnutí a pipeline jako brána ───────────────────────────────────
def test_den_bez_overene_hranice_se_nevyhodnoti_a_stav_nese_duvod(tmp_path: Path) -> None:
    write_history(tmp_path)
    write_minutes(tmp_path, "ES", day_minutes(FRI_27, *WEAK))
    db = make_db(tmp_path)
    make_repository(db)
    clock = Clock(after_decision(FRI_27))
    job = make_job(tmp_path, clock, db)

    # Pipeline bez expirace front kontraktu: neví se, který kontrakt se měří
    job.run({"ES": PipelineView(backfill_done=True, contract=None)})
    assert bars_of(db) == [] and status_of(db) == ("waiting", WAIT_NO_CONTRACT)
    assert DailySetupRepository(db).rolls("ES") == []

    # Řádek přepnutí bez hranice: ověřování neprošlo žádný den
    add_roll(db, boundary_ts=None, gap=None, verified_at=None)
    job.run(views(ES=True))
    assert bars_of(db) == [] and status_of(db) == ("waiting", WAIT_ROLL)

    # Ověřování prošlo historii: ta se uzavře, den za ní čeká dál
    with db.begin() as conn:
        conn.execute(update(daily_setup_rolls).values(verified_through=HISTORY[-1]))
    job.run(views(ES=True))
    assert [row["day"] for row in bars_of(db)] == HISTORY
    assert status_of(db) == ("waiting", WAIT_ROLL)

    # Záznam stojí s důvodem z řádku
    with db.begin() as conn:
        conn.execute(update(daily_setup_rolls).values(halt_reason="mezeru nejde změřit"))
    job.run(views(ES=True))
    row = DailySetupRepository(db).status("ES")
    assert row is not None
    assert (row.status, row.reason, row.detail) == ("halted", HALT_ROLL, "mezeru nejde změřit")
    assert [row["day"] for row in bars_of(db)] == HISTORY

    # Ověřování skončilo: den se uzavře
    with db.begin() as conn:
        conn.execute(
            update(daily_setup_rolls).values(
                halt_reason=None,
                boundary_ts=ROLL_TS,
                gap=ROLL_GAP,
                verified_at=utc(2026, 12, 11, 22, 20),
            )
        )
    job.run(views(ES=True))
    assert bars_of(db)[-1]["day"] == FRI_27 and status_of(db) == ("running", None)


def test_bez_bezici_pipeline_se_symbol_nevyhodnocuje(tmp_path: Path) -> None:
    write_history(tmp_path)
    db = make_db(tmp_path)
    make_repository(db)
    add_roll(db)
    job = make_job(tmp_path, Clock(after_decision(HISTORY[-1])), db, symbols=("ES", "NQ"))
    write_history(tmp_path, "NQ")
    add_roll(db, "NQ")
    job.run(views(NQ=True))
    # Jeden průchod bez pipeline (roll expirace opcí v settle) stav nemění, jen se nepočítá
    assert bars_of(db, "ES") == [] and DailySetupRepository(db).status("ES") is None
    assert [row["day"] for row in bars_of(db, "NQ")] == HISTORY
    job.run(views(NQ=True))
    assert bars_of(db, "ES") == [] and status_of(db, "ES") == ("waiting", WAIT_NO_PIPELINE)
    job.run(views(ES=True, NQ=True))
    assert [row["day"] for row in bars_of(db, "ES")] == HISTORY
    assert status_of(db, "ES") == ("running", None)

    # Minutu bez pipeline po běžícím stavu úloha nezapíše
    job.run(views(NQ=True))
    assert status_of(db, "ES") == ("running", None)


def test_stojici_zaznam_je_videt_hned_i_kdyz_neni_co_pocitat(tmp_path: Path) -> None:
    clock = Clock(after_decision(HISTORY[-1]))
    db, job = prepared(tmp_path, clock)
    clock.now += 60 * MINUTE  # žádný den k uzavření, žádná pozice
    job.run(views(ES=True))
    assert status_of(db) == ("running", None)
    with db.begin() as conn:
        conn.execute(
            update(daily_setup_rolls).values(halt_reason="pipeline sleduje starší kontrakt")
        )
    clock.now += MINUTE
    job.run(views(ES=True))
    row = DailySetupRepository(db).status("ES")
    assert row is not None
    assert (row.status, row.reason, row.detail) == (
        "halted",
        HALT_ROLL,
        "pipeline sleduje starší kontrakt",
    )


def test_po_restartu_zustava_cas_posledni_minuty_i_nahled(tmp_path: Path) -> None:
    clock = Clock(after_decision(HISTORY[-1]))
    db, job = prepared(tmp_path, clock)
    write_minutes(tmp_path, "ES", day_minutes(FRI_27, *BASE))
    clock.now = after_decision(FRI_27)
    job.run(views(ES=True))
    last_minute = settle_ts(FRI_27) + 10 * MINUTE
    closed = DailySetupRepository(db).status("ES")
    assert closed is not None and closed.evaluated_to == last_minute and closed.preview is None

    # Restart bez pozice, nic není na řadě: čas poslední vyhodnocené minuty zůstává
    clock.now += 30 * MINUTE
    make_job(tmp_path, clock, db).run(views(ES=True))
    after = DailySetupRepository(db).status("ES")
    assert after is not None and after.evaluated_to == last_minute
    assert (after.status, after.updated_at) == ("running", closed.updated_at)  # nic se nepřepsalo

    # Otevřený obchod v náhledu, restart bez pipeline: náhled i čas zůstávají
    write_minutes(tmp_path, "ES", day_minutes(MON_30, *WEAK))
    clock.now = after_decision(MON_30)
    job = make_job(tmp_path, clock, db)
    job.run(views(ES=True))
    entry = ds.first_scheduled_minute(TUE_1)
    write_minutes(tmp_path, "ES", [flat(entry, 4960.0)])
    clock.now = entry + PREVIEW_INTERVAL
    job.run(views(ES=True))
    shown = DailySetupRepository(db).status("ES")
    assert shown is not None and shown.preview is not None
    assert (shown.preview.status, shown.evaluated_to) == ("open", entry)

    restarted = make_job(tmp_path, clock, db)
    for _ in range(2):
        clock.now += MINUTE
        restarted.run({})
    kept = DailySetupRepository(db).status("ES")
    assert kept is not None and (kept.status, kept.reason) == ("waiting", WAIT_NO_PIPELINE)
    assert kept.preview == shown.preview and kept.evaluated_to == entry


def test_chyba_po_restartu_cas_posledni_minuty_nesmaze(tmp_path: Path) -> None:
    clock = Clock(after_decision(HISTORY[-1]))
    db, _ = prepared(tmp_path, clock)
    before = DailySetupRepository(db).status("ES")
    assert before is not None and before.evaluated_to is not None
    write_minutes(tmp_path, "ES", [flat(settle_ts(FRI_27) - MINUTE, float("nan"))])
    clock.now = after_decision(FRI_27)
    make_job(tmp_path, clock, db).run(views(ES=True))
    failed = DailySetupRepository(db).status("ES")
    assert failed is not None and (failed.status, failed.reason) == ("halted", HALT_ERROR)
    assert failed.evaluated_to == before.evaluated_to


def test_overovani_prepnuti_zastavi_nahled_a_stav_to_rekne(tmp_path: Path) -> None:
    clock = Clock(after_decision(HISTORY[-1]))
    db, job = prepared(tmp_path, clock)
    write_minutes(tmp_path, "ES", day_minutes(FRI_27, *WEAK))
    clock.now = after_decision(FRI_27)
    job.run(views(ES=True))
    entry = ds.first_scheduled_minute(MON_30)
    write_minutes(tmp_path, "ES", [flat(entry, 4960.0)])
    clock.now = entry + PREVIEW_INTERVAL
    job.run(views(ES=True))
    shown = DailySetupRepository(db).status("ES")
    assert shown is not None and shown.preview is not None

    # Zjištěné přepnutí, ověřování prošlo jen do pátku: náhled se nepočítá a starý se nedrží
    with db.begin() as conn:
        conn.execute(update(daily_setup_rolls).values(verified_at=None, verified_through=FRI_27))
    clock.now += PREVIEW_INTERVAL
    job.run(views(ES=True))
    held = DailySetupRepository(db).status("ES")
    assert held is not None and (held.status, held.reason) == ("waiting", WAIT_ROLL)
    assert held.preview is None and held.evaluated_to == entry


def test_uloha_je_do_prvniho_vypoctu_vypnuta() -> None:
    assert Settings.model_fields["daily_setups_enabled"].default is False


class Pipeline:
    """Co úloha čte z `InstrumentPipeline`: stav startovního doplnění a expiraci kontraktu."""

    def __init__(self, done: bool = True, front_expiry: dt.date | None = None) -> None:
        self.startup_backfill_done = lambda: done
        self.front_expiry = front_expiry


def test_snimek_pipeline_nese_stav_doplneni_a_kontraktni_mesic() -> None:
    # Den expirace z IBKR a z definic tastytrade se shodovat nemusí; kontrakt je měsíc
    pipelines = {
        "ES": Pipeline(True, dt.date(2027, 3, 19)),
        "NQ": Pipeline(False, dt.date(2027, 3, 18)),
        "SPY": Pipeline(True),
    }
    assert pipeline_views(pipelines) == {
        "ES": PipelineView(backfill_done=True, contract="202703"),
        "NQ": PipelineView(backfill_done=False, contract="202703"),
        "SPY": PipelineView(backfill_done=True, contract=None),
    }


# ── čas uzavření dne ─────────────────────────────────────────────────────────
def prepared(
    tmp_path: Path, clock: Clock, positioning: PositioningInputs | None = None
) -> tuple[Engine, DailySetupJob]:
    """Historie uzavřená prvním během úlohy v čase `clock`; další dny se uzavírají s časem."""
    write_history(tmp_path)
    db = make_db(tmp_path)
    make_repository(db)
    add_roll(db)
    job = make_job(tmp_path, clock, db, positioning=positioning)
    job.run(views(ES=True))
    assert [row["day"] for row in bars_of(db)] == HISTORY
    return db, job


def test_den_uzavreny_pred_vstupni_minutou_da_cekajici_signal_s_casem(tmp_path: Path) -> None:
    clock = Clock(after_decision(HISTORY[-1]))
    db, job = prepared(tmp_path, clock)
    write_minutes(tmp_path, "ES", day_minutes(FRI_27, *WEAK))
    entry = ds.first_scheduled_minute(MON_30)
    assert entry == utc(2026, 11, 29, 23)

    clock.now = entry - dt.timedelta(seconds=20)  # poslední průchod před vstupní minutou
    job.run(views(ES=True))
    (row,) = trades_of(db)
    assert (row.signal_day, row.status, row.decided_at) == (FRI_27, "pending", clock.now)
    assert row.entry_ts is None and row.reason is None


def test_den_uzavreny_ve_vstupni_minute_da_neprovedeny_signal(tmp_path: Path) -> None:
    clock = Clock(after_decision(HISTORY[-1]))
    db, job = prepared(tmp_path, clock)
    write_minutes(tmp_path, "ES", day_minutes(FRI_27, *WEAK))
    write_minutes(tmp_path, "ES", day_minutes(MON_30, *BASE))
    entry = ds.first_scheduled_minute(MON_30)

    clock.now = entry  # engine naběhl až ve vstupní minutě
    job.run(views(ES=True))
    (row,) = trades_of(db)
    assert (row.status, row.reason, row.decided_at) == ("unfilled", "late", entry)
    assert row.entry_ts == entry and row.entry is None

    # Neprovedený signál se nevezme ani později a další signál neblokuje
    clock.now = after_decision(MON_30)
    job.run(views(ES=True))
    assert trades_of(db) == [row]
    assert bars_of(db)[-1]["day"] == MON_30


def test_po_vypadku_ulohy_plati_skutecny_cas_uzavreni(tmp_path: Path) -> None:
    clock = Clock(after_decision(HISTORY[-1]))
    db, _ = prepared(tmp_path, clock)
    for day in (FRI_27, MON_30):
        write_minutes(tmp_path, "ES", day_minutes(day, *WEAK))

    # Úloha neběžela od středy do úterního rána; první běh už proběhl, dny mají skutečný čas
    clock.now = utc(2026, 12, 1, 9)
    make_job(tmp_path, clock, db).run(views(ES=True))
    late, pending = trades_of(db)
    assert (late.signal_day, late.status, late.reason) == (FRI_27, "unfilled", "late")
    assert (pending.signal_day, pending.status, pending.decided_at) == (
        MON_30,
        "unfilled",
        clock.now,
    )


# ── zavřený trh a chybějící bary ─────────────────────────────────────────────
def test_uzavre_den_o_vikendu_v_pauze_i_po_nedelnim_otevreni_bez_upozorneni(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    saturday = utc(2026, 11, 28, 12)
    pause = et(2026, 11, 30, 17, 20)
    sunday_open = utc(2026, 11, 29, 23) + dt.timedelta(seconds=30)
    assert is_market_closed(saturday) and is_market_closed(pause)
    assert not is_market_closed(sunday_open)

    # Úloha IBKR nepotřebuje: čte jen partice a záznam. Pipeline při výpadku spojení zůstává
    clock = Clock(after_decision(HISTORY[-1]))
    db, job = prepared(tmp_path, clock)
    write_minutes(tmp_path, "ES", day_minutes(FRI_27, *WEAK))
    with caplog.at_level(logging.INFO):
        clock.now = saturday
        job.run(views(ES=True))
        assert bars_of(db)[-1]["day"] == FRI_27 and trades_of(db)[0].status == "pending"

        # Nedělní otevření: vstupní minuta uložená, náhled ukáže vstup; záznam čeká na uzavření
        write_minutes(tmp_path, "ES", [flat(utc(2026, 11, 29, 23), 4960.0)])
        clock.now = sunday_open + PREVIEW_INTERVAL
        job.run(views(ES=True))
        status = DailySetupRepository(db).status("ES")
        assert status is not None and status.preview is not None
        assert (status.preview.status, status.preview.entry) == ("open", 4960.0)
        assert status.evaluated_to == utc(2026, 11, 29, 23)
        assert trades_of(db)[0].status == "pending"

        # Denní pauza po pondělku, ze kterého je uložená jen vstupní minuta: neúplný bar
        clock.now = pause
        job.run(views(ES=True))
        monday = bars_of(db)[-1]
        assert (monday["day"], monday["minutes"], monday["incomplete"]) == (MON_30, 1, True)
        (trade,) = trades_of(db)
        assert (trade.status, trade.entry_ts) == ("open", utc(2026, 11, 29, 23))

        # Úterý bez jediné minuty: den bez baru (mezera dat), obchod běží dál
        clock.now = et(2026, 12, 1, 17, 20)
        job.run(views(ES=True))
    tuesday = bars_of(db)[-1]
    assert tuesday["day"] == TUE_1 and tuesday["close"] is None and tuesday["minutes"] is None
    assert trades_of(db) == [trade]
    assert status_of(db) == ("running", None)
    assert [record for record in caplog.records if record.levelno >= logging.WARNING] == []
    assert "mezera dat" in caplog.text


# ── startovní doplnění barů (rozhodnutí B z 26. 12. 2026) ────────────────────
def test_dalsi_pruchod_pred_vstupni_minutou() -> None:
    entry = utc(2026, 11, 29, 23)
    assert another_pass_before(entry, utc(2026, 11, 29, 22, 58) + dt.timedelta(seconds=59))
    # Průchod ve 22:59 je poslední: další přijde nejdřív ve vstupní minutě
    assert not another_pass_before(entry, utc(2026, 11, 29, 22, 59))
    assert not another_pass_before(entry, utc(2026, 11, 29, 22, 59) + dt.timedelta(seconds=59))
    assert not another_pass_before(entry, entry)
    assert not another_pass_before(entry, entry + MINUTE)


def test_po_startu_ceka_na_startovni_doplneni_a_uzavre_i_z_doplnenych_minut(
    tmp_path: Path,
) -> None:
    clock = Clock(after_decision(HISTORY[-1]))
    db, _ = prepared(tmp_path, clock)
    # Engine spadl před koncem dne: uložené minuty končí dopoledne
    full = day_minutes(FRI_27, *WEAK)
    write_minutes(tmp_path, "ES", full[:3])

    clock.now = after_decision(FRI_27) + 5 * MINUTE  # start enginu, doplnění běží
    job = make_job(tmp_path, clock, db)
    job.run(views(ES=False))
    assert bars_of(db)[-1]["day"] == HISTORY[-1]
    assert status_of(db) == ("waiting", WAIT_BACKFILL)

    write_minutes(tmp_path, "ES", full)  # doplnění zapsalo zbytek dne
    clock.now += 2 * MINUTE
    job.run(views(ES=True))
    bar = bars_of(db)[-1]
    assert bar["day"] == FRI_27 and bar["close"] == 4955.0 and bar["incomplete"] is False
    (row,) = trades_of(db)
    assert (row.status, row.decided_at) == ("pending", clock.now)
    assert status_of(db) == ("running", None)


def test_kdyz_startovni_doplneni_selze_uzavre_hned(tmp_path: Path) -> None:
    clock = Clock(after_decision(HISTORY[-1]))
    db, _ = prepared(tmp_path, clock)
    write_minutes(tmp_path, "ES", day_minutes(FRI_27, *WEAK)[:3])

    clock.now = after_decision(FRI_27) + 5 * MINUTE
    # Selhané nebo zrušené doplnění je pro úlohu skončené: pipeline hlásí True
    make_job(tmp_path, clock, db).run(views(ES=True))
    bar = bars_of(db)[-1]
    # Bar z minut do výpadku: závěr z poslední uložené minuty, příznak „neúplný“
    assert (bar["day"], bar["close"], bar["incomplete"]) == (FRI_27, 5010.0, True)
    assert trades_of(db) == []


def test_kdyz_startovni_doplneni_neskonci_uzavre_pred_vstupni_minutou(tmp_path: Path) -> None:
    clock = Clock(after_decision(HISTORY[-1]))
    db, _ = prepared(tmp_path, clock)
    write_minutes(tmp_path, "ES", day_minutes(FRI_27, *WEAK))
    entry = ds.first_scheduled_minute(MON_30)
    job = make_job(tmp_path, clock, db)

    for moment in (after_decision(FRI_27), utc(2026, 11, 28, 12), entry - 2 * MINUTE):
        clock.now = moment
        job.run(views(ES=False))
        assert bars_of(db)[-1]["day"] == HISTORY[-1]
        assert status_of(db) == ("waiting", WAIT_BACKFILL)

    clock.now = entry - dt.timedelta(seconds=55)  # poslední průchod smyčky před vstupem
    job.run(views(ES=False))
    (row,) = trades_of(db)
    assert (row.status, row.decided_at) == ("pending", clock.now)  # signál je včasný


def test_po_vstupni_minute_ceka_na_doplneni_a_strop_da_dalsi_vstupni_minuta(
    tmp_path: Path,
) -> None:
    """Rozhodnutí vlastníka z 26. 12. 2026 (2 A): engine naběhl až po vstupní minutě."""
    clock = Clock(after_decision(HISTORY[-1]))
    db, _ = prepared(tmp_path, clock)
    full = day_minutes(FRI_27, *WEAK)
    write_minutes(tmp_path, "ES", full[:3])  # engine spadl v pátek před koncem dne
    job = make_job(tmp_path, clock, db)

    # Pondělí ráno, doplnění běží: pátek se neuzavře, dokud doplnění neskončí
    for moment in (utc(2026, 11, 30, 9), utc(2026, 11, 30, 9, 2), utc(2026, 11, 30, 15)):
        clock.now = moment
        job.run(views(ES=False))
        assert bars_of(db)[-1]["day"] == HISTORY[-1] and trades_of(db) == []
        assert status_of(db) == ("waiting", WAIT_BACKFILL)

    # Doplnění zapsalo zbytek pátku a skončilo: bar je z doplněných minut, signál je pozdní
    write_minutes(tmp_path, "ES", full)
    clock.now += MINUTE
    job.run(views(ES=True))
    bar = bars_of(db)[-1]
    assert (bar["day"], bar["close"], bar["incomplete"]) == (FRI_27, 4955.0, False)
    (row,) = trades_of(db)
    assert (row.status, row.reason, row.decided_at) == ("unfilled", "late", clock.now)
    assert status_of(db) == ("running", None)


def test_kdyz_doplneni_po_vstupni_minute_neskonci_uzavre_pred_dalsi_vstupni_minutou(
    tmp_path: Path,
) -> None:
    clock = Clock(after_decision(HISTORY[-1]))
    db, _ = prepared(tmp_path, clock)
    write_minutes(tmp_path, "ES", day_minutes(FRI_27, *WEAK))
    write_minutes(tmp_path, "ES", day_minutes(MON_30, *WEAK))
    job = make_job(tmp_path, clock, db)

    # Doplnění neskončí celé pondělí: po páteční vstupní minutě se čeká dál, i po konci pondělí
    entry = ds.first_scheduled_minute(TUE_1)
    for moment in (utc(2026, 11, 30, 9), after_decision(MON_30), entry - 2 * MINUTE):
        clock.now = moment
        job.run(views(ES=False))
        assert bars_of(db)[-1]["day"] == HISTORY[-1]
        assert status_of(db) == ("waiting", WAIT_BACKFILL)

    # Poslední průchod smyčky před další vstupní minutou uzavře po řadě oba skončené dny
    clock.now = entry - dt.timedelta(seconds=30)
    job.run(views(ES=False))
    assert [row["day"] for row in bars_of(db)[-2:]] == [FRI_27, MON_30]
    late, pending = trades_of(db)
    assert (late.signal_day, late.status, late.reason) == (FRI_27, "unfilled", "late")
    # Pondělní signál je včasný: uzavřen před svou vstupní minutou
    assert (pending.signal_day, pending.status, pending.decided_at) == (
        MON_30,
        "pending",
        clock.now,
    )

    # Po další vstupní minutě se bez doplnění zase čeká: strop dá až ta následující
    write_minutes(tmp_path, "ES", day_minutes(TUE_1, *BASE))
    clock.now = ds.first_scheduled_minute(WED_2) + 5 * MINUTE
    job.run(views(ES=False))
    assert bars_of(db)[-1]["day"] == MON_30 and status_of(db) == ("waiting", WAIT_BACKFILL)


# ── neuzavřený den ───────────────────────────────────────────────────────────
def test_neuzavreny_den_se_pocita_znovu_od_stavu_po_uzavreni_predchoziho_dne(
    tmp_path: Path,
) -> None:
    clock = Clock(after_decision(HISTORY[-1]))
    db, job = prepared(tmp_path, clock)
    write_minutes(tmp_path, "ES", day_minutes(FRI_27, *WEAK))
    clock.now = after_decision(FRI_27)
    job.run(views(ES=True))
    (pending,) = trades_of(db)
    entry = ds.first_scheduled_minute(MON_30)

    def preview() -> TradeRow | None:
        row = DailySetupRepository(db).status("ES")
        assert row is not None
        return row.preview

    assert preview() is None  # signál čeká, náhled se od záznamu neliší

    # Vstupní minutu engine neuložil (výpadek); první uložená minuta je o hodinu později
    write_minutes(tmp_path, "ES", [flat(entry + 60 * MINUTE, 4962.0)])
    clock.now = entry + 61 * MINUTE
    job.run(views(ES=True))
    assert preview() is None  # na pozdější minutě se nevstupuje

    # Doplnění barů zapíše vstupní minutu: vstup se v náhledu objeví
    write_minutes(tmp_path, "ES", [flat(entry, 4960.0)])
    clock.now += PREVIEW_INTERVAL
    job.run(views(ES=True))
    shown = preview()
    assert shown is not None
    assert (shown.status, shown.entry_ts, shown.entry) == ("open", entry, 4960.0)
    assert trades_of(db) == [pending]  # záznam se náhledem nemění

    # Doplněná minuta s minimem pod stopem: stop se objeví zpětně na ní
    stop_minute = M(entry + 30 * MINUTE, 4900.0, 4900.0, 4700.0, 4750.0)
    write_minutes(tmp_path, "ES", [stop_minute])
    clock.now += PREVIEW_INTERVAL
    job.run(views(ES=True))
    shown = preview()
    assert shown is not None
    assert (shown.status, shown.reason, shown.exit_ts) == ("closed", "stop", stop_minute.ts)
    assert shown.exit == pending.stop
    assert trades_of(db) == [pending]

    # Uzavření dne zapíše, co platí z minut uložených v tu chvíli
    write_minutes(tmp_path, "ES", [flat(settle_ts(MON_30) - MINUTE, 4800.0)])
    clock.now = after_decision(MON_30)
    job.run(views(ES=True))
    (closed,) = trades_of(db)
    assert (closed.status, closed.reason, closed.exit_ts) == ("closed", "stop", stop_minute.ts)
    assert (closed.entry_ts, closed.entry, closed.exit) == (entry, 4960.0, pending.stop)
    assert preview() is None
    record = (bars_of(db), trades_of(db))

    # Minuta doplněná až po uzavření dne záznam nezmění (ohlásí ji kontrola před bodem)
    write_minutes(tmp_path, "ES", [M(entry + 10 * MINUTE, 4900.0, 4900.0, 4600.0, 4700.0)])
    clock.now += 10 * MINUTE
    job.run(views(ES=True))
    make_job(tmp_path, clock, db).run(views(ES=True))
    assert (bars_of(db), trades_of(db)) == record


def test_nahled_nejvys_jednou_za_pet_minut_a_bez_pozice_se_necte(tmp_path: Path) -> None:
    clock = Clock(after_decision(HISTORY[-1]))
    read = partition_reader(tmp_path)
    calls: list[dt.datetime] = []

    def counting(symbol: str, start: dt.datetime, end: dt.datetime) -> Sequence[ds.StoredMinute]:
        calls.append(clock.now)
        return read(symbol, start, end)

    write_history(tmp_path)
    db = make_db(tmp_path)
    make_repository(db)
    add_roll(db)
    job = make_job(tmp_path, clock, db, reader=counting)
    job.run(views(ES=True))
    calls.clear()

    # Bez čekajícího signálu a bez obchodu úloha mezi uzavřeními partice nečte
    for _ in range(10):
        clock.now += MINUTE
        job.run(views(ES=True))
    assert calls == []

    write_minutes(tmp_path, "ES", day_minutes(FRI_27, *WEAK))
    clock.now = after_decision(FRI_27)
    job.run(views(ES=True))
    calls.clear()
    start = clock.now
    for _ in range(11):
        clock.now += MINUTE
        job.run(views(ES=True))
    assert calls == [start + 5 * MINUTE, start + 10 * MINUTE]


# ── chyba vyhodnocení ────────────────────────────────────────────────────────
def test_chyba_symbolu_druhy_nezastavi_a_po_oprave_se_pokracuje(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    for symbol in ("ES", "NQ"):
        write_history(tmp_path, symbol)
    write_minutes(tmp_path, "ES", [flat(settle_ts(HISTORY[3]) - 5 * MINUTE, float("nan"))])
    db = make_db(tmp_path)
    make_repository(db)
    add_roll(db, "ES")
    add_roll(db, "NQ")
    clock = Clock(after_decision(HISTORY[-1]))
    job = make_job(tmp_path, clock, db, symbols=("ES", "NQ"))
    with caplog.at_level(logging.ERROR):
        for _ in range(3):
            job.run(views(ES=True, NQ=True))
            clock.now += MINUTE
    assert [row["day"] for row in bars_of(db, "ES")] == HISTORY[:3]
    assert [row["day"] for row in bars_of(db, "NQ")] == HISTORY
    row = DailySetupRepository(db).status("ES")
    assert row is not None and (row.status, row.reason) == ("halted", HALT_ERROR)
    assert row.detail is not None and "nemá konečné ceny" in row.detail
    # Táž chyba se neloguje každou minutu
    assert len([record for record in caplog.records if record.levelno >= logging.ERROR]) == 1

    write_minutes(tmp_path, "ES", [flat(settle_ts(HISTORY[3]) - 5 * MINUTE, 5000.0)])
    job.run(views(ES=True, NQ=True))
    assert [row["day"] for row in bars_of(db, "ES")] == HISTORY
    assert status_of(db, "ES") == ("running", None)


# ── minutový cyklus na úlohu nečeká ──────────────────────────────────────────
async def test_minutovy_cyklus_na_ulohu_neceka_a_druhy_beh_se_nespusti(tmp_path: Path) -> None:
    write_history(tmp_path)
    db = make_db(tmp_path)
    make_repository(db)
    add_roll(db)
    release = threading.Event()
    reads = 0
    read = partition_reader(tmp_path)

    def slow(symbol: str, start: dt.datetime, end: dt.datetime) -> Sequence[ds.StoredMinute]:
        nonlocal reads
        reads += 1
        release.wait(60.0)  # pomalý bind mount: vlákno stojí, dokud ho test nepustí
        return read(symbol, start, end)

    daily = make_job(tmp_path, Clock(after_decision(HISTORY[-1])), db, reader=slow)
    job: BackgroundJob[list[HistoryNeed]] = BackgroundJob("Denní setupy")

    pipelines = {"ES": Pipeline(True, dt.date(2027, 3, 19))}
    started = time.monotonic()
    for _ in range(3):  # tři průchody hlavní smyčky, zatímco první běh stojí na čtení
        if not job.running:
            assert job.start(daily.run, pipeline_views(pipelines))
        await asyncio.sleep(0.05)
    assert time.monotonic() - started < 1.0
    assert reads == 1 and job.running

    release.set()
    for _ in range(500):
        if not job.running:
            break
        await asyncio.sleep(0.01)
    assert not job.running
    assert [row["day"] for row in bars_of(db)] == HISTORY


def test_tabulky_nemaji_delete_api_a_zaznam_je_v_ctyrech_tabulkach(tmp_path: Path) -> None:
    db = run_retro(tmp_path)
    assert not any("delete" in name for name in dir(DailySetupRepository))
    with db.connect() as conn:
        counts = {
            table.name: len(conn.execute(select(table)).fetchall())
            for table in (
                daily_setup_bars,
                daily_setup_trades,
                daily_setup_rolls,
                daily_setup_state,
            )
        }
    assert counts == {
        "daily_setup_bars": len(HISTORY) + len(SCRIPT),
        "daily_setup_trades": 7,
        "daily_setup_rolls": 1,
        "daily_setup_state": 1,
    }
    assert DailySetupRepository(db).first_run_at() == after_decision(LAST)
    assert next_trading_session(LAST) == dt.date(2026, 12, 17)


async def test_startovni_doplneni_je_skoncene_i_po_chybe_a_po_zruseni() -> None:
    """Pipeline hlásí stav úlohy `initial_backfill`: `done()` platí po konci, chybě i zrušení."""
    release = asyncio.Event()

    async def backfill(fail: bool) -> None:
        await release.wait()
        if fail:
            raise RuntimeError("IBKR historii nevydal")

    class TaskPipeline:
        front_expiry = dt.date(2027, 3, 19)

        def __init__(self, task: asyncio.Task[None]) -> None:
            self.startup_backfill_done = task.done

    def done(pipelines: dict[str, TaskPipeline]) -> dict[str, bool]:
        return {name: view.backfill_done for name, view in pipeline_views(pipelines).items()}

    tasks = {name: asyncio.create_task(backfill(name == "NQ")) for name in ("ES", "NQ", "YM")}
    pipelines = {name: TaskPipeline(task) for name, task in tasks.items()}
    await asyncio.sleep(0)
    assert done(pipelines) == {"ES": False, "NQ": False, "YM": False}

    tasks["YM"].cancel()  # zastavení pipeline doplnění ruší
    release.set()
    await asyncio.gather(*tasks.values(), return_exceptions=True)
    assert done(pipelines) == {"ES": True, "NQ": True, "YM": True}
