"""Audit positioningu k rozhodnutí denního setupu (#2046) na syntetických particích."""

from __future__ import annotations

import datetime as dt
import importlib.util
import sys
from pathlib import Path
from typing import Any

import pandas as pd
import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "audit_positioning_v2_2046.py"
UTC = dt.UTC
DAY = dt.date(2026, 11, 24)  # úterý, zimní čas: settle 21:00 UTC, konec seance 22:00 UTC
NEXT = "20261125"


def _load() -> Any:
    spec = importlib.util.spec_from_file_location("audit_positioning_v2_2046", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def mod() -> Any:
    return _load()


def _ts(hour: int, minute: int) -> dt.datetime:
    return dt.datetime(DAY.year, DAY.month, DAY.day, hour, minute, tzinfo=UTC)


def _write(path: Path, rows: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(rows).to_parquet(path)


def _level(ts: dt.datetime, flip: float | None, put: float, gex: float) -> dict[str, Any]:
    return {
        "ts_min": ts,
        "flip": flip,
        "call_wall": 7300.0,
        "put_wall": put,
        "centroid": 7200.0,
        "total_gex": gex,
    }


def _store(tmp_path: Path) -> Path:
    derived = tmp_path / "derived"
    sym = derived / "ES"
    _write(
        sym / "bars" / f"{DAY}.parquet",
        [
            {"ts_min": _ts(20, 58), "close": 7190.0},
            {"ts_min": _ts(20, 59), "close": 7200.0},  # poslední minuta před settle
            {"ts_min": _ts(21, 0), "close": 7150.0},  # už po settle
        ],
    )
    _write(
        sym / NEXT / "levels" / f"{DAY}.parquet",
        [
            _level(_ts(20, 50), 7180.0, 7100.0, 500.0),
            _level(_ts(20, 59), 7210.0, 7110.0, 400.0),  # dostupný k settle (ts ≤ T − 1 min)
            _level(_ts(21, 0), 7000.0, 7120.0, 300.0),  # vzniká až po settle
            _level(_ts(21, 59), None, 7130.0, -50.0),  # dostupný ke konci seance, bez flipu
        ],
    )
    _write(  # řetěz téže seance: put wall známá při US openu (14:30 UTC)
        sym / "20261124" / "levels" / f"{DAY}.parquet",
        [
            _level(_ts(14, 29), 7150.0, 7205.0, 100.0),
            _level(_ts(14, 30), 7150.0, 7000.0, 100.0),  # vzniká až po openu
        ],
    )
    _write(
        sym / "features" / f"{DAY}.parquet",
        [
            {"ts": _ts(21, 30), "expiry": "20261124", "max_pain": 1.0},  # jiný řetěz
            {"ts": _ts(21, 40), "expiry": NEXT, "max_pain": 7250.0},
        ],
    )
    return derived


def test_okamzik_rozhodnuti_a_dalsi_seance(mod: Any) -> None:
    assert mod.decision_ts(DAY, "settle") == _ts(21, 0)
    assert mod.decision_ts(DAY, "konec") == _ts(22, 0)
    early = dt.date(2026, 11, 27)  # zkrácená seance: settle 13:00 ET, Globex do 13:15 ET
    assert mod.decision_ts(early, "settle") == dt.datetime(2026, 11, 27, 18, 0, tzinfo=UTC)
    assert mod.decision_ts(early, "konec") == dt.datetime(2026, 11, 27, 18, 15, tzinfo=UTC)
    assert mod.next_trading_session(dt.date(2026, 11, 20)) == dt.date(2026, 11, 23)  # přes víkend
    assert mod.next_trading_session(dt.date(2026, 11, 25)) == dt.date(2026, 11, 27)  # Díkůvzdání
    assert mod.next_trading_session(dt.date(2026, 11, 27)) == dt.date(2026, 11, 30)


def test_snimek_cte_jen_radek_dostupny_pred_rozhodnutim(mod: Any, tmp_path: Path) -> None:
    derived = _store(tmp_path)
    at_settle = mod.snapshot(derived, "ES", DAY, "settle")
    assert (at_settle.reason, at_settle.next_expiry, at_settle.close) == ("", NEXT, 7200.0)
    assert (at_settle.flip, at_settle.put_wall, at_settle.age_min) == (7210.0, 7110.0, 0.0)
    assert at_settle.max_pain is None  # log features má k settle jen expirující řetěz
    assert at_settle.day_put_wall == 7205.0  # řádek 14:29, ne 14:30
    at_end = mod.snapshot(derived, "ES", DAY, "konec")
    assert (at_end.flip, at_end.put_wall, at_end.total_gex, at_end.age_min) == (
        None,
        7130.0,
        -50.0,
        0.0,
    )
    assert (at_end.max_pain, at_end.max_pain_age_min) == (7250.0, 19.0)


def test_podminky_kandidatu(mod: Any, tmp_path: Path) -> None:
    derived = _store(tmp_path)
    at_settle = mod.conditions(mod.snapshot(derived, "ES", DAY, "settle"))
    assert at_settle == {
        "gamma_rezim_kladny": False,  # závěr 7200 pod flipem 7210
        "zaver_nad_put_wall_dalsi_seance": True,
        "zaver_nad_put_wall_dne": False,  # 7200 pod put wall dne 7205
        "max_pain_nad_cenou": None,
        "dva_ze_tri": None,  # bez max pain se nehlasuje
    }
    at_end = mod.conditions(mod.snapshot(derived, "ES", DAY, "konec"))
    assert at_end == {
        "gamma_rezim_kladny": False,  # bez flipu rozhoduje znaménko total GEX (−50)
        "zaver_nad_put_wall_dalsi_seance": True,
        "zaver_nad_put_wall_dne": False,
        "max_pain_nad_cenou": True,
        "dva_ze_tri": False,  # jen jeden hlas ze tří
    }


def test_chybejici_retez_ma_duvod(mod: Any, tmp_path: Path) -> None:
    derived = _store(tmp_path)
    prev = dt.date(2026, 11, 23)  # další seance je 24. 11., její řetěz nemá partici dne 23. 11.
    snap = mod.snapshot(derived, "ES", prev, "settle")
    assert snap.reason == "řetěz bez partice dne"
    assert snap.close is None and snap.flip is None
    assert set(mod.conditions(snap).values()) == {None}
    far = dt.date(2026, 11, 25)  # další seance 27. 11., složka řetězu neexistuje
    assert mod.snapshot(derived, "ES", far, "konec").reason == "řetěz další seance se nesleduje"
    roll = dt.date(2026, 12, 14)  # týden kvartální expirace 18. 12. 2026
    assert mod.snapshot(derived, "ES", roll, "settle").reason.endswith("(týden rollu)")
    assert mod.in_roll_week(dt.date(2026, 12, 10)) and not mod.in_roll_week(dt.date(2026, 12, 9))


def test_sber_a_posledni_dokoncena_seance(mod: Any, tmp_path: Path) -> None:
    derived = _store(tmp_path)
    df = mod.collect(derived, "ES", DAY, DAY)
    assert list(df["moment"]) == ["settle", "konec"]
    assert list(df["reason"]) == ["", ""]
    before_end = dt.datetime(2026, 11, 24, 21, 59, tzinfo=UTC)
    assert mod.last_finished_session(before_end) == dt.date(2026, 11, 23)
    assert mod.last_finished_session(_ts(22, 0)) == DAY
    sunday = dt.datetime(2026, 11, 29, 12, 0, tzinfo=UTC)
    assert mod.last_finished_session(sunday) == dt.date(2026, 11, 27)
