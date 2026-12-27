"""Denní setup „Slabý závěr“ v1 — čisté funkce `compute/daily_setups.py` (#2054, #2094, ADR-0064).

Jen syntetické minuty: z dat po 25. 11. 2026 se před prvním výpočtem (fáze 5, #2060) nic
nepočítá. Shodu se zmrazeným skriptem měření ověřuje `test_daily_setups_frozen.py`.
"""

from __future__ import annotations

import datetime as dt
import itertools
import math
import random
import statistics
from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass, replace

import pytest

from gexlens_engine.compute import daily_setups as ds
from gexlens_engine.compute.marketclock import is_market_closed
from gexlens_engine.compute.settle import (
    ET_TZ,
    is_trading_session,
    next_trading_session,
    previous_trading_session,
    session_bounds,
)

COST = 3.72  # náklad 1 MES
POINT = 5.0  # hodnota bodu 1 MES


@dataclass(frozen=True)
class M:
    """Uložená minuta v testu."""

    ts: dt.datetime
    open: float
    high: float
    low: float
    close: float
    #: Původ minuty jako v `derived/{symbol}/bars`; pravidlo ho nečte
    source: str = "ibkr"


def et(year: int, month: int, day: int, hour: int, minute: int = 0) -> dt.datetime:
    """Čas na hodinách ET jako UTC."""
    return dt.datetime(year, month, day, hour, minute, tzinfo=ET_TZ).astimezone(dt.UTC)


def utc(year: int, month: int, day: int, hour: int, minute: int = 0) -> dt.datetime:
    return dt.datetime(year, month, day, hour, minute, tzinfo=dt.UTC)


def flat(ts: dt.datetime, price: float) -> M:
    return M(ts, price, price, price, price)


def cost_at(_ts: dt.datetime) -> float:
    return COST


def run(
    state: ds.State,
    minutes: list[M],
    *,
    cost: Callable[[dt.datetime], float] = cost_at,
    boundaries: Sequence[ds.RollBoundary] = (),
    excluded: Collection[dt.datetime] = (),
) -> tuple[ds.State, list[ds.Trade | ds.UnfilledSignal]]:
    """Vyhodnotí minuty neuzavřeného dne: toho, kterému patří poslední z nich."""
    day = ds.trading_day_of(minutes[-1].ts)
    return ds.advance(state, day, minutes, cost_at=cost, boundaries=boundaries, excluded=excluded)


def daily(
    day: dt.date, o: float, h: float, lo: float, c: float, gap_sum: float = 0.0
) -> ds.DailyBar:
    """Denní bar zadaný přímo (bez minut)."""
    start = ds.bar_start(day)
    return ds.DailyBar(day, o, h, lo, c, gap_sum, 1, 0, start, start, False)


def history(before: dt.date, count: int = 20) -> list[ds.DailyBar]:
    """`count` barů před dnem `before`: závěr 5000, rozpětí 40 b (TR = 40)."""
    days: list[dt.date] = []
    day = before
    for _ in range(count):
        day = previous_trading_session(day)
        days.append(day)
    return [daily(d, 5000.0, 5020.0, 4980.0, 5000.0) for d in reversed(days)]


WED = dt.date(2026, 11, 18)
THU = dt.date(2026, 11, 19)
FRI = dt.date(2026, 11, 20)
MON = dt.date(2026, 11, 23)
TUE = dt.date(2026, 11, 24)
#: Slabý závěr: IBS = 5 / 60, TR = 60, ATR = (19 × 40 + 60) / 20 = 41, stop = 4955 − 102,5
WEAK = (5000.0, 5010.0, 4950.0, 4955.0)
STOP = 4852.5


def signal_state(day: dt.date) -> ds.State:
    """Stav po rozhodnutí o dni `day` se slabým závěrem: čeká signál se stopem 4852,5."""
    state = ds.decide(ds.State(), [*history(day), daily(day, *WEAK)])
    assert state.signal is not None and state.signal.stop == STOP
    return state


def open_trade(day: dt.date, entry: float = 4960.0) -> tuple[ds.State, dt.datetime]:
    """Stav s obchodem otevřeným na první minutě baru po dni `day`."""
    start = ds.bar_start(next_trading_session(day))
    state, done = run(signal_state(day), [flat(start, entry)])
    assert done == [] and state.trade is not None
    return state, start


# ── kalendář baru ────────────────────────────────────────────────────────────
def test_bar_bezneho_dne_zacina_v_18_et_a_konci_v_17_et() -> None:
    assert ds.bar_start(WED) == et(2026, 11, 17, 18) == utc(2026, 11, 17, 23)
    assert ds.bar_end(WED) == et(2026, 11, 18, 17) == utc(2026, 11, 18, 22)
    summer = dt.date(2026, 7, 15)
    assert ds.bar_start(summer) == utc(2026, 7, 14, 22)
    assert ds.bar_end(summer) == utc(2026, 7, 15, 21)


def test_sobota_a_nedele_bar_nemaji() -> None:
    saturday, sunday = dt.date(2026, 11, 21), dt.date(2026, 11, 22)
    for day in (saturday, sunday):
        assert not is_trading_session(day)
        with pytest.raises(ValueError, match="není obchodní den"):
            ds.bar_start(day)
        with pytest.raises(ValueError, match="není obchodní den"):
            ds.bar_end(day)
        with pytest.raises(ValueError, match="není obchodní den"):
            ds.build_daily_bar(day, [])
        with pytest.raises(ValueError, match="není obchodní den"):
            ds.evaluate_day(ds.State(), [], day, [], cost_at=cost_at)
    assert ds.trading_days(FRI, MON) == [FRI, MON]
    # sobotní minuta i nedělní minuta před otevřením patří pondělí
    assert ds.trading_day_of(utc(2026, 11, 21, 12)) == MON
    assert ds.trading_day_of(et(2026, 11, 22, 12)) == MON
    assert ds.trading_day_of(et(2026, 11, 22, 18)) == MON


def test_pondeli_navazuje_na_patek() -> None:
    assert next_trading_session(FRI) == MON
    assert previous_trading_session(MON) == FRI
    assert ds.bar_end(FRI) == et(2026, 11, 20, 17)
    assert ds.bar_start(MON) == et(2026, 11, 22, 18)
    # páteční minuta po konci obchodování patří pondělí, poslední páteční minuta pátku
    assert ds.trading_day_of(et(2026, 11, 20, 16, 59)) == FRI
    assert ds.trading_day_of(et(2026, 11, 20, 17)) == MON
    # TR pondělí se měří proti závěru pátku: mezera přes víkend je v ATR
    bars = [*history(FRI), daily(FRI, 5000.0, 5020.0, 4980.0, 4990.0)]
    monday = daily(MON, 5100.0, 5110.0, 5090.0, 5105.0)
    assert ds.atr([*bars, monday]) == pytest.approx((18 * 40 + 40 + (5110 - 4990)) / 20)
    # rozhodnutí o pátku se plní v neděli v 18:00 ET
    assert signal_state(FRI).fill_from == et(2026, 11, 22, 18)


def test_svatek_ve_ctvrtek_patri_k_baru_patku_a_patek_je_zkraceny() -> None:
    friday = dt.date(2026, 11, 27)  # den po Díkůvzdání: zkrácená seance
    assert ds.bar_start(friday) == et(2026, 11, 25, 18)  # open sváteční seance
    assert ds.bar_end(friday) == et(2026, 11, 27, 13, 15)
    minutes = [
        M(et(2026, 11, 25, 17, 30), 90.0, 500.0, 1.0, 90.0),  # pauza středy: mimo bary
        M(et(2026, 11, 25, 18), 100.0, 101.0, 99.0, 100.5),  # open sváteční seance
        M(et(2026, 11, 26, 10), 100.5, 108.0, 100.0, 107.0),  # maximum ve sváteční seanci
        M(et(2026, 11, 26, 18), 107.0, 107.5, 106.0, 106.5),  # první minuta vlastní seance
        M(et(2026, 11, 27, 12, 59), 106.5, 107.0, 105.0, 105.5),  # poslední minuta před settle
        M(et(2026, 11, 27, 13, 5), 105.5, 106.0, 95.0, 96.0),  # po settle: minimum
        M(et(2026, 11, 27, 13, 20), 96.0, 400.0, 2.0, 96.0),  # po konci obchodování
    ]
    bar = ds.build_daily_bar(friday, minutes)
    assert bar is not None
    assert (bar.open, bar.high, bar.low, bar.close) == (100.0, 108.0, 95.0, 105.5)
    assert (bar.minutes, bar.first_ts, bar.close_ts) == (
        5,
        et(2026, 11, 25, 18),
        et(2026, 11, 27, 12, 59),
    )
    assert not bar.incomplete
    assert ds.trading_day_of(et(2026, 11, 26, 10)) == friday
    assert ds.trading_day_of(et(2026, 11, 27, 13, 20)) == dt.date(2026, 11, 30)
    # bez minut sváteční seance, ve které Globex podle rozvrhu obchodoval, je bar neúplný
    own = [minute for minute in minutes if minute.ts >= et(2026, 11, 26, 18)]
    partial = ds.build_daily_bar(friday, own)
    assert partial is not None and partial.incomplete
    assert (partial.open, partial.high) == (107.0, 107.5)


def test_svatek_v_pondeli_bar_utery_zacina_v_nedeli() -> None:
    tuesday = dt.date(2027, 1, 19)  # po Dni Martina Luthera Kinga
    assert ds.bar_start(tuesday) == et(2027, 1, 17, 18)
    assert ds.trading_day_of(et(2027, 1, 18, 10)) == tuesday
    # rozhodnutí o pátku před svátkem se plní na open sváteční seance v neděli
    assert signal_state(dt.date(2027, 1, 15)).fill_from == et(2027, 1, 17, 18)
    # rozhodnutí o středě před Díkůvzdáním se plní týž večer na open sváteční seance
    assert signal_state(dt.date(2026, 11, 25)).fill_from == et(2026, 11, 25, 18)


def test_svatek_bez_globexu_bar_neoznaci() -> None:
    friday = dt.date(2025, 12, 26)  # po Vánocích ve čtvrtek: Globex 25. 12. neobchoduje
    assert ds.bar_start(friday) == et(2025, 12, 24, 18)
    minutes = [
        flat(et(2025, 12, 25, 18), 100.0),
        flat(et(2025, 12, 26, 15, 59), 101.0),
    ]
    bar = ds.build_daily_bar(friday, minutes)
    assert bar is not None and not bar.incomplete


def test_svatek_v_patek_seance_do_zadneho_baru_nepatri() -> None:
    thursday, monday = dt.date(2026, 7, 2), dt.date(2026, 7, 6)  # pátek 3. 7. je svátek
    assert next_trading_session(thursday) == monday
    assert ds.bar_end(thursday) == et(2026, 7, 2, 17)
    assert ds.bar_start(monday) == et(2026, 7, 5, 18)  # sváteční seance se přeskočí
    holiday = M(et(2026, 7, 3, 10), 5000.0, 5200.0, 4700.0, 5000.0)
    assert ds.trading_day_of(holiday.ts) == monday
    minutes = [
        flat(et(2026, 7, 1, 18), 5000.0),
        flat(et(2026, 7, 2, 15, 59), 5000.0),
        holiday,
        flat(et(2026, 7, 5, 18), 5000.0),
        flat(et(2026, 7, 6, 15, 59), 5000.0),
    ]
    for day in (thursday, monday):
        bar = ds.build_daily_bar(day, minutes)
        assert bar is not None and (bar.high, bar.low) == (5000.0, 5000.0)
    # rozhodnutí o čtvrtku se plní až v neděli, ne ve sváteční seanci
    state = signal_state(thursday)
    assert state.fill_from == et(2026, 7, 5, 18)
    state, done = run(state, [holiday])
    assert done == [] and state.signal is not None and state.trade is None
    # stop otevřeného obchodu se ve sváteční seanci testuje a patří pondělí
    state, _ = open_trade(dt.date(2026, 7, 1))
    state, done = run(state, [holiday])
    (trade,) = done
    assert isinstance(trade, ds.Trade)
    assert (trade.reason, trade.exit, trade.exit_day) == ("stop", STOP, monday)
    assert state.trade is None


def test_zkracena_seance_konci_ve_13_15_et_a_zaver_je_pred_13_00_et() -> None:
    eve = dt.date(2026, 12, 24)  # Štědrý den ve čtvrtek
    assert ds.bar_start(eve) == et(2026, 12, 23, 18)
    assert ds.bar_end(eve) == et(2026, 12, 24, 13, 15)
    minutes = [
        flat(et(2026, 12, 23, 18), 100.0),
        M(et(2026, 12, 24, 12, 59), 100.0, 102.0, 99.0, 101.0),
        M(et(2026, 12, 24, 13, 14), 101.0, 105.0, 97.0, 104.0),
        M(et(2026, 12, 24, 13, 15), 104.0, 300.0, 3.0, 104.0),
    ]
    bar = ds.build_daily_bar(eve, minutes)
    assert bar is not None
    assert (bar.open, bar.high, bar.low, bar.close) == (100.0, 105.0, 97.0, 101.0)
    assert bar.close_ts == et(2026, 12, 24, 12, 59) and not bar.incomplete
    # další bar je až pondělí 28. 12.: pátek 25. 12. je svátek před víkendem
    assert next_trading_session(eve) == dt.date(2026, 12, 28)
    assert ds.bar_start(dt.date(2026, 12, 28)) == et(2026, 12, 27, 18)


def test_tyden_zmeny_casu() -> None:
    # USA končí letní čas v neděli 1. 11. 2026: pátek je v EDT, pondělí v EST
    friday, monday = dt.date(2026, 10, 30), dt.date(2026, 11, 2)
    assert (ds.bar_start(friday), ds.bar_end(friday)) == (
        utc(2026, 10, 29, 22),
        utc(2026, 10, 30, 21),
    )
    assert (ds.bar_start(monday), ds.bar_end(monday)) == (
        utc(2026, 11, 1, 23),
        utc(2026, 11, 2, 22),
    )
    late = M(utc(2026, 11, 2, 21, 30), 100.0, 110.0, 100.0, 105.0)  # 16:30 ET: hodina po settle
    minutes = [flat(utc(2026, 11, 1, 23), 100.0), flat(utc(2026, 11, 2, 20, 59), 100.0), late]
    bar = ds.build_daily_bar(monday, minutes)
    assert bar is not None and (bar.high, bar.close, bar.incomplete) == (110.0, 100.0, False)
    # USA začínají letní čas v neděli 14. 3. 2027: pátek je v EST, pondělí v EDT
    friday, monday = dt.date(2027, 3, 12), dt.date(2027, 3, 15)
    assert (ds.bar_start(friday), ds.bar_end(friday)) == (
        utc(2027, 3, 11, 23),
        utc(2027, 3, 12, 22),
    )
    assert (ds.bar_start(monday), ds.bar_end(monday)) == (
        utc(2027, 3, 14, 22),
        utc(2027, 3, 15, 21),
    )
    pause = M(utc(2027, 3, 15, 21, 30), 100.0, 110.0, 100.0, 105.0)  # 17:30 ET: pauza
    minutes = [flat(utc(2027, 3, 14, 22), 100.0), flat(utc(2027, 3, 15, 19, 59), 100.0), pause]
    bar = ds.build_daily_bar(monday, minutes)
    assert bar is not None and (bar.high, bar.incomplete) == (100.0, False)
    assert ds.trading_day_of(pause.ts) == dt.date(2027, 3, 16)


# ── bar obchodního dne ───────────────────────────────────────────────────────
def _wednesday() -> list[M]:
    return [
        M(et(2026, 11, 17, 17, 30), 98.0, 900.0, 1.0, 98.0),  # pauza úterý
        M(et(2026, 11, 17, 18), 100.0, 101.0, 99.5, 100.5),
        M(et(2026, 11, 18, 10), 100.5, 104.0, 100.0, 103.0),
        M(et(2026, 11, 18, 15, 59), 103.0, 103.5, 102.0, 102.5),  # poslední minuta před settle
        M(et(2026, 11, 18, 16), 102.5, 102.75, 102.25, 102.6),  # minuta settle už závěr nedává
        M(et(2026, 11, 18, 16, 30), 102.5, 106.0, 102.0, 105.0),  # hodina po settle: maximum
        M(et(2026, 11, 18, 16, 59), 105.0, 105.5, 97.0, 98.0),  # a minimum
        M(et(2026, 11, 18, 17, 30), 98.0, 800.0, 2.0, 98.0),  # pauza středy
        M(et(2026, 11, 18, 18), 98.0, 700.0, 3.0, 98.0),  # první minuta dalšího baru
    ]


def test_bar_cte_hodinu_po_settle_ale_ne_pauzu() -> None:
    bar = ds.build_daily_bar(WED, _wednesday())
    assert bar == ds.DailyBar(
        day=WED,
        open=100.0,
        high=106.0,
        low=97.0,
        close=102.5,
        gap_sum=0.0,
        minutes=6,
        excluded=0,
        first_ts=et(2026, 11, 17, 18),
        close_ts=et(2026, 11, 18, 15, 59),
        incomplete=False,
    )


def test_neuplny_bar_a_mezera_dat() -> None:
    minutes = _wednesday()
    without_first = [minute for minute in minutes if minute.ts != et(2026, 11, 17, 18)]
    bar = ds.build_daily_bar(WED, without_first)
    assert bar is not None and bar.incomplete and bar.open == 100.5
    without_last = [minute for minute in minutes if minute.ts != et(2026, 11, 18, 15, 59)]
    bar = ds.build_daily_bar(WED, without_last)
    assert bar is not None and bar.incomplete
    assert (bar.close, bar.close_ts) == (103.0, et(2026, 11, 18, 10))
    # den bez jediné minuty před settle bar nemá
    after_settle = [minute for minute in minutes if minute.ts >= et(2026, 11, 18, 16)]
    assert ds.build_daily_bar(WED, after_settle) is None
    assert ds.build_daily_bar(WED, []) is None


def test_vyrazena_minuta_se_bere_jako_neulozena() -> None:
    minutes = _wednesday()
    spike = et(2026, 11, 18, 16, 30)
    pause = et(2026, 11, 17, 17, 30)
    bar = ds.build_daily_bar(WED, minutes, excluded={spike, pause})
    assert bar is not None
    # maximum z vyřazené minuty zmizelo; vyřazená minuta v pauze se počítá k tomuto dni
    assert (bar.high, bar.minutes, bar.excluded, bar.incomplete) == (105.5, 5, 2, True)
    # vyřazená minuta jiného dne se nepočítá
    other = ds.build_daily_bar(WED, minutes, excluded={et(2026, 11, 18, 17, 30)})
    assert other is not None and (other.excluded, other.incomplete) == (0, False)
    # den, kterému po vyřazení nezbyla minuta před settle, bar nemá
    before_settle = {minute.ts for minute in minutes if minute.ts < et(2026, 11, 18, 16)}
    assert ds.build_daily_bar(WED, minutes, excluded=before_settle) is None
    # na vyřazené minutě se netestuje stop
    entry = flat(et(2026, 11, 18, 18), 4960.0)
    crash = M(et(2026, 11, 18, 18, 1), 4962.0, 4962.0, 4000.0, 4962.0)
    after = flat(et(2026, 11, 18, 18, 2), 4962.0)
    state, done = run(signal_state(WED), [entry, crash, after], excluded={crash.ts})
    assert done == [] and state.trade is not None
    assert (state.trade.entry_ts, state.evaluated_to) == (entry.ts, after.ts)
    # a neplní se na ní vstup: vyřazená vstupní minuta chybí a na další minutě se nevstoupí
    state, done = run(signal_state(WED), [entry, crash, after], excluded={entry.ts})
    assert done == [] and state.trade is None and state.signal is not None


def test_ceny_pres_roll() -> None:
    boundary = ds.RollBoundary(et(2026, 11, 18, 16, 1), 60.0)
    later = ds.RollBoundary(et(2026, 11, 19, 10), -10.0)
    stored = [
        flat(et(2026, 11, 18, 16), 5000.0),
        flat(et(2026, 11, 18, 16, 1), 5060.0),
        flat(et(2026, 11, 19, 9, 59), 5061.0),
        flat(et(2026, 11, 19, 10), 5051.0),
    ]
    adjusted = ds.adjusted_minutes(stored, [boundary, later])
    assert [minute.gap_sum for minute in adjusted] == [0.0, 60.0, 60.0, 50.0]
    assert [minute.close for minute in adjusted] == [5000.0, 5000.0, 5001.0, 5001.0]
    with pytest.raises(ValueError, match="Hranice rollů nejsou seřazené"):
        ds.adjusted_minutes(stored, [later, boundary])
    with pytest.raises(ValueError, match="Minuty nejsou seřazené"):
        ds.adjusted_minutes([stored[1], stored[0]])
    with pytest.raises(ValueError, match="nemá konečné ceny"):
        ds.adjusted_minutes([M(stored[0].ts, 1.0, math.nan, 1.0, 1.0)])


def test_bar_s_hranici_rollu_uvnitr_se_sklada_z_upravenych_minut() -> None:
    boundary = ds.RollBoundary(et(2026, 11, 18, 16, 1), 60.0)
    stored = [
        flat(et(2026, 11, 17, 18), 5000.0),
        M(et(2026, 11, 18, 15, 59), 5000.0, 5004.0, 4990.0, 4995.0),
        M(et(2026, 11, 18, 16, 1), 5055.0, 5066.0, 5052.0, 5058.0),  # nový kontrakt, +60 b
        flat(et(2026, 11, 18, 18), 5058.0),
        flat(et(2026, 11, 19, 15, 59), 5062.0),
    ]
    wednesday = ds.build_daily_bar(WED, stored, [boundary])
    assert wednesday is not None
    # skok na hranici není v rozpětí baru: maximum 5066 − 60, minimum ze starého kontraktu
    assert (wednesday.high, wednesday.low, wednesday.close) == (5006.0, 4990.0, 4995.0)
    assert wednesday.gap_sum == 0.0  # závěr je ještě ze starého kontraktu
    thursday = ds.build_daily_bar(THU, stored, [boundary])
    assert thursday is not None
    assert (thursday.open, thursday.close, thursday.gap_sum) == (4998.0, 5002.0, 60.0)
    # hranice před settle: bar nese G minuty závěru, ne první minuty (ta má G = 0)
    early = ds.RollBoundary(et(2026, 11, 18, 10), 60.0)
    switched = ds.build_daily_bar(WED, stored, [early])
    assert switched is not None
    assert (switched.open, switched.high, switched.low) == (5000.0, 5006.0, 4930.0)
    assert (switched.close, switched.gap_sum) == (4935.0, 60.0)


# ── pravidlo ─────────────────────────────────────────────────────────────────
def test_ibs_a_bar_bez_rozpeti() -> None:
    assert ds.ibs(daily(WED, 100.0, 110.0, 90.0, 95.0)) == 0.25
    assert ds.ibs(daily(WED, 100.0, 100.0, 100.0, 100.0)) is None


def test_atr_je_prosty_prumer_dvaceti_true_range() -> None:
    bars = history(WED)
    assert ds.atr(bars) is None  # 20 barů nestačí, TR prvního potřebuje předchozí závěr
    gap_up = daily(WED, 5100.0, 5110.0, 5090.0, 5105.0)  # TR = 5110 − 5000 (mezera)
    assert ds.atr([*bars, gap_up]) == pytest.approx((19 * 40 + 110) / 20)
    # 22 barů: nejstarší TR z okna vypadne
    inside = daily(THU, 5105.0, 5106.0, 5104.0, 5105.0)  # TR = 2
    assert ds.atr([*bars, gap_up, inside]) == pytest.approx((18 * 40 + 110 + 2) / 20)


def test_signal_potrebuje_slaby_zaver_a_21_baru() -> None:
    bars = history(WED)
    signal = ds.signal_of([*bars, daily(WED, *WEAK)])
    assert signal is not None and (signal.day, signal.stop) == (WED, STOP)
    assert signal.ibs == pytest.approx(5 / 60) and signal.atr == pytest.approx(41.0)
    assert ds.signal_of([*bars[1:], daily(WED, *WEAK)]) is None  # jen 20 barů
    # hranice je ostrá: IBS přesně 0,2 signál není
    assert ds.ibs(daily(WED, 5000.0, 5010.0, 4960.0, 4970.0)) == 0.2
    assert ds.signal_of([*bars, daily(WED, 5000.0, 5010.0, 4960.0, 4970.0)]) is None
    assert ds.signal_of([*bars, daily(WED, 5000.0, 5000.0, 5000.0, 5000.0)]) is None


def test_signal_nevznikne_kdyz_skutecny_zaver_minus_stop_neni_kladny() -> None:
    # skutečný závěr = upravený závěr + G: 4955 − 4860 = 95 b, vzdálenost stopu 102,5 b
    bars = history(WED)
    assert ds.signal_of([*bars, daily(WED, *WEAK, gap_sum=-4860.0)]) is None
    kept = ds.signal_of([*bars, daily(WED, *WEAK, gap_sum=-4850.0)])
    assert kept is not None and kept.stop == STOP  # stop je v upravených cenách


# ── plnění ───────────────────────────────────────────────────────────────────
def test_vstup_na_open_prvni_minuty_dalsiho_baru() -> None:
    state = signal_state(FRI)
    pause = M(et(2026, 11, 20, 17, 30), 4000.0, 4000.0, 4000.0, 4000.0)  # před dalším barem
    state, done = run(state, [pause])
    assert done == [] and state.signal is not None and state.trade is None
    sunday = M(et(2026, 11, 22, 18), 4960.0, 4970.0, 4958.0, 4965.0)
    state, done = run(state, [sunday], cost=lambda ts: 1.0 if ts == sunday.ts else 9.0)
    assert done == [] and state.signal is None and state.fill_from is None
    trade = state.trade
    assert trade is not None
    assert (trade.entry_ts, trade.entry, trade.cost) == (sunday.ts, 4960.0, 1.0)
    assert (trade.entry_day, trade.signal.day, trade.signal.stop) == (MON, FRI, STOP)
    assert state.evaluated_to == sunday.ts


@pytest.mark.parametrize("open_price", [STOP, STOP - 0.25, 4000.0])
def test_vstup_na_stopu_nebo_pod_nim_je_neprovedeny_signal(open_price: float) -> None:
    state = signal_state(FRI)
    minute = M(et(2026, 11, 22, 18), open_price, open_price + 50.0, open_price - 5.0, open_price)
    state, done = run(state, [minute])
    assert done == [ds.UnfilledSignal(state_signal(FRI), minute.ts, "stop", open_price)]
    assert state.signal is None and state.trade is None
    # neprovedený signál není obchod: do počtu, součtů ani do denní řady nevstupuje
    trades = [item for item in done if isinstance(item, ds.Trade)]
    values = ds.daily_values([MON, TUE], [], trades, POINT)
    assert trades == [] and values == [0.0, 0.0]
    card = ds.card_metrics(trades, len(done) - len(trades), values, POINT)
    assert (card.trades, card.unfilled, card.sum_usd, card.sum_r) == (0, 1, 0.0, 0.0)
    assert (card.win_rate, card.mean_r, card.sharpe) == (None, None, None)


def state_signal(day: dt.date) -> ds.Signal:
    signal = signal_state(day).signal
    assert signal is not None
    return signal


def test_vstup_tesne_nad_stopem_obchod_otevre() -> None:
    state = signal_state(FRI)
    minute = flat(et(2026, 11, 22, 18), STOP + 0.25)
    state, done = run(state, [minute])
    assert done == [] and state.trade is not None and state.trade.entry == STOP + 0.25


def test_stop_plni_na_stopu_a_pres_mezeru_na_open() -> None:
    # uvnitř minuty: minimum pod stopem, open nad ním → plní se na stopu
    state, start = open_trade(THU)
    dip = M(start + dt.timedelta(minutes=5), 4900.0, 4905.0, 4800.0, 4810.0)
    state, done = run(state, [dip])
    (trade,) = done
    assert isinstance(trade, ds.Trade)
    assert (trade.reason, trade.exit, trade.exit_ts) == ("stop", STOP, dip.ts)
    assert state.trade is None
    assert ds.trade_usd(trade, POINT) == pytest.approx((STOP - 4960.0) * POINT - COST)
    # minimum přesně na stopu stačí
    state, start = open_trade(THU)
    touch = M(start + dt.timedelta(minutes=5), 4900.0, 4905.0, STOP, 4900.0)
    _, done = run(state, [touch])
    assert [type(item) for item in done] == [ds.Trade]
    # těsně nad stopem obchod běží dál
    state, start = open_trade(THU)
    near = M(start + dt.timedelta(minutes=5), 4900.0, 4905.0, STOP + 0.25, 4900.0)
    state, done = run(state, [near])
    assert done == [] and state.trade is not None


def test_stop_pres_pauzu_a_vikend_plni_na_open_pod_stopem() -> None:
    # pátek drží nad stopem, v neděli trh otevře pod ním: plní se na open, ne na stopu
    state, _ = open_trade(THU)
    friday_close = flat(et(2026, 11, 20, 16, 59), 4900.0)
    sunday_open = M(et(2026, 11, 22, 18), 4700.0, 4720.0, 4690.0, 4710.0)
    state, done = run(state, [friday_close, sunday_open])
    (trade,) = done
    assert isinstance(trade, ds.Trade)
    assert (trade.reason, trade.exit, trade.exit_ts) == ("stop", 4700.0, sunday_open.ts)
    assert trade.exit_day == MON
    assert ds.trade_usd(trade, POINT) == pytest.approx((4700.0 - 4960.0) * POINT - COST)
    assert ds.trade_r(trade, POINT) == pytest.approx(
        ((4700.0 - 4960.0) * POINT - COST) / ((4960.0 - STOP) * POINT)
    )
    # minuta uložená v denní pauze se testuje taky a patří dalšímu obchodnímu dni
    state, _ = open_trade(WED)
    pause = M(et(2026, 11, 19, 17, 30), 4800.0, 4810.0, 4790.0, 4800.0)
    _, done = run(state, [pause])
    (trade,) = done
    assert isinstance(trade, ds.Trade)
    assert (trade.reason, trade.exit, trade.exit_day) == ("stop", 4800.0, FRI)


def test_poradi_na_jedne_minute() -> None:
    # výstup pravidlem má na open pod stopem přednost před stopem; cena je open
    state, _ = open_trade(WED)
    strong = daily(THU, 4960.0, 5000.0, 4950.0, 4995.0)  # IBS = 0,9
    state = ds.decide(state, [*history(THU), strong])
    assert (state.exit_reason, state.fill_from) == ("rule", et(2026, 11, 19, 18))
    crash = M(et(2026, 11, 19, 18), 4700.0, 4705.0, 4600.0, 4650.0)
    state, done = run(state, [crash])
    (trade,) = done
    assert isinstance(trade, ds.Trade)
    assert (trade.reason, trade.exit) == ("rule", 4700.0)
    assert state == ds.State(evaluated_to=crash.ts)
    # stop v minutě vstupu: vstup na open, potom test stopu minimem téže minuty
    state = signal_state(FRI)
    minute = M(et(2026, 11, 22, 18), 4960.0, 4961.0, 4800.0, 4810.0)
    state, done = run(state, [minute])
    (trade,) = done
    assert isinstance(trade, ds.Trade)
    assert (trade.entry, trade.reason, trade.exit) == (4960.0, "stop", STOP)
    assert trade.entry_ts == trade.exit_ts == minute.ts


def test_stop_v_pauze_zrusi_cekajici_vystup() -> None:
    state, _ = open_trade(WED)
    state = ds.decide(state, [*history(THU), daily(THU, 4960.0, 5000.0, 4950.0, 4995.0)])
    pause = M(et(2026, 11, 19, 17, 30), 4900.0, 4900.0, 4840.0, 4850.0)  # před dalším barem
    state, done = run(state, [pause])
    (trade,) = done
    assert isinstance(trade, ds.Trade)
    assert (trade.reason, trade.exit) == ("stop", STOP)
    assert (state.trade, state.exit_reason, state.fill_from) == (None, None, None)


# ── rozhodnutí ───────────────────────────────────────────────────────────────
def test_vystup_pravidlem_a_casem() -> None:
    state, _ = open_trade(WED)  # den vstupu je čtvrtek
    assert state.trade is not None and state.trade.entry_day == THU
    bars = history(THU)
    # první den s barem: IBS přesně 0,5 výstup není (hranice je ostrá), čas ještě neplatí
    middle = daily(THU, 4960.0, 5000.0, 4900.0, 4950.0)
    assert ds.ibs(middle) == 0.5
    waiting = ds.decide(state, [*bars, middle])
    assert (waiting.exit_reason, waiting.fill_from) == (None, None)
    # druhý den s barem: výstup časem na open dalšího baru (pátek → neděle 18:00 ET)
    weak_friday = daily(FRI, 4950.0, 4960.0, 4900.0, 4905.0)
    timed = ds.decide(waiting, [*bars, middle, weak_friday])
    assert (timed.exit_reason, timed.fill_from) == ("time", et(2026, 11, 22, 18))
    # nový signál při zavíraném obchodu nevzniká, ani když je závěr slabý
    assert timed.signal is None
    # platí-li pravidlo i čas, důvod je pravidlo
    strong_friday = daily(FRI, 4950.0, 5000.0, 4940.0, 4990.0)
    ruled = ds.decide(waiting, [*bars, middle, strong_friday])
    assert ruled.exit_reason == "rule"
    # pravidlo platí už první den
    assert ds.decide(state, [*bars, strong_friday_on(THU)]).exit_reason == "rule"
    # výstup se plní na open první minuty dalšího baru
    sunday = flat(et(2026, 11, 22, 18), 4930.0)
    after, done = run(timed, [sunday])
    (trade,) = done
    assert isinstance(trade, ds.Trade)
    assert (trade.reason, trade.exit, trade.exit_day) == ("time", 4930.0, MON)
    assert after.trade is None and after.exit_reason is None


def strong_friday_on(day: dt.date) -> ds.DailyBar:
    return daily(day, 4950.0, 5000.0, 4940.0, 4990.0)


def test_bar_bez_rozpeti_nerozhoduje_ale_do_drzeni_se_pocita() -> None:
    state, _ = open_trade(WED)
    bars = history(THU)
    still = daily(THU, 4960.0, 4960.0, 4960.0, 4960.0)
    waiting = ds.decide(state, [*bars, still])
    assert waiting.exit_reason is None
    weak_friday = daily(FRI, 4950.0, 4960.0, 4900.0, 4905.0)
    assert ds.decide(waiting, [*bars, still, weak_friday]).exit_reason == "time"
    # bar bez rozpětí ve druhém dni výstup časem nedá; rozhodne až další den s rozpětím
    middle = daily(THU, 4960.0, 5000.0, 4900.0, 4950.0)
    second = ds.decide(ds.decide(state, [*bars, middle]), [*bars, middle, flat_bar(FRI)])
    assert second.exit_reason is None
    third = ds.decide(second, [*bars, middle, flat_bar(FRI), daily(MON, *WEAK)])
    assert third.exit_reason == "time"


def flat_bar(day: dt.date) -> ds.DailyBar:
    return daily(day, 4950.0, 4950.0, 4950.0, 4950.0)


def test_den_bez_baru_se_do_drzeni_nepocita() -> None:
    state, _ = open_trade(WED)  # den vstupu čtvrtek
    bars = history(THU)
    middle = daily(THU, 4960.0, 5000.0, 4900.0, 4950.0)
    waiting = ds.decide(state, [*bars, middle])
    # pátek bar nemá (mezera dat): pondělí je teprve druhý den s barem
    monday = daily(MON, 4950.0, 4960.0, 4900.0, 4905.0)
    assert ds.decide(waiting, [*bars, middle, monday]).exit_reason == "time"
    # vstup v den bez baru: prvním dnem s barem je až pátek, druhým pondělí
    first = ds.decide(state, [*bars, daily(FRI, 4950.0, 4960.0, 4900.0, 4920.0)])
    assert first.exit_reason is None
    late = ds.decide(first, [*bars, daily(FRI, 4950.0, 4960.0, 4900.0, 4920.0), monday])
    assert late.exit_reason == "time"


def test_opakovane_minuty_se_znovu_nevyhodnoti() -> None:
    state = signal_state(FRI)
    sunday = M(et(2026, 11, 22, 18), 4960.0, 4961.0, 4800.0, 4810.0)
    stopped, done = run(state, [sunday])
    assert len(done) == 1 and stopped.trade is None and stopped.signal is None
    again, done = run(stopped, [sunday])
    assert again == stopped and done == []


def test_signal_hned_po_stopu() -> None:
    # obchod zastavený během dne D: na konci D je řada bez pozice a slabý závěr dá nový signál
    state, start = open_trade(WED)
    crash = M(start + dt.timedelta(hours=10), 4900.0, 4905.0, 4700.0, 4705.0)
    state, done = run(state, [crash])
    assert len(done) == 1 and state.trade is None
    weak_thursday = daily(THU, 4960.0, 4965.0, 4700.0, 4705.0)
    state = ds.decide(state, [*history(THU), weak_thursday])
    assert state.signal is not None and state.signal.day == THU


def test_cekajici_signal_dalsi_signal_nepusti() -> None:
    # pravidlo „bez čekajícího signálu“: dokud signál čeká na vstup, další nevznikne
    state = signal_state(WED)
    waiting = ds.decide(state, [*history(WED), daily(WED, *WEAK), daily(FRI, *WEAK)])
    assert waiting.signal == state.signal and waiting.fill_from == state.fill_from


def _three_days() -> list[M]:
    """Středa se slabým závěrem, čtvrtek se vstupem a slabým závěrem, stop v pauze a pátek."""
    return [
        flat(et(2026, 11, 17, 18), 5000.0),
        M(et(2026, 11, 18, 10), 5000.0, 5010.0, 4950.0, 4960.0),
        M(et(2026, 11, 18, 15, 59), 4960.0, 4962.0, 4952.0, 4955.0),
        flat(et(2026, 11, 18, 18), 4960.0),  # vstup
        M(et(2026, 11, 19, 10), 4960.0, 4965.0, 4900.0, 4905.0),
        M(et(2026, 11, 19, 15, 59), 4905.0, 4910.0, 4895.0, 4900.0),
        M(et(2026, 11, 19, 17, 5), 4900.0, 4900.0, 4800.0, 4810.0),  # pauza: stop
        flat(et(2026, 11, 19, 18), 4850.0),
        M(et(2026, 11, 20, 15, 59), 4850.0, 4860.0, 4840.0, 4858.0),
    ]


def test_evaluate_day_uzavira_dny_po_rade() -> None:
    stored = _three_days()
    first = ds.evaluate_day(ds.State(), history(WED), WED, stored, cost_at=cost_at)
    assert first.bar is not None and first.state.signal is not None
    assert (first.bar.open, first.bar.high, first.bar.low, first.bar.close) == WEAK
    assert (first.state.signal.stop, first.state.closed) == (STOP, WED)
    bars = [*history(WED), first.bar]
    # uzavřený den se podruhé nevyhodnotí a žádný den se nepřeskočí
    with pytest.raises(ValueError, match="je na řadě 2026-11-19, ne 2026-11-18"):
        ds.evaluate_day(first.state, history(WED), WED, stored, cost_at=cost_at)
    with pytest.raises(ValueError, match="je na řadě 2026-11-19, ne 2026-11-20"):
        ds.evaluate_day(first.state, bars, FRI, stored, cost_at=cost_at)
    with pytest.raises(ValueError, match="je na řadě 2026-11-19, ne 2026-11-20"):
        ds.advance(first.state, FRI, stored, cost_at=cost_at)
    with pytest.raises(ValueError, match="musí být novější"):
        ds.evaluate_day(ds.State(), bars, WED, stored, cost_at=cost_at)
    # den bez minut se uzavře bez baru a bez rozhodnutí; čekajícímu signálu chybí vstupní minuta
    empty = ds.evaluate_day(first.state, bars, THU, [], cost_at=cost_at)
    missing = ds.UnfilledSignal(first.state.signal, et(2026, 11, 18, 18), "missing")
    assert (empty.bar, empty.outcomes) == (None, [missing])
    assert empty.state == replace(first.state, signal=None, fill_from=None, closed=THU)


def _closing(day: dt.date) -> dt.datetime:
    """Čas uzavření dne naživo: 15 minut po konci obchodování."""
    return ds.bar_end(day) + dt.timedelta(minutes=15)


def test_nazivo_po_castech_vyjde_stejne_jako_zpetny_dopocet() -> None:
    stored = _three_days()

    def close(
        state: ds.State, bars: list[ds.DailyBar], day: dt.date, minutes: list[M]
    ) -> ds.DayResult:
        return ds.evaluate_day(state, bars, day, minutes, cost_at=cost_at, closed_at=_closing(day))

    # zpětně se stejnými časy uzavření: den po dni nad vším, co je uložené
    start = close(ds.State(), history(WED), WED, stored)
    assert start.bar is not None and start.state.signal is not None
    assert start.state.signal.decided_at == _closing(WED) == et(2026, 11, 18, 17, 15)
    bars = [*history(WED), start.bar]
    thursday = close(start.state, bars, THU, stored)
    assert thursday.bar is not None and thursday.outcomes == []
    friday = close(thursday.state, [*bars, thursday.bar], FRI, stored)
    # čtvrtek se rozhoduje s otevřeným obchodem: slabý závěr nový signál nedá, stop v pauze
    # přijde až po rozhodnutí a patří pátku
    assert thursday.state.trade is not None and thursday.state.signal is None
    (stopped,) = friday.outcomes
    assert isinstance(stopped, ds.Trade)
    assert (stopped.reason, stopped.exit, stopped.exit_day) == ("stop", STOP, FRI)
    assert friday.state.trade is None

    # naživo: náhledy nad tím, co je zrovna uložené, vždy ze stavu po uzavření předchozího dne
    def stored_by(now: dt.datetime) -> list[M]:
        return [minute for minute in stored if minute.ts < now]

    live, done = ds.advance(start.state, THU, stored_by(et(2026, 11, 18, 18, 5)), cost_at=cost_at)
    assert done == [] and live.trade is not None
    assert live.trade.entry_ts == live.evaluated_to == et(2026, 11, 18, 18)
    live, done = ds.advance(start.state, THU, stored, cost_at=cost_at)
    # minuta z pauzy čeká na uzavření čtvrtka, i když už je uložená
    assert done == [] and live.trade == thursday.state.trade
    assert live.evaluated_to == et(2026, 11, 19, 15, 59)
    # uzavření dne nad minutami uloženými v tu chvíli dá totéž co zpětný dopočet
    assert close(start.state, bars, THU, stored_by(_closing(THU))) == thursday
    live, done = ds.advance(thursday.state, FRI, stored_by(_closing(THU)), cost_at=cost_at)
    assert done == [stopped] and live.trade is None
    assert close(thursday.state, [*bars, thursday.bar], FRI, stored_by(_closing(FRI))) == friday
    # záznam dne z průběžného stavu nevzniká
    with pytest.raises(ValueError, match="ne z průběžného stavu"):
        close(live, [*bars, thursday.bar], FRI, stored)


def test_minuta_doplnena_pozdeji_se_zapocte_ze_stavu_po_uzavreni_predchoziho_dne() -> None:
    stored = _three_days()
    start = ds.evaluate_day(ds.State(), history(WED), WED, stored, cost_at=cost_at)
    assert start.bar is not None
    bars = [*history(WED), start.bar]
    # čtvrteční minuta s minimem pod stopem se uloží až po výpadku, ostatní minuty jsou včas
    late = M(et(2026, 11, 19, 9), 4960.0, 4962.0, 4700.0, 4958.0)
    on_time = [minute for minute in stored if minute.ts < et(2026, 11, 19, 17)]
    complete = sorted([*on_time, late], key=lambda minute: minute.ts)
    # zpětný dopočet nad úplnými minutami: stop na doplněné minutě
    backfill = ds.evaluate_day(start.state, bars, THU, complete, cost_at=cost_at)
    (stopped,) = backfill.outcomes
    assert isinstance(stopped, ds.Trade)
    assert (stopped.reason, stopped.exit, stopped.exit_ts) == ("stop", STOP, late.ts)
    # průběžný stav minutu vyhodnocenou „za sebou“ přeskočí; den se z něj proto neuzavírá
    live, done = ds.advance(start.state, THU, on_time, cost_at=cost_at)
    assert done == [] and live.trade is not None
    live, done = ds.advance(live, THU, complete, cost_at=cost_at)
    assert done == [] and live.trade is not None
    with pytest.raises(ValueError, match="ne z průběžného stavu"):
        ds.evaluate_day(live, bars, THU, complete, cost_at=cost_at)
    # ze stavu po uzavření předchozího dne vyjde náhled i uzavření dne jako zpětný dopočet
    preview, done = ds.advance(start.state, THU, complete, cost_at=cost_at)
    assert done == [stopped] and preview.trade is None
    assert ds.evaluate_day(start.state, bars, THU, complete, cost_at=cost_at) == backfill
    assert backfill.bar is not None and backfill.bar.low == 4700.0 < STOP


def test_minuta_uzavreneho_dne_ulozena_po_uzavreni_zaznam_nezmeni() -> None:
    stored = _three_days()
    start = ds.evaluate_day(ds.State(), history(WED), WED, stored, cost_at=cost_at)
    assert start.bar is not None
    bars = [*history(WED), start.bar]
    thursday = ds.evaluate_day(start.state, bars, THU, stored, cost_at=cost_at)
    assert thursday.bar is not None and thursday.state.trade is not None
    # po uzavření čtvrtka se doplní jeho minuta z hodiny po settle s minimem pod stopem
    late = M(et(2026, 11, 19, 16, 30), 4900.0, 4901.0, 4000.0, 4900.0)
    complete = sorted([*stored, late], key=lambda minute: minute.ts)
    assert ds.trading_day_of(late.ts) == THU
    friday = ds.evaluate_day(thursday.state, [*bars, thursday.bar], FRI, complete, cost_at=cost_at)
    # pátek ji nečte: stop přijde až na minutě z pauzy, která do úseku pátku patří
    (stopped,) = friday.outcomes
    assert isinstance(stopped, ds.Trade)
    assert (stopped.exit_ts, stopped.exit_day) == (et(2026, 11, 19, 17, 5), FRI)
    assert ds.day_segment(FRI) == (et(2026, 11, 19, 17), et(2026, 11, 20, 17))


# ── vstup: první minuta baru podle rozvrhu a včasné rozhodnutí (#2094) ───────
@pytest.mark.parametrize(
    ("day", "entry"),
    [
        # běžný den: týž večer v 18:00 ET
        (WED, et(2026, 11, 18, 18)),
        # pátek: nedělní otevření v 18:00 ET
        (FRI, et(2026, 11, 22, 18)),
        # svátek ve čtvrtek (Díkůvzdání) a v pondělí (MLK): otevření sváteční seance
        (dt.date(2026, 11, 25), et(2026, 11, 25, 18)),
        (dt.date(2027, 1, 15), et(2027, 1, 17, 18)),
        # svátek v pátek (3. 7. a Velký pátek): sváteční seance se přeskočí, vstup je v neděli
        (dt.date(2026, 7, 2), et(2026, 7, 5, 18)),
        (dt.date(2027, 3, 25), et(2027, 3, 28, 18)),
        # Vánoce a Nový rok ve čtvrtek: Globex neobchoduje, vstup až v 18:00 ET svátku
        (dt.date(2025, 12, 24), et(2025, 12, 25, 18)),
        (dt.date(2025, 12, 31), et(2026, 1, 1, 18)),
        # Nový rok v pondělí: v neděli se neotevírá, vstup až v pondělí v 18:00 ET
        (dt.date(2028, 12, 29), et(2029, 1, 1, 18)),
        # zkrácená seance: po Díkůvzdání a na Štědrý den před Vánocemi v pátek
        (dt.date(2026, 11, 27), et(2026, 11, 29, 18)),
        (dt.date(2026, 12, 24), et(2026, 12, 27, 18)),
        # týden změny času v USA: pátek v EDT a neděle v EST, na jaře naopak
        (dt.date(2026, 10, 30), utc(2026, 11, 1, 23)),
        (dt.date(2027, 3, 12), utc(2027, 3, 14, 22)),
    ],
)
def test_vstupni_minuta_je_prvni_minuta_dalsiho_baru_podle_rozvrhu(
    day: dt.date, entry: dt.datetime
) -> None:
    assert ds.first_scheduled_minute(next_trading_session(day)) == entry
    assert signal_state(day).fill_from == entry
    assert not is_market_closed(entry)


def test_prvni_minuta_podle_rozvrhu_je_zacatek_baru_krome_svatku_bez_globexu() -> None:
    later: dict[dt.date, dt.datetime] = {}
    for day in ds.trading_days(dt.date(2024, 1, 1), dt.date(2030, 12, 31)):
        first = ds.first_scheduled_minute(day)
        assert ds.bar_start(day) <= first < ds.bar_end(day)
        assert not is_market_closed(first)
        if first != ds.bar_start(day):
            # do té minuty je trh od začátku baru zavřený
            assert is_market_closed(first - dt.timedelta(minutes=1))
            assert is_market_closed(ds.bar_start(day))
            later[day] = first
    # bar po Vánocích a po Novém roce v pondělí až čtvrtek: první minuta je 18:00 ET svátku
    assert later == {
        dt.date(2024, 1, 2): et(2024, 1, 1, 18),
        dt.date(2024, 12, 26): et(2024, 12, 25, 18),
        dt.date(2025, 1, 2): et(2025, 1, 1, 18),
        dt.date(2025, 12, 26): et(2025, 12, 25, 18),
        dt.date(2026, 1, 2): et(2026, 1, 1, 18),
        dt.date(2028, 12, 26): et(2028, 12, 25, 18),
        dt.date(2029, 1, 2): et(2029, 1, 1, 18),
        dt.date(2029, 12, 26): et(2029, 12, 25, 18),
        dt.date(2030, 1, 2): et(2030, 1, 1, 18),
        dt.date(2030, 12, 26): et(2030, 12, 25, 18),
    }
    assert all(first == session_bounds(day)[0] for day, first in later.items())
    # svátek, sobota a neděle bar nemají, tedy ani první minutu
    for closed in (dt.date(2026, 12, 25), dt.date(2026, 12, 26), dt.date(2026, 12, 27)):
        with pytest.raises(ValueError, match="není obchodní den"):
            ds.first_scheduled_minute(closed)


def _wednesday_signal(closed_at: dt.datetime | None) -> tuple[ds.DayResult, list[ds.DailyBar]]:
    """Středa se slabým závěrem uzavřená v čase `closed_at` a bary do středy včetně."""
    result = ds.evaluate_day(
        ds.State(), history(WED), WED, _three_days(), cost_at=cost_at, closed_at=closed_at
    )
    assert result.bar is not None
    return result, [*history(WED), result.bar]


#: Vstupní minuta signálu ze středy 18. 11. 2026
ENTRY = et(2026, 11, 18, 18)


def test_vcasny_signal_vstoupi_i_na_minute_doplnene_zpetne() -> None:
    wednesday, bars = _wednesday_signal(_closing(WED))
    signal = wednesday.state.signal
    assert signal is not None and wednesday.outcomes == []
    assert (signal.decided_at, wednesday.state.fill_from) == (et(2026, 11, 18, 17, 15), ENTRY)
    # vstupní minutu doplnila historie IBKR až po výpadku: pravidlo původ nečte, cena platí
    stored = [replace(m, source="ibkr_hist") if m.ts == ENTRY else m for m in _three_days()]
    assert [m.source for m in stored if m.ts == ENTRY] == ["ibkr_hist"]
    thursday = ds.evaluate_day(
        wednesday.state, bars, THU, stored, cost_at=cost_at, closed_at=_closing(THU)
    )
    trade = thursday.state.trade
    assert trade is not None and thursday.outcomes == []
    assert (trade.entry_ts, trade.entry, trade.signal) == (ENTRY, 4960.0, signal)
    # poslední minuta před vstupní minutou je ještě včas
    last, _ = _wednesday_signal(ENTRY - dt.timedelta(minutes=1))
    assert last.state.signal is not None and last.outcomes == []
    # signál bez času je zpětný dopočet a bere se jako včasný
    backfill, _ = _wednesday_signal(None)
    assert backfill.state.signal is not None and backfill.state.signal.decided_at is None
    entered = ds.evaluate_day(backfill.state, bars, THU, stored, cost_at=cost_at)
    assert entered.state.trade is not None and entered.state.trade.entry_ts == ENTRY


@pytest.mark.parametrize(
    "delay", [dt.timedelta(0), dt.timedelta(minutes=1), dt.timedelta(hours=14)]
)
def test_rozhodnuti_ve_vstupni_minute_nebo_po_ni_je_neprovedeny_signal(
    delay: dt.timedelta,
) -> None:
    on_time, bars = _wednesday_signal(_closing(WED))
    assert on_time.state.signal is not None
    late, _ = _wednesday_signal(ENTRY + delay)
    signal = replace(on_time.state.signal, decided_at=ENTRY + delay)
    assert late.outcomes == [ds.UnfilledSignal(signal, ENTRY, "late")]
    assert (late.state.signal, late.state.fill_from, late.state.closed) == (None, None, WED)
    assert late.bar == on_time.bar
    # vstupní minuta je uložená, ale nevstoupí se na ní ani později
    stored = _three_days()
    preview, done = ds.advance(late.state, THU, stored, cost_at=cost_at)
    assert done == [] and preview.trade is None
    thursday = ds.evaluate_day(
        late.state, bars, THU, stored, cost_at=cost_at, closed_at=_closing(THU)
    )
    assert thursday.outcomes == [] and thursday.state.trade is None
    # řada je bez pozice a bez čekajícího signálu: slabý čtvrtek dá nový signál
    assert thursday.state.signal is not None and thursday.state.signal.day == THU


def test_patecni_signal_uzavreny_o_vikendu_je_vcas_do_nedelniho_otevreni() -> None:
    sunday = et(2026, 11, 22, 18)
    stored = [
        flat(et(2026, 11, 19, 18), 5000.0),
        M(et(2026, 11, 20, 10), 5000.0, 5010.0, 4950.0, 4960.0),
        M(et(2026, 11, 20, 15, 59), 4960.0, 4962.0, 4952.0, 4955.0),
    ]

    def friday(closed_at: dt.datetime) -> ds.DayResult:
        return ds.evaluate_day(
            ds.State(), history(FRI), FRI, stored, cost_at=cost_at, closed_at=closed_at
        )

    # sobota v poledne je před nedělní vstupní minutou
    saturday = friday(et(2026, 11, 21, 12))
    assert saturday.outcomes == [] and saturday.state.fill_from == sunday
    assert saturday.state.signal is not None
    late = friday(sunday)
    assert late.outcomes == [
        ds.UnfilledSignal(replace(saturday.state.signal, decided_at=sunday), sunday, "late")
    ]
    # den nejde uzavřít dřív, než skončil
    with pytest.raises(ValueError, match="uzavřít ho v"):
        friday(et(2026, 11, 20, 16, 59))
    assert friday(ds.bar_end(FRI)).state.signal is not None


def test_chybejici_vstupni_minuta_je_neprovedeny_signal_a_pozdeji_se_nevstoupi() -> None:
    wednesday, bars = _wednesday_signal(_closing(WED))
    signal = wednesday.state.signal
    assert signal is not None
    missing = ds.UnfilledSignal(signal, ENTRY, "missing")
    # první uložená minuta baru je až druhá minuta rozvrhu
    second = flat(ENTRY + dt.timedelta(minutes=1), 4961.0)
    without = sorted(
        [*(m for m in _three_days() if m.ts != ENTRY), second], key=lambda minute: minute.ts
    )
    # náhled: signál čeká, na druhé ani na žádné další minutě se nevstoupí
    preview, done = ds.advance(wednesday.state, THU, without, cost_at=cost_at)
    assert done == [] and preview.trade is None and preview.signal == signal
    assert preview.evaluated_to == et(2026, 11, 19, 15, 59)
    thursday = ds.evaluate_day(
        wednesday.state, bars, THU, without, cost_at=cost_at, closed_at=_closing(THU)
    )
    assert thursday.outcomes == [missing] and thursday.state.trade is None
    # bar dne vstupu má první minutu až 18:01 ET a je neúplný
    assert thursday.bar is not None and thursday.bar.incomplete
    assert (thursday.bar.first_ts, thursday.bar.open) == (second.ts, 4961.0)
    # neprovedený signál další signál neblokuje: slabý čtvrtek dá nový
    assert thursday.state.signal is not None and thursday.state.signal.day == THU
    # vstupní minuta vyřazená při ověření rollu (jiný kontrakt) je totéž
    excluded = ds.evaluate_day(
        wednesday.state, bars, THU, _three_days(), cost_at=cost_at, excluded={ENTRY}
    )
    assert excluded.outcomes == [missing] and excluded.state.trade is None
    # den vstupu bez jediné minuty: signál je neprovedený, bar ani rozhodnutí nejsou
    empty = ds.evaluate_day(wednesday.state, bars, THU, [], cost_at=cost_at)
    assert (empty.outcomes, empty.bar, empty.state.signal) == ([missing], None, None)


def test_vyrazena_prvni_hodina_baru_signal_neprovede() -> None:
    # hodina z #1997: první hodina nedělní seance nese minuty jiného kontraktu a vyřadí se
    friday_minutes = [
        flat(et(2026, 11, 19, 18), 5000.0),
        M(et(2026, 11, 20, 10), 5000.0, 5010.0, 4950.0, 4960.0),
        M(et(2026, 11, 20, 15, 59), 4960.0, 4962.0, 4952.0, 4955.0),
    ]
    sunday = et(2026, 11, 22, 18)
    hour = [flat(sunday + dt.timedelta(minutes=i), 5020.0) for i in range(60)]
    monday_minutes = [
        *hour,
        flat(sunday + dt.timedelta(hours=1), 4960.0),
        M(et(2026, 11, 23, 15, 59), 4960.0, 4990.0, 4955.0, 4985.0),
    ]
    friday = ds.evaluate_day(
        ds.State(), history(FRI), FRI, friday_minutes, cost_at=cost_at, closed_at=_closing(FRI)
    )
    signal = friday.state.signal
    assert friday.bar is not None and signal is not None
    assert friday.state.fill_from == sunday
    monday = ds.evaluate_day(
        friday.state,
        [*history(FRI), friday.bar],
        MON,
        monday_minutes,
        cost_at=cost_at,
        excluded={minute.ts for minute in hour},
        closed_at=_closing(MON),
    )
    # na první použitelné minutě (19:00 ET) se nevstoupí: vstupní minuta je vyřazená
    assert monday.outcomes == [ds.UnfilledSignal(signal, sunday, "missing")]
    assert monday.state.trade is None
    assert monday.bar is not None
    assert (monday.bar.first_ts, monday.bar.excluded, monday.bar.incomplete) == (
        sunday + dt.timedelta(hours=1),
        60,
        True,
    )


def test_vstup_doplneny_pred_uzavrenim_dne_se_v_zaznamu_objevi() -> None:
    wednesday, bars = _wednesday_signal(_closing(WED))
    signal = wednesday.state.signal
    assert signal is not None
    stored = _three_days()
    noon = et(2026, 11, 19, 12)
    # první běh: engine po výpadku měří až od rána, vstupní minuta uložená není → signál čeká
    first_run = [m for m in stored if m.ts != ENTRY and m.ts < noon]
    waiting, done = ds.advance(wednesday.state, THU, first_run, cost_at=cost_at)
    assert done == [] and waiting.trade is None and waiting.signal == signal
    # doplnění barů vstupní minutu přidá: náhled ze stavu po uzavření středy vstup ukáže
    second_run = [m for m in stored if m.ts < noon]
    preview, done = ds.advance(wednesday.state, THU, second_run, cost_at=cost_at)
    assert done == [] and preview.trade is not None
    assert (preview.trade.entry_ts, preview.trade.entry) == (ENTRY, 4960.0)
    # průběžný stav z prvního běhu doplněnou minutu přeskočí, proto se z něj den neuzavírá
    stale, done = ds.advance(waiting, THU, second_run, cost_at=cost_at)
    assert done == [] and stale.trade is None
    with pytest.raises(ValueError, match="ne z průběžného stavu"):
        ds.evaluate_day(waiting, bars, THU, stored, cost_at=cost_at, closed_at=_closing(THU))
    # uzavření dne nad minutami uloženými v tu chvíli: obchod v záznamu je
    thursday = ds.evaluate_day(
        wednesday.state, bars, THU, stored, cost_at=cost_at, closed_at=_closing(THU)
    )
    assert thursday.outcomes == [] and thursday.state.trade == preview.trade
    # minuta doplněná až po uzavření dne záznam nezmění: signál zůstane neprovedený
    late_fill = [m for m in stored if m.ts != ENTRY]
    closed = ds.evaluate_day(
        wednesday.state, bars, THU, late_fill, cost_at=cost_at, closed_at=_closing(THU)
    )
    assert closed.outcomes == [ds.UnfilledSignal(signal, ENTRY, "missing")]
    assert closed.bar is not None
    friday = ds.evaluate_day(
        closed.state, [*bars, closed.bar], FRI, stored, cost_at=cost_at, closed_at=_closing(FRI)
    )
    taken = [item.signal.day for item in friday.outcomes if isinstance(item, ds.Trade)]
    assert WED not in taken
    assert friday.state.trade is None or friday.state.trade.signal.day == THU


def test_vystup_se_plni_na_prvni_ulozene_minute_dalsiho_baru() -> None:
    # výstup pravidlem podmínku vstupní minuty nemá: plní se na první uložené minutě baru,
    # i když je až třetí podle rozvrhu a doplnila se zpětně
    state, _ = open_trade(WED)
    strong = daily(THU, 4960.0, 5000.0, 4950.0, 4995.0)
    state = ds.decide(state, [*history(THU), strong])
    assert (state.exit_reason, state.fill_from) == ("rule", et(2026, 11, 19, 18))
    third = M(et(2026, 11, 19, 18, 2), 4990.0, 4991.0, 4989.0, 4990.0, source="ibkr_hist")
    state, done = run(state, [third])
    (trade,) = done
    assert isinstance(trade, ds.Trade)
    assert (trade.reason, trade.exit, trade.exit_ts) == ("rule", 4990.0, third.ts)
    assert state.trade is None


def test_po_svatku_bez_globexu_se_vstupuje_az_na_prvni_minute_podle_rozvrhu() -> None:
    eve = dt.date(2025, 12, 24)  # zkrácená seance, 25. 12. Globex neobchoduje
    entry = et(2025, 12, 25, 18)
    state = signal_state(eve)
    assert state.fill_from == entry != ds.bar_start(dt.date(2025, 12, 26))
    # minuta uložená proti rozvrhu před vstupní minutou vstup nedá
    stray = flat(et(2025, 12, 24, 19), 4960.0)
    state, done = run(state, [stray])
    assert done == [] and state.trade is None and state.signal is not None
    state, done = run(state, [stray, flat(entry, 4961.0)])
    assert done == [] and state.trade is not None
    assert (state.trade.entry_ts, state.trade.entry) == (entry, 4961.0)
    assert state.trade.entry_day == dt.date(2025, 12, 26)


# ── roll uvnitř obchodu ──────────────────────────────────────────────────────
def test_roll_uvnitr_obchodu_plati_jeden_naklad_navic_a_skok_neni_zisk() -> None:
    state, start = open_trade(WED)  # vstup 4960 ve středu v 18:00 ET, stop 4852,5
    boundary = ds.RollBoundary(et(2026, 11, 19, 16, 1), 60.0)
    stored = [
        flat(et(2026, 11, 19, 16), 4960.0),
        flat(et(2026, 11, 19, 16, 1), 5020.0),  # nový kontrakt: +60 b, upraveně 4960
        # skutečný stop v novém kontraktu je 4852,5 + 60 = 4912,5: těsně nad ním obchod drží
        M(et(2026, 11, 19, 16, 30), 5020.0, 5021.0, 4912.75, 5020.0),
    ]
    state, done = run(state, stored, boundaries=[boundary])
    assert done == [] and state.trade is not None
    assert state.trade.rolls == (boundary,)
    # výstup časem na open dalšího baru za 5030 = upraveně 4970
    state = replace(state, exit_reason="time", fill_from=et(2026, 11, 19, 18))
    out = flat(et(2026, 11, 19, 18), 5030.0)
    state, done = run(state, [*stored, out], boundaries=[boundary])
    (trade,) = done
    assert isinstance(trade, ds.Trade)
    assert (trade.exit, trade.rolls, trade.cost) == (4970.0, (boundary,), COST)
    assert ds.trade_usd(trade, POINT) == pytest.approx((4970.0 - 4960.0) * POINT - 2 * COST)
    # stop za hranicí platí ve skutečné ceně nového kontraktu a plní se v upravené
    state, _ = open_trade(WED)
    hit = M(et(2026, 11, 19, 16, 30), 5020.0, 5021.0, 4912.5, 5020.0)
    _, done = run(state, [*stored[:2], hit], boundaries=[boundary])
    (trade,) = done
    assert isinstance(trade, ds.Trade)
    assert (trade.reason, trade.exit) == ("stop", STOP)
    assert ds.trade_usd(trade, POINT) == pytest.approx((STOP - 4960.0) * POINT - 2 * COST)


def test_roll_na_minute_vstupu_naklad_navic_neplati_a_na_minute_vystupu_ano() -> None:
    entry_ts = et(2026, 11, 18, 18)
    at_entry = ds.RollBoundary(entry_ts, 60.0)
    state, done = run(signal_state(WED), [flat(entry_ts, 5020.0)], boundaries=[at_entry])
    assert done == [] and state.trade is not None
    # signál z doby před hranicí: stop se v upravených cenách nemění, vstup je 5020 − 60
    assert (state.trade.entry, state.trade.signal.stop, state.trade.rolls) == (4960.0, STOP, ())
    exit_ts = et(2026, 11, 19, 18)
    at_exit = ds.RollBoundary(exit_ts, -20.0)
    state = replace(state, exit_reason="rule", fill_from=exit_ts)
    _, done = run(state, [flat(exit_ts, 5010.0)], boundaries=[at_entry, at_exit])
    (trade,) = done
    assert isinstance(trade, ds.Trade)
    assert (trade.exit, trade.rolls) == (4970.0, (at_exit,))
    assert ds.trade_usd(trade, POINT) == pytest.approx(10.0 * POINT - 2 * COST)


# ── výsledek, denní řada a karta ─────────────────────────────────────────────
def test_naklad_a_hodnota_bodu_mikra() -> None:
    assert ds.point_value("ES") == 5.0 and ds.point_value("NQ") == 2.0
    assert ds.trade_cost_usd("ES", 1.22) == pytest.approx(3.72)
    assert ds.trade_cost_usd("NQ", 1.22) == pytest.approx(2.22)
    with pytest.raises(ValueError, match="nemá mikro kontrakt"):
        ds.point_value("SPY")
    state, _ = open_trade(WED)
    assert state.trade is not None
    with pytest.raises(ValueError, match="Otevřený obchod nemá výsledek"):
        ds.trade_usd(state.trade, POINT)


def _series() -> tuple[list[dt.date], list[ds.DailyBar], ds.Trade, ds.Trade]:
    monday = dt.date(2026, 11, 16)
    days = ds.trading_days(monday, MON)  # 16.–20. 11. a 23. 11.
    bars = [
        daily(monday, 4990.0, 5005.0, 4985.0, 5000.0),
        daily(dt.date(2026, 11, 17), 5000.0, 5015.0, 4995.0, 5010.0),
        daily(WED, 5010.0, 5012.0, 4985.0, 4990.0),
        daily(THU, 4990.0, 5045.0, 4988.0, 5040.0),
        # pátek bar nemá
        daily(MON, 5040.0, 5055.0, 5035.0, 5050.0),
    ]
    closed = ds.Trade(
        signal=ds.Signal(monday, 0.1, 40.0, 4900.0),
        entry_ts=et(2026, 11, 16, 18),  # patří úterý
        entry=5000.0,
        cost=COST,
        exit_ts=et(2026, 11, 18, 18),  # patří čtvrtku
        exit=5030.0,
        reason="time",
    )
    running = ds.Trade(
        signal=ds.Signal(THU, 0.1, 36.0, 4950.0),
        entry_ts=et(2026, 11, 19, 18),  # patří pátku
        entry=5040.0,
        cost=COST,
    )
    return days, bars, closed, running


def test_denni_rada_hodnoty_jednoho_mikra() -> None:
    days, bars, closed, running = _series()
    values = ds.daily_values(days, bars, [closed], POINT)
    # náklad se strhává v den vstupu, otevřený obchod se oceňuje závěrem dne
    assert values == pytest.approx([0.0, 46.28, -53.72, 146.28, 146.28, 146.28])
    assert ds.daily_changes(values) == pytest.approx([0.0, 46.28, -100.0, 200.0, 0.0, 0.0])
    # pátek bez baru oceňuje otevřený obchod posledním známým závěrem (čtvrtek 5040)
    values = ds.daily_values(days, bars, [running, closed], POINT)
    assert values == pytest.approx([0.0, 46.28, -53.72, 146.28, 142.56, 192.56])
    # roll uvnitř otevřeného obchodu platí náklad v den hranice
    friday_roll = replace(running, rolls=(ds.RollBoundary(et(2026, 11, 20, 16, 1), 60.0),))
    values = ds.daily_values(days, bars, [closed, friday_roll], POINT)
    assert values[4:] == pytest.approx([138.84, 188.84])
    sunday_roll = replace(running, rolls=(ds.RollBoundary(et(2026, 11, 22, 18), 60.0),))
    values = ds.daily_values(days, bars, [closed, sunday_roll], POINT)
    assert values[4:] == pytest.approx([142.56, 188.84])


def test_metriky_karty() -> None:
    days, bars, closed, running = _series()
    values = ds.daily_values(days, bars, [closed, running], POINT)
    card = ds.card_metrics([closed, running], 2, values, POINT)
    risk = (5000.0 - 4900.0) * POINT
    assert (card.trades, card.unfilled, card.win_rate, card.days) == (1, 2, 1.0, 6)
    assert card.sum_usd == pytest.approx(146.28)
    assert card.sum_r == pytest.approx(146.28 / risk)
    assert card.mean_r == pytest.approx(146.28 / risk)
    # největší propad se měří od vrcholu počítaného od nuly: 46,28 → −53,72
    assert card.max_drawdown == pytest.approx(-100.0)
    assert card.worst_day == pytest.approx(-100.0)
    changes = [0.0, 46.28, -100.0, 200.0, -3.72, 50.0]
    sharpe = statistics.mean(changes) / statistics.stdev(changes) * math.sqrt(252)
    assert card.sharpe is not None
    assert card.sharpe.sharpe == pytest.approx(sharpe)
    assert card.sharpe.error == pytest.approx(math.sqrt((1 + sharpe**2 / 504) * 252 / 6))
    assert card.sharpe.t == pytest.approx(sharpe * math.sqrt(6 / 252))
    # obchod, který je od vstupu ve ztrátě: podíl ziskových 0 a propad měřený od nuly
    loser = replace(closed, entry=5020.0, exit=4990.0)
    values = ds.daily_values(days, bars, [loser], POINT)
    assert values[:4] == pytest.approx([0.0, -53.72, -153.72, -153.72])
    card = ds.card_metrics([loser], 0, values, POINT)
    assert card.win_rate == 0.0 and card.sum_usd == pytest.approx(-153.72)
    assert card.max_drawdown == pytest.approx(-153.72)
    assert card.sum_r == pytest.approx(-153.72 / ((5020.0 - 4900.0) * POINT))
    # řada, která začíná ztrátou: vrchol je nula, ne první hodnota
    assert ds.card_metrics([], 0, [-50.0, -20.0, -80.0], POINT).max_drawdown == -80.0
    # ziskový je jen obchod s USD > 0; přesná nula ziskový není
    even = replace(closed, cost=0.0, exit=closed.entry)
    assert ds.trade_usd(even, POINT) == 0.0
    assert ds.card_metrics([even], 0, values, POINT).win_rate == 0.0


def test_meritko_drzeni() -> None:
    days, bars, _, _ = _series()
    # koupeno na open prvního baru (4990), oceněno závěrem každého dne; pátek bez baru drží 5040
    assert ds.hold_values(days, bars, POINT) == pytest.approx(
        [50.0, 100.0, 0.0, 250.0, 250.0, 300.0]
    )
    assert ds.hold_values(days, bars[1:], POINT) is None  # první den bar nemá
    assert ds.hold_values([], bars, POINT) is None


# ── verdikt ──────────────────────────────────────────────────────────────────
def _values(sharpe: float, sessions: int) -> list[float]:
    """Denní řada se zadaným Sharpe: změny ±1 kolem průměru (sudý počet dnů)."""
    assert sessions % 2 == 0
    deviation = math.sqrt(sessions / (sessions - 1))
    mean = sharpe * deviation / math.sqrt(252)
    changes = [mean + (1.0 if i % 2 == 0 else -1.0) for i in range(sessions)]
    return list(itertools.accumulate(changes))


def test_sharpe_chyba_a_t() -> None:
    stats = ds.sharpe_stats(ds.daily_changes(_values(0.92, 252)))
    assert stats is not None
    assert stats.sharpe == pytest.approx(0.92)
    assert stats.error == pytest.approx(math.sqrt(1 + 0.92**2 / 504))
    assert stats.t == pytest.approx(0.92)
    # chyba při Sharpe 0 z tabulky definice: 2,05 · 1,41 · 1,00 · 0,71 · 0,58
    for checkpoint, error in zip(ds.CHECKPOINTS, (2.05, 1.41, 1.00, 0.71, 0.58), strict=True):
        stats = ds.sharpe_stats(ds.daily_changes(_values(0.0, checkpoint.sessions)))
        assert stats is not None and round(stats.error, 2) == error
    assert ds.sharpe_stats([]) is None and ds.sharpe_stats([1.0]) is None
    assert ds.sharpe_stats([2.0, 2.0, 2.0]) is None  # bez rozptylu


@pytest.mark.parametrize(
    ("sessions", "sharpe", "symbol", "state"),
    [
        # 60 a 126 seancí: jen kolaps (t < −1,96 ⇔ Sharpe pod −4,02 a −2,77)
        (60, -4.03, "ES", "collapse"),
        (60, -4.00, "ES", "open"),
        (60, 9.00, "ES", "open"),
        (126, -2.78, "NQ", "collapse"),
        (126, -2.76, "NQ", "open"),
        # 252 seancí: doloženo od 1,65; zamítnuto pod −0,73 (MES) a −0,83 (MNQ); kolaps pod −1,96
        (252, 1.65, "ES", "proven"),
        (252, 1.64, "ES", "open"),
        (252, -0.72, "ES", "open"),
        (252, -0.73, "ES", "rejected"),
        (252, -0.82, "NQ", "open"),
        (252, -0.83, "NQ", "rejected"),
        (252, -1.95, "ES", "rejected"),
        (252, -1.97, "ES", "collapse"),
        # 504 seancí: 1,16 · −0,24 / −0,34 · −1,39 (meze tabulky jsou zaokrouhlené)
        (504, 1.17, "ES", "proven"),
        (504, 1.16, "ES", "open"),
        (504, -0.23, "ES", "open"),
        (504, -0.25, "ES", "rejected"),
        (504, -0.33, "NQ", "open"),
        (504, -0.35, "NQ", "rejected"),
        (504, -1.38, "ES", "rejected"),
        (504, -1.39, "ES", "collapse"),
        # 756 seancí: 0,95 · −0,03 / −0,13 · −1,13
        (756, 0.96, "NQ", "proven"),
        (756, 0.94, "NQ", "open"),
        (756, -0.02, "ES", "open"),
        (756, -0.04, "ES", "rejected"),
        (756, -0.12, "NQ", "open"),
        (756, -0.14, "NQ", "rejected"),
        (756, -1.13, "NQ", "rejected"),
        (756, -1.14, "NQ", "collapse"),
    ],
)
def test_stav_verdiktu_podle_mezi_z_definice(
    sessions: int, sharpe: float, symbol: str, state: str
) -> None:
    checkpoint = next(item for item in ds.CHECKPOINTS if item.sessions == sessions)
    values = _values(sharpe, sessions)
    measured = ds.MEASURED_SHARPE[symbol]
    assert ds.checkpoint_state(values, measured, verdict=checkpoint.verdict) == state


def test_rada_bez_obchodu_zustava_otevrena() -> None:
    assert ds.checkpoint_state([0.0] * 252, 0.92, verdict=True) == "open"


def _states(days: Sequence[dt.date], values: Sequence[float]) -> list[str | None]:
    return [result.state for result in ds.checkpoint_results(days, values, 0.92)]


def test_kontrolni_bod_se_hodnoti_az_po_uzavreni_sveho_dne() -> None:
    first, second = ds.CHECKPOINTS[0], ds.CHECKPOINTS[1]
    before = ds.trading_days(ds.MEASUREMENT_START, previous_trading_session(first.day))
    falling = [-1e6 * step * step for step in range(len(before))]
    assert _states(before, falling) == [None] * len(ds.CHECKPOINTS)
    assert _states([], []) == [None] * len(ds.CHECKPOINTS)
    # v den bodu se hodnotí; druhý bod čeká na svůj den
    days = ds.trading_days(ds.MEASUREMENT_START, first.day)
    assert len(days) == first.sessions
    assert _states(days, _values(1.0, len(days))) == ["open", None, None, None, None]
    days = ds.trading_days(ds.MEASUREMENT_START, second.day)
    assert _states(days, _values(1.0, len(days))) == ["open", "open", None, None, None]


def test_kontrolni_bod_cte_jen_dny_do_sveho_data() -> None:
    first = ds.CHECKPOINTS[0]
    days = ds.trading_days(ds.MEASUREMENT_START, next_trading_session(first.day))
    # kolaps v prvních 60 dnech; den po bodu ho nezmění a další body se už nehodnotí
    values = [*_values(-4.03, first.sessions), 1e9]
    assert _states(days, values) == ["collapse", None, None, None, None]
    # obráceně: propad až po bodu se do něj nepočítá
    values = [*_values(1.0, first.sessions), -1e9]
    assert _states(days, values) == ["open", None, None, None, None]


def test_konecny_verdikt_dalsi_body_nehodnoti() -> None:
    year = ds.CHECKPOINTS[2]
    days = ds.trading_days(ds.MEASUREMENT_START, ds.CHECKPOINTS[3].day)
    proven = _values(1.65, year.sessions)
    # po „doloženo“ v roce řada spadne; bod 504 seancí se už nehodnotí
    values = [*proven, *[proven[-1] - 1e6 * step for step in range(1, len(days) - len(proven) + 1)]]
    assert _states(days, values) == ["open", "open", "proven", None, None]
    flat = _values(1.0, len(days))
    assert _states(days, flat)[:4] == ["open", "open", "open", "open"]


def test_denni_rada_musi_mit_hodnotu_na_kazdy_den() -> None:
    days = ds.trading_days(ds.MEASUREMENT_START, ds.CHECKPOINTS[0].day)
    with pytest.raises(ValueError, match="hodnot"):
        ds.checkpoint_results(days, [0.0] * (len(days) - 1), 0.92)


def test_kontrolni_body_maji_pocet_seanci_podle_kalendare() -> None:
    assert dt.date(2026, 11, 27) == ds.MEASUREMENT_START
    assert [(item.sessions, item.verdict) for item in ds.CHECKPOINTS] == [
        (60, False),
        (126, False),
        (252, True),
        (504, True),
        (756, True),
    ]
    for checkpoint in ds.CHECKPOINTS:
        assert is_trading_session(checkpoint.day)
        days = ds.trading_days(ds.MEASUREMENT_START, checkpoint.day)
        assert len(days) == checkpoint.sessions
    # historie ATR: 20 obchodních dnů 29. 10. až 25. 11. 2026, první rozhodnutí má 21 barů
    assert len(ds.trading_days(dt.date(2026, 10, 29), dt.date(2026, 11, 25))) == ds.ATR_BARS


# ── bod v minulosti ──────────────────────────────────────────────────────────
#: Průběh závěrů 26 dnů od 29. 10. 2026: 20 dnů historie, potom slabé (w) a silné (s) závěry.
#: Signál 21. den, výstup pravidlem, nový signál a výstup časem.
_CLOSES = "n" * 20 + "wswwwn"


def _synthetic_minutes() -> tuple[list[dt.date], list[M]]:
    """Minuty 26 obchodních dnů přes změnu času, Díkůvzdání a zkrácenou seanci."""
    rng = random.Random(2054)
    days = ds.trading_days(dt.date(2026, 10, 29), dt.date(2026, 12, 4))
    assert len(days) == len(_CLOSES)
    minutes: list[M] = []
    price = 5000.0
    for day, kind in zip(days, _CLOSES, strict=True):
        start, end = ds.bar_start(day), ds.bar_end(day)
        low, high = price - 30.0, price + 30.0
        close = {"n": price - 2.0, "w": low + 4.0, "s": high - 4.0}[kind]
        settle_minute = end - dt.timedelta(minutes=61 if end.minute == 0 else 16)
        own_open = session_bounds(day)[0]  # po svátku začíná bar dřív než vlastní seance
        stamps = [
            (start, price, price + 3.0, price - 3.0, price + 1.0),
            (start + dt.timedelta(hours=9), price + 1.0, high, low, price - 5.0),
            *([(own_open, price, price + 1.0, price - 1.0, price)] if own_open != start else []),
            (settle_minute, price - 5.0, max(price - 5.0, close) + 1.0, close - 1.0, close),
            # po settle a v pauze: ceny, které by rozhodnutí změnily, kdyby se četly špatně
            (end - dt.timedelta(minutes=5), close, close + 2.0, close - 2.0, close + 1.0),
            (end + dt.timedelta(minutes=30), close, close + 8.0, close - 8.0, close),
        ]
        minutes.extend(M(*row) for row in stamps)
        price = close + rng.choice([-4.0, 0.0, 4.0])
    return days, minutes


def _replay(days: list[dt.date], minutes_for: dict[dt.date, list[M]]) -> list[ds.DayResult]:
    state = ds.State()
    bars: list[ds.DailyBar] = []
    results = []
    for day in days:
        result = ds.evaluate_day(state, bars, day, minutes_for[day], cost_at=cost_at)
        state = result.state
        if result.bar is not None:
            bars.append(result.bar)
        results.append(result)
    return results


def test_rozhodnuti_o_dni_necte_minuty_od_konce_dne() -> None:
    days, minutes = _synthetic_minutes()
    past = {day: [m for m in minutes if m.ts < ds.bar_end(day)] for day in days}
    everything = {day: minutes for day in days}
    # minuty od konce dne dál (pauza, minuta plnění, další dny) s nesmyslnými cenami
    spoiled = {
        day: [
            m if m.ts < ds.bar_end(day) else M(m.ts, m.open / 3, m.high * 3, m.low / 9, m.close / 3)
            for m in minutes
        ]
        for day in days
    }
    reference = _replay(days, past)
    assert _replay(days, everything) == reference
    assert _replay(days, spoiled) == reference
    # řada není prázdná: signál, vstup, výstup časem i pravidlem a bar každého dne
    assert all(result.bar is not None and not result.bar.incomplete for result in reference)
    signals = [result.state.signal.day for result in reference if result.state.signal]
    closed = [item for result in reference for item in result.outcomes]
    assert signals and all(isinstance(item, ds.Trade) for item in closed)
    assert {item.reason for item in closed if isinstance(item, ds.Trade)} == {"time", "rule"}
    # každý vstup leží až za koncem dne svého signálu
    for item in closed:
        assert isinstance(item, ds.Trade)
        assert item.entry_ts >= ds.bar_end(item.signal.day)
        assert item.entry_ts == ds.bar_start(next_trading_session(item.signal.day))
