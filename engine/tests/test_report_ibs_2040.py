"""Zpráva o nákupu slabého závěru (#2040) — `scripts/report_ibs_2040.py`.

Jen syntetická data: skript nad obchody zmrazeného simulátoru (#2029) sčítá a kreslí, pravidla nemá.
"""

from __future__ import annotations

import datetime as dt
import importlib.util
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pytest

SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"


def _load(name: str) -> Any:
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def rep() -> Any:
    return _load("report_ibs_2040")


@pytest.fixture(scope="module")
def frozen(rep: Any) -> Any:
    return rep.load_frozen()


def _bars(frozen: Any, tail: list[tuple[float, float, float, float]], g_from: int = -1) -> Any:
    """25 plochých denních barů a za nimi `tail`; od baru `g_from` nový kontrakt (mezera 2 b)."""
    rows = [(100.0, 101.0, 99.0, 100.0)] * 25 + tail
    o, h, lo, c = (np.array(x, float) for x in zip(*rows, strict=True))
    g = np.zeros(len(rows))
    if g_from >= 0:
        g[g_from:] = 2.0
        o[g_from:], h[g_from:], lo[g_from:], c[g_from:] = (x[g_from:] + 2.0 for x in (o, h, lo, c))
    day = pd.bdate_range("2021-01-04", periods=len(rows)).to_numpy().astype("datetime64[D]")
    return frozen.Bars("ES", day.astype("datetime64[ns]"), day, o, h, lo, c, g, 1440)


WEAK = (100.0, 100.5, 98.0, 98.2)  # IBS 0,08 → nákup na dalším open
STRONG = (98.5, 100.5, 98.4, 100.3)  # IBS 0,90 → výstup na dalším open
FLAT = (100.4, 101.0, 100.0, 100.5)


def _cell(rep: Any, frozen: Any, bars: Any) -> Any:
    sim = frozen.Sim(bars, cost_points=frozen.COST_POINTS["ES"], usd_per_point=5.0)
    return rep.build_cell(sim.run(frozen.Gemini()), "ES", 1, 5.0)


def test_obchod_v_usd_a_naklad_rozdeleny_na_poplatky_a_skluz(rep: Any, frozen: Any) -> None:
    cell = _cell(rep, frozen, _bars(frozen, [WEAK, STRONG, FLAT]))
    (row,) = cell.rows
    assert (row.entry_day, row.exit_day) == (dt.date(2021, 2, 9), dt.date(2021, 2, 10))
    assert (row.entry_price, row.sessions, row.reason) == (98.5, 1, "strategie")
    assert row.gross_usd == pytest.approx((100.4 - 98.5) * 5.0)
    assert row.fee_usd == pytest.approx(1.22)  # 2 × 0,61 $
    assert row.slip_usd == pytest.approx(2 * 0.25 * 5.0)  # 1 tick na stranu
    assert row.net_usd == pytest.approx(9.5 - 3.72)
    atr = (19 * 2.0 + 2.5) / 20
    assert row.stop_usd == pytest.approx((98.5 - (98.2 - 2.5 * atr)) * 5.0)


def test_soucet_obchodu_je_konec_denni_rady(rep: Any, frozen: Any) -> None:
    weak2 = (99.0, 99.2, 97.0, 97.1)
    cell = _cell(rep, frozen, _bars(frozen, [WEAK, STRONG, FLAT, weak2, STRONG, FLAT]))
    assert len(cell.closed) == 2
    assert sum(r.net_usd for r in cell.rows) == pytest.approx(float(cell.equity[-1]))
    assert cell.daily.sum() == pytest.approx(float(cell.equity[-1]))
    stats = rep.summarize(cell)
    assert stats["gross"] - stats["fee"] - stats["slip"] == pytest.approx(stats["total"])
    assert stats["trades"] == 2 and stats["open"] == 0


def test_otevreny_obchod_na_konci_obdobi_je_ocenen_zaverem(rep: Any, frozen: Any) -> None:
    hold = (98.5, 99.0, 98.0, 98.4)  # IBS 0,4: ani výstup, ani signál
    cell = _cell(rep, frozen, _bars(frozen, [WEAK, hold]))
    (row,) = cell.rows
    assert row.exit_day is None and row.reason == "otevřený" and row.sessions == 1
    assert row.gross_usd == pytest.approx((98.4 - 98.5) * 5.0)
    assert row.net_usd == pytest.approx(float(cell.equity[-1]))
    assert cell.closed == ()
    assert rep.summarize(cell)["open"] == 1


def test_obchod_pres_roll_plati_dva_round_tripy(rep: Any, frozen: Any) -> None:
    hold = (98.5, 99.0, 98.0, 98.4)
    cell = _cell(rep, frozen, _bars(frozen, [WEAK, hold, STRONG, FLAT], g_from=27))
    (row,) = cell.rows
    assert row.fee_usd == pytest.approx(2 * 1.22)
    assert row.slip_usd == pytest.approx(2 * 2.5)
    assert row.gross_usd == pytest.approx((100.4 - 98.5) * 5.0)  # mezera rollu 2 b není zisk


def test_hodnota_kontraktu_a_drzeni(rep: Any, frozen: Any) -> None:
    cell = _cell(rep, frozen, _bars(frozen, [WEAK, STRONG, FLAT]))
    assert cell.notional[0] == pytest.approx(100.0 * 5.0)  # první den: open
    assert cell.notional[-1] == pytest.approx(100.3 * 5.0)  # jinak předchozí close
    assert cell.hold.sum() == pytest.approx((100.5 - 100.0) * 5.0)


def test_propad_a_doba_bez_noveho_maxima(rep: Any) -> None:
    days = np.arange("2021-01-01", "2021-01-08", dtype="datetime64[D]")
    equity = np.array([-5.0, 10.0, 4.0, 2.0, 9.0, 12.0, 11.0])
    low, i_high, i_low = rep.drawdown(equity)
    assert (low, i_high, i_low) == (-8.0, 1, 3)
    span, since, until = rep.longest_underwater(days, equity)
    assert (span, since, until) == (3, dt.date(2021, 1, 2), dt.date(2021, 1, 5))
    assert rep.drawdown(np.array([-3.0, -7.0, -1.0]))[0] == -7.0  # vrchol se počítá od nuly


def test_nasobky_nakladu_a_roky(rep: Any) -> None:
    rows = (
        rep.Row(dt.date(2021, 1, 4), dt.date(2021, 1, 5), 100.0, 1, 30.0, 1.22, 2.5, 50.0, "s"),
        rep.Row(dt.date(2021, 1, 6), dt.date(2021, 1, 7), 100.0, 1, -10.0, 1.22, 2.5, 50.0, "s"),
    )
    assert rep.cost_table(rows, (1, 2)) == [
        (1, pytest.approx(20.0 - 7.44)),
        (2, pytest.approx(20.0 - 14.88)),
    ]
    days = np.array(["2020-12-31", "2021-01-04", "2021-06-01"], dtype="datetime64[D]")
    assert rep.by_year(days, np.array([1.0, 2.0, 3.0])) == {2020: 1.0, 2021: 5.0}


def test_format_cisel(rep: Any) -> None:
    assert rep.fmt_usd(14262.4) == "+14 262 $"
    assert rep.fmt_usd(-2077.2) == "−2 077 $"
    assert rep.fmt_usd(-0.3) == "0 $"
    assert rep.fmt_usd(861.0, sign=False) == "861 $"
    assert rep.fmt_num(2.41, 2, sign=True) == "+2,41"
    assert rep.fmt_pct(-12.84) == "−12,8 %"
    assert rep.fmt_num(float("nan")) == "—"


def test_dilky_osy_pokryji_rozsah(rep: Any) -> None:
    ticks = rep.nice_ticks(-2077.0, 32557.0, 8)
    assert ticks[0] <= -2077.0 and ticks[-1] >= 32557.0 and 0.0 in ticks
    assert ticks == [-5000.0 + 5000.0 * k for k in range(9)]
    assert rep.nice_ticks(3.0, 3.0)[0] <= 3.0


def test_cara_si_necha_extremy_sloupce(rep: Any) -> None:
    xs = np.array([0.0, 0.05, 0.1, 0.15, 10.0])
    ys = np.array([5.0, 9.0, 1.0, 4.0, 7.0])
    assert rep.polyline(xs, ys) == "0.0,5.0 0.1,9.0 0.1,1.0 0.1,4.0 10.0,7.0"


def test_obdobi_za_sebou_a_grafy_jsou_platne_svg(rep: Any, frozen: Any) -> None:
    first = _cell(rep, frozen, _bars(frozen, [WEAK, STRONG, FLAT]))
    second = _cell(rep, frozen, _bars(frozen, [WEAK, STRONG, FLAT, WEAK, STRONG, FLAT]))
    shifted = rep.Cell(
        "ES",
        2,
        second.days + np.timedelta64(365, "D"),
        second.equity,
        second.notional,
        second.hold,
        second.rows,
    )
    es = rep.chain(first, shifted)
    assert es.usd[-1] == pytest.approx(float(first.equity[-1] + second.equity[-1]))
    assert es.split == shifted.days[0]
    assert es.pct[-1] == pytest.approx(
        float((first.daily / first.notional).sum() + (second.daily / second.notional).sum()) * 100
    )
    nq = rep.Chain("NQ", es.days, es.usd * 2, es.pct * 2, es.hold_pct, es.split)
    chains = {"ES": es, "NQ": nq}
    for draw, words in (
        (rep.chart_usd, ("MES", "MNQ", "období 2")),
        (rep.chart_pct, ("pravidlo", "držení", "MNQ")),
    ):
        svg = draw(chains)
        root = ET.fromstring(svg)
        assert root.tag.endswith("svg") and "nan" not in svg.lower()
        assert all(w in svg for w in words)
        assert len(root.findall("{http://www.w3.org/2000/svg}polyline")) >= 2


def test_graf_po_letech(rep: Any) -> None:
    days = np.array(
        [f"{y}-06-01" for y in range(2018, 2023)] + ["2022-06-02"], dtype="datetime64[D]"
    )
    pct = np.cumsum(np.array([3.0, -4.0, 10.0, 1.0, -2.0, 0.5]))
    es = rep.Chain("ES", days, pct * 10, pct, pct, np.datetime64("2020-06-01"))
    nq = rep.Chain("NQ", days, pct * 20, -pct, pct, np.datetime64("2020-06-01"))
    svg = rep.chart_years({"ES": es, "NQ": nq})
    root = ET.fromstring(svg)
    bars = root.findall("{http://www.w3.org/2000/svg}path")
    assert len(bars) == 2 * 5 and "nan" not in svg.lower() and "2020" in svg


def test_stop_a_tabulky_zpravy(rep: Any, frozen: Any) -> None:
    crash = (98.5, 98.6, 90.0, 95.0)  # seance vstupu spadne pod stop → výstup na stopu; IBS 0,58
    stopped = _cell(rep, frozen, _bars(frozen, [WEAK, crash, FLAT]))
    (row,) = stopped.rows
    atr = (19 * 2.0 + 2.5) / 20
    assert row.reason == "stop" and row.sessions == 0
    assert row.gross_usd == pytest.approx(-row.stop_usd) == pytest.approx(-(0.3 + 2.5 * atr) * 5.0)
    stats = rep.summarize(stopped)
    assert (stats["stopped"], stats["trades"], stats["in_market"]) == (1, 1, 0.0)
    assert stats["stop_median"] == pytest.approx(row.stop_usd) == stats["stop_max"]
    assert stats["worst"] == pytest.approx(row.net_usd) and stats["max_dd"] == pytest.approx(
        row.net_usd
    )
    hold = (98.5, 99.0, 98.0, 98.4)
    opened = _cell(rep, frozen, _bars(frozen, [WEAK, hold]))
    two = _cell(rep, frozen, _bars(frozen, [WEAK, STRONG, FLAT, WEAK, STRONG, FLAT]))
    assert rep.summarize(two)["in_market"] == pytest.approx(2 / 31)
    cells = {("ES", 1): opened, ("NQ", 1): two, ("ES", 2): stopped, ("NQ", 2): two}
    lines = rep.report(cells)
    assert sum(line.startswith("### ") for line in lines) == 5
    text = "\n".join(lines)
    assert "0 + 1 otevřený" in text and "| 1 z 1 |" in text and "| 0 z 2 |" in text
    assert "Vzdálenost stopu: medián / nejvíc" in text and "| 2021 |" in text
