"""Stavby baru seance v auditu pro denní setupy (#2045, ADR-0064) na syntetických minutách."""

from __future__ import annotations

import datetime as dt
import importlib.util
import sys
from pathlib import Path
from typing import Any

import pandas as pd
import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "audit_session_bar_2045.py"


def _load() -> Any:
    spec = importlib.util.spec_from_file_location("audit_session_bar_2045", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def mod() -> Any:
    return _load()


def _minutes(day: dt.date, rows: list[tuple[int, float, float, float, float]]) -> pd.DataFrame:
    """Minuty seance `day`: (minuta od 18:00 ET, open, high, low, close)."""
    return pd.DataFrame(
        [{"d": day, "k": k, "open": o, "high": h, "low": lo, "close": c} for k, o, h, lo, c in rows]
    )


def test_settle_minute_radna_a_zkracena_seance(mod: Any) -> None:
    assert mod.settle_minute(dt.date(2026, 11, 25)) == 1320  # 16:00 ET
    assert mod.settle_minute(dt.date(2026, 11, 27)) == 1140  # den po Díkůvzdání, 13:00 ET
    assert mod.settle_minute(dt.date(2026, 7, 15)) == 1320  # letní čas nic nemění


def test_tri_stavby_se_lisi_jen_hodinou_po_settle(mod: Any) -> None:
    day = dt.date(2026, 11, 25)
    df = _minutes(
        day,
        [
            (0, 100.0, 101.0, 99.0, 100.5),
            (700, 100.5, 104.0, 100.0, 103.0),
            (1319, 103.0, 103.5, 102.0, 102.5),  # poslední minuta před settle
            (1320, 102.5, 106.0, 102.0, 105.0),  # hodina po settle: nové maximum
            (1379, 105.0, 105.5, 97.0, 98.0),  # a nové minimum, závěr v 17:00 ET
        ],
    )
    b = mod.session_bars(df).loc[day]
    assert (b.o, b.k_first, b.k_last, b.ks, b.k_last_pre) == (100.0, 0, 1379, 1320, 1319)
    assert (b.h_settle, b.lo_settle, b.c_settle) == (104.0, 99.0, 102.5)
    assert (b.h_hybrid, b.lo_hybrid, b.c_hybrid) == (106.0, 97.0, 102.5)
    assert (b.h_globex, b.lo_globex, b.c_globex) == (106.0, 97.0, 98.0)
    bars = mod.session_bars(df)
    assert mod.ibs(bars, "settle").loc[day] == pytest.approx(3.5 / 5.0)
    assert mod.ibs(bars, "hybrid").loc[day] == pytest.approx(5.5 / 9.0)
    assert mod.ibs(bars, "globex").loc[day] == pytest.approx(1.0 / 9.0)


def test_zkracena_seance_konci_zaver_pred_13_et(mod: Any) -> None:
    day = dt.date(2026, 11, 27)
    df = _minutes(
        day,
        [
            (0, 50.0, 51.0, 49.0, 50.0),
            (1139, 50.0, 50.5, 49.5, 50.25),  # 12:59 ET
            (1154, 50.25, 52.0, 50.0, 51.5),  # 13:14 ET, po settle
        ],
    )
    b = mod.session_bars(df).loc[day]
    assert (b.ks, b.k_last_pre, b.c_settle, b.c_hybrid) == (1140, 1139, 50.25, 50.25)
    assert (b.h_settle, b.h_hybrid, b.c_globex) == (51.0, 52.0, 51.5)


def test_seance_bez_minuty_pred_settle_a_bez_rozpeti(mod: Any) -> None:
    late, flat = dt.date(2026, 11, 24), dt.date(2026, 11, 25)
    df = pd.concat(
        [
            _minutes(late, [(1330, 10.0, 11.0, 9.0, 10.5)]),  # jen minuta po settle
            _minutes(flat, [(0, 20.0, 20.0, 20.0, 20.0), (5, 20.0, 20.0, 20.0, 20.0)]),
        ],
        ignore_index=True,
    )
    bars = mod.session_bars(df)
    assert pd.isna(bars.loc[late, "c_settle"])
    assert pd.isna(bars.loc[late, "k_last_pre"])
    assert pd.isna(mod.ibs(bars, "settle").loc[flat])  # bar bez rozpětí nemá IBS


def test_svatecni_seance_patri_k_dalsimu_obchodnimu_dni_podle_rezimu(mod: Any) -> None:
    labor_day, friday_holiday = dt.date(2026, 9, 7), dt.date(2026, 7, 3)
    assert mod.bar_day(dt.date(2026, 9, 8), "zadna") == dt.date(2026, 9, 8)
    assert mod.bar_day(labor_day, "zadna") is None
    assert mod.bar_day(labor_day, "vsechny") == dt.date(2026, 9, 8)
    assert mod.bar_day(labor_day, "bez_vikendu") == dt.date(2026, 9, 8)
    assert mod.bar_day(friday_holiday, "vsechny") == dt.date(2026, 7, 6)
    assert mod.bar_day(friday_holiday, "bez_vikendu") is None  # mezi svátkem a pondělím je víkend


def test_bar_po_svatku_zacina_openem_svatecni_seance(mod: Any) -> None:
    holiday, day = dt.date(2026, 9, 7), dt.date(2026, 9, 8)
    df = pd.concat(
        [
            _minutes(holiday, [(0, 90.0, 95.0, 80.0, 94.0), (1139, 94.0, 96.0, 93.0, 95.0)]),
            _minutes(
                day,
                [
                    (0, 100.0, 101.0, 99.0, 100.5),
                    (1319, 100.5, 102.0, 100.0, 101.0),
                    (1379, 101.0, 101.5, 100.5, 101.25),
                ],
            ),
        ],
        ignore_index=True,
    )
    own = mod.session_bars(df).loc[day]
    assert (own.o, own.h_hybrid, own.lo_hybrid, own.c_hybrid, own.merged) == (
        100.0,
        102.0,
        99.0,
        101.0,
        False,
    )
    merged = mod.session_bars(df, "vsechny").loc[day]
    assert (merged.o, merged.h_hybrid, merged.lo_hybrid, merged.c_hybrid, merged.merged) == (
        90.0,
        102.0,
        80.0,
        101.0,
        True,
    )
    assert (merged.h_settle, merged.lo_settle) == (102.0, 80.0)  # svátek leží celý před settle
    assert (merged.k_first, merged.k_last, merged.k_last_pre) == (0, 1379, 1319)  # vlastní seance
    assert holiday not in mod.session_bars(df, "vsechny").index


def test_uplna_seance_podle_rozvrhu(mod: Any) -> None:
    normal, early = dt.date(2026, 11, 25), dt.date(2026, 11, 27)
    rows = [(0, 10.0, 11.0, 9.0, 10.0), (1139, 10.0, 11.0, 9.0, 10.5)]
    df = pd.concat(
        [
            _minutes(normal, [*rows, (1379, 10.5, 11.0, 10.0, 10.5)]),
            _minutes(early, [*rows, (1154, 10.5, 11.0, 10.0, 10.5)]),  # konec ve 13:14 ET
        ],
        ignore_index=True,
    )
    bars = mod.session_bars(df)
    assert list(mod.is_complete(bars)) == [True, True]
    cut = mod.session_bars(df[df["k"] < 1154])
    assert list(mod.is_complete(cut)) == [False, False]


def test_shoda_s_denni_radou(mod: Any) -> None:
    day = dt.date(2026, 11, 25)
    df = _minutes(day, [(0, 100.0, 110.0, 100.0, 101.0), (1319, 101.0, 102.0, 100.5, 101.0)])
    bars = mod.session_bars(df)
    daily = pd.DataFrame(
        {"o_y": [100.0], "h_y": [110.0], "lo_y": [100.0], "c_y": [105.0]}, index=[day]
    )
    a = mod.agreement(bars, daily, "hybrid")
    assert (a["sessions"], a["open_tick"], a["high_tick"], a["low_tick"]) == (1.0, 1.0, 1.0, 1.0)
    assert a["close_tick"] == 0.0  # závěr 101 proti 105
    assert (a["signals_daily"], a["signals_bar"], a["signals_both"]) == (0.0, 1.0, 0.0)
    assert (a["low_state"], a["ibs_far"]) == (0.0, 1.0)  # IBS 0,1 proti 0,5


def test_audit_necte_za_koncem_zmerenych_dat(mod: Any) -> None:
    assert mod.parse_args(["--daily-dir", "x"]).to == dt.date(2026, 11, 25)
    with pytest.raises(SystemExit, match="za koncem změřených dat"):
        mod.parse_args(["--daily-dir", "x", "--to", "2026-11-26"])
