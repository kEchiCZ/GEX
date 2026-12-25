"""Shoda denního setupu „Slabý závěr“ v1 se zmrazeným skriptem měření #2029 (#2054).

Specifikace je v `docs/research/2039-denni-setup-slaby-zaver.md`, oddíl „Test shody se zmrazeným
skriptem“: čisté funkce z `compute/daily_setups.py` musí na stejných denních barech dát stejné
obchody a stejnou denní řadu jako třída `Gemini` a simulátor ve `scripts/measure_ai_contest_2029.py`
s pevnou velikostí 1 jednotky. Funkce v1 dostanou jako cestu ceny uvnitř dne jednu minutu s cenami
denního baru, uloženou na první minutě baru podle rozvrhu: jen na ní se smí vstoupit (#2094).
Dny se uzavírají bez času uzavření, tedy jako zpětný dopočet, ve kterém je každý signál včasný.

Řada je syntetická s pevným semenem. Ceny leží na ticku 0,25 a mezery rollů na jeho polovině, jako
u skutečných barů a mediánu jejich rozdílů; aritmetika upravených cen je pak přesná a rozhodnutí
obou výpočtů se nemůže lišit zaokrouhlením.

Jediný povolený rozdíl je vstup na open na stopu nebo pod ním: zmrazený skript u příkazu se
zastropovanou velikostí obchod otevře a na témže baru zavře (výsledek = −náklad), v1 zapíše
neprovedený signál. Takové obchody se z porovnání vyjmou, jejich počet se ověří zvlášť a denní řada
se porovnává po vrácení jejich nákladu.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import importlib.util
import math
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from gexlens_engine.compute import daily_setups as ds

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "measure_ai_contest_2029.py"
FROZEN_BLOB = "8fabd77c"
SEED = 2054
BARS = 2300
#: Jako v produkci: 20 barů historie ATR, první rozhodnutí na 21. baru, řada začíná bez pozice
START = 20
TOLERANCE = 1e-9
#: Klidné období: ATR pod 0,47 % ceny, zmrazený skript pak dává příkaz se zastropovanou velikostí
QUIET = range(595, 665)
ROLL_EVERY = 63
ROLL_GAPS = (63.5, 12.125, -7.75, 30.25, 276.75)
#: Vložené případy ze specifikace testu a bar, na kterém každý začíná
CASES = {
    "entry_gap": 130,
    "gap_in_trade": 230,
    "rule_and_gap": 330,
    "stop_then_signal": 430,
    "flat_in_trade": 530,
    "entry_gap_capped": 630,
    "roll_in_trade": 730,
    "roll_at_exit": 830,
    "roll_at_entry": 940,
    "two_rolls": 1030,
    "low_close": 1130,
    "flat_idle": 1230,
    "entry_at_stop": 1330,
    "low_at_stop": 1430,
}


@dataclass(frozen=True)
class M:
    """Uložená minuta v testu."""

    ts: dt.datetime
    open: float
    high: float
    low: float
    close: float


@dataclass
class Series:
    days: list[dt.date]
    o: np.ndarray
    h: np.ndarray
    lo: np.ndarray
    c: np.ndarray
    g: np.ndarray  # součet mezer rollů do baru včetně
    marks: dict[str, int]  # bar signálu každého vloženého případu


def _load() -> Any:
    spec = importlib.util.spec_from_file_location("measure_ai_contest_2029", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def frozen() -> Any:
    return _load()


def _grid(value: float) -> float:
    return round(value * 4) / 4


def _series() -> Series:
    """Syntetická řada denních barů: spojitá cena (upravená) plus součet mezer rollů.

    Do náhodné řady jsou vložené případy ze specifikace testu. Každý začíná dvěma silnými
    závěry (řada je po nich bez pozice) a slabým závěrem, který dá signál.
    """
    rng = np.random.default_rng(SEED)
    o, h, lo, c = (np.empty(BARS) for _ in range(4))
    price = 5000.0
    for i in range(BARS):
        vol = 0.0006 if i in QUIET else 0.011
        o[i] = _grid(price * (1 + rng.normal(0, vol / 3)))
        c[i] = _grid(o[i] * (1 + rng.normal(0, vol)) + 0.01 * (5000.0 - o[i]))
        h[i] = max(o[i], c[i]) + _grid(abs(rng.normal(0, vol / 2)) * price)
        lo[i] = min(o[i], c[i]) - _grid(abs(rng.normal(0, vol / 2)) * price)
        price = float(c[i])
    g = np.zeros(BARS)
    marks: dict[str, int] = {}

    def bar(i: int, o_: float, h_: float, lo_: float, c_: float) -> None:
        o[i], h[i], lo[i], c[i] = o_, h_, lo_, c_

    def roll(i: int, gap: float) -> None:
        g[i:] += gap

    # běžné rolly mimo vložené případy; některé padnou do obchodů samy
    planted = {i for at in CASES.values() for i in range(at - 1, at + 8)}
    for k, i in enumerate(range(50, BARS, ROLL_EVERY)):
        if i not in planted:
            roll(i, ROLL_GAPS[k % len(ROLL_GAPS)])

    def setup(name: str, *, quiet: bool = False) -> tuple[int, float]:
        """Dva silné závěry a slabý závěr; vrací bar signálu a jeho závěr."""
        at = CASES[name]
        base = float(c[at - 1])
        if quiet:
            bar(at, base, base + 2.0, base - 2.0, base + 1.75)
            bar(at + 1, base, base + 2.0, base - 2.0, base + 1.75)
            bar(at + 2, base + 1.0, base + 2.0, base - 6.0, base - 5.5)
        else:
            bar(at, base, base + 10.0, base - 10.0, base + 9.0)
            bar(at + 1, base, base + 10.0, base - 10.0, base + 9.0)
            bar(at + 2, base + 5.0, base + 12.0, base - 40.0, base - 38.0)
        marks[name] = at + 2
        return at + 2, float(c[at + 2])

    def weak(i: int, ref: float) -> None:  # IBS = 0,125: obchod drží
        bar(i, ref + 1.0, ref + 7.0, ref - 9.0, ref - 7.0)

    def strong(i: int, ref: float) -> None:  # IBS > 0,5: výstup pravidlem
        bar(i, ref + 1.0, ref + 21.0, ref - 1.0, ref + 19.0)

    def gap_down(i: int, ref: float) -> None:  # open hluboko pod stopem
        low = _grid(0.85 * ref)
        bar(i, low, low + 5.0, low - 30.0, low - 10.0)

    def still(i: int, ref: float) -> None:  # bar bez rozpětí
        bar(i, ref + 1.0, ref + 1.0, ref + 1.0, ref + 1.0)

    def stop_of(i: int) -> float:
        """Stop signálu baru `i` (závěr − 2,5 × průměr 20 TR), jen k umístění cen přesně na něj."""
        previous = c[i - 20 : i]
        ranges = np.maximum(h[i - 19 : i + 1], previous) - np.minimum(lo[i - 19 : i + 1], previous)
        return float(c[i] - 2.5 * float(ranges.mean()))

    # open pod stopem na vstupu: příkaz podle rizika zmrazený skript odmítne
    s, ref = setup("entry_gap")
    gap_down(s + 1, ref)
    # open pod stopem během obchodu: stop se plní na open
    s, ref = setup("gap_in_trade")
    weak(s + 1, ref)
    gap_down(s + 2, ref)
    # výstup pravidlem na open pod stopem: důvod zůstává pravidlo
    s, ref = setup("rule_and_gap")
    strong(s + 1, ref)
    gap_down(s + 2, ref)
    # stop uvnitř baru a hned po něm nový signál
    s, ref = setup("stop_then_signal")
    weak(s + 1, ref)
    crash = _grid(0.85 * ref)
    bar(s + 2, ref - 7.0, ref - 4.0, crash, crash + 5.0)
    strong(s + 3, crash + 5.0)
    # bar bez rozpětí v obchodu: nerozhoduje, do doby držení se počítá
    s, ref = setup("flat_in_trade")
    still(s + 1, ref)
    weak(s + 2, ref)
    # open pod stopem na vstupu s těsným stopem: příkaz se zastropovanou velikostí
    s, ref = setup("entry_gap_capped", quiet=True)
    bar(s + 1, ref - 60.0, ref - 58.0, ref - 64.0, ref - 59.0)
    # roll s mezerou uvnitř obchodu
    s, ref = setup("roll_in_trade")
    weak(s + 1, ref)
    weak(s + 2, ref)
    roll(s + 2, 41.5)
    # roll na baru výstupu: náklad navíc se platí
    s, ref = setup("roll_at_exit")
    weak(s + 1, ref)
    weak(s + 2, ref)
    roll(s + 3, -8.25)
    # roll na baru vstupu: náklad navíc se neplatí, stop ze signálu se nemění
    s, ref = setup("roll_at_entry")
    strong(s + 1, ref)
    roll(s + 1, 12.125)
    # dva rolly uvnitř jednoho obchodu
    s, ref = setup("two_rolls")
    still(s + 1, ref)
    still(s + 2, ref)
    weak(s + 3, ref)
    roll(s + 2, 20.0)
    roll(s + 3, 15.5)
    # skutečný závěr 100 b je pod vzdáleností stopu: signál nevznikne
    s, ref = setup("low_close")
    low_gap = 100.0 - ref - float(g[s])
    roll(s - 2, low_gap)
    roll(s + 1, -low_gap)
    # bar bez rozpětí bez pozice
    s, ref = setup("flat_idle")
    still(s, ref)
    # open přesně na stopu na vstupu: obchod nevznikne
    s, ref = setup("entry_at_stop")
    stop = stop_of(s)
    bar(s + 1, stop, stop + 5.0, stop - 30.0, stop - 10.0)
    # minimum přesně na stopu během obchodu: stop platí
    s, ref = setup("low_at_stop")
    weak(s + 1, ref)
    stop = stop_of(s)
    bar(s + 2, ref - 7.0, ref - 4.0, stop, stop + 5.0)

    days = ds.trading_days(dt.date(2015, 1, 2), dt.date(2025, 1, 2))[:BARS]
    assert len(days) == BARS and g[0] == 0.0
    return Series(days, o + g, h + g, lo + g, c + g, g, marks)


@pytest.fixture(scope="module")
def series() -> Series:
    return _series()


def _run_frozen(frozen: Any, series: Series, symbol: str) -> Any:
    day = np.array(series.days, dtype="datetime64[D]")
    bars = frozen.Bars(
        symbol,
        day.astype("datetime64[ns]"),
        day,
        series.o,
        series.h,
        series.lo,
        series.c,
        series.g,
        1440,
    )
    sim = frozen.Sim(
        bars,
        cost_points=frozen.COST_POINTS[symbol],
        start_day=series.days[START],
        usd_per_point=frozen.POINT_USD[symbol],
    )
    return sim.run(frozen.Gemini())


@dataclass
class V1:
    bars: list[ds.DailyBar]
    trades: list[ds.Trade]  # uzavřené a na konci případný otevřený
    unfilled: list[ds.UnfilledSignal]


def _run_v1(series: Series, cost: float) -> V1:
    """Čisté funkce v1 den po dni: jedna minuta denního baru na první minutě baru podle rozvrhu."""
    stamps = [ds.first_scheduled_minute(day) for day in series.days]
    minutes = [
        M(ts, float(o), float(h), float(lo), float(c))
        for ts, o, h, lo, c in zip(stamps, series.o, series.h, series.lo, series.c, strict=True)
    ]
    boundaries = [
        ds.RollBoundary(stamps[i], float(series.g[i] - series.g[i - 1]))
        for i in range(1, BARS)
        if series.g[i] != series.g[i - 1]
    ]
    state = ds.State()
    result = V1([], [], [])
    for i, day in enumerate(series.days):
        if i < START:  # historie ATR: jen bar, bez rozhodnutí
            history = ds.build_daily_bar(day, [minutes[i]], boundaries)
            assert history is not None
            result.bars.append(history)
            continue
        evaluated = ds.evaluate_day(
            state,
            result.bars[-(ds.ATR_BARS + 5) :],
            day,
            [minutes[i]],
            cost_at=lambda _ts: cost,
            boundaries=boundaries,
        )
        state = evaluated.state
        assert evaluated.bar is not None
        result.bars.append(evaluated.bar)
        for item in evaluated.outcomes:
            if isinstance(item, ds.Trade):
                result.trades.append(item)
            else:
                result.unfilled.append(item)
    if state.trade is not None:
        result.trades.append(state.trade)
    return result


def test_zmrazeny_skript_ma_puvodni_blob() -> None:
    data = SCRIPT.read_bytes().replace(b"\r\n", b"\n")
    blob = hashlib.sha1(b"blob %d\0" % len(data) + data, usedforsecurity=False).hexdigest()
    assert blob.startswith(FROZEN_BLOB)


def test_rada_obsahuje_pripady_ze_specifikace(frozen: Any, series: Series) -> None:
    """Pojistka testu shody: syntetická řada opravdu obsahuje to, co má test pokrýt."""
    sim = _run_frozen(frozen, series, "ES")
    trades = sim.all_trades()
    by_entry = {t.entry_i: t for t in trades}
    marks = series.marks
    adjusted_o = series.o - series.g
    assert len(series.days) >= 2000 and len(trades) > 300
    assert all(t.stop is not None and t.stop > 0 for t in trades)
    # open pod stopem na vstupu: odmítnutý příkaz i obchod zavřený na baru vstupu
    assert sim.rejected >= 1 and marks["entry_gap"] + 1 not in by_entry
    capped = by_entry[marks["entry_gap_capped"] + 1]
    assert capped.entry <= capped.stop and capped.exit_i == capped.entry_i
    assert capped.exit == capped.entry  # výsledek = −náklad
    # open pod stopem během obchodu: stop na open, pod cenou stopu
    gapped = by_entry[marks["gap_in_trade"] + 1]
    assert gapped.reason == "stop" and gapped.exit < gapped.stop
    assert gapped.exit == adjusted_o[gapped.exit_i]
    # výstup pravidlem na open pod stopem
    ruled = by_entry[marks["rule_and_gap"] + 1]
    assert ruled.reason == "strategie" and ruled.exit < ruled.stop
    # stop uvnitř baru a signál na témže baru
    stopped = by_entry[marks["stop_then_signal"] + 1]
    assert stopped.reason == "stop" and stopped.exit == stopped.stop
    assert stopped.exit_i + 1 in by_entry
    # bar bez rozpětí v obchodu i bez pozice
    flat = series.h == series.lo
    held = by_entry[marks["flat_in_trade"] + 1]
    assert flat[held.entry_i] and held.exit_i == held.entry_i + 2
    assert flat[marks["flat_idle"]] and marks["flat_idle"] + 1 not in by_entry
    # rolly: uvnitř obchodu, na baru výstupu, na baru vstupu a dva v jednom obchodu
    assert by_entry[marks["roll_in_trade"] + 1].rolls == 1
    assert by_entry[marks["roll_at_exit"] + 1].rolls == 1
    assert by_entry[marks["roll_at_entry"] + 1].rolls == 0
    assert by_entry[marks["two_rolls"] + 1].rolls == 2
    assert sum(1 for t in trades if t.rolls) >= 8  # i běžné rolly padnou do obchodů
    # skutečný závěr pod vzdáleností stopu: slabý závěr bez signálu
    assert series.c[marks["low_close"]] == 100.0 and marks["low_close"] + 1 not in by_entry
    # přesné rovnosti: open na stopu obchod neotevře, minimum na stopu ho zastaví
    assert sim.rejected >= 2 and marks["entry_at_stop"] + 1 not in by_entry
    touched = by_entry[marks["low_at_stop"] + 1]
    assert touched.reason == "stop" and touched.exit == touched.stop
    assert (series.lo - series.g)[touched.exit_i] == touched.stop
    assert adjusted_o[touched.exit_i] > touched.stop


@pytest.mark.parametrize("symbol", ["ES", "NQ"])
def test_shoda_obchodu_a_denni_rady_se_zmrazenym_skriptem(
    frozen: Any, series: Series, symbol: str
) -> None:
    sim = _run_frozen(frozen, series, symbol)
    point = ds.point_value(symbol)
    cost = frozen.COST_POINTS[symbol] * frozen.POINT_USD[symbol]
    assert point == frozen.POINT_USD[symbol]
    # dnešní parametry dávají stejný náklad jako měření (3,72 $ MES, 2,22 $ MNQ)
    assert ds.trade_cost_usd(symbol, 1.22) == pytest.approx(cost, abs=TOLERANCE)
    v1 = _run_v1(series, cost)
    index = {day: i for i, day in enumerate(series.days)}

    # jediný povolený rozdíl: vstup na open na stopu nebo pod ním
    measured = sim.all_trades()
    cut = [t for t in measured if t.exit_i == t.entry_i and t.entry <= t.stop]
    cut_ids = {id(t) for t in cut}
    kept = [t for t in measured if id(t) not in cut_ids]
    assert len(cut) >= 1 and sim.rejected >= 2
    assert len(v1.unfilled) == len(cut) + sim.rejected
    # jediný důvod je open na stopu nebo pod ním: vstupní minuta nikdy nechybí a signál je včas
    assert {item.reason for item in v1.unfilled} == {"stop"}
    opens = [(item.open, item.signal.stop) for item in v1.unfilled if item.open is not None]
    assert len(opens) == len(v1.unfilled)
    # mezi neprovedenými je i open přesně na stopu
    assert any(price == stop for price, stop in opens)
    unfilled_at = {index[ds.trading_day_of(item.ts)] for item in v1.unfilled}
    assert {t.entry_i for t in cut} <= unfilled_at
    assert all(price <= stop for price, stop in opens)

    # obchody: bar a cena vstupu, stop, bar a cena výstupu, důvod, počet rollů a náklad
    assert len(v1.trades) == len(kept)
    reasons = set()
    for trade, ref in zip(v1.trades, kept, strict=True):
        assert index[trade.signal.day] == ref.entry_i - 1
        assert index[trade.entry_day] == ref.entry_i
        assert trade.entry == pytest.approx(ref.entry, abs=TOLERANCE)
        assert trade.signal.stop == pytest.approx(ref.stop, abs=TOLERANCE)
        assert len(trade.rolls) == ref.rolls
        assert trade.cost * (1 + len(trade.rolls)) == pytest.approx(ref.cost, abs=TOLERANCE)
        if ref.exit is None:
            assert trade.exit is None and trade.reason is None
            continue
        assert trade.exit_day is not None and index[trade.exit_day] == ref.exit_i
        assert trade.exit == pytest.approx(ref.exit, abs=TOLERANCE)
        # „pravidlo“ a „čas“ odpovídají jednomu důvodu zmrazeného skriptu (výstup strategie)
        assert trade.reason is not None
        assert {"stop": "stop", "rule": "strategie", "time": "strategie"}[
            trade.reason
        ] == ref.reason
        usd = (ref.exit - ref.entry) * ref.units - ref.cost
        assert ds.trade_usd(trade, point) == pytest.approx(usd, abs=TOLERANCE)
        reasons.add(trade.reason)
    assert reasons == {"stop", "rule", "time"}

    # denní řada hodnoty 1 mikra po vrácení nákladu vyjmutých obchodů
    days = series.days[START:]
    assert [mark[0] for mark in sim.marks] == [np.datetime64(day, "D") for day in days]
    expected = np.array([mark[1] for mark in sim.marks], float)
    for t in cut:
        expected[t.entry_i - START :] += t.cost
    values = ds.daily_values(days, v1.bars, v1.trades, point)
    assert float(np.max(np.abs(np.array(values) - expected))) <= TOLERANCE

    # metriky karty stejnými vzorci jako výpis 1 mikra ve zmrazeném skriptu
    card = ds.card_metrics(v1.trades, len(v1.unfilled), values, point)
    x = np.diff(np.concatenate([[0.0], expected]))
    sharpe = float(x.mean() / x.std(ddof=1) * math.sqrt(252))
    run = np.cumsum(x)
    assert card.sharpe is not None
    assert card.sharpe.sharpe == pytest.approx(sharpe, abs=1e-6)
    assert card.sharpe.error == pytest.approx(frozen.sr_se(sharpe, len(x)), abs=1e-6)
    assert card.sharpe.t == pytest.approx(sharpe * math.sqrt(len(x) / 252), abs=1e-6)
    drawdown = float((run - np.maximum.accumulate(np.maximum(run, 0.0))).min())
    assert card.max_drawdown == pytest.approx(drawdown, abs=1e-6)
    assert card.worst_day == pytest.approx(float(x.min()), abs=1e-6)
    closed = [t for t in kept if t.exit is not None]
    assert (card.trades, card.unfilled) == (len(closed), len(cut) + sim.rejected)
    net = [(t.exit - t.entry) * t.units - t.cost for t in closed]
    assert card.sum_usd == pytest.approx(sum(net), abs=1e-6)
    assert card.win_rate == pytest.approx(sum(1 for value in net if value > 0) / len(net))
    risk = [value / (t.risk * t.units) for value, t in zip(net, closed, strict=True)]
    assert card.sum_r == pytest.approx(sum(risk), abs=1e-6)
