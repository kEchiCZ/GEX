"""Noha K1 nad opčním positioningem (#1909) — `scripts/measure_positioning_leg_1909.py`.

Jen syntetická data: pravidlo je předregistrované a na historii se pouští jednou, až po sloučení.
Skript žije ve `scripts/` a importuje zmrazené skripty #1901, proto se `scripts/` na dobu
načtení přidává do `sys.path`.
"""

from __future__ import annotations

import datetime as dt
import importlib.util
import math
import sys
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import pytest

from gexlens_engine.compute.settle import is_early_close, is_trading_session, us_open_ts

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "measure_positioning_leg_1909.py"
N = 1380  # minut seance ve zmrazené mřížce
D0 = dt.date(2026, 11, 10)  # úterý
D1 = dt.date(2026, 11, 11)  # středa
D2 = dt.date(2026, 11, 12)  # čtvrtek
BASE = 5000.0


def _load() -> Any:
    spec = importlib.util.spec_from_file_location("measure_positioning_leg_1909", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    sys.path.insert(0, str(SCRIPT.parent))
    try:
        spec.loader.exec_module(module)
    finally:
        sys.path.remove(str(SCRIPT.parent))
    return module


@pytest.fixture(scope="module")
def mod() -> Any:
    return _load()


def _grid(mod: Any, dates: list[dt.date]) -> Any:
    """Plochá mřížka na BASE: každá seance úplná, bez rollu a bez zkráceného dne."""
    n = len(dates)
    flat = np.full((n, N), BASE)
    return mod.Grid(
        sym="ES",
        dates=dates,
        o=flat.copy(),
        h=flat.copy(),
        lo=flat.copy(),
        c=flat.copy(),
        rth_bars=np.full(n, 390),
        is_session=np.ones(n, dtype=bool),
        early_close=np.zeros(n, dtype=bool),
        ok_rth=np.ones(n, dtype=bool),
        roll=np.zeros(n, dtype=bool),
        adj=np.zeros(n),
        rolls=[],
        unused=[],
    )


def _set_from(grid: Any, i: int, k: int, price: float) -> None:
    """Od minuty k do konce seance i plochá cena `price`."""
    for arr in (grid.o, grid.h, grid.lo, grid.c):
        arr[i, k:] = price


def _levels(day: dt.date, rows: dict[int, tuple[float | None, float | None]]) -> pd.DataFrame:
    """Řádky levels se štítkem v minutách od 9:30 ET: minuta → (flip, total_gex)."""
    open_ts = pd.Timestamp(us_open_ts(day))
    nan = float("nan")
    return pd.DataFrame(
        {
            "ts_min": [open_ts + pd.Timedelta(minutes=m) for m in rows],
            "flip": [nan if flip is None else flip for flip, _ in rows.values()],
            "total_gex": [nan if total is None else total for _, total in rows.values()],
        }
    )


def _present(grid: Any) -> Any:
    return np.ones(grid.c.shape, dtype=bool)


# ── levels: jen štítky 15:24–15:28 ET ────────────────────────────────────────
def test_levels_takes_last_row_in_window_and_ignores_1529(mod: Any) -> None:
    lv = _levels(D1, {353: (1.0, 1.0), 355: (2.0, 2.0), 358: (3.0, 3.0), 359: (4.0, -4.0)})
    assert mod.levels_at_decision(lv, D1) == (3.0, 3.0)


def test_levels_outside_window_is_unknown(mod: Any) -> None:
    lv = _levels(D1, {353: (1.0, 1.0), 359: (4.0, -4.0), 360: (5.0, 5.0)})
    assert mod.levels_at_decision(lv, D1) is None
    assert mod.levels_at_decision(None, D1) is None
    assert mod.levels_at_decision(lv.iloc[0:0], D1) is None


def test_levels_missing_flip_and_total(mod: Any) -> None:
    assert mod.levels_at_decision(_levels(D1, {356: (None, -2.5)}), D1) == (None, -2.5)
    assert mod.levels_at_decision(_levels(D1, {356: (None, None)}), D1) == (None, 0.0)


def test_levels_window_is_unsorted_safe(mod: Any) -> None:
    lv = _levels(D1, {358: (3.0, 3.0), 354: (1.0, 1.0)})
    assert mod.levels_at_decision(lv, D1) == (3.0, 3.0)


# ── stop: pevných 10 b, plnění za stop nebo za horší open ────────────────────
def test_stop_long_fills_at_stop_price(mod: Any) -> None:
    op = np.array([100.0, 99.0, 95.0, 94.0])
    hi = np.array([100.5, 99.5, 95.5, 94.5])
    lo = np.array([98.5, 94.5, 89.75, 80.0])
    assert mod.stop_exit(1, op, hi, lo, 94.0) == (90.0, True)


def test_stop_short_fills_at_stop_price_on_exact_touch(mod: Any) -> None:
    op = np.array([100.0, 104.0, 108.0])
    hi = np.array([104.0, 108.0, 110.0])
    lo = np.array([99.0, 103.0, 107.0])
    assert mod.stop_exit(-1, op, hi, lo, 108.0) == (110.0, True)


def test_stop_gap_open_fills_at_open(mod: Any) -> None:
    op = np.array([100.0, 99.0, 87.5])
    hi = np.array([100.0, 99.0, 88.0])
    lo = np.array([99.0, 91.0, 87.0])
    assert mod.stop_exit(1, op, hi, lo, 88.0) == (87.5, True)
    assert mod.stop_exit(-1, 200.0 - op, 200.0 - lo, 200.0 - hi, 112.0) == (112.5, True)


def test_stop_in_first_bar(mod: Any) -> None:
    op = np.array([100.0, 100.0])
    assert mod.stop_exit(1, op, op + 1.0, np.array([89.0, 100.0]), 100.0) == (90.0, True)


def test_no_stop_exits_at_time(mod: Any) -> None:
    op = np.array([100.0, 95.0, 92.0])
    hi = np.array([101.0, 109.75, 93.0])
    lo = np.array([94.0, 90.25, 91.0])
    assert mod.stop_exit(1, op, hi, lo, 85.0) == (85.0, False)  # až výstupní cena je za stopem
    assert mod.stop_exit(-1, op, hi, lo, 92.5) == (92.5, False)


# ── výběr dne a směr ─────────────────────────────────────────────────────────
def test_fade_up_move_in_positive_regime(mod: Any) -> None:
    grid = _grid(mod, [D0, D1])
    _set_from(grid, 1, mod.K_DECIDE - 1, BASE + 40.0)  # cena v 15:30 ET nad předchozím close
    grid.o[1, mod.K_DECIDE] = BASE + 41.0  # vstup
    grid.h[1, mod.K_DECIDE + 3] = BASE + 51.25  # stop 10 b nad vstupem
    grid.o[1, mod.K_FILL] = BASE + 30.0
    levels = {D1: _levels(D1, {357: (BASE, -9.0)})}  # P ≥ flip → kladný režim i při TotalGEX < 0
    trades, events = mod.find_trades(grid, _present(grid), levels.get)
    assert [d for d, _ in events] == [D0]  # první seance v datech nemá předchozí close
    assert len(trades) == 1
    t = trades[0]
    assert (t.day, t.side, t.regime, t.has_levels) == (D1, -1, "positive", True)
    assert (t.entry, t.exit, t.stopped, t.thin) == (BASE + 41.0, BASE + 51.0, True, False)
    assert t.gross == -10.0


def test_fade_down_move_without_stop_exits_at_1600(mod: Any) -> None:
    grid = _grid(mod, [D0, D1])
    _set_from(grid, 1, mod.K_DECIDE - 1, BASE - 20.0)
    grid.o[1, mod.K_FILL] = BASE - 14.0
    levels = {D1: _levels(D1, {354: (None, 3.0)})}
    trades, _ = mod.find_trades(grid, _present(grid), levels.get)
    t = trades[0]
    assert (t.side, t.regime, t.stopped) == (1, "positive", False)
    assert t.gross == 6.0


def test_regime_negative_and_unknown(mod: Any) -> None:
    grid = _grid(mod, [D0, D1, D2])
    _set_from(grid, 1, mod.K_DECIDE - 1, BASE + 5.0)
    _set_from(grid, 2, mod.K_DECIDE - 1, BASE + 9.0)
    levels = {D1: _levels(D1, {356: (BASE + 50.0, 4.0)}), D2: _levels(D2, {359: (BASE, 4.0)})}
    trades, _ = mod.find_trades(grid, _present(grid), levels.get)
    assert [(t.day, t.regime, t.has_levels) for t in trades] == [
        (D1, "negative", True),  # P pod flipem
        (D2, None, False),  # jen řádek 15:29 ET → režim neurčený, varianta (b) obchod má
    ]


def test_days_without_decision(mod: Any) -> None:
    d3, d5 = dt.date(2026, 11, 13), dt.date(2026, 11, 17)
    grid = _grid(mod, [D0, D1, D2, d3, d5])  # pondělí 16. 11. v barech chybí
    present = _present(grid)
    _set_from(grid, 2, mod.K_DECIDE - 1, BASE + 5.0)
    present[2, mod.K_DECIDE - 1] = False  # D2: chybí bar 15:29 ET
    _set_from(grid, 3, mod.K_DECIDE - 1, BASE + 5.0)
    _set_from(grid, 4, mod.K_DECIDE - 1, BASE + 9.0)
    trades, events = mod.find_trades(grid, present, lambda _day: None)
    assert [t.day for t in trades] == []
    assert [d for d, _ in events] == [D0, D1, D2, d3, d5]
    text = dict(events)
    assert "předchozí seance" in text[D0]  # první seance v datech
    assert "předchozí close" in text[D1]  # P = C
    assert "15:29" in text[D2]
    assert "předchozí close" in text[d3]  # D2 skončil na BASE + 5 jako cena D3 v 15:30
    assert "předchozí seance" in text[d5]  # bezprostředně předchozí seance 16. 11. chybí


def test_previous_session_without_closing_bars(mod: Any) -> None:
    grid = _grid(mod, [D0, D1])
    _set_from(grid, 1, mod.K_DECIDE - 1, BASE + 5.0)
    present = _present(grid)
    present[0, mod.K_FILL - mod.CLOSE_WINDOW : mod.K_FILL] = False
    trades, events = mod.find_trades(grid, present, lambda _day: None)
    assert trades == [] and "závěru RTH" in events[0][1]
    present[0, mod.K_FILL - 2] = True  # stačí jeden bar v posledních 5 minutách
    trades, _ = mod.find_trades(grid, present, lambda _day: None)
    assert [t.day for t in trades] == [D1]


def test_early_close_day_is_skipped_and_gives_previous_close(mod: Any) -> None:
    fri, mon = dt.date(2026, 11, 27), dt.date(2026, 11, 30)
    grid = _grid(mod, [D0, fri, mon])
    grid.early_close[1] = True
    _set_from(grid, 1, mod.K_OPEN, BASE + 100.0)
    _set_from(grid, 1, mod.K_EARLY, BASE + 300.0)  # po 13:00 ET už není RTH zkráceného dne
    _set_from(grid, 2, mod.K_DECIDE - 1, BASE + 90.0)  # pod close 12:59 ET → long
    trades, _ = mod.find_trades(grid, _present(grid), lambda _day: None)
    assert [(t.day, t.side) for t in trades] == [(mon, 1)]


def test_roll_between_sessions_converts_previous_close(mod: Any) -> None:
    grid = _grid(mod, [D0, D1])
    grid.adj[:] = [60.0, 0.0]  # D1 otevírá na novém kontraktu o 60 b výš
    _set_from(grid, 1, mod.K_DECIDE - 1, BASE + 50.0)  # v cenách nového kontraktu pokles o 10 b
    trades, _ = mod.find_trades(grid, _present(grid), lambda _day: None)
    assert [(t.day, t.side) for t in trades] == [(D1, 1)]


def test_roll_inside_rth_excludes_session(mod: Any) -> None:
    legs = sys.modules["measure_portfolio_legs_1901"]
    grid = _grid(mod, [D0, D1, D2])
    _set_from(grid, 1, mod.K_DECIDE - 1, BASE + 5.0)
    _set_from(grid, 2, mod.K_DECIDE - 1, BASE + 9.0)
    grid.rolls = [
        legs.Roll(
            first_bar=pd.Timestamp("2026-11-11 17:00", tz="UTC"),
            boundary=D1,
            session=D1,
            k=mod.K_OPEN + 150,
            gap=60.0,
            ratio=1.01,
            checked=True,
            pause_min=1,
        )
    ]
    trades, events = mod.find_trades(grid, _present(grid), lambda _day: None)
    assert [t.day for t in trades] == [D2]
    assert (D1, "vyřazeno — roll mezi 9:30 a 16:00 ET") in events


def test_missing_bars_after_entry_are_flagged_not_dropped(mod: Any) -> None:
    grid = _grid(mod, [D0, D1])
    _set_from(grid, 1, mod.K_DECIDE - 1, BASE + 5.0)
    present = _present(grid)
    present[1, mod.K_DECIDE + 5 : mod.K_DECIDE + 8] = False  # 27 z 30 minut
    trades, _ = mod.find_trades(grid, present, lambda _day: None)
    assert [t.thin for t in trades] == [True]
    present = _present(grid)
    present[1, mod.K_FILL] = False  # chybí bar 16:00 ET
    trades, _ = mod.find_trades(grid, present, lambda _day: None)
    assert [t.thin for t in trades] == [True]


def test_selection_uses_nothing_after_decision_time(mod: Any) -> None:
    """Směr, režim a výběr dne se nezmění, když se přepíše vše po 15:30:00 ET."""
    grid = _grid(mod, [D0, D1])
    _set_from(grid, 1, mod.K_DECIDE - 1, BASE + 12.0)
    before = {D1: _levels(D1, {355: (BASE + 2.0, 1.0)})}
    first, _ = mod.find_trades(grid, _present(grid), before.get)

    rng = np.random.default_rng(1909)
    for arr in (grid.o, grid.h, grid.lo, grid.c):
        arr[1, mod.K_DECIDE :] = BASE + rng.normal(0.0, 300.0, N - mod.K_DECIDE)
    present = _present(grid)
    present[1, mod.K_DECIDE :] = False
    after = {
        D1: _levels(D1, {355: (BASE + 2.0, 1.0), 359: (BASE + 900.0, -1.0), 361: (None, -5.0)})
    }
    second, _ = mod.find_trades(grid, present, after.get)

    def key(trades: list[Any]) -> list[tuple[dt.date, int, str | None, bool]]:
        return [(t.day, t.side, t.regime, t.has_levels) for t in trades]

    assert key(first) == key(second) == [(D1, -1, "positive", True)]


# ── denní řady, váha, kritéria ───────────────────────────────────────────────
def _trade(mod: Any, day: dt.date, regime: str | None, gross: float) -> Any:
    return mod.Trade(
        day=day,
        side=1,
        regime=regime,
        has_levels=regime is not None,
        entry=100.0,
        exit=100.0 + gross,
        stopped=False,
        thin=False,
    )


def test_daily_usd_filters_regime_and_charges_costs(mod: Any) -> None:
    trades = [
        _trade(mod, D0, "positive", 4.0),
        _trade(mod, D1, "negative", -10.0),
        _trade(mod, D2, None, 2.0),
        _trade(mod, dt.date(2026, 11, 13), "positive", 9.0),  # mimo vypisované dny
    ]
    days = [D0, D1, D2]
    cost, usd = mod.cost_points("ES"), mod.point_usd("ES")
    k1 = mod.daily_usd(trades, days, "positive")
    assert list(k1.index) == days
    assert k1.tolist() == pytest.approx([(4.0 - cost) * usd, 0.0, 0.0])
    assert mod.daily_usd(trades, days, "negative").tolist() == pytest.approx(
        [0.0, (-10.0 - cost) * usd, 0.0]
    )
    assert mod.daily_usd(trades, days, None).tolist() == pytest.approx(
        [(4.0 - cost) * usd, (-10.0 - cost) * usd, (2.0 - cost) * usd]
    )


def test_stop_budget_is_50_usd_on_one_mes(mod: Any) -> None:
    assert mod.STOP_POINTS * mod.point_usd("ES") == 50.0  # ADR-0038


def test_leg_weight(mod: Any) -> None:
    assert mod.leg_weight(219.0, 31.0) == 7
    assert mod.leg_weight(100.0, 40.0) == 3  # 2,5 → nahoru
    assert mod.leg_weight(100.0, 1000.0) == 1
    assert mod.leg_weight(100.0, 0.0) is None
    assert mod.leg_weight(0.0, 5.0) is None


def _series_with_sharpe(target: float, n: int) -> Any:
    base = np.tile([1.0, -1.0], n // 2)
    return base + target * base.std(ddof=1) / math.sqrt(252)


def test_z_for_three_main_tests(mod: Any) -> None:
    assert mod.MAIN_TESTS == 3
    assert pytest.approx(2.128, abs=5e-4) == mod.Z_MAIN


def test_criteria_at_252_days(mod: Any) -> None:
    assert mod.sharpe(_series_with_sharpe(3.0, 252)) == pytest.approx(3.0)
    strong = mod.criteria(_series_with_sharpe(4.3, 252))
    assert "SR > 0 doloženo" in strong and "SR > 2 doloženo" in strong
    good = mod.criteria(_series_with_sharpe(3.0, 252))
    assert "SR > 0 doloženo" in good and "SR > 2 nedoloženo" in good
    assert "nezamítnuto" in good and "kolaps ne" in good
    weak = mod.criteria(_series_with_sharpe(2.0, 252))
    assert "SR > 0 nedoloženo" in weak and "nezamítnuto" in weak  # práh SR > 0 je 2,14
    assert "nezamítnuto (práh -0.14)" in mod.criteria(_series_with_sharpe(-0.1, 252))
    lost = mod.criteria(_series_with_sharpe(-0.5, 252))
    assert "ZAMÍTNUTO" in lost and "kolaps ne" in lost
    assert "kolaps ANO" in mod.criteria(_series_with_sharpe(-2.0, 252))
    assert "kritéria až od" in mod.criteria(np.zeros(252))


def test_checkpoint_dates(mod: Any) -> None:
    assert mod.checkpoint_dates() == {
        60: dt.date(2027, 3, 1),
        126: dt.date(2027, 6, 3),
        252: dt.date(2027, 12, 2),
        504: dt.date(2028, 12, 1),
        756: dt.date(2029, 12, 4),
    }


def test_run_role(mod: Any) -> None:
    assert mod.run_role(mod.HISTORY_FROM, mod.HISTORY_TO, 95).startswith("jediný běh na historii")
    assert mod.run_role(mod.FORWARD_FROM, dt.date(2027, 12, 2), 252) == "závazný kontrolní bod"
    assert mod.run_role(mod.FORWARD_FROM, dt.date(2027, 3, 1), 60).startswith("kontrolní bod")
    assert mod.run_role(mod.FORWARD_FROM, dt.date(2027, 3, 2), 61).startswith("mimo kontrolní bod")
    assert mod.run_role(None, mod.HISTORY_TO, 600).startswith("mimo předregistrovaná období")
    assert mod.run_role(mod.HISTORY_FROM, dt.date(2026, 11, 30), 94).startswith("mimo předreg")


def test_welch_t(mod: Any) -> None:
    a = np.array([1.0, 2.0, 3.0, 4.0])
    b = np.array([0.0, 1.0, 2.0, 3.0, 4.0, 5.0])
    expected = (a.mean() - b.mean()) / math.sqrt(a.var(ddof=1) / 4 + b.var(ddof=1) / 6)
    assert mod.welch_t(a, b) == pytest.approx(expected)
    assert mod.welch_t(a[:1], b) is None
    assert mod.welch_t(np.ones(3), np.ones(4)) is None


# ── celý běh `main()` na syntetických datech ─────────────────────────────────
FIRST, LAST = dt.date(2026, 9, 21), dt.date(2026, 12, 1)  # bez kvartálního rollu uvnitř


def _sessions() -> list[dt.date]:
    span = (FIRST + dt.timedelta(days=i) for i in range((LAST - FIRST).days + 1))
    return [d for d in span if is_trading_session(d)]


def _write_synthetic_data(root: Path) -> None:
    """Náhodná procházka ES a NQ po minutách celé seance a úrovně 0DTE ES s dírami."""
    rng = np.random.default_rng(1909)
    sessions = _sessions()
    opens: dict[dt.date, float] = {}
    for sym, base in (("ES", 7000.0), ("NQ", 26000.0)):
        frames = []
        price = base
        for day in sessions:
            start = pd.Timestamp(
                f"{day - dt.timedelta(days=1)} 18:00", tz=ZoneInfo("America/New_York")
            )
            close = price + np.cumsum(rng.normal(0.0, base / 3500.0, N))
            first = np.concatenate([[price], close[:-1]])
            wick = np.abs(rng.normal(0.0, base / 7000.0, N))
            frames.append(
                pd.DataFrame(
                    {
                        "ts_min": pd.date_range(start.tz_convert("UTC"), periods=N, freq="1min"),
                        "open": first,
                        "high": np.maximum(first, close) + wick,
                        "low": np.minimum(first, close) - wick,
                        "close": close,
                        "volume": 100.0,
                        "source": "live",
                    }
                )
            )
            price = float(close[-1])
            if sym == "ES":
                opens[day] = float(first[930])
        bars = root / "data" / "derived" / sym / "bars"
        bars.mkdir(parents=True)
        pd.concat(frames).to_parquet(bars / "all.parquet", index=False)
    for n, day in enumerate(sessions):
        if n % 5 == 0:
            continue  # den bez partice levels
        minutes = range(340) if n % 5 == 1 else range(390)  # n % 5 == 1: řádky končí v 15:09 ET
        open_ts = pd.Timestamp(us_open_ts(day))
        sign = 1.0 if n % 2 else -1.0
        frame = pd.DataFrame(
            {
                "ts_min": [open_ts + pd.Timedelta(minutes=m) for m in minutes],
                "flip": float("nan") if n % 5 == 2 else opens[day] + sign * 40.0,
                "call_wall": opens[day] + 100.0,
                "put_wall": opens[day] - 100.0,
                "centroid": opens[day],
                "total_gex": sign * 1e9,
            }
        )
        levels = root / "data" / "derived" / "ES" / day.strftime("%Y%m%d") / "levels"
        levels.mkdir(parents=True)
        frame.to_parquet(levels / f"{day.isoformat()}.parquet", index=False)
    (root / "cal.csv").write_text(
        "ts_event,name\n2026-10-28T18:00:00+00:00,FOMC Statement\n"
        "2026-11-05T13:30:00+00:00,Nonfarm Payrolls\n",
        encoding="utf-8",
    )


def _run_main(mod: Any, monkeypatch: pytest.MonkeyPatch, *args: str) -> None:
    monkeypatch.setattr(sys, "argv", ["measure_positioning_leg_1909.py", *args])
    mod.main()


def test_main_end_to_end_on_synthetic_data(
    mod: Any,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _write_synthetic_data(tmp_path)
    monkeypatch.chdir(tmp_path)
    # 51 syntetických seancí po známých rollech: zmrazený skript by jinak chtěl seance rollů
    # od roku 2024 a 200 denních svíček pro trend; do souboru zmrazeného skriptu se nesahá
    legs = sys.modules["measure_portfolio_legs_1901"]
    monkeypatch.setattr(legs, "KNOWN_ROLLS", ())
    monkeypatch.setattr(legs, "SMA_TREND", 20)
    sessions = _sessions()
    decided = len(sessions) - 1 - sum(is_early_close(d) for d in sessions)
    history = ("--calendar", "cal.csv", "--from", "2026-07-20", "--to", "2026-12-01")

    _run_main(mod, monkeypatch, *history, "--events")
    out = capsys.readouterr().out
    assert "jediný běh na historii" in out
    assert f"dnů s rozhodnutím {decided} z {len(sessions)}" in out
    assert "252: 2027-12-02" in out
    assert "== Pravidlo po běhu na historii" in out
    for section in ("== Data K1", "== Výhrady k datům", "== Noha a varianty", "== Kritéria"):
        assert section in out
    listed = [line for line in out.splitlines() if " long  " in line or " short " in line]
    assert len(listed) == decided

    _run_main(mod, monkeypatch, *history, "--weight", "7")
    out = capsys.readouterr().out
    assert "kniha MES 2 : 7" in out and "K3v + w× K1" in out
    assert "(ze vzorce" in out

    # Období celé v budoucnosti: skript bere skutečné „teď“, pevné datum za koncem
    # syntetických dat by se dnem běhu stalo dokončeným dnem kalendáře
    with pytest.raises(SystemExit, match="žádný dokončený obchodní den"):
        _run_main(mod, monkeypatch, "--calendar", "cal.csv", "--from", "2099-01-01")
