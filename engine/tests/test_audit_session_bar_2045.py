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
