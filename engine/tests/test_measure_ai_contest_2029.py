"""Čtyři strategie ze soutěže AI modelů na futures (#2029) — `scripts/measure_ai_contest_2029.py`.

Jen syntetická data: převod na futures je zapsaný předem a na datech ES/NQ se pouští až po
sloučení (`docs/research/2029-soutez-ai-strategie-futures.md`).
"""

from __future__ import annotations

import datetime as dt
import importlib.util
import math
import sys
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "measure_ai_contest_2029.py"
MIN = np.timedelta64(1, "m")


def _load() -> Any:
    spec = importlib.util.spec_from_file_location("measure_ai_contest_2029", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def mod() -> Any:
    return _load()


def _daily(
    mod: Any,
    c: list[float],
    *,
    o: list[float] | None = None,
    h: list[float] | None = None,
    lo: list[float] | None = None,
    g: list[float] | None = None,
    sym: str = "ES",
) -> Any:
    """Denní bary od pondělí 4. 1. 2021; bez zadání je open = předchozí close a rozpětí ±1."""
    n = len(c)
    ca = np.array(c, float)
    oa = np.array(o, float) if o is not None else np.concatenate([[ca[0]], ca[:-1]])
    ha = np.array(h, float) if h is not None else np.maximum(oa, ca) + 1.0
    la = np.array(lo, float) if lo is not None else np.minimum(oa, ca) - 1.0
    ga = np.array(g, float) if g is not None else np.zeros(n)
    day = pd.bdate_range("2021-01-04", periods=n).to_numpy().astype("datetime64[D]")
    return mod.Bars(sym, day.astype("datetime64[ns]"), day, oa, ha, la, ca, ga, 1440)


class _Script:
    """Strategie z testu: v daném baru zavolá zadanou akci."""

    name = "test"

    def __init__(self, actions: dict[int, Any]) -> None:
        self.actions = actions

    def on_bar(self, sim: Any, i: int, live: bool) -> None:
        if live and i in self.actions:
            self.actions[i](sim, i)


# ── data ─────────────────────────────────────────────────────────────────────
def test_yahoo_sessions_posun_v_letnim_case(mod: Any) -> None:
    stamps = [dt.date(2019, 6, 30), dt.date(2019, 7, 1), dt.date(2019, 7, 3), dt.date(2019, 7, 4)]
    # neděle → pondělí, pondělí → úterý; značka 3. 7. je seance 3. 7. (4. 7. je svátek);
    # značka 4. 7. → 5. 7.
    assert mod.yahoo_sessions(stamps) == [
        dt.date(2019, 7, 1),
        dt.date(2019, 7, 2),
        dt.date(2019, 7, 3),
        dt.date(2019, 7, 5),
    ]


def test_yahoo_sessions_zima_a_svatek(mod: Any) -> None:
    stamps = [dt.date(2002, 11, 27), dt.date(2002, 11, 28), dt.date(2002, 11, 29)]
    # Díkůvzdání 28. 11. 2002 je seance jen na Globexu → vyřazeno
    assert mod.yahoo_sessions(stamps) == [dt.date(2002, 11, 27), None, dt.date(2002, 11, 29)]


def test_expiry_sessions_velky_patek(mod: Any) -> None:
    got = mod.expiry_sessions(dt.date(2008, 1, 2), dt.date(2008, 7, 1))
    assert got == [dt.date(2008, 3, 20), dt.date(2008, 6, 20)]  # 21. 3. 2008 byl Velký pátek


def _roll_csv(tmp_path: Path, *, after_shift: float = 0.0, carry: float = 0.01) -> tuple[int, Any]:
    """Syntetická řada kolem expirace 20. 12. 2019: index 1000, báze nového kontraktu `carry`."""
    days = [d.date() for d in pd.bdate_range("2019-11-18", "2019-12-31")]
    days = [d for d in days if d not in (dt.date(2019, 11, 28), dt.date(2019, 12, 25))]
    expiry = dt.date(2019, 12, 20)
    idx = pd.DataFrame(
        {"date": days, "open": 1000.0, "high": 1004.0, "low": 996.0, "close": 1000.0}
    )
    fut = idx.copy()
    for k, d in enumerate(days):
        left = sum(1 for x in days if d < x <= expiry)  # seancí do expirace starého kontraktu
        after = sum(1 for x in days if expiry < x <= d)
        basis = carry * left / 63 if d <= expiry else carry * (63 - after) / 63 + after_shift
        for col in ("open", "high", "low", "close"):
            fut.loc[k, col] = idx.loc[k, col] * (1 + basis)
    e = days.index(expiry)
    fut.loc[e, ["high", "low", "close"]] = [1001.0, 999.0, 1003.13]  # useknutý bar, close = SOQ
    idx.loc[e, ["high", "low", "close"]] = [1010.0, 990.0, 992.0]
    idx.to_csv(tmp_path / "GSPC.csv", index=False)
    fut.to_csv(tmp_path / "ESF.csv", index=False)
    return e, fut


def test_prepare_daily_roll_a_bar_expirace(mod: Any, tmp_path: Path) -> None:
    """Báze 1 % na novém kontraktu: mezera rollu z báze a bar expirace dopočtený z indexu."""
    carry = 0.01
    e, _ = _roll_csv(tmp_path)

    bars, splices = mod.prepare_daily("ES", tmp_path, dt.date(2019, 12, 31))

    assert [s.expiry for s in splices] == [dt.date(2019, 12, 20)]
    assert splices[0].first_new == dt.date(2019, 12, 23) and splices[0].rebuilt
    assert splices[0].rel == pytest.approx(carry, abs=2e-5)
    r0 = 1 + carry * 2 / 63  # první roll řady: báze starého kontraktu z mediánu tří barů před
    assert bars.c[e] == pytest.approx(992.0 * r0, abs=0.01)  # close z indexu, ne SOQ
    assert bars.h[e] == pytest.approx(1010.0 * r0, abs=0.01)
    assert bars.lo[e] == pytest.approx(990.0 * r0, abs=0.01)
    assert bars.g[e] == 0.0
    # v cenách „cena − g" navazuje nový kontrakt na starý: změna = pohyb indexu (992 → 1000)
    # v cenách futures mínus jednodenní rozpad báze nového kontraktu
    u = bars.c - bars.g
    assert u[e + 1] - u[e] == pytest.approx(8.0 * (1 + carry) - carry * 1000.0 / 63, abs=0.05)


def test_prepare_daily_bar_expirace_nezavisi_na_budoucnosti(mod: Any, tmp_path: Path) -> None:
    e, _ = _roll_csv(tmp_path)
    a, _ = mod.prepare_daily("ES", tmp_path, dt.date(2019, 12, 31))
    _roll_csv(tmp_path, after_shift=0.004)  # jiné ceny nového kontraktu po rollu
    b, _ = mod.prepare_daily("ES", tmp_path, dt.date(2019, 12, 31))
    cut, _ = mod.prepare_daily("ES", tmp_path, dt.date(2019, 12, 20))  # data končí dnem expirace
    for x, y, z in zip(
        mod._arrays(a)[2:6], mod._arrays(b)[2:6], mod._arrays(cut)[2:6], strict=True
    ):
        assert np.array_equal(x[: e + 1], y[: e + 1]) and np.array_equal(x[: e + 1], z[: e + 1])
    # báze nového kontraktu vyšší o 0,4 % → mezera vyšší o 0,4 % indexu, plus oprava o rozpad báze
    assert b.g[e + 1] - a.g[e + 1] == pytest.approx(0.004 * 992.0 * (1 + 2 / 59), abs=0.01)


def test_prepare_daily_radky_bez_ceny_a_roll_bez_indexu(mod: Any, tmp_path: Path) -> None:
    e, fut = _roll_csv(tmp_path)
    broken = fut.copy()
    broken.loc[3, "close"] = np.nan
    broken.to_csv(tmp_path / "ESF.csv", index=False)
    bars, _ = mod.prepare_daily("ES", tmp_path, dt.date(2019, 12, 31))
    assert len(bars) == len(fut) - 1 and "1 řádků bez ceny" in bars.notes[0]
    assert np.isfinite(bars.c).all()

    fut.to_csv(tmp_path / "ESF.csv", index=False)
    idx = pd.read_csv(tmp_path / "GSPC.csv")
    idx = idx.drop(index=[e + 1, e + 2, e + 3])  # index chybí ve třech barech po rollu
    idx.to_csv(tmp_path / "GSPC.csv", index=False)
    with pytest.raises(SystemExit, match="mezeru nejde určit"):
        mod.prepare_daily("ES", tmp_path, dt.date(2019, 12, 31))


def test_to_m5_sklada_minuty(mod: Any) -> None:
    ts = pd.date_range("2025-01-06 14:30", periods=7, freq="1min", tz="UTC")
    df = pd.DataFrame(
        {
            "ts_min": ts,
            "open": [10, 11, 12, 13, 14, 15, 16.0],
            "high": [11, 12, 13, 14, 15, 16, 17.0],
            "low": [9, 10, 11, 12, 13, 14, 15.0],
            "close": [10.5, 11.5, 12.5, 13.5, 14.5, 15.5, 16.5],
            "d": dt.date(2025, 1, 6),
        }
    )
    b = mod.to_m5("ES", df)
    assert len(b) == 2 and b.step_min == 5
    assert (b.o[0], b.h[0], b.lo[0], b.c[0]) == (10.0, 15.0, 9.0, 14.5)
    assert (b.o[1], b.h[1], b.lo[1], b.c[1]) == (15.0, 17.0, 14.0, 16.5)


# ── simulátor ────────────────────────────────────────────────────────────────
def test_prikaz_se_plni_na_dalsim_open_a_plati_naklad(mod: Any) -> None:
    bars = _daily(mod, [100.0, 100.0, 110.0, 120.0], o=[100.0, 100.0, 102.0, 110.0])
    strat = _Script({1: lambda s, i: s.buy(i, size_pct=100.0, tag="x")})
    sim = mod.Sim(bars, cost_points=0.5).run(strat)
    t = sim.all_trades()[0]
    assert t.entry_i == 2 and t.entry_actual == 102.0
    units = 10_000.0 / 102.0
    assert t.units == pytest.approx(units)
    assert sim.marks[2][1] == pytest.approx(10_000.0 - units * 0.5 + units * (110.0 - 102.0))
    assert sim.marks[3][1] == pytest.approx(10_000.0 - units * 0.5 + units * (120.0 - 102.0))


def test_stop_ve_sve_cene_a_na_open_za_nim(mod: Any) -> None:
    buy = {0: lambda s, i: s.buy(i, size_pct=100.0, stop=95.0, tag="x")}
    inside = _daily(mod, [100.0, 100.0, 97.0], o=[100.0, 100.0, 99.0], lo=[99.0, 99.0, 94.0])
    t = mod.Sim(inside, cost_points=0.0).run(_Script(buy)).all_trades()[0]
    assert (t.exit, t.exit_i, t.reason) == (95.0, 2, "stop")
    gap = _daily(mod, [100.0, 100.0, 92.0], o=[100.0, 100.0, 93.0], lo=[99.0, 99.0, 91.0])
    t = mod.Sim(gap, cost_points=0.0).run(_Script(buy)).all_trades()[0]
    assert (t.exit, t.exit_i, t.reason) == (93.0, 2, "stop")


def test_short_stop_a_vystup_strategie(mod: Any) -> None:
    bars = _daily(
        mod, [100.0, 100.0, 104.0, 104.0], o=[100.0, 100.0, 100.0, 104.0], h=[101, 101, 106, 105]
    )
    sell = {0: lambda s, i: s.sell(i, size_pct=50.0, stop=105.0, tag="x")}
    t = mod.Sim(bars, cost_points=0.0).run(_Script(sell)).all_trades()[0]
    assert (t.side, t.exit, t.reason) == (-1, 105.0, "stop")
    calm = _daily(mod, [100.0, 100.0, 98.0, 97.0], o=[100.0, 100.0, 100.0, 96.0])
    acts = {0: sell[0], 2: lambda s, i: s.close(s.positions[0])}
    t = mod.Sim(calm, cost_points=0.0).run(_Script(acts)).all_trades()[0]
    assert (t.exit, t.exit_i, t.reason) == (96.0, 3, "strategie")


def test_velikost_z_rizika_a_strop_paky(mod: Any) -> None:
    bars = _daily(mod, [100.0, 100.0, 100.0], o=[100.0, 100.0, 100.0])
    risk = {0: lambda s, i: s.buy(i, risk_pct=2.0, stop=96.0, tag="x")}
    t = mod.Sim(bars, cost_points=0.0).run(_Script(risk)).all_trades()[0]
    assert t.units == pytest.approx(10_000.0 * 0.02 / 4.0) and t.risk == 4.0
    big = {0: lambda s, i: s.buy(i, size_pct=5000.0, tag="x")}
    t = mod.Sim(bars, cost_points=0.0).run(_Script(big)).all_trades()[0]
    assert t.cut and t.units == pytest.approx(30 * 10_000.0 / 100.0)


def test_roll_bez_fantomoveho_zisku(mod: Any) -> None:
    """Skok ceny o mezeru rollu není zisk; držená pozice zaplatí jeden round-trip navíc."""
    bars = _daily(
        mod,
        [100.0, 100.0, 100.0, 150.0, 150.0],
        o=[100.0, 100.0, 100.0, 150.0, 150.0],
        g=[0.0, 0.0, 0.0, 50.0, 50.0],
    )
    buy = {0: lambda s, i: s.buy(i, size_pct=100.0, tag="x")}
    sim = mod.Sim(bars, cost_points=0.5).run(_Script(buy))
    t = sim.all_trades()[0]
    assert t.rolls == 1
    assert sim.marks[-1][1] == pytest.approx(10_000.0 - 2 * t.units * 0.5)


def test_spatny_stop_a_neplatna_cisla(mod: Any) -> None:
    bars = _daily(mod, [100.0, 100.0, 90.0, 90.0], o=[100.0, 100.0, 94.0, 90.0])
    wrong = {1: lambda s, i: s.buy(i, risk_pct=2.0, stop=95.0, tag="x")}  # open 94 je pod stopem
    for usd in (None, 5.0):  # účet soutěže i pevná velikost příkaz odmítnou
        sim = mod.Sim(bars, cost_points=0.5, usd_per_point=usd).run(_Script(wrong))
        assert sim.all_trades() == [] and sim.rejected == 1
    nan = {0: lambda s, i: s.buy(i, size_pct=100.0, stop=float("nan"), tag="x")}
    with pytest.raises(ValueError, match="stop musí být kladné číslo"):
        mod.Sim(bars, cost_points=0.5).run(_Script(nan))


def test_obchod_se_skokem_uvnitr_se_hlasi(mod: Any) -> None:
    bars = _m5(mod, "2025-01-06T00:00", 12)
    bars.jumps = [(int(bars.t[5].astype("int64")), 0.01)]
    acts = {
        2: lambda s, i: s.buy(i, size_pct=100.0, tag="x"),
        7: lambda s, i: s.close(s.positions[0]),
    }
    sim = mod.Sim(bars, cost_points=0.0).run(_Script(acts))
    (line,) = mod.trades_over_jumps(sim)
    assert "POZOR obchod x" in line and "+1.00%" in line
    bars.jumps = [(int(bars.t[1].astype("int64")), 0.01)]  # skok před vstupem
    assert mod.trades_over_jumps(sim) == ["  obchod se skokem ≥ 0,4 % uvnitř: žádný"]


def test_pevna_velikost_v_usd(mod: Any) -> None:
    bars = _daily(mod, [100.0, 100.0, 103.0], o=[100.0, 100.0, 101.0])
    buy = {0: lambda s, i: s.buy(i, size_pct=100.0, tag="x")}
    sim = mod.Sim(bars, cost_points=0.5, usd_per_point=5.0).run(_Script(buy))
    assert sim.all_trades()[0].units == 5.0
    assert sim.marks[-1][1] == pytest.approx(5.0 * (103.0 - 100.0) - 5.0 * 0.5)


def test_ucet_od_data_s_historii(mod: Any) -> None:
    bars = _daily(mod, [100.0] * 6)
    seen: list[int] = []
    strat = _Script({i: (lambda s, k: seen.append(k)) for i in range(6)})
    sim = mod.Sim(bars, cost_points=0.0, start_day=dt.date(2021, 1, 7)).run(strat)
    assert sim.start_i == 3 and seen == [3, 4, 5] and len(sim.marks) == 3


def test_contest_metrics(mod: Any) -> None:
    days = np.array(["2021-12-31", "2022-12-31", "2023-01-01"], dtype="datetime64[D]")
    m = mod.contest_metrics(
        days, np.array([12_000.0, 9_000.0, 14_400.0]), np.datetime64("2021-01-01")
    )
    assert m["maxdd"] == pytest.approx(0.25)
    assert m["cagr"] == pytest.approx(1.44 ** (1 / m["years"]) - 1)
    assert m["calmar"] == pytest.approx(m["cagr"] / 0.25)


# ── Grok ─────────────────────────────────────────────────────────────────────
def test_grok_tretiny_podle_prumeru(mod: Any) -> None:
    c = [100.0 + 0.1 * k for k in range(230)] + [118.0] * 3
    # po 200 barech je close nad všemi třemi průměry; pád na 118 je pod SMA 50, nad SMA 150 a 200
    sim = mod.Sim(_daily(mod, c), cost_points=0.0).run(mod.Grok())
    tags = [(t.entry_i, t.tag) for t in sim.all_trades()]
    assert tags[0] == (200, "3")
    assert tags[1] == (231, "2")
    first, second = sim.all_trades()[:2]
    assert first.exit_i == 231 and second.units * second.entry_actual == pytest.approx(
        sim.marks[230][1] * 2 / 3, rel=1e-3
    )


# ── Gemini ───────────────────────────────────────────────────────────────────
def _gemini_bars(mod: Any, tail: list[tuple[float, float, float, float]]) -> Any:
    rows = [(100.0, 101.0, 99.0, 100.0)] * 25 + tail
    o, h, lo, c = (list(x) for x in zip(*rows, strict=True))
    return _daily(mod, c, o=o, h=h, lo=lo)


def test_gemini_vstup_stop_a_vystup_po_silnem_dni(mod: Any) -> None:
    tail = [
        (100.0, 100.5, 98.0, 98.2),  # IBS 0,08 → nákup na dalším open
        (98.5, 100.5, 98.4, 100.3),  # IBS 0,90 → výstup na dalším open
        (100.4, 101.0, 100.0, 100.5),
    ]
    sim = mod.Sim(_gemini_bars(mod, tail), cost_points=0.0).run(mod.Gemini())
    (t,) = sim.all_trades()
    assert (t.entry_i, t.entry_actual, t.exit_i, t.exit, t.reason) == (
        26,
        98.5,
        27,
        100.4,
        "strategie",
    )
    atr = (19 * 2.0 + 2.5) / 20  # 19 barů s rozpětím 2 a signální bar 100,5 − 98
    assert t.stop == pytest.approx(98.2 - 2.5 * atr)
    assert t.units == pytest.approx(10_000.0 * mod.Gemini.RISK_PCT / 100 / (98.5 - t.stop))


def test_gemini_vystup_po_dvou_barech(mod: Any) -> None:
    weak = (98.0, 99.0, 97.0, 97.6)  # IBS 0,3: ani signál, ani výstup
    tail = [(100.0, 100.5, 98.0, 98.2), weak, weak, (97.5, 98.0, 97.0, 97.8)]
    sim = mod.Sim(_gemini_bars(mod, tail), cost_points=0.0).run(mod.Gemini())
    t = sim.all_trades()[0]
    assert (t.entry_i, t.exit_i, t.reason) == (26, 28, "strategie")  # drží bary 26 a 27


# ── 5min bary ────────────────────────────────────────────────────────────────
def _m5(mod: Any, start: str, n: int, price: float = 5000.0, sym: str = "ES") -> Any:
    """Souvislé ploché 5min bary od `start` (UTC), bez víkendových mezer."""
    t = np.datetime64(start, "ns") + np.arange(n) * 5 * MIN
    flat = np.full(n, price)
    day = (t + np.timedelta64(1, "h")).astype("datetime64[D]")  # přibližný den seance
    return mod.Bars(sym, t, day, flat.copy(), flat.copy(), flat.copy(), flat.copy(), np.zeros(n), 5)


def _at(bars: Any, when: str) -> int:
    i = int(np.searchsorted(bars.t, np.datetime64(when, "ns")))
    assert bars.t[i] == np.datetime64(when, "ns")
    return i


def _set(bars: Any, when: str, o: float, h: float, lo: float, c: float) -> None:
    i = _at(bars, when)
    bars.o[i], bars.h[i], bars.lo[i], bars.c[i] = o, h, lo, c


def _orb_day(bars: Any, day: str, up: bool = True) -> None:
    """Pásmo 9:30–10:00 ET (zima: 14:30 UTC) 5000–5010 ve směru `up`, průraz v 10:05, pak drží."""
    s = 1.0 if up else -1.0
    mid = 5005.0
    for k in range(6):  # prvních 30 minut: tělo 8 b z pásma 10 b
        a = mid - s * 4.0 + s * 8.0 * k / 6
        b = mid - s * 4.0 + s * 8.0 * (k + 1) / 6
        t = np.datetime64(f"{day}T14:30", "ns") + k * 5 * MIN
        _set(
            bars,
            str(t),
            a,
            max(a, b) + (1.0 if k == 5 and up else 0.0),
            min(a, b) - (0.0 if up else 0.0),
            b,
        )
    i0 = _at(bars, f"{day}T14:30")
    bars.h[i0 : i0 + 6] = np.minimum(bars.h[i0 : i0 + 6], 5010.0)
    bars.h[i0 + 5] = 5010.0 if up else bars.h[i0 + 5]
    bars.lo[i0] = 5000.0 if up else bars.lo[i0]
    if not up:
        bars.lo[i0 + 5], bars.h[i0] = 5000.0, 5010.0
    out = 5012.0 if up else 4998.0
    i1 = _at(bars, f"{day}T15:00")
    _set(
        bars,
        f"{day}T15:00",
        bars.c[i1 - 1],
        max(out, bars.c[i1 - 1]),
        min(out, bars.c[i1 - 1]),
        out,
    )
    end = _at(bars, f"{day}T22:00")
    for arr in (bars.o, bars.h, bars.lo, bars.c):
        arr[i1 + 1 : end] = out


def test_chatgpt_orb_obchod_po_dvaceti_pasmech(mod: Any) -> None:
    days = [str(d.date()) for d in pd.bdate_range("2025-01-06", periods=22)]
    bars = _m5(mod, "2025-01-05T23:00", 288 * 31)
    for d in days:
        _orb_day(bars, d, up=True)
    sim = mod.Sim(bars, cost_points=0.0).run(mod.ChatGPT(bars))
    trades = sim.all_trades()
    # prvních 20 dnů jen sbírá šířku pásma; 21. a 22. den obchod
    assert [str(bars.t[t.entry_i])[:16] for t in trades] == [f"{d}T15:05" for d in days[20:]]
    t = trades[0]
    assert (t.side, t.stop, t.entry_actual) == (1, 5000.0, 5012.0)
    assert str(bars.t[t.exit_i])[11:16] == "17:00" and t.reason == "strategie"  # 150 minut po open
    size = min(mod.ChatGPT.MAX_SIZE_PCT, mod.ChatGPT.RISK_PCT * 5012.0 / 12.0)
    assert t.units == pytest.approx(10_000.0 * size / 100 / 5012.0)


def test_chatgpt_orb_proti_smeru_prvnich_30_minut_neobchoduje(mod: Any) -> None:
    days = [str(d.date()) for d in pd.bdate_range("2025-01-06", periods=21)]
    bars = _m5(mod, "2025-01-05T23:00", 288 * 30)
    for d in days:
        _orb_day(bars, d, up=True)
    i = _at(bars, f"{days[20]}T15:00")  # 21. den: průraz dolů proti rostoucím prvním 30 minutám
    end = _at(bars, f"{days[20]}T22:00")
    for arr in (bars.o, bars.h, bars.c):
        arr[i:end] = 4998.0
    bars.lo[i:end] = 4998.0
    bars.o[i], bars.h[i] = bars.c[i - 1], bars.c[i - 1]
    sim = mod.Sim(bars, cost_points=0.0).run(mod.ChatGPT(bars))
    assert sim.all_trades() == []


def test_chatgpt_stop_na_druhe_strane_pasma(mod: Any) -> None:
    days = [str(d.date()) for d in pd.bdate_range("2025-01-06", periods=21)]
    bars = _m5(mod, "2025-01-05T23:00", 288 * 30)
    for d in days:
        _orb_day(bars, d, up=True)
    _set(bars, f"{days[20]}T15:20", 5012.0, 5012.0, 4999.0, 5001.0)
    (t,) = mod.Sim(bars, cost_points=0.0).run(mod.ChatGPT(bars)).all_trades()
    assert (t.exit, t.reason, str(bars.t[t.exit_i])[11:16]) == (5000.0, "stop", "15:20")


# ── Claude ───────────────────────────────────────────────────────────────────
def test_claude_platebni_dny(mod: Any) -> None:
    c = mod.Claude(_m5(mod, "2026-01-01T00:00", 10))

    def day(text: str) -> int:
        return int(np.datetime64(text, "D").astype(int))

    assert c.settlement_day(day("2026-01-05"))  # pondělí 5.
    assert c.settlement_day(day("2026-01-09"))  # pátek, 10. je sobota
    assert c.settlement_day(day("2026-05-29"))  # pátek, 30. je sobota
    assert not c.settlement_day(day("2026-01-12"))
    assert not c.settlement_day(day("2026-02-27"))  # únor nemá 30.


def test_claude_casy_obchodu_v_tokiu_a_londyne(mod: Any) -> None:
    bars = _m5(mod, "2026-01-12T00:00", 288 * 5)  # po 12. 1. … pá 16. 1. 2026, bez mezer
    sim = mod.Sim(bars, cost_points=0.0).run(mod.Claude(bars))
    got = [
        (t.tag, t.side, str(bars.t[t.entry_i])[:16], str(bars.t[t.exit_i])[:16])
        for t in sim.all_trades()
    ]
    # 600 barů historie = 50 hodin → první obchody až 15. 1. (platební den): Tokio 9:30 = 0:30 UTC
    assert ("yen_buy", 1, "2026-01-15T00:30", "2026-01-15T00:55") in got
    assert ("yen_short", -1, "2026-01-15T00:55", "2026-01-15T01:30") in got
    assert ("euro_short", -1, "2026-01-15T09:00", "2026-01-15T13:00") in got
    assert ("euro_short", -1, "2026-01-16T09:00", "2026-01-16T13:00") in got
    assert not [g for g in got if g[0].startswith("yen") and not g[2].startswith("2026-01-15")]
    assert not [g for g in got if g[2] < "2026-01-14T02:00"]  # před 600 bary se neobchoduje


def test_claude_londyn_v_letnim_case(mod: Any) -> None:
    bars = _m5(mod, "2026-06-08T00:00", 288 * 5)
    sim = mod.Sim(bars, cost_points=0.0).run(mod.Claude(bars))
    euro = [str(bars.t[t.entry_i])[:16] for t in sim.all_trades() if t.tag == "euro_short"]
    assert "2026-06-11T08:00" in euro  # 9:00 Londýn v letním čase = 8:00 UTC


def test_claude_velikost_stop_a_pojistka(mod: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    bars = _m5(mod, "2026-01-12T00:00", 288 * 12)
    monkeypatch.setattr(mod.Claude, "SWITCH", {False: 3, True: 140})
    sim = mod.Sim(bars, cost_points=0.5).run(mod.Claude(bars))
    euro = [t for t in sim.all_trades() if t.tag == "euro_short"]
    # ploché ceny: každý papírový výsledek je záporný o náklad → po třech signálech se obchod
    # vypne. Historie 600 barů je plná 14. 1. ve 2:00 UTC, proto obchody 14., 15. a 16. 1.
    days = [str(bars.t[t.entry_i])[:10] for t in euro]
    assert days == ["2026-01-14", "2026-01-15", "2026-01-16"]
    t = euro[0]
    assert t.stop == pytest.approx(5000.0 * 1.01)
    size = mod.Claude.SIZE * 10.0 / 21.98
    assert t.units == pytest.approx(sim_equity_before(sim, t) * size / 100 / 5000.0, rel=1e-6)


def sim_equity_before(sim: Any, trade: Any) -> float:
    """Účet těsně před plněním obchodu: start mínus náklady dřívějších obchodů (ploché ceny)."""
    earlier = [t for t in sim.all_trades() if t.entry_i < trade.entry_i]
    return 10_000.0 - float(sum(t.cost for t in earlier))


# ── nahlížení do budoucnosti ─────────────────────────────────────────────────
def _random_daily(mod: Any, n: int, seed: int) -> Any:
    rng = np.random.default_rng(seed)
    c = 1000.0 * np.exp(np.cumsum(rng.normal(0.0003, 0.012, n)))
    o = np.concatenate([[c[0]], c[:-1]]) * (1 + rng.normal(0, 0.002, n))
    h = np.maximum(o, c) * (1 + np.abs(rng.normal(0, 0.004, n)))
    lo = np.minimum(o, c) * (1 - np.abs(rng.normal(0, 0.004, n)))
    g = np.cumsum(np.where(np.arange(n) % 63 == 62, 5.0, 0.0))
    return _daily(mod, list(c + g), o=list(o + g), h=list(h + g), lo=list(lo + g), g=list(g))


@pytest.mark.parametrize("name", ["grok", "gemini"])
def test_denni_strategie_nevidi_budoucnost(mod: Any, name: str) -> None:
    bars = _random_daily(mod, 700, seed=7)
    report = mod.truncation_report(name, bars, None)
    assert all(ok for _, _, ok in report) and report[-1][1] > 0


@pytest.mark.parametrize("name", ["chatgpt", "claude"])
def test_intradenni_strategie_nevidi_budoucnost(mod: Any, name: str) -> None:
    rng = np.random.default_rng(11)
    bars = _m5(mod, "2025-01-05T23:00", 288 * 45)
    n = len(bars)
    c = 5000.0 * np.exp(np.cumsum(rng.normal(0, 0.0006, n)))
    o = np.concatenate([[c[0]], c[:-1]])
    bars.o[:], bars.c[:] = o, c
    bars.h[:] = np.maximum(o, c) * (1 + np.abs(rng.normal(0, 0.0003, n)))
    bars.lo[:] = np.minimum(o, c) * (1 - np.abs(rng.normal(0, 0.0003, n)))
    report = mod.truncation_report(name, bars, None)
    assert all(ok for _, _, ok in report) and report[-1][1] > 0
    assert math.isfinite(mod.simulate(name, bars, None, fixed=True).marks[-1][1])
