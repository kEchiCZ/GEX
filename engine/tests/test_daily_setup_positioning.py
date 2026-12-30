"""Denní setup „Slabý závěr“ v2 — stav tří podmínek positioningu u signálu v1 (#2126).

Jen syntetické řádky `levels`, logu `features` a archivu OI (sqlite místo PG): z dat po
25. 11. 2026 se před prvním výpočtem (fáze 5, #2060) žádný stav pravidla nepočítá. Definice:
`docs/research/2039-denni-setup-slaby-zaver-v2.md`.
"""

from __future__ import annotations

import datetime as dt
import math
from collections.abc import Mapping, Sequence
from dataclasses import replace
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from sqlalchemy import create_engine
from sqlalchemy.engine import Engine
from test_daily_setup_job import (
    BASE,
    FRI_27,
    HISTORY,
    MON_30,
    TUE_1,
    WEAK,
    Clock,
    add_roll,
    after_decision,
    day_minutes,
    make_db,
    make_job,
    make_repository,
    prepared,
    trades_of,
    utc,
    views,
    write_history,
    write_minutes,
)
from test_daily_setups import COST, POINT, daily, et

from gexlens_engine.compute import daily_setup_positioning as dp
from gexlens_engine.compute import daily_setups as ds
from gexlens_engine.compute.settle import is_trading_session
from gexlens_engine.compute.setups import max_pain_strike
from gexlens_engine.daily_setups import PositioningInputs, StoredPositioning
from gexlens_engine.storage.daily_setups_store import (
    DailySetupRepository,
    positioning_from_json,
    positioning_to_json,
)
from gexlens_engine.storage.oi_archive import OIEodRepository, OIRecord
from gexlens_engine.storage.parquet_store import FEATURES_SCHEMA, LEVELS_SCHEMA

MINUTE = dt.timedelta(minutes=1)
#: Čas čtení v čistých testech a závěr dne s jeho minutou
T = utc(2026, 11, 3, 22)
CLOSE = 5000.0
CLOSE_TS = utc(2026, 11, 3, 20, 59)


def levels(
    ts: dt.datetime,
    *,
    flip: float | None = None,
    put_wall: float | None = None,
    total_gex: float | None = 1.0,
) -> dp.LevelsReading:
    return dp.LevelsReading(ts, flip, put_wall, total_gex)


# ── řádek k času čtení ───────────────────────────────────────────────────────
def test_radek_se_stitkem_casu_cteni_se_necte() -> None:
    before, at = levels(T - MINUTE, flip=1.0), levels(T, flip=2.0)
    assert dp.row_at([before, at], T) is before
    assert dp.row_at([at], T) == "no_row"
    assert dp.row_at([], T) == "no_row"


def test_radek_plati_nejvys_patnact_minut_po_konci_sve_minuty() -> None:
    edge = levels(T - 16 * MINUTE)  # minuta skončila přesně 15 minut před časem čtení
    assert dp.row_at([edge], T) is edge
    assert dp.row_at([levels(T - 17 * MINUTE)], T) == "stale"
    # Starší řádek před platným nevadí: čte se poslední
    assert dp.row_at([levels(T - 60 * MINUTE), edge], T) is edge


def test_pri_stejnem_stitku_plati_pozdeji_zapsany_radek() -> None:
    first, second = levels(T - MINUTE, flip=1.0), levels(T - MINUTE, flip=2.0)
    assert dp.row_at([first, levels(T - 5 * MINUTE), second], T) is second


def test_chybejici_slozka_retezu_a_chybejici_partice_jsou_duvod() -> None:
    for missing in ("no_chain", "no_partition"):
        assert dp.row_at(missing, T) == missing
        for condition in (
            dp.gamma_condition(CLOSE, CLOSE_TS, missing, T),
            dp.put_wall_condition(CLOSE, CLOSE_TS, missing, T),
            dp.max_pain_log_condition(CLOSE, CLOSE_TS, missing, T),
        ):
            assert (condition.state, condition.reason) == ("no_data", missing)
            assert condition.row_ts is None and condition.values is None


# ── tři podmínky ─────────────────────────────────────────────────────────────
def gamma(row: dp.LevelsReading, close: float = CLOSE) -> dp.Condition:
    return dp.gamma_condition(close, CLOSE_TS, [row], T)


def test_gamma_rezim_podle_flipu_a_bez_flipu_podle_znamenka_total_gex() -> None:
    label = T - MINUTE
    # Flip rozhoduje i proti znaménku total GEX; závěr přesně na flipu je kladný režim
    assert gamma(levels(label, flip=4990.0, total_gex=-5.0)).state == "holds"
    assert gamma(levels(label, flip=5000.0, total_gex=-5.0)).state == "holds"
    assert gamma(levels(label, flip=5000.25, total_gex=5.0)).state == "fails"
    # Chybějící flip nejsou chybějící data
    assert gamma(levels(label, total_gex=3.0)).state == "holds"
    assert gamma(levels(label, total_gex=-3.0)).state == "fails"
    held = gamma(levels(label, flip=4990.0, total_gex=-5.0))
    assert held.values == {"flip": 4990.0, "total_gex": -5.0}
    assert (held.row_ts, held.reason, held.read_at) == (label, None, None)


def test_prazdny_profil_neplati() -> None:
    label = T - MINUTE
    for total in (0.0, None, math.nan):
        for condition in (
            gamma(levels(label, flip=4990.0, total_gex=total)),
            dp.put_wall_condition(
                CLOSE, CLOSE_TS, [levels(label, put_wall=4900.0, total_gex=total)], T
            ),
        ):
            assert (condition.state, condition.reason) == ("no_data", "empty_profile")
            assert condition.row_ts == label


def test_stary_radek_je_bez_dat_i_kdyz_nese_uroven() -> None:
    old = T - 17 * MINUTE
    assert gamma(levels(old, flip=4990.0)).reason == "stale"
    assert dp.put_wall_condition(CLOSE, CLOSE_TS, [levels(old, put_wall=1.0)], T).reason == "stale"
    log = [dp.MaxPainReading(old, 6000.0)]
    assert dp.max_pain_log_condition(CLOSE, CLOSE_TS, log, T).reason == "stale"


def test_put_wall_ma_ostrou_nerovnost_a_radek_bez_zdi_neplati() -> None:
    label = T - MINUTE

    def wall(value: float | None) -> dp.Condition:
        return dp.put_wall_condition(CLOSE, CLOSE_TS, [levels(label, put_wall=value)], T)

    assert wall(4999.75).state == "holds"
    assert wall(5000.0).state == "fails"  # závěr přesně na zdi není nad zdí
    assert wall(5010.0).state == "fails"
    assert (wall(None).state, wall(None).reason) == ("no_data", "no_level")
    assert wall(4999.75).values == {"put_wall": 4999.75}


def test_max_pain_z_logu_ma_ostrou_nerovnost_a_radek_bez_hodnoty_neplati() -> None:
    label = T - MINUTE

    def log(value: float | None) -> dp.Condition:
        return dp.max_pain_log_condition(CLOSE, CLOSE_TS, [dp.MaxPainReading(label, value)], T)

    assert log(5000.25).state == "holds"
    assert log(5000.0).state == "fails"
    assert log(4990.0).state == "fails"
    assert (log(None).state, log(None).reason) == ("no_data", "no_level")
    assert (log(5000.25).row_ts, log(5000.25).values) == (label, {"max_pain": 5000.25})


OI: dict[tuple[float, str], float] = {
    (4900.0, "P"): 100.0,
    (5000.0, "C"): 40.0,
    (5050.0, "P"): 300.0,
    (5100.0, "C"): 100.0,
}


def test_max_pain_z_archivu_je_max_pain_strike_a_prazdny_archiv_je_bez_dat() -> None:
    expected = max_pain_strike(OI)
    assert expected is not None
    read = utc(2026, 11, 3, 22, 15)
    above = dp.max_pain_archive_condition(expected - 0.25, OI, read, same_contract=True)
    assert (above.state, above.values, above.read_at) == ("holds", {"max_pain": expected}, read)
    assert above.row_ts is None
    on_it = dp.max_pain_archive_condition(expected, OI, read, same_contract=True)
    assert on_it.state == "fails"
    # Archiv řetěz nenese, nebo z něj max pain spočítat nejde (nulové OI)
    for empty in ({}, {(5000.0, "C"): 0.0}):
        missing = dp.max_pain_archive_condition(CLOSE, empty, read, same_contract=True)
        assert (missing.state, missing.reason, missing.read_at) == ("no_data", "no_archive", read)
    other = dp.max_pain_archive_condition(CLOSE, OI, read, same_contract=False)
    assert (other.state, other.reason, other.values) == ("no_data", "roll", {"max_pain": expected})


# ── roll kontraktu ───────────────────────────────────────────────────────────
def test_hranice_rollu_mezi_radkem_a_zaverem_da_bez_dat() -> None:
    label = T - MINUTE  # po závěru
    morning = CLOSE_TS - 300 * MINUTE  # před závěrem
    for boundary_ts, crossed_evening, crossed_morning in (
        (CLOSE_TS, False, True),  # závěrečná minuta je první minuta nového kontraktu
        (CLOSE_TS + MINUTE, True, False),  # roll minutu po závěru: večerní řádek je na novém
        (label, True, False),
        (label + MINUTE, False, False),
        (morning, False, False),  # ranní řádek i závěr už na novém kontraktu
        (morning + MINUTE, False, True),
    ):
        boundaries = [ds.RollBoundary(boundary_ts, 60.0)]
        assert dp.crosses_roll(label, CLOSE_TS, boundaries) is crossed_evening
        assert dp.crosses_roll(CLOSE_TS, morning, boundaries) is crossed_morning
        evening = dp.gamma_condition(CLOSE, CLOSE_TS, [levels(label, flip=1.0)], T, boundaries)
        assert (evening.reason == "roll") is crossed_evening
        log = dp.max_pain_log_condition(
            CLOSE, CLOSE_TS, [dp.MaxPainReading(label, 6000.0)], T, boundaries
        )
        assert (log.reason == "roll") is crossed_evening
        wall = dp.put_wall_condition(
            CLOSE, CLOSE_TS, [levels(morning, put_wall=1.0)], morning + MINUTE, boundaries
        )
        assert (wall.reason == "roll") is crossed_morning
        if crossed_morning:
            assert (wall.state, wall.values, wall.row_ts) == ("no_data", {"put_wall": 1.0}, morning)


def test_archiv_oi_a_zaver_z_ruznych_kontraktu_podle_hranice_v_dni_klice() -> None:
    day = dt.date(2026, 12, 10)
    close_ts = utc(2026, 12, 10, 20, 59)

    def crossed(boundary: dt.datetime) -> bool:
        return dp.archive_crosses_roll(day, close_ts, [ds.RollBoundary(boundary, 60.0)])

    # Běžný roll v settle: řetěz i závěr jsou ze starého kontraktu
    assert not crossed(utc(2026, 12, 10, 21, 1))
    # Restart v den rollu před settle: archiv z rána nese starý kontrakt, závěr je z nového
    assert crossed(utc(2026, 12, 10, 15, 0))
    assert crossed(close_ts)
    assert crossed(utc(2026, 12, 10, 0, 1))
    # Hranice na začátku UTC dne klíče nebo dřív: klíč zapsala jen pipeline nového kontraktu
    assert not crossed(utc(2026, 12, 10, 0, 0))
    assert not crossed(utc(2026, 12, 9, 23, 30))
    # Den před kvartální expirací (17. 12. 2026): roll proběhl 10. 12., řetěz 18. 12. zapsala
    # pipeline nového kontraktu a závěr je z něj také
    thursday = dt.date(2026, 12, 17)
    old_roll = [ds.RollBoundary(utc(2026, 12, 10, 21, 1), 63.5)]
    assert not dp.archive_crosses_roll(thursday, utc(2026, 12, 17, 20, 59), old_roll)
    assert not dp.archive_crosses_roll(thursday, utc(2026, 12, 17, 20, 59), [])


# ── kalendář čtení ───────────────────────────────────────────────────────────
def test_cas_cteni_a_retez_dalsiho_dne_podle_kalendare() -> None:
    # Pátek proti pondělí; 27. 11. 2026 je zkrácená seance: konec 13:15 ET, US open 9:30 ET
    friday = dp.read_plan(FRI_27)
    assert friday == dp.ReadPlan(MON_30, et(2026, 11, 27, 13, 15), et(2026, 11, 27, 9, 30))
    # Běžný den
    assert dp.read_plan(TUE_1) == dp.ReadPlan(
        dt.date(2026, 12, 2), et(2026, 12, 1, 17), et(2026, 12, 1, 9, 30)
    )
    # Před svátkem: řetěz dalšího dne je až pondělní (25. 12. 2026 se neobchoduje)
    eve = dt.date(2026, 12, 24)
    assert not is_trading_session(dt.date(2026, 12, 25))
    assert dp.read_plan(eve).next_day == dt.date(2026, 12, 28)
    assert dp.read_plan(eve).end == ds.bar_end(eve)
    # Sobota a neděle obchodní den nejsou: den signálu to být nemůže
    for weekend in (dt.date(2026, 11, 28), dt.date(2026, 11, 29)):
        with pytest.raises(ValueError, match="není obchodní den"):
            dp.read_plan(weekend)
    # Partice je UTC den času čtení
    assert dp.partition_day(friday.end) == FRI_27 == dp.partition_day(friday.us_open)


def test_zaver_dne_je_ve_skutecne_cene() -> None:
    bar = ds.DailyBar(
        day=TUE_1,
        open=4900.0,
        high=4950.0,
        low=4890.0,
        close=4940.0,
        gap_sum=60.0,
        minutes=5,
        excluded=0,
        first_ts=utc(2026, 11, 30, 23),
        close_ts=utc(2026, 12, 1, 20, 59),
        incomplete=False,
    )
    assert dp.real_close(bar) == 5000.0


def test_kontext_projde_jsonem_beze_zmeny_a_nese_tri_podminky() -> None:
    context = dp.Positioning(
        4955.125,
        {
            dp.GAMMA: dp.Condition(
                "fails", values={"flip": 4960.0, "total_gex": -1.5e9}, row_ts=T - MINUTE
            ),
            dp.PUT_WALL: dp.Condition("no_data", "no_chain"),
            dp.MAX_PAIN: dp.Condition("holds", values={"max_pain": 5000.0}, read_at=T),
        },
    )
    stored = positioning_to_json(context)
    assert positioning_from_json(stored) == context
    rules = stored["rules"]
    assert isinstance(rules, dict)
    assert {name: rule["definition"] for name, rule in rules.items()} == dp.DEFINITIONS
    with pytest.raises(ValueError, match="čekám"):
        dp.Positioning(1.0, {dp.GAMMA: dp.Condition("holds")})
    rules[dp.GAMMA]["definition"] = 2
    with pytest.raises(ValueError, match="verzi 2"):
        positioning_from_json(stored)


# ── výběr obchodů pravidla, karta a srovnání (#2127) ─────────────────────────
def context_with(*states: dp.ConditionState) -> dp.Positioning:
    """Kontext se stavy podmínek v pořadí `dp.RULES`; „bez dat“ nese důvod."""
    return dp.Positioning(
        CLOSE,
        {
            rule: dp.Condition(state, "no_chain" if state == "no_data" else None)
            for rule, state in zip(dp.RULES, states, strict=True)
        },
    )


MON_16 = dt.date(2026, 11, 16)
WED_18 = dt.date(2026, 11, 18)
THU_19 = dt.date(2026, 11, 19)
#: Uzavřený obchod po pondělí 16. 11.: vstup v úterním baru, výstup ve čtvrtečním
FIRST_TRADE = ds.Trade(
    signal=ds.Signal(MON_16, 0.1, 40.0, 4900.0),
    entry_ts=et(2026, 11, 16, 18),
    entry=5000.0,
    cost=COST,
    exit_ts=et(2026, 11, 18, 18),
    exit=5030.0,
    reason="time",
)
#: Otevřený obchod po čtvrtku 19. 11.: vstup v pátečním baru
RUNNING_TRADE = ds.Trade(
    signal=ds.Signal(THU_19, 0.1, 36.0, 4950.0),
    entry_ts=et(2026, 11, 19, 18),
    entry=5040.0,
    cost=COST,
)
SERIES_DAYS = ds.trading_days(MON_16, dt.date(2026, 11, 23))
SERIES_BARS = [
    daily(MON_16, 4990.0, 5005.0, 4985.0, 5000.0),
    daily(dt.date(2026, 11, 17), 5000.0, 5015.0, 4995.0, 5010.0),
    daily(WED_18, 5010.0, 5012.0, 4985.0, 4990.0),
    daily(THU_19, 4990.0, 5045.0, 4988.0, 5040.0),
    daily(dt.date(2026, 11, 20), 5040.0, 5050.0, 5030.0, 5045.0),
    daily(dt.date(2026, 11, 23), 5045.0, 5055.0, 5035.0, 5050.0),
]


def test_tri_skupiny_davaji_pocet_obchodu_a_obchod_je_prave_v_jedne() -> None:
    second = replace(FIRST_TRADE, signal=ds.Signal(WED_18, 0.15, 40.0, 4890.0))
    trades = [FIRST_TRADE, second, RUNNING_TRADE]
    signals = {
        MON_16: context_with("holds", "fails", "no_data"),
        WED_18: context_with("fails", "fails", "no_data"),
        THU_19: context_with("holds", "no_data", "no_data"),
        # kontext neprovedeného signálu: obchod k němu není, do žádné skupiny nepatří
        dt.date(2026, 11, 24): context_with("holds", "holds", "holds"),
    }
    expected = {
        dp.GAMMA: ([FIRST_TRADE, RUNNING_TRADE], [second], []),
        dp.PUT_WALL: ([], [FIRST_TRADE, second], [RUNNING_TRADE]),
        dp.MAX_PAIN: ([], [], trades),
    }
    for rule in dp.RULES:
        groups = dp.trades_by_state(trades, signals, rule)
        assert tuple(groups) == dp.STATES == ("holds", "fails", "no_data")
        assert tuple(groups.values()) == expected[rule]
        assert sum(len(group) for group in groups.values()) == len(trades)
    assert dp.trades_by_state([], signals, dp.GAMMA) == {"holds": [], "fails": [], "no_data": []}
    with pytest.raises(ValueError, match="nemá kontext positioningu"):
        dp.trades_by_state(trades, {MON_16: signals[MON_16]}, dp.GAMMA)
    with pytest.raises(ValueError, match="neznám"):
        dp.trades_by_state(trades, signals, "v2_flip")


def test_karta_pravidla_je_karta_v1_nad_vzatymi_obchody_a_jinde_ma_rada_nulu() -> None:
    trades = [FIRST_TRADE, RUNNING_TRADE]
    signals = {
        MON_16: context_with("holds", "fails", "no_data"),
        THU_19: context_with("fails", "holds", "no_data"),
    }
    # v1: oba obchody; otevřený se od pátku oceňuje závěrem dne
    whole = ds.daily_values(SERIES_DAYS, SERIES_BARS, trades, POINT)
    assert whole == pytest.approx([0.0, 46.28, -53.72, 146.28, 167.56, 192.56])

    # v2_gamma vzalo jen první obchod: řada je řada v1 nad tímto obchodem a v pátek
    # a v pondělí, kdy běží jen obchod, který pravidlo vynechalo, se nemění
    taken = dp.trades_by_state(trades, signals, dp.GAMMA)["holds"]
    values = ds.daily_values(SERIES_DAYS, SERIES_BARS, taken, POINT)
    assert values == ds.daily_values(SERIES_DAYS, SERIES_BARS, [FIRST_TRADE], POINT)
    assert ds.daily_changes(values) == pytest.approx([0.0, 46.28, -100.0, 200.0, 0.0, 0.0])
    card = ds.card_metrics(taken, 0, values, POINT)
    assert (card.trades, card.days) == (1, 6)
    assert card.sum_usd == pytest.approx(146.28)
    assert card.sum_r == pytest.approx(146.28 / ((5000.0 - 4900.0) * POINT))

    # v2_put_wall vzalo jen otevřený obchod: do čtvrtka 0 $, potom jeho ocenění závěrem;
    # uzavřený obchod pravidlo nemá
    taken = dp.trades_by_state(trades, signals, dp.PUT_WALL)["holds"]
    values = ds.daily_values(SERIES_DAYS, SERIES_BARS, taken, POINT)
    assert values == pytest.approx([0.0, 0.0, 0.0, 0.0, 21.28, 46.28])
    assert ds.card_metrics(taken, 0, values, POINT).trades == 0

    # v2_max_pain nevzalo nic: řada je samá nula a karta nemá obchod ani Sharpe
    taken = dp.trades_by_state(trades, signals, dp.MAX_PAIN)["holds"]
    values = ds.daily_values(SERIES_DAYS, SERIES_BARS, taken, POINT)
    assert values == [0.0] * 6
    empty = ds.card_metrics(taken, 0, values, POINT)
    assert (empty.trades, empty.sum_r, empty.mean_r, empty.sharpe) == (0, 0.0, None, None)

    # srovnání: součty skupin dávají součty v1 a počty počet uzavřených obchodů v1
    v1 = ds.card_metrics(trades, 0, whole, POINT)
    for rule in dp.RULES:
        sums = [
            ds.card_metrics(group, 0, [], POINT)
            for group in dp.trades_by_state(trades, signals, rule).values()
        ]
        assert sum(item.trades for item in sums) == v1.trades == 1
        assert sum(item.sum_r for item in sums) == pytest.approx(v1.sum_r)


# ── čtení z partic a z archivu OI ────────────────────────────────────────────
def chain(day: dt.date) -> str:
    return day.strftime("%Y%m%d")


def write_levels(
    derived: Path,
    expiry: dt.date,
    rows: Sequence[tuple[dt.datetime, float | None, float | None, float | None]],
    symbol: str = "ES",
) -> None:
    """Zapíše partici `levels` řetězu: (štítek, flip, put wall, total GEX) v daném pořadí."""
    path = derived / symbol / chain(expiry) / "levels" / f"{rows[0][0].date().isoformat()}.parquet"
    path.parent.mkdir(parents=True, exist_ok=True)
    table = pa.Table.from_pylist(
        [
            {"ts_min": ts, "flip": flip, "put_wall": put_wall, "total_gex": total}
            for ts, flip, put_wall, total in rows
        ],
        schema=LEVELS_SCHEMA,
    )
    pq.write_table(table, path)


def write_log(
    derived: Path,
    rows: Sequence[tuple[dt.datetime, dt.date, float | None]],
    symbol: str = "ES",
) -> None:
    """Zapíše partici logu `features`: (štítek, expirace řetězu, max pain)."""
    path = derived / symbol / "features" / f"{rows[0][0].date().isoformat()}.parquet"
    path.parent.mkdir(parents=True, exist_ok=True)
    table = pa.Table.from_pylist(
        [
            {
                "ts": ts,
                "expiry": chain(expiry),
                "open": 1.0,
                "high": 1.0,
                "low": 1.0,
                "close": 1.0,
                "call_flow": 0.0,
                "put_flow": 0.0,
                "opt_vol": 0.0,
                "max_pain": max_pain,
            }
            for ts, expiry, max_pain in rows
        ],
        schema=FEATURES_SCHEMA,
    )
    pq.write_table(table, path)


def make_oi(tmp_path: Path) -> OIEodRepository:
    repository = OIEodRepository(create_engine(f"sqlite+pysqlite:///{tmp_path / 'oi.sqlite'}"))
    repository.ensure_schema()
    return repository


def write_oi(
    repository: OIEodRepository,
    expiry: dt.date,
    day: dt.date,
    oi: Mapping[tuple[float, str], float],
    trading_class: str = "",
) -> None:
    repository.upsert_many(
        [
            OIRecord("ES", chain(expiry), strike, right, day, value, trading_class=trading_class)
            for (strike, right), value in oi.items()
        ],
        captured_ts=utc(2026, 11, 27, 12),
    )


class Recording:
    """Vstupy pravidel v2, které si pamatují, co se z nich četlo."""

    def __init__(self, inner: PositioningInputs) -> None:
        self.inner = inner
        self.calls: list[tuple[str, dt.date, dt.date]] = []

    def levels(
        self, symbol: str, expiry: dt.date, utc_day: dt.date
    ) -> Sequence[dp.LevelsReading] | dp.MissingSource:
        self.calls.append(("levels", expiry, utc_day))
        return self.inner.levels(symbol, expiry, utc_day)

    def max_pain_log(
        self, symbol: str, expiry: dt.date, utc_day: dt.date
    ) -> Sequence[dp.MaxPainReading] | dp.MissingSource:
        self.calls.append(("log", expiry, utc_day))
        return self.inner.max_pain_log(symbol, expiry, utc_day)

    def oi(self, symbol: str, expiry: dt.date, day: dt.date) -> Mapping[tuple[float, str], float]:
        self.calls.append(("oi", expiry, day))
        return self.inner.oi(symbol, expiry, day)

    def read(self, kind: str) -> list[tuple[dt.date, dt.date]]:
        return [(expiry, day) for name, expiry, day in self.calls if name == kind]


def test_cteni_partic_rozlisi_chybejici_retez_partici_a_radek(tmp_path: Path) -> None:
    inputs = StoredPositioning(tmp_path, make_oi(tmp_path))
    # Týden rollu: složka řetězu neexistuje
    assert inputs.levels("ES", MON_30, FRI_27) == "no_chain"
    label = utc(2026, 11, 27, 18, 14)
    write_levels(tmp_path, MON_30, [(label, None, 4950.0, None)])
    assert inputs.levels("ES", MON_30, MON_30) == "no_partition"
    assert inputs.levels("ES", MON_30, FRI_27) == [dp.LevelsReading(label, None, 4950.0, None)]
    # Log: bez partice, a s particí bez řádku řetězu
    assert inputs.max_pain_log("ES", MON_30, FRI_27) == "no_partition"
    write_log(tmp_path, [(label, FRI_27, 5000.0), (label, MON_30, None)])
    assert inputs.max_pain_log("ES", MON_30, FRI_27) == [dp.MaxPainReading(label, None)]
    assert inputs.max_pain_log("ES", TUE_1, FRI_27) == []
    assert dp.max_pain_log_condition(CLOSE, label, [], label + MINUTE).reason == "no_row"


def test_archiv_oi_se_cte_pod_klicem_dne_a_scita_pres_serie(tmp_path: Path) -> None:
    repository = make_oi(tmp_path)
    inputs = StoredPositioning(tmp_path, repository)
    write_oi(repository, MON_30, FRI_27, OI, "E1A")
    write_oi(repository, MON_30, FRI_27, {(5050.0, "P"): 50.0, (5200.0, "C"): 10.0}, "EW")
    write_oi(repository, MON_30, MON_30, {(4000.0, "P"): 999.0})  # jiný klíč dne
    write_oi(repository, TUE_1, FRI_27, {(4000.0, "P"): 999.0})  # jiný řetěz
    read = inputs.oi("ES", MON_30, FRI_27)
    assert read == {**OI, (5050.0, "P"): 350.0, (5200.0, "C"): 10.0}
    records = repository.values_for("ES", chain(MON_30), FRI_27)
    expected = max_pain_strike({(r.strike, r.right): r.oi for r in records})
    condition = dp.max_pain_archive_condition(CLOSE, read, T, same_contract=True)
    assert condition.values == {"max_pain": expected}
    assert inputs.oi("ES", MON_30, TUE_1) == {}


# ── úloha ────────────────────────────────────────────────────────────────────
#: Časy čtení dne 27. 11. 2026 (zkrácená seance): konec obchodování a US open
END = et(2026, 11, 27, 13, 15)
US_OPEN = et(2026, 11, 27, 9, 30)
#: Závěr slabého dne `WEAK`
WEAK_CLOSE = 4955.0


def context_of(db: Engine, day: dt.date = FRI_27) -> dp.Positioning:
    return DailySetupRepository(db).positioning("ES")[day]


def write_inputs(tmp_path: Path, repository: OIEodRepository) -> float:
    """Vstupy tří podmínek pro signál z 27. 11. 2026; vrací max pain archivu OI."""
    write_levels(
        tmp_path,
        MON_30,
        [
            (END - 2 * MINUTE, 4900.0, None, 1.0e9),
            (END - MINUTE, 4960.0, None, 5.0),
            (END, 4000.0, None, 5.0),  # štítek času čtení: nečte se
        ],
    )
    write_levels(
        tmp_path,
        FRI_27,
        [(US_OPEN - MINUTE, None, 4950.0, -2.0), (US_OPEN, None, 4990.0, -2.0)],
    )
    # Log by dal jiný stav než archiv: u dne s časem uzavření se nečte
    write_log(tmp_path, [(END - MINUTE, MON_30, 4000.0)])
    write_oi(repository, MON_30, FRI_27, OI)
    expected = max_pain_strike(OI)
    assert expected is not None and expected > WEAK_CLOSE
    return expected


def test_den_s_casem_uzavreni_cte_archiv_oi_a_log_necte(tmp_path: Path) -> None:
    clock = Clock(after_decision(HISTORY[-1]))
    oi = make_oi(tmp_path)
    inputs = Recording(StoredPositioning(tmp_path, oi))
    db, job = prepared(tmp_path, clock, inputs)
    assert inputs.calls == []  # historie ATR rozhodnutí nemá a nic nečte
    write_minutes(tmp_path, "ES", day_minutes(FRI_27, *WEAK))
    max_pain = write_inputs(tmp_path, oi)

    clock.now = ds.first_scheduled_minute(MON_30) - dt.timedelta(seconds=20)
    job.run(views(ES=True))
    (row,) = trades_of(db)
    assert (row.signal_day, row.status, row.decided_at) == (FRI_27, "pending", clock.now)
    context = context_of(db)
    assert context.close == WEAK_CLOSE
    assert context.conditions[dp.GAMMA] == dp.Condition(
        "fails", values={"flip": 4960.0, "total_gex": 5.0}, row_ts=END - MINUTE
    )
    assert context.conditions[dp.PUT_WALL] == dp.Condition(
        "holds", values={"put_wall": 4950.0}, row_ts=US_OPEN - MINUTE
    )
    assert context.conditions[dp.MAX_PAIN] == dp.Condition(
        "holds", values={"max_pain": max_pain}, read_at=row.decided_at
    )
    assert inputs.read("oi") == [(MON_30, FRI_27)]
    assert inputs.read("log") == []
    assert inputs.read("levels") == [(MON_30, FRI_27), (FRI_27, FRI_27)]


class TickingClock(Clock):
    """Hodiny, které se každým přečtením posunou o sekundu."""

    def __call__(self) -> dt.datetime:
        self.now += dt.timedelta(seconds=1)
        return self.now


def test_archiv_oi_se_cte_pred_casem_uzavreni_dne(tmp_path: Path) -> None:
    clock = TickingClock(after_decision(HISTORY[-1]))
    oi = make_oi(tmp_path)
    db, job = prepared(tmp_path, clock, StoredPositioning(tmp_path, oi))
    write_minutes(tmp_path, "ES", day_minutes(FRI_27, *WEAK))
    write_inputs(tmp_path, oi)
    clock.now = after_decision(FRI_27)
    job.run(views(ES=True))
    (row,) = trades_of(db)
    read_at = context_of(db).conditions[dp.MAX_PAIN].read_at
    assert read_at is not None and row.decided_at is not None
    # Čas přečtení je změřený hned po čtení archivu; hodiny uzavření dne se čtou až po něm
    assert row.decided_at - read_at == dt.timedelta(seconds=1)


def test_prazdny_archiv_u_dne_s_casem_uzavreni_log_nenahradi(tmp_path: Path) -> None:
    clock = Clock(after_decision(HISTORY[-1]))
    inputs = Recording(StoredPositioning(tmp_path, make_oi(tmp_path)))
    db, job = prepared(tmp_path, clock, inputs)
    write_minutes(tmp_path, "ES", day_minutes(FRI_27, *WEAK))
    # Log řetěz dalšího dne nese, archiv ne: stav je „bez dat“ a log se nečte
    write_log(tmp_path, [(END - MINUTE, MON_30, 5000.0)])
    clock.now = after_decision(FRI_27)
    job.run(views(ES=True))
    pain = context_of(db).conditions[dp.MAX_PAIN]
    assert (pain.state, pain.reason, pain.values) == ("no_data", "no_archive", None)
    assert inputs.read("log") == [] and inputs.read("oi") == [(MON_30, FRI_27)]


def test_kontext_se_po_uzavreni_dne_nemeni_a_opakovany_beh_nic_neprepise(tmp_path: Path) -> None:
    clock = Clock(after_decision(HISTORY[-1]))
    oi = make_oi(tmp_path)
    inputs = StoredPositioning(tmp_path, oi)
    db, job = prepared(tmp_path, clock, inputs)
    write_minutes(tmp_path, "ES", day_minutes(FRI_27, *WEAK))
    write_inputs(tmp_path, oi)
    clock.now = ds.first_scheduled_minute(MON_30) - dt.timedelta(seconds=20)
    job.run(views(ES=True))
    recorded = context_of(db)

    # Partice i archiv se po uzavření dne změní; obchod vstoupí a skončí
    write_levels(tmp_path, MON_30, [(END - MINUTE, 4000.0, None, 9.0)])
    write_levels(tmp_path, FRI_27, [(US_OPEN - MINUTE, None, 4999.0, 9.0)])
    write_oi(oi, MON_30, FRI_27, {(4000.0, "P"): 1.0e6})
    write_minutes(tmp_path, "ES", day_minutes(MON_30, 4960.0, 5010.0, 4955.0, 5005.0))
    write_minutes(tmp_path, "ES", day_minutes(TUE_1, *BASE))
    for now in (after_decision(MON_30), after_decision(TUE_1), after_decision(TUE_1) + MINUTE):
        clock.now = now
        job.run(views(ES=True))
    (row,) = trades_of(db)
    assert (row.status, row.reason) == ("closed", "rule")
    assert context_of(db) == recorded
    # Nová úloha nad stejným záznamem (restart): nic nezdvojí ani nepřepíše
    make_job(tmp_path, clock, db, positioning=inputs).run(views(ES=True))
    assert trades_of(db) == [row]
    assert DailySetupRepository(db).positioning("ES") == {FRI_27: recorded}


def test_den_bez_casu_uzavreni_cte_log_a_archiv_necte(tmp_path: Path) -> None:
    write_history(tmp_path)
    write_minutes(tmp_path, "ES", day_minutes(FRI_27, *WEAK))
    oi = make_oi(tmp_path)
    inputs = Recording(StoredPositioning(tmp_path, oi))
    write_inputs(tmp_path, oi)
    db = make_db(tmp_path)
    make_repository(db)
    add_roll(db)
    # První běh úlohy až po skončení dne: zpětný dopočet, signál čas uzavření nemá
    make_job(tmp_path, Clock(after_decision(FRI_27)), db, positioning=inputs).run(views(ES=True))
    (row,) = trades_of(db)
    assert (row.signal_day, row.status, row.decided_at) == (FRI_27, "pending", None)
    max_pain = context_of(db).conditions[dp.MAX_PAIN]
    assert max_pain == dp.Condition("fails", values={"max_pain": 4000.0}, row_ts=END - MINUTE)
    assert inputs.read("oi") == []
    assert inputs.read("log") == [(MON_30, FRI_27)]
    # Řádky `levels` čte zpětný dopočet stejně jako živý běh
    assert context_of(db).conditions[dp.GAMMA].row_ts == END - MINUTE
    assert context_of(db).conditions[dp.PUT_WALL].state == "holds"


def test_neprovedeny_signal_nese_kontext_a_chybejici_vstupy_maji_duvod(tmp_path: Path) -> None:
    clock = Clock(after_decision(HISTORY[-1]))
    db, job = prepared(tmp_path, clock)  # žádný řetěz, žádný log, prázdný archiv
    write_minutes(tmp_path, "ES", day_minutes(FRI_27, *WEAK))
    write_minutes(tmp_path, "ES", day_minutes(MON_30, *BASE))
    clock.now = ds.first_scheduled_minute(MON_30)  # den uzavřen až ve vstupní minutě
    job.run(views(ES=True))
    (row,) = trades_of(db)
    assert (row.status, row.reason) == ("unfilled", "late")
    context = context_of(db)
    assert context.close == WEAK_CLOSE
    reasons = {rule: (c.state, c.reason) for rule, c in context.conditions.items()}
    assert reasons == {
        dp.GAMMA: ("no_data", "no_chain"),
        dp.PUT_WALL: ("no_data", "no_chain"),
        dp.MAX_PAIN: ("no_data", "no_archive"),
    }
    assert context.conditions[dp.MAX_PAIN].read_at == clock.now


def test_restart_v_den_rollu_pred_settle_da_bez_dat_pro_radek_i_archiv(tmp_path: Path) -> None:
    write_history(tmp_path)
    db = make_db(tmp_path)
    make_repository(db)
    # Přepnutí dopoledne 27. 11.: ranní řádek je na starém kontraktu, závěr už na novém
    boundary = US_OPEN + 60 * MINUTE
    add_roll(db, boundary_ts=boundary, detected_at=boundary)
    clock = Clock(after_decision(HISTORY[-1]))
    oi = make_oi(tmp_path)
    job = make_job(tmp_path, clock, db, positioning=StoredPositioning(tmp_path, oi))
    job.run(views(ES=True))
    write_minutes(tmp_path, "ES", day_minutes(FRI_27, *WEAK))
    max_pain = write_inputs(tmp_path, oi)

    clock.now = after_decision(FRI_27)
    job.run(views(ES=True))
    context = context_of(db)
    # Večerní řádek řetězu dalšího dne i závěr jsou z nového kontraktu
    assert context.conditions[dp.GAMMA].state == "fails"
    wall = context.conditions[dp.PUT_WALL]
    assert (wall.state, wall.reason, wall.values) == ("no_data", "roll", {"put_wall": 4950.0})
    # Archiv pod klíčem 27. 11. mohla ráno zapsat pipeline starého kontraktu, závěr je z nového
    pain = context.conditions[dp.MAX_PAIN]
    assert (pain.state, pain.reason, pain.values) == ("no_data", "roll", {"max_pain": max_pain})


def test_signal_bez_kontextu_a_kontext_bez_signalu_se_nezapise(tmp_path: Path) -> None:
    repository = make_repository(make_db(tmp_path))
    stamp = utc(2026, 12, 1)
    signal = ds.Signal(FRI_27, 0.1, 10.0, 4900.0)
    entry = ds.first_scheduled_minute(MON_30)
    with_signal = ds.DayResult(ds.State(signal=signal, fill_from=entry, closed=FRI_27), None, [])
    without = ds.DayResult(ds.State(closed=FRI_27), None, [])
    context = dp.Positioning(1.0, {rule: dp.Condition("no_data", "no_chain") for rule in dp.RULES})
    for result, positioning, message in (
        (with_signal, None, "kontext positioningu chybí"),
        (without, context, "kontext positioningu přišel"),
    ):
        with pytest.raises(ValueError, match=message):
            repository.close_day(
                "ES",
                FRI_27,
                before=ds.State(),
                result=result,
                computed_at=stamp,
                started_at=stamp,
                positioning=positioning,
            )
    assert repository.list_trades("ES") == [] and repository.checkpoint("ES") is None
