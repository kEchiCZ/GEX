"""Denní setup „Slabý závěr“ — zjištění přepnutí kontraktu a ověření hranice rollu v úloze (#2056).

Syntetické minuty v particích, sqlite místo PG a historie kontraktů z mock vrstvy
(`MockContractHistoryClient`): IBKR se v testech nevolá a z dat po 25. 11. 2026 se před
prvním výpočtem (fáze 5, #2060) nic nepočítá. Čisté funkce ověření má
`test_daily_setup_rolls.py`, úlohu bez přepnutí `test_daily_setup_job.py`.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import logging
import time
from collections.abc import Iterable, Mapping
from dataclasses import replace
from pathlib import Path
from typing import Any, Literal

import pytest
from ib_async import IB, Future
from sqlalchemy.exc import IntegrityError
from test_daily_setup_job import (
    BASE,
    FRI_4,
    FRI_27,
    HISTORY,
    MON_7,
    MON_30,
    ROLL_GAP,
    ROLL_TS,
    THU_3,
    TUE_1,
    VERIFIED,
    WEAK,
    WED_2,
    Clock,
    Pipeline,
    add_roll,
    after_decision,
    bars_of,
    day_minutes,
    make_db,
    make_job,
    make_repository,
    status_of,
    trades_of,
    utc,
    views,
    without_times,
    write_minutes,
)
from test_daily_setups import M, et, flat

from gexlens_engine.__main__ import _contract_expiry, _contract_from_cache
from gexlens_engine.adapters import ContractHistoryError, IbContractHistoryClient
from gexlens_engine.background import BackgroundJob
from gexlens_engine.compute import daily_setup_rolls as dr
from gexlens_engine.compute import daily_setups as ds
from gexlens_engine.compute.marketclock import is_market_closed
from gexlens_engine.daily_setups import (
    DECEMBER_2026_ROLLS,
    HALT_ERROR,
    HALT_ROLL,
    WAIT_ROLL,
    DailySetupJob,
    PipelineView,
    daily_setup_pass,
    pipeline_views,
    roll_inputs,
)
from gexlens_engine.discovery_cache import FrontFuture, tasty_discovery
from gexlens_engine.ibkr.contract_history import (
    OFFLINE,
    ROLL_HISTORY_PRIORITY,
    ContractHistoryReader,
    DayHistory,
    HistoryKey,
    HistoryNeed,
    HistorySnapshot,
)
from gexlens_engine.ibkr.mock import MockContractHistoryClient
from gexlens_engine.ibkr.pacing import PacingGuard
from gexlens_engine.ibkr.underlying import Bar
from gexlens_engine.storage.daily_setups_store import (
    DailySetupConflict,
    DailySetupRepository,
    KnownRoll,
    RollRow,
    RollVerification,
)
from gexlens_engine.tasty.symbols import TastyDefinitions, TastyExpiration, TastyFuture

MINUTE = dt.timedelta(minutes=1)
OLD_C, NEW_C = "202612", "202703"
TUE_8, WED_9, ROLL_DAY, FRI_11, MON_14 = (dt.date(2026, 12, day) for day in (8, 9, 10, 11, 14))
#: Pondělí 30. 11. ve tvaru #1997: první hodinu seance nese nový kontrakt, za ní je den starého
HOUR_1997 = [utc(2026, 11, 29, 23) + index * MINUTE for index in range(60)]
AFTER_HOUR = [utc(2026, 11, 30) + index * MINUTE for index in range(90)]
MONDAY = (4960.0, 5010.0, 4955.0, 5005.0)


def flat_bar(ts: dt.datetime, price: float) -> Bar:
    """Bar historie kontraktu s jednou cenou a nenulovým objemem."""
    return Bar(ts, price, price, price, price, 10.0)


class Tape:
    """Uložené minuty a k nim historie obou kontraktů pro mock vrstvu.

    Minuty se zadávají v cenách starého kontraktu, nový je o `gap` výš. Uloží se v cenách
    kontraktu `side`; historie má pro každou zadanou minutu bar u obou kontraktů.
    """

    def __init__(self, gap: float = ROLL_GAP) -> None:
        self.gap = gap
        self.stored: list[M] = []
        self.old: list[Bar] = []
        self.new: list[Bar] = []

    def add(self, minutes: Iterable[M], side: Literal["old", "new"]) -> Tape:
        shift = self.gap if side == "new" else 0.0
        for minute in minutes:
            self.stored.append(
                M(
                    minute.ts,
                    minute.open + shift,
                    minute.high + shift,
                    minute.low + shift,
                    minute.close + shift,
                )
            )
            self.history([minute])
        return self

    def history(self, minutes: Iterable[M], volume: float = 10.0) -> Tape:
        """Bary obou kontraktů v daných minutách, bez uložené minuty."""
        for minute in minutes:
            self.old.append(self._bar(minute, 0.0, volume))
            self.new.append(self._bar(minute, self.gap, volume))
        return self

    @staticmethod
    def _bar(minute: M, shift: float, volume: float) -> Bar:
        return Bar(
            minute.ts,
            minute.open + shift,
            minute.high + shift,
            minute.low + shift,
            minute.close + shift,
            volume,
        )

    def write(self, derived: Path, until: dt.date | None = None, symbol: str = "ES") -> None:
        """Zapíše uložené minuty; s `until` jen ty, které patří dnům do `until` včetně."""
        write_minutes(
            derived,
            symbol,
            [m for m in self.stored if until is None or ds.trading_day_of(m.ts) <= until],
        )

    def client(self, symbol: str = "ES") -> MockContractHistoryClient:
        return MockContractHistoryClient({(symbol, OLD_C): self.old, (symbol, NEW_C): self.new})


class Loop:
    """Hlavní smyčka v malém: průchod úlohy a čtení historie, o kterou běh požádal."""

    def __init__(self, job: DailySetupJob, client: MockContractHistoryClient, clock: Clock) -> None:
        self.job = job
        self.connected = True
        self.reader = ContractHistoryReader(
            client.fetch_day_bars,
            PacingGuard(max_requests=100_000),
            connected=lambda: self.connected,
            clock=clock,
        )

    def step(self, pipelines: Mapping[str, PipelineView]) -> list[HistoryNeed]:
        """Jeden průchod: běh úlohy se staženou historií, potom čtení toho, co chce příště."""

        async def one() -> list[HistoryNeed]:
            needs = self.job.run(pipelines, self.reader.snapshot())
            self.reader.request(needs)
            await self.reader.drain()
            return needs

        return asyncio.run(one())

    def settle(self, pipelines: Mapping[str, PipelineView], limit: int = 80) -> int:
        """Průchody, dokud běh nějakou historii potřebuje; vrací jejich počet."""
        for count in range(1, limit + 1):
            if not self.step(pipelines):
                return count
        raise AssertionError(f"Úloha po {limit} průchodech stále čeká na historii")


def december_tape() -> Tape:
    """Historie ATR, hodina z #1997, prosincové přepnutí 10. 12. ve 21:01 UTC a den po něm."""
    tape = Tape()
    for day in HISTORY:
        tape.add(day_minutes(day, *BASE), "old")
    tape.add(day_minutes(FRI_27, *WEAK), "old")  # slabý závěr → signál
    tape.add([flat(ts, 4960.0) for ts in HOUR_1997], "new")
    # Za cizí hodinou musí být víc minut starého kontraktu, než má blok (známé omezení)
    tape.add([*[flat(ts, 4962.0) for ts in AFTER_HOUR], *day_minutes(MON_30, *MONDAY)[1:]], "old")
    for day in (TUE_1, WED_2, THU_3, FRI_4, MON_7, TUE_8, WED_9):
        tape.add(day_minutes(day, *BASE), "old")
    roll_day = day_minutes(ROLL_DAY, *BASE)
    tape.add(roll_day[:-1], "old")
    tape.add([flat(ROLL_TS, 5001.0), roll_day[-1]], "new")
    # Oba kontrakty se v den rollu obchodují celý den, i v minutách, které engine neuložil
    tape.history([flat(utc(2026, 12, 10, 14) + i * MINUTE, 5000.0 + i) for i in range(90)])
    tape.add(day_minutes(FRI_11, *BASE), "new")
    return tape


def seeded(tmp_path: Path, name: str = "daily.sqlite") -> tuple[Any, DailySetupRepository]:
    """Záznam s prosincovým přepnutím doplněným při zavedení schématu."""
    db = make_db(tmp_path, name)
    repository = make_repository(db)
    assert repository.seed_rolls(DECEMBER_2026_ROLLS) == list(DECEMBER_2026_ROLLS)
    return db, repository


def roll_row(db: Any, symbol: str = "ES") -> RollRow:
    return DailySetupRepository(db).rolls(symbol)[-1]


# ── zjištění přepnutí ────────────────────────────────────────────────────────
def test_kontrakt_pipeline_z_ibkr_z_cache_discovery_i_z_definic_tastytrade() -> None:
    """`front_expiry` nastaví založení pipeline z kontraktu, ať ho určila kterákoli cesta."""
    ibkr = Future("ES", lastTradeDateOrContractMonth="20270319", exchange="CME")
    cache = _contract_from_cache(FrontFuture("ES", 1, "CME", "50", "20270319", "ESH7", "ES"))
    # Definice tastytrade s jiným dnem expirace téhož kontraktu
    definitions = TastyDefinitions(
        futures=(
            TastyFuture("/ESZ6", "ESZ6", dt.date(2026, 12, 18), 50.0, "CME", "ES"),
            TastyFuture("/ESH7", "ESH7", dt.date(2027, 3, 18), 50.0, "CME", "ES"),
        ),
        expirations=(TastyExpiration("EW3", "/ESH7", "20261218", (6900.0,)),),
        fetched_at=utc(2026, 12, 10, 0, 5),
    )
    found = tasty_discovery("ES", definitions, now=utc(2026, 12, 10, 12), front_roll_days=8)
    assert found is not None
    tasty = _contract_from_cache(found.front)
    for front in (ibkr, cache, tasty):
        pipelines = {"ES": Pipeline(True, _contract_expiry(front))}
        assert pipeline_views(pipelines)["ES"].contract == NEW_C


def test_prvni_radek_je_vychozi_stav_a_restart_na_temze_kontraktu_nezapise_nic(
    tmp_path: Path,
) -> None:
    db = make_db(tmp_path)
    repository = make_repository(db)
    clock = Clock(utc(2027, 1, 5, 15))
    job = make_job(tmp_path, clock, db)

    # Bez pipeline se symbol nevyhodnocuje a o kontraktu se nezapíše nic
    job.run({})
    job.run({})
    assert repository.rolls("ES") == []

    # První řádek symbolu je výchozí stav bez starého kontraktu: řada začíná dnem zjištění
    assert job.run({"ES": PipelineView(True, OLD_C)}) == []
    (first,) = repository.rolls("ES")
    assert (first.new_contract, first.old_contract, first.detected_at) == (OLD_C, None, clock.now)
    assert roll_inputs([first]).start == dt.date(2027, 1, 5)
    assert not roll_inputs([first]).verifying and status_of(db) == ("running", None)

    # Restart na tomtéž kontraktu (nová úloha, tentýž záznam) nezapíše nic
    clock.now += 5 * MINUTE
    make_job(tmp_path, clock, db).run({"ES": PipelineView(True, OLD_C)})
    assert repository.rolls("ES") == [first]

    # Novější měsíc je přepnutí: řádek se starým a novým kontraktem a časem zjištění
    clock.now += 5 * MINUTE
    job.run({"ES": PipelineView(True, NEW_C)})
    job.run({"ES": PipelineView(True, NEW_C)})
    rows = repository.rolls("ES")
    assert rows[0] == first and len(rows) == 2
    switch = rows[1]
    assert (switch.old_contract, switch.new_contract, switch.detected_at) == (
        OLD_C,
        NEW_C,
        clock.now,
    )
    assert (switch.boundary_ts, switch.gap, switch.verified_at, switch.halt_reason) == (
        None,
        None,
        None,
        None,
    )
    assert roll_inputs(rows).active == switch


def test_starsi_kontrakt_nez_posledni_zapsany_zaznam_zastavi(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    tape = Tape()
    for day in HISTORY:
        tape.add(day_minutes(day, *BASE), "old")
    tape.write(tmp_path)
    db = make_db(tmp_path)
    make_repository(db)
    add_roll(db)  # poslední zapsaný kontrakt je březnový
    job = make_job(tmp_path, Clock(after_decision(HISTORY[-1])), db)

    with caplog.at_level(logging.INFO):
        assert job.run({"ES": PipelineView(True, OLD_C)}) == []
    row = DailySetupRepository(db).status("ES")
    assert row is not None and (row.status, row.reason) == ("halted", HALT_ROLL)
    assert row.detail == f"pipeline sleduje kontrakt {OLD_C}, starší než poslední zapsaný {NEW_C}"
    assert roll_row(db).halt_reason == row.detail and bars_of(db) == []
    assert "záznam stojí" in caplog.text

    # Důvod je v řádku přepnutí: záznam stojí, i když pipeline zase sleduje zapsaný kontrakt
    job.run(views(ES=True))
    assert status_of(db) == ("halted", HALT_ROLL) and bars_of(db) == []
    assert len(DailySetupRepository(db).rolls("ES")) == 1


# ── ověření hranice a mezery ─────────────────────────────────────────────────
def test_tvar_10_12_2026_hranice_o_minutu_pozdeji_a_mezera_z_historie(tmp_path: Path) -> None:
    """Přepnutí zjištěné naživo ve 21:01:17 UTC; minutu 21:01 dodal zdroj ještě ze starého
    kontraktu a trh se mezi 21:01 a 21:02 pohnul o 7 bodů."""
    tape = Tape()
    for day in HISTORY:
        tape.add(day_minutes(day, *BASE), "old")
    tape.write(tmp_path)
    db = make_db(tmp_path)
    repository = make_repository(db)
    repository.record_contract("ES", OLD_C, old_contract=None, detected_at=utc(2026, 9, 10, 21, 1))
    # Řada začíná v říjnu: výchozí řádek je z doby před historií ATR
    clock = Clock(after_decision(HISTORY[-1]))
    job = make_job(tmp_path, clock, db)
    client = tape.client()
    loop = Loop(job, client, clock)
    assert loop.step({"ES": PipelineView(True, OLD_C)}) == []
    assert [row["day"] for row in bars_of(db)] == HISTORY and client.calls == []

    # Den rollu: do 21:01 včetně starý kontrakt, od 21:02 nový; stará minuta i za hranicí
    day = ROLL_DAY
    settle = ROLL_TS - MINUTE
    old_minutes = [
        flat(ds.bar_start(day), 5000.0),
        flat(settle - 180 * MINUTE, 5020.0),
        flat(settle - 120 * MINUTE, 4980.0),
        *[flat(settle - index * MINUTE, 5000.0) for index in range(70, 0, -1)],
        flat(settle, 5000.0),
        flat(ROLL_TS, 5000.0),
    ]
    new_minutes = [flat(ROLL_TS + index * MINUTE, 5007.0) for index in range(1, 30)]
    stray = flat(ROLL_TS + 40 * MINUTE, 5007.0)
    tape.add(old_minutes, "old").add(new_minutes, "new").add([stray], "old")
    tape.write(tmp_path)
    client.histories = tape.client().histories

    clock.now = utc(2026, 12, 10, 21, 1) + dt.timedelta(seconds=17)
    assert loop.step({"ES": PipelineView(True, NEW_C)}) == []  # den ještě neskončil
    detected = roll_row(db)
    assert (detected.old_contract, detected.new_contract) == (OLD_C, NEW_C)
    assert detected.detected_at == clock.now and client.calls == []

    clock.now = after_decision(day)
    needs = loop.step({"ES": PipelineView(True, NEW_C)})
    # Dva kontrakty × dva dny UTC, do kterých úsek dne sahá
    assert sorted(need.key for need in needs) == sorted(
        ("ES", contract, utc_day)
        for contract in (OLD_C, NEW_C)
        for utc_day in (dt.date(2026, 12, 9), dt.date(2026, 12, 10))
    )
    # Dny bez uložených minut před dnem rollu se uzavřely jako mezera dat; den rollu čeká
    assert status_of(db) == ("waiting", WAIT_ROLL) and bars_of(db)[-1]["day"] == WED_9
    assert loop.step({"ES": PipelineView(True, NEW_C)}) == []
    assert len(client.calls) == 4

    row = roll_row(db)
    assert row.boundary_ts == ROLL_TS + MINUTE == utc(2026, 12, 10, 21, 2)
    # Mezera je medián ze dvou historií; rozdíl sousedních uložených minut by byl o 7 b větší
    assert row.gap == ROLL_GAP
    assert (5007.0 + ROLL_GAP) - 5000.0 == ROLL_GAP + 7.0
    assert (row.verified_through, row.verified_at) == (day, clock.now)
    assert row.excluded == (stray.ts,) and row.halt_reason is None
    # Stará minuta za hranicí zůstává mezi přiřazenými: je na špatné straně dělení
    assert [(run.side, run.count) for run in row.assigned] == [
        ("old", 75),
        ("new", 29),
        ("old", 1),
    ]
    bar = bars_of(db)[-1]
    assert (bar["day"], bar["excluded"], bar["incomplete"]) == (day, 1, True)
    # Bar je v cenách starého kontraktu: minuty za hranicí jsou o mezeru níž
    assert (bar["open"], bar["high"], bar["low"], bar["close"]) == (5000.0, 5020.0, 4980.0, 5000.0)
    assert bar["gap_sum"] == 0.0 and bar["minutes"] == 75 + 29
    assert status_of(db) == ("running", None)


def test_hodina_noveho_kontraktu_pred_hranici_se_vyradi_a_zaznam_bezi_dal(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    tape = december_tape()
    tape.write(tmp_path)
    db, _ = seeded(tmp_path)
    clock = Clock(after_decision(FRI_11))
    client = tape.client()
    loop = Loop(make_job(tmp_path, clock, db), client, clock)
    with caplog.at_level(logging.INFO):
        passes = loop.settle(views(ES=True))

    days = [*HISTORY, FRI_27, MON_30, TUE_1, WED_2, THU_3, FRI_4, MON_7, TUE_8, WED_9]
    bars = bars_of(db)
    assert [row["day"] for row in bars] == [*days, ROLL_DAY, FRI_11]
    # Zpětný dopočet ověřuje den po dni, jeden den na průchod, až do dne přepnutí: první
    # průchod jen požádá o historii, poslední uzavře i den po přepnutí
    assert passes == len(days) + 2
    row = roll_row(db)
    assert (row.boundary_ts, row.gap) == (ROLL_TS, ROLL_GAP)
    assert (row.verified_through, row.verified_at) == (ROLL_DAY, clock.now)
    assert row.excluded == tuple(HOUR_1997)
    assert [(run.side, run.count) for run in row.assigned][1:] == [
        ("new", 60),
        ("old", (90 + 4) + 7 * 5 + 4),
        ("new", 2),
    ]

    # Bar 30. 11. začíná první nevyřazenou minutou, nese počet vyřazených minut a příznak
    monday = next(bar for bar in bars if bar["day"] == MON_30)
    assert monday["first_ts"] == utc(2026, 11, 30) and monday["open"] == 4962.0
    assert (monday["excluded"], monday["incomplete"]) == (60, True)
    assert (monday["high"], monday["low"], monday["close"]) == MONDAY[1:]
    # Signál z 27. 11. je neprovedený: vstupní minuta je vyřazená
    (signal,) = trades_of(db)
    assert (signal.signal_day, signal.status, signal.reason) == (FRI_27, "unfilled", "missing")
    assert signal.entry_ts == HOUR_1997[0] == ds.first_scheduled_minute(MON_30)
    # Vyřazení se loguje jako WARNING s rozsahem minut, nic se neposílá
    warnings = [record for record in caplog.records if record.levelno >= logging.WARNING]
    assert len(warnings) == 1 and "60 minut jiného kontraktu se nepoužije" in warnings[0].message
    assert "2026-11-29T23:00 až 2026-11-29T23:59 UTC" in warnings[0].message

    # Den přepnutí a den po něm: ceny jsou upravené o změřenou mezeru
    roll_bar, after = bars[-2], bars[-1]
    assert (roll_bar["excluded"], roll_bar["incomplete"], roll_bar["gap_sum"]) == (0, False, 0.0)
    assert (after["open"], after["close"], after["gap_sum"]) == (5000.0, 5000.0, ROLL_GAP)
    assert status_of(db) == ("running", None)
    # Po konci ověřování se historie nečte: den po přepnutí se uzavřel bez dotazu
    assert max(day for _, _, day in client.calls) == ROLL_DAY
    assert {contract for _, contract, _ in client.calls} == {OLD_C, NEW_C}
    assert all(day.weekday() != 5 for _, _, day in client.calls)  # sobota uložené minuty nemá
    assert loop.reader.snapshot().loaded == {}


def test_bar_slozeny_nazivo_a_dopocteny_zpetne_vyjde_stejne_i_s_vyrazenymi_minutami(
    tmp_path: Path,
) -> None:
    tape = december_tape()
    retro_dir, live_dir = tmp_path / "retro", tmp_path / "live"
    tape.write(retro_dir)
    retro, _ = seeded(tmp_path, "retro.sqlite")
    clock = Clock(after_decision(FRI_11))
    Loop(make_job(retro_dir, clock, retro), tape.client(), clock).settle(views(ES=True))

    # Naživo: minuty dne jsou uložené, až když den skončí, a ověřuje se den po dni
    live, _ = seeded(tmp_path, "live.sqlite")
    clock = Clock(after_decision(HISTORY[0]))
    loop = Loop(make_job(live_dir, clock, live), tape.client(), clock)
    closed = ds.trading_days(HISTORY[0], FRI_11)
    assert [row["day"] for row in bars_of(retro)] == closed
    for day in closed:
        tape.write(live_dir, until=day)
        clock.now = after_decision(day)
        loop.settle(views(ES=True))

    assert without_times(bars_of(live)) == without_times(bars_of(retro))
    assert [bar["excluded"] for bar in bars_of(live) if bar["excluded"]] == [60]
    assert [replace(row, decided_at=None) for row in trades_of(live)] == trades_of(retro)
    live_roll, retro_roll = roll_row(live), roll_row(retro)
    assert live_roll.verified_at is not None and retro_roll.verified_at is not None
    assert replace(live_roll, verified_at=None) == replace(retro_roll, verified_at=None)


def test_nedostupna_historie_znamena_cekani_a_pri_zavrenem_trhu_zadne_upozorneni(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    saturday = utc(2026, 12, 12, 12)
    sunday_open = utc(2026, 12, 13, 23) + dt.timedelta(seconds=30)
    pause = et(2026, 12, 14, 17, 20)
    assert is_market_closed(saturday) and is_market_closed(pause)
    assert not is_market_closed(sunday_open)

    tape = december_tape()
    tape.write(tmp_path)
    db, _ = seeded(tmp_path)
    clock = Clock(saturday)
    client = tape.client()
    client.unavailable = True  # IBKR historii nevydá (výpadek farmy)
    loop = Loop(make_job(tmp_path, clock, db), client, clock)
    with caplog.at_level(logging.INFO):
        for moment in (saturday, sunday_open, pause):
            clock.now = moment
            for _ in range(2):  # další běh to zkusí znovu
                assert loop.step(views(ES=True)) != []
                assert status_of(db) == ("waiting", WAIT_ROLL) and bars_of(db) == []
        calls = len(client.calls)
        assert calls > 0
        # Proč symbol čeká, je vidět ve stavu pro blok
        waiting = DailySetupRepository(db).status("ES")
        assert waiting is not None and waiting.detail == (
            f"historie {OLD_C} za 2026-10-28: ConnectionError: mock: IBKR historii nevydal"
        )

        # Bez spojení s IBKR se čtečka neptá vůbec
        loop.connected = False
        for _ in range(2):
            assert loop.step(views(ES=True)) != [] and len(client.calls) == calls
        offline = DailySetupRepository(db).status("ES")
        assert offline is not None and (offline.status, offline.reason) == ("waiting", WAIT_ROLL)
        assert offline.detail == f"historie {OLD_C} za 2026-10-28: {OFFLINE}"
    # Úloha ani čtečka nejsou hlídač dat: žádný alert, žádný push, v logu jen INFO
    assert [record for record in caplog.records if record.levelno >= logging.WARNING] == []
    assert "není k dispozici" in caplog.text and "čeká na spojení s IBKR" in caplog.text
    assert roll_row(db).verified_through is None

    # Historie se vrátila: den se ověří a uzavře, záznam pokračuje sám
    loop.connected, client.unavailable = True, False
    loop.settle(views(ES=True))
    assert [bar["day"] for bar in bars_of(db)[-2:]] == [FRI_11, MON_14]
    assert roll_row(db).boundary_ts == ROLL_TS and status_of(db) == ("running", None)
    recovered = DailySetupRepository(db).status("ES")
    assert recovered is not None and recovered.detail is None


def after_outage(tmp_path: Path, *, last: dt.date, traded: bool) -> tuple[Any, Loop, Clock]:
    """Engine vypnutý ode dne po `last` do 13. 12.: po startu doplnění zapsalo minuty už
    z nového kontraktu. `traded` = historie má oba kontrakty i z doby výpadku."""
    tape = Tape()
    for day in ds.trading_days(HISTORY[0], last):
        tape.add(day_minutes(day, *BASE), "old")
    tape.write(tmp_path)
    db = make_db(tmp_path)
    repository = make_repository(db)
    repository.record_contract("ES", OLD_C, old_contract=None, detected_at=utc(2026, 9, 10, 21, 1))
    clock = Clock(after_decision(last))
    client = tape.client()
    loop = Loop(make_job(tmp_path, clock, db), client, clock)
    assert loop.step({"ES": PipelineView(True, OLD_C)}) == []
    assert bars_of(db)[-1]["day"] == last

    tape.add(day_minutes(FRI_11, *BASE), "new").add(day_minutes(MON_14, *BASE), "new")
    if traded:
        tape.history([flat(utc(2026, 12, 10, 14) + i * MINUTE, 5000.0 + i) for i in range(90)])
    tape.write(tmp_path)
    client.histories = tape.client().histories
    clock.now = utc(2026, 12, 14, 9)  # start enginu v pondělí, pipeline už na novém kontraktu
    return db, loop, clock


def test_engine_vypnuty_pres_roll_hranice_na_prvni_doplnene_minute(tmp_path: Path) -> None:
    db, loop, clock = after_outage(tmp_path, last=TUE_8, traded=True)
    loop.settle(views(ES=True))
    first = ds.bar_start(FRI_11)
    row = roll_row(db)
    assert (row.old_contract, row.new_contract, row.detected_at) == (OLD_C, NEW_C, clock.now)
    # Kde nový kontrakt v uložených minutách začíná, určí ověření, ne čas zjištění
    assert row.boundary_ts == first == utc(2026, 12, 10, 23)
    # Mezera je z historie obou kontraktů, nezávisle na tom, co engine uložil
    assert row.gap == ROLL_GAP and row.excluded == ()
    # Pátek skončil před zjištěním: hranice je prozatímní, ověřování běží do konce pondělí
    assert (row.verified_through, row.verified_at) == (FRI_11, None)
    bars = bars_of(db)
    assert [(bar["day"], bar["close"]) for bar in bars[-3:]] == [
        (WED_9, None),
        (ROLL_DAY, None),
        (FRI_11, 5000.0),
    ]
    assert bars[-1]["first_ts"] == first and bars[-1]["gap_sum"] == ROLL_GAP
    assert status_of(db) == ("running", None)

    clock.now = after_decision(MON_14)
    loop.settle(views(ES=True))
    done = roll_row(db)
    assert (done.boundary_ts, done.gap) == (first, ROLL_GAP)
    assert (done.verified_through, done.verified_at) == (MON_14, clock.now)
    assert bars_of(db)[-1]["day"] == MON_14


def test_mezeru_nejde_zmerit_zaznam_stoji_s_duvodem(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    # V mock historii se v okně 96 hodin před hranicí neobchodoval ani jeden kontrakt
    db, loop, _ = after_outage(tmp_path, last=FRI_4, traded=False)
    with caplog.at_level(logging.INFO):
        # Dny bez minut se uzavřou. Pátek 11. 12. má hranici na první doplněné minutě;
        # společné minuty se hledají den po dni zpět, až okno 96 hodin dojde
        requested = [len(loop.step(views(ES=True))) for _ in range(6)]
    assert requested == [4, 6, 8, 10, 12, 0]
    row = DailySetupRepository(db).status("ES")
    assert row is not None and (row.status, row.reason) == ("halted", HALT_ROLL)
    assert row.detail == (
        f"mezeru rollu {OLD_C} → {NEW_C} nejde změřit: 0 společných minut za 96 hodin"
        " před hranicí 2026-12-10T23:00 UTC"
    )
    stuck = roll_row(db)
    assert (stuck.halt_reason, stuck.boundary_ts, stuck.verified_through) == (
        row.detail,
        None,
        ROLL_DAY,
    )
    assert bars_of(db)[-1]["day"] == ROLL_DAY
    # Stojící záznam historii nechce a nic dalšího nepočítá
    assert loop.step(views(ES=True)) == [] and loop.reader.snapshot().loaded == {}
    assert bars_of(db)[-1]["day"] == ROLL_DAY


def roll_day_live(tmp_path: Path) -> tuple[Any, Loop, Clock, Tape, MockContractHistoryClient]:
    """Záznam uzavřený do 9. 12. na starém kontraktu; den rollu teprve přijde."""
    tape = Tape()
    for day in HISTORY:
        tape.add(day_minutes(day, *BASE), "old")
    tape.write(tmp_path)
    db = make_db(tmp_path)
    repository = make_repository(db)
    repository.record_contract("ES", OLD_C, old_contract=None, detected_at=utc(2026, 9, 10, 21, 1))
    clock = Clock(after_decision(WED_9))
    client = tape.client()
    loop = Loop(make_job(tmp_path, clock, db), client, clock)
    assert loop.step({"ES": PipelineView(True, OLD_C)}) == []
    assert bars_of(db)[-1]["day"] == WED_9
    return db, loop, clock, tape, client


def test_chyba_pri_uzavreni_dne_vrati_i_overeni_a_dalsi_beh_overi_znovu(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Den, který ověření prošel, je vždy i uzavřený: obojí je jedna transakce."""
    db, loop, clock, tape, client = roll_day_live(tmp_path)
    settle = ROLL_TS - MINUTE
    before = [flat(settle - index * MINUTE, 5000.0) for index in range(240, 0, -1)]
    tape.add([flat(ds.bar_start(ROLL_DAY), 5000.0), *before], "old")
    tape.add([flat(ROLL_TS + index * MINUTE, 5000.0) for index in range(30)], "new")
    tape.write(tmp_path)
    client.histories = tape.client().histories
    clock.now = ROLL_TS + dt.timedelta(seconds=10)
    loop.step(views(ES=True))  # zjištění přepnutí
    detected = roll_row(db)
    clock.now = after_decision(ROLL_DAY)
    assert loop.step(views(ES=True)) != []  # požadavek na historii

    # Zápis baru jednou selže (výpadek PG): nezapíše se ani výsledek ověření
    original = DailySetupRepository._insert_bar
    failures: list[dt.date] = []

    def failing(
        self: DailySetupRepository, conn: Any, symbol: str, day: dt.date, *rest: Any
    ) -> None:
        if day == ROLL_DAY and not failures:
            failures.append(day)
            raise RuntimeError("výpadek PG")
        original(self, conn, symbol, day, *rest)

    monkeypatch.setattr(DailySetupRepository, "_insert_bar", failing)
    loop.step(views(ES=True))
    assert failures == [ROLL_DAY] and status_of(db) == ("halted", HALT_ERROR)
    assert roll_row(db) == detected and bars_of(db)[-1]["day"] == WED_9

    # Než to další běh zkusí znovu, doplnění barů zapíše před hranici minuty nového kontraktu
    late = [flat(settle - 200 * MINUTE + index * MINUTE, 5000.0) for index in range(20)]
    tape.add(late, "new")
    tape.write(tmp_path)
    client.histories = tape.client().histories
    clock.now += MINUTE
    loop.settle(views(ES=True))
    row = roll_row(db)
    assert row.boundary_ts == ROLL_TS and row.gap == ROLL_GAP
    assert row.excluded == tuple(minute.ts for minute in late)
    assert (row.verified_through, row.verified_at) == (ROLL_DAY, clock.now)
    bar = bars_of(db)[-1]
    # Den se ověřil znovu z minut uložených při uzavření: cizí minuty v baru nejsou
    assert (bar["day"], bar["excluded"], bar["incomplete"]) == (ROLL_DAY, 20, True)
    assert (bar["high"], bar["low"], bar["close"]) == (5000.0, 5000.0, 5000.0)
    assert status_of(db) == ("running", None)


def test_restart_v_den_rollu_hranice_zustane_na_skutecnem_prepnuti(tmp_path: Path) -> None:
    """Pipeline založená v první části dne UTC vzala nový kontrakt dřív než v settle a pozdější
    doplnění přepsalo nezměřené minuty před přepnutím barem nového kontraktu."""
    db, loop, clock, tape, client = roll_day_live(tmp_path)
    restart = utc(2026, 12, 10, 8)
    settle = ROLL_TS - MINUTE  # 21:00 UTC; závěr dne je minuta před ním
    rewritten = [flat(utc(2026, 12, 10, 3) + index * MINUTE, 5001.0) for index in range(25)]
    holes = {minute.ts for minute in rewritten}
    # Měřené minuty starého kontraktu od začátku baru do restartu, kromě přepsaných děr
    night = [
        flat(ts, 5000.0)
        for ts in (ds.bar_start(ROLL_DAY) + index * MINUTE for index in range(540))
        if ts not in holes
    ]
    morning = [flat(restart + index * MINUTE, 5002.0) for index in range(180)]
    close = [
        flat(settle - 180 * MINUTE, 5020.0),
        flat(settle - 120 * MINUTE, 4980.0),
        flat(settle - MINUTE, 5000.0),
        flat(settle + 10 * MINUTE, 5000.0),
    ]
    tape.add(night, "old").add(rewritten, "new").add([*morning, *close], "new")
    tape.write(tmp_path)
    client.histories = tape.client().histories

    clock.now = restart + dt.timedelta(seconds=30)  # nejbližší průchod smyčky po restartu
    assert loop.step(views(ES=True)) == []
    assert roll_row(db).detected_at == clock.now and bars_of(db)[-1]["day"] == WED_9

    clock.now = after_decision(ROLL_DAY)
    loop.settle(views(ES=True))
    row = roll_row(db)
    assert row.boundary_ts == restart and row.gap == ROLL_GAP
    assert row.excluded == tuple(minute.ts for minute in rewritten)
    assert (row.verified_through, row.verified_at) == (ROLL_DAY, clock.now)
    bar = bars_of(db)[-1]
    assert (bar["day"], bar["excluded"], bar["incomplete"]) == (ROLL_DAY, 25, True)
    # Ceny jsou ve starém kontraktu: minuty od hranice jsou o změřenou mezeru níž
    assert (bar["open"], bar["high"], bar["low"], bar["close"]) == (5000.0, 5020.0, 4980.0, 5000.0)
    assert bar["gap_sum"] == ROLL_GAP and bar["minutes"] == (540 - 25) + 180 + 4


def test_dve_neoverena_prepnuti_se_overi_po_rade(tmp_path: Path) -> None:
    """Záznam založený až po dalším rollu: prosincové přepnutí je doplněné, další zjistí první
    běh. Dny prvního přepnutí se pod druhým znovu neověřují."""
    third_c, second_gap = "202706", 40.0
    tape = december_tape()
    stored: list[M] = []
    third: list[Bar] = []

    def later(minutes: list[M], side: Literal["old", "new"]) -> None:
        """Minuty po prosincové hranici v cenách starého (březnového) nebo nového kontraktu."""
        tape.history(minutes)  # prosincový a březnový kontrakt mají bar v každé minutě
        for minute in minutes:
            third.append(flat_bar(minute.ts, minute.close + ROLL_GAP + second_gap))
            price = minute.close + ROLL_GAP + (second_gap if side == "new" else 0.0)
            stored.append(flat(minute.ts, price))

    # Den po prosincovém přepnutí je už na pásce; další kontrakt se ten den také obchodoval
    third.extend(
        flat_bar(minute.ts, minute.close + ROLL_GAP + second_gap)
        for minute in day_minutes(FRI_11, *BASE)
    )
    tue_15, wed_16, thu_17, fri_18 = (dt.date(2026, 12, day) for day in (15, 16, 17, 18))
    later(day_minutes(MON_14, *BASE), "old")
    later(day_minutes(tue_15, *BASE), "old")
    wednesday = day_minutes(wed_16, *BASE)
    later(wednesday[:2], "old")
    later(wednesday[2:], "new")  # od 19:00 UTC už další kontrakt
    later(day_minutes(thu_17, *BASE), "new")
    later(day_minutes(fri_18, *BASE), "new")
    tape.write(tmp_path)
    write_minutes(tmp_path, "ES", stored)
    client = MockContractHistoryClient(
        {("ES", OLD_C): tape.old, ("ES", NEW_C): tape.new, ("ES", third_c): third}
    )
    db, repository = seeded(tmp_path)
    clock = Clock(after_decision(fri_18))
    loop = Loop(make_job(tmp_path, clock, db), client, clock)
    loop.settle({"ES": PipelineView(True, third_c)})

    december, next_roll = repository.rolls("ES")
    assert (december.boundary_ts, december.gap) == (ROLL_TS, ROLL_GAP)
    assert (december.verified_through, december.verified_at) == (ROLL_DAY, clock.now)
    assert december.excluded == tuple(HOUR_1997)
    assert (next_roll.old_contract, next_roll.new_contract) == (NEW_C, third_c)
    assert next_roll.detected_at == clock.now
    boundary = wednesday[2].ts
    assert boundary == utc(2026, 12, 16, 19)
    assert (next_roll.boundary_ts, next_roll.gap, next_roll.excluded) == (boundary, second_gap, ())
    # Pátek skončil před zjištěním: hranice je prozatímní a ověřování běží dál
    assert (next_roll.verified_through, next_roll.verified_at) == (fri_18, None)
    assert roll_inputs([december, next_roll]).active == next_roll

    bars = {bar["day"]: bar for bar in bars_of(db)}
    # Den prosincového přepnutí se pod dalším neověřil: jeho minuty nikdo nevyřadil
    assert (bars[ROLL_DAY]["excluded"], bars[ROLL_DAY]["incomplete"]) == (0, False)
    assert [bar["excluded"] for bar in bars.values() if bar["excluded"]] == [60]
    assert bars[tue_15]["gap_sum"] == ROLL_GAP
    assert bars[wed_16]["gap_sum"] == bars[fri_18]["gap_sum"] == ROLL_GAP + second_gap
    assert all(bars[day]["close"] == 5000.0 for day in (MON_14, tue_15, wed_16, thu_17, fri_18))
    # Historie prosincového kontraktu se pro dny dalšího přepnutí nečte
    assert max(day for _, contract, day in client.calls if contract == OLD_C) == ROLL_DAY
    assert min(day for _, contract, day in client.calls if contract == third_c) == ROLL_DAY
    assert status_of(db) == ("running", None)


# ── řádky přepnutí a úložiště ────────────────────────────────────────────────
def test_overuje_se_vzdy_jen_prvni_neovereny_radek() -> None:
    december = replace(VERIFIED, verified_through=ROLL_DAY)
    march = RollRow(
        symbol="ES",
        new_contract="202706",
        old_contract=NEW_C,
        detected_at=utc(2027, 3, 11, 21, 1),
        boundary_ts=None,
        gap=None,
        excluded=(),
        verified_through=None,
        verified_at=None,
        halt_reason=None,
    )
    # Živě: prosinec je ověřený, březnové přepnutí ještě žádný den neprošlo. Dny do konce
    # prosincového ověřování patří jemu a znovu se neověřují
    live = roll_inputs([december, march])
    assert live.active == march and live.verified_through == ROLL_DAY
    assert live.boundaries == (ds.RollBoundary(ROLL_TS, ROLL_GAP),)

    # Záznam založený až po březnu: obě přepnutí čekají, na řadě je prosincové
    pending = replace(december, boundary_ts=None, gap=None, verified_at=None)
    both = roll_inputs([replace(pending, verified_through=FRI_4), march])
    assert both.active is not None and both.active.new_contract == NEW_C
    assert both.verifying and both.verified_through == FRI_4
    assert roll_inputs([replace(pending, verified_through=None), march]).verified_through is None


def test_prosincove_prepnuti_se_doplni_jednou_a_jen_symbolu_bez_radku(tmp_path: Path) -> None:
    db = make_db(tmp_path)
    repository = make_repository(db)
    assert [(k.symbol, k.old_contract, k.new_contract) for k in DECEMBER_2026_ROLLS] == [
        ("ES", OLD_C, NEW_C),
        ("NQ", OLD_C, NEW_C),
    ]
    assert [k.detected_at for k in DECEMBER_2026_ROLLS] == [
        dt.datetime(2026, 12, 10, 21, 1, 10, tzinfo=dt.UTC),
        dt.datetime(2026, 12, 10, 21, 1, 17, tzinfo=dt.UTC),
    ]
    add_roll(db, "NQ", new_contract="202706", old_contract=NEW_C)  # NQ už řádek má
    assert repository.seed_rolls(DECEMBER_2026_ROLLS) == [DECEMBER_2026_ROLLS[0]]
    assert repository.seed_rolls(DECEMBER_2026_ROLLS) == []  # další start enginu
    (row,) = repository.rolls("ES")
    assert (row.old_contract, row.new_contract) == (OLD_C, NEW_C)
    assert row.detected_at == DECEMBER_2026_ROLLS[0].detected_at
    assert (row.boundary_ts, row.gap, row.verified_at, row.assigned) == (None, None, None, ())
    assert [r.new_contract for r in repository.rolls("NQ")] == ["202706"]
    # Řádek nese starý kontrakt, takže zpětný dopočet smí před něj až k začátku řady
    assert roll_inputs([row]).start == ds.history_start()


def test_overeni_dne_se_zapisuje_s_uzavrenim_dne_a_jen_kdyz_navazuje(tmp_path: Path) -> None:
    db = make_db(tmp_path)
    repository = make_repository(db)
    repository.seed_rolls([KnownRoll("ES", OLD_C, NEW_C, utc(2026, 12, 10, 21, 1))])
    with pytest.raises(IntegrityError):
        repository.record_contract("ES", NEW_C, old_contract=OLD_C, detected_at=utc(2027, 1, 1))
    (row,) = repository.rolls("ES")
    run = dr.Run("old", 5, utc(2026, 10, 28, 22))
    minute, later = utc(2026, 10, 29, 3), utc(2026, 10, 30, 3)
    stamp = utc(2026, 12, 26)
    first_day, second_day, third_day = HISTORY[:3]

    def close(day: dt.date, before: ds.State, verification: RollVerification) -> None:
        """Uzavře den bez baru spolu s výsledkem jeho ověření."""
        repository.close_day(
            "ES",
            day,
            before=before,
            result=ds.DayResult(ds.State(closed=day), None, []),
            computed_at=stamp,
            started_at=stamp,
            verification=verification,
        )

    with pytest.raises(ValueError, match="zapisují spolu"):
        RollVerification(row, (run,), (), ROLL_TS, None, None)
    with pytest.raises(ValueError, match="bez hranice"):
        RollVerification(row, (run,), (), None, None, utc(2027, 1, 1))

    close(first_day, ds.State(), RollVerification(row, (run,), (minute,), None, None, None))
    (first,) = repository.rolls("ES")
    assert (first.verified_through, first.assigned, first.excluded) == (
        first_day,
        (run,),
        (minute,),
    )

    # Ověření ze staršího stavu řádku neprojde a den se neuzavře: nezapíše se nic
    stale = RollVerification(row, (), (), None, None, None)
    with pytest.raises(DailySetupConflict, match="nestojí na dni None"):
        close(second_day, ds.State(closed=first_day), stale)
    # Neprojde-li uzavření dne, vrátí se s ním i ověření
    fresh = RollVerification(first, (run,), (later,), None, None, None)
    with pytest.raises(DailySetupConflict, match="uzavřený do"):
        close(third_day, ds.State(closed=second_day), fresh)
    assert repository.rolls("ES") == [first]
    assert [bar["day"] for bar in bars_of(db)] == [first_day]

    # Dřívější vyřazené minuty zůstávají, nové se připojí; konec ověřování řádek zamkne
    ended = utc(2026, 12, 10, 22, 16)
    final = RollVerification(first, (run,), (later,), ROLL_TS, ROLL_GAP, ended)
    close(second_day, ds.State(closed=first_day), final)
    (done,) = repository.rolls("ES")
    assert done == final.applied(second_day)
    assert done.excluded == (minute, later) and done.verified_through == second_day
    assert (done.boundary_ts, done.gap, done.verified_at) == (ROLL_TS, ROLL_GAP, ended)
    with pytest.raises(DailySetupConflict, match="neběží"):
        close(
            third_day,
            ds.State(closed=second_day),
            RollVerification(done, (), (), ROLL_TS, 1.0, None),
        )
    assert [bar["day"] for bar in bars_of(db)] == [first_day, second_day]
    # Důvod stání se zapíše jednou a další ho nepřepíše
    repository.halt_roll("ES", NEW_C, "první důvod")
    repository.halt_roll("ES", NEW_C, "druhý důvod")
    assert repository.rolls("ES")[0].halt_reason == "první důvod"
    assert repository.rolls("ES")[0].gap == ROLL_GAP


# ── čtení historie pod PacingGuard a minutový cyklus ─────────────────────────
class SpyGuard(PacingGuard):
    def __init__(self) -> None:
        super().__init__(max_requests=100_000)
        self.priorities: list[int] = []

    async def run(self, key: Any, func: Any, *, priority: int = 0) -> Any:
        self.priorities.append(priority)
        return await super().run(key, func, priority=priority)


def bars_at(*minutes: dt.datetime, close: float = 5000.0) -> list[Bar]:
    return [Bar(ts, close, close, close, close, 10.0) for ts in minutes]


async def test_historie_se_cte_pod_pacing_guardem_s_nizsi_prioritou_nez_doplneni_baru() -> None:
    day = dt.date(2026, 12, 10)
    client = MockContractHistoryClient({("ES", OLD_C): bars_at(utc(2026, 12, 10, 14))})
    guard = SpyGuard()
    clock = Clock(utc(2026, 12, 10, 22, 16))
    reader = ContractHistoryReader(
        client.fetch_day_bars, guard, connected=lambda: True, clock=clock
    )
    until = utc(2026, 12, 10, 22)
    needs = [HistoryNeed("ES", OLD_C, day, until), HistoryNeed("ES", NEW_C, day, until)]

    reader.request(needs)
    assert reader.snapshot().loaded == {}  # požadavek nečeká: čtení běží na pozadí
    await reader.drain()
    # Doplnění barů má prioritu 0 (dnešek) a 1 (historie); ověření rollu jde až po něm
    assert guard.priorities == [ROLL_HISTORY_PRIORITY] * 2 and ROLL_HISTORY_PRIORITY == 2
    loaded = reader.snapshot().loaded
    assert set(loaded) == {("ES", OLD_C, day), ("ES", NEW_C, day)}
    assert loaded[("ES", OLD_C, day)] == DayHistory(
        {utc(2026, 12, 10, 14): dr.HistoryMinute(5000.0, 10.0)}, clock.now
    )
    # Kontrakt bez baru ten den má prázdnou historii, ne chybějící
    assert loaded[("ES", NEW_C, day)].bars == {}

    # Co je stažené, se znovu nečte; den stažený dřív, než kam má sahat, ano
    reader.request(needs)
    await reader.drain()
    assert len(client.calls) == 2
    clock.now = utc(2026, 12, 11, 22, 16)
    midnight = utc(2026, 12, 11)
    reader.request([HistoryNeed("ES", OLD_C, day, midnight)])
    assert reader.snapshot().loaded == {}
    await reader.drain()
    assert client.calls[2:] == [("ES", OLD_C, day)]
    assert reader.snapshot().loaded[("ES", OLD_C, day)].fetched_at == clock.now
    # Požadavek bez položek paměť uvolní
    reader.request([])
    assert reader.snapshot() == HistorySnapshot()


async def test_doplneni_baru_ma_pod_pacing_guardem_prednost() -> None:
    guard = PacingGuard(max_requests=1, window_s=0.05)
    order: list[str] = []

    async def backfill() -> None:
        order.append("backfill")

    async def fetch(symbol: str, contract: str, day: dt.date) -> list[Bar]:
        order.append("roll")
        return []

    await guard.run("slot", backfill)  # okno je plné: další dotazy čekají ve frontě
    reader = ContractHistoryReader(fetch, guard, connected=lambda: True)
    reader.request([HistoryNeed("ES", OLD_C, dt.date(2026, 12, 10), utc(2026, 12, 10, 22))])
    await asyncio.sleep(0)  # dotaz ověření rollu už čeká
    later = asyncio.create_task(guard.run(("ES", dt.date(2026, 12, 9)), backfill, priority=1))
    await asyncio.gather(later, reader.drain())
    assert order == ["backfill", "backfill", "roll"]


async def test_minutovy_cyklus_na_cteni_historie_ani_na_overeni_neceka(tmp_path: Path) -> None:
    tape = december_tape()
    tape.write(tmp_path)
    db, _ = seeded(tmp_path)
    clock = Clock(after_decision(FRI_11))
    job = make_job(tmp_path, clock, db)
    release = asyncio.Event()
    client = tape.client()

    async def slow(symbol: str, contract: str, day: dt.date) -> list[Bar]:
        await release.wait()  # HMDS neodpovídá
        return await client.fetch_day_bars(symbol, contract, day)

    reader = ContractHistoryReader(
        slow, PacingGuard(max_requests=100_000), connected=lambda: True, clock=clock
    )
    background: BackgroundJob[None] = BackgroundJob("Denní setupy")
    one_pass = daily_setup_pass(job, reader, asyncio.get_running_loop())

    async def passes(count: int) -> float:
        """`count` průchodů hlavní smyčky; vrací nejdelší dobu, kterou průchod zabral."""
        longest = 0.0
        for _ in range(count):
            started = time.monotonic()
            if not background.running:
                background.start(one_pass, views(ES=True), reader.snapshot())
            longest = max(longest, time.monotonic() - started)
            for _ in range(200):  # zbytek minuty: úloha doběhne ve vlákně
                await asyncio.sleep(0.005)
                if not background.running:
                    break
        return longest

    # Čtení historie stojí: průchody běží dál a úloha jen čeká na ověření
    assert await passes(3) < 0.2
    assert status_of(db) == ("waiting", WAIT_ROLL) and bars_of(db) == []
    release.set()
    await reader.drain()
    # Požadavek z vlákna dorazil do smyčky hned po doběhu: další průchod historii má
    assert await passes(2) < 0.2
    assert bars_of(db)[0]["day"] == HISTORY[0]


# ── produkční klient historie nad ib_async ───────────────────────────────────
class _Detail:
    def __init__(self, contract: Future) -> None:
        self.contract = contract


class _Bars(list):  # type: ignore[type-arg]
    reqId = 7


class _Item:
    def __init__(self, date: dt.datetime | dt.date, close: float, volume: float) -> None:
        self.date = date
        self.open = self.high = self.low = self.close = close
        self.volume = volume


class FakeIB:
    """Jen to, co klient historie z ib_async čte: detail kontraktu, historii a `errorEvent`."""

    def __init__(self) -> None:
        self.errorEvent = IB().errorEvent  # táž událost jako u skutečného klienta
        self.listeners = len(self.errorEvent)
        self.details: list[_Detail] = [
            _Detail(Future("ES", "20261218", "CME", localSymbol="ESZ6", conId=1))
        ]
        self.items: list[_Item] = []
        self.errors: list[tuple[int, int, str]] = []
        self.detail_requests: list[Future] = []
        self.history_requests: list[dict[str, Any]] = []
        self.hang = False

    async def reqContractDetailsAsync(self, contract: Future) -> list[_Detail]:
        self.detail_requests.append(contract)
        return self.details

    async def reqHistoricalDataAsync(self, contract: Future, **kwargs: Any) -> _Bars:
        self.history_requests.append({"contract": contract, **kwargs})
        if self.hang:
            await asyncio.sleep(3600)
        for error in self.errors:
            self.errorEvent.emit(*error, contract)
        return _Bars(self.items)


async def test_klient_historie_hleda_kontrakt_i_po_expiraci_a_chybu_dotazu_nevraci_jako_prazdno(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    day = dt.date(2026, 12, 10)
    ib = FakeIB()
    ib.items = [
        _Item(utc(2026, 12, 9, 23, 59), 4999.0, 3.0),  # sousední den
        _Item(dt.datetime(2026, 12, 10, 14, 0), 5000.0, 0.0),  # naivní čas je UTC
        _Item(utc(2026, 12, 10, 14, 1), 5001.0, 12.0),
        _Item(dt.date(2026, 12, 10), 5002.0, 1.0),  # denní bar sem nepatří
    ]
    client = IbContractHistoryClient(ib)  # type: ignore[arg-type]
    bars = await client.fetch_day_bars("ES", OLD_C, day)
    assert [(bar.ts, bar.close, bar.volume) for bar in bars] == [
        (utc(2026, 12, 10, 14, 0), 5000.0, 0.0),
        (utc(2026, 12, 10, 14, 1), 5001.0, 12.0),
    ]
    template = ib.detail_requests[0]
    assert (template.symbol, template.lastTradeDateOrContractMonth, template.exchange) == (
        "ES",
        OLD_C,
        "CME",
    )
    assert template.includeExpired is True
    request = ib.history_requests[0]
    assert request["contract"].includeExpired is True and request["contract"].localSymbol == "ESZ6"
    assert (request["durationStr"], request["barSizeSetting"], request["whatToShow"]) == (
        "86400 S",
        "1 min",
        "TRADES",
    )
    assert request["endDateTime"] == utc(2026, 12, 11) and request["useRTH"] is False
    assert request["timeout"] == 0  # timeout knihovny by vrátil prázdný seznam

    # Kontrakt se hledá jednou; den bez barů je prázdný seznam, varování IBKR dotaz nekazí
    ib.items = []
    ib.errors = [(7, 2106, "HMDS data farm connection is OK:ushmds"), (8, 162, "cizí dotaz")]
    assert await client.fetch_day_bars("ES", OLD_C, dt.date(2026, 12, 12)) == []
    assert len(ib.detail_requests) == 1 and len(ib.history_requests) == 2

    # Po posledním obchodním dni kontrakt bar mít nemůže: IBKR se na něj neptá, i kdyby
    # odpovídal chybou. V den expirace (18. 12.) se ještě ptá
    ib.errors = [(7, 162, "HMDS query returned no data")]
    assert await client.fetch_day_bars("ES", OLD_C, dt.date(2026, 12, 21)) == []
    assert len(ib.history_requests) == 2
    with pytest.raises(ContractHistoryError, match="IBKR chyba 162"):
        await client.fetch_day_bars("ES", OLD_C, dt.date(2026, 12, 18))
    assert len(ib.history_requests) == 3

    # Dotaz ukončený chybou IBKR vrací ib_async jako prázdný seznam: klient z něj dělá výjimku
    ib.errors = [(7, 162, "Historical Market Data Service error message:pacing violation")]
    with pytest.raises(ContractHistoryError, match="IBKR chyba 162"):
        await client.fetch_day_bars("ES", OLD_C, day)
    assert len(ib.errorEvent) == ib.listeners  # posluchač klienta se po dotazu odpojil

    # Kontrakt, který IBKR nezná, a dotaz bez odpovědi jsou také výjimka
    ib.errors, ib.details = [], []
    with pytest.raises(ContractHistoryError, match="IBKR nezná"):
        await client.fetch_day_bars("NQ", OLD_C, day)
    ib.hang = True
    monkeypatch.setattr(IbContractHistoryClient, "_REQUEST_TIMEOUT_S", 0.01)
    with pytest.raises(TimeoutError):
        await client.fetch_day_bars("ES", OLD_C, day)


def test_snimek_historie_je_pro_vlakno_nemenny() -> None:
    async def read() -> HistorySnapshot:
        client = MockContractHistoryClient({("ES", OLD_C): bars_at(utc(2026, 12, 10, 14))})
        reader = ContractHistoryReader(client.fetch_day_bars, PacingGuard(), connected=lambda: True)
        reader.request([HistoryNeed("ES", OLD_C, dt.date(2026, 12, 10), utc(2026, 12, 10, 22))])
        await reader.drain()
        return reader.snapshot()

    snapshot = asyncio.run(read())
    key: HistoryKey = ("ES", NEW_C, dt.date(2026, 12, 10))
    with pytest.raises(TypeError):
        snapshot.loaded[key] = DayHistory({}, utc(2026, 12, 10))  # type: ignore[index]
    with pytest.raises(TypeError):
        snapshot.failed[key] = "chyba"  # type: ignore[index]
    with pytest.raises(TypeError):
        next(iter(snapshot.loaded.values())).bars[utc(2026, 12, 10)] = dr.HistoryMinute(1.0, 1.0)  # type: ignore[index]
