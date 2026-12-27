"""Měření vstupů pravidel v2 denního setupu (#2058) na syntetických particích."""

from __future__ import annotations

import datetime as dt
import importlib.util
import sys
from pathlib import Path
from typing import Any

import pandas as pd
import pytest

SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"
UTC = dt.UTC
DAY = dt.date(2026, 11, 24)  # úterý, zimní čas: konec obchodování 22:00 UTC
NEXT = "20261125"


def _load(name: str) -> Any:
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def mod() -> Any:
    _load("audit_positioning_v2_2046")  # skript měření ho importuje jako sousední modul
    return _load("measure_v2_inputs_2058")


@pytest.fixture(autouse=True)
def _fresh_cache(mod: Any) -> None:
    mod.audit._read.cache_clear()  # čtení partic se pamatuje podle cesty


def _ts(hour: int, minute: int, day: dt.date = DAY) -> dt.datetime:
    return dt.datetime(day.year, day.month, day.day, hour, minute, tzinfo=UTC)


def _write(path: Path, rows: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(rows).to_parquet(path)


def _level(ts: dt.datetime, put: float | None, gex: float = 100.0) -> dict[str, Any]:
    return {"ts_min": ts, "flip": 7150.0, "call_wall": 7300.0, "put_wall": put, "total_gex": gex}


def test_trida_posledniho_zapisu_archivu_proti_konci_obchodovani(mod: Any) -> None:
    end = _ts(22, 0)
    assert mod.write_class(None, end) == mod.WRITE_UNKNOWN
    assert mod.write_class(_ts(22, 0), end) == mod.WRITE_BEFORE_END
    assert mod.write_class(_ts(22, 15), end) == mod.WRITE_BEFORE_DECISION
    assert mod.write_class(_ts(22, 16), end) == mod.WRITE_BEFORE_ENTRY
    assert mod.write_class(_ts(23, 0), end) == mod.WRITE_BEFORE_ENTRY
    assert mod.write_class(_ts(23, 1), end) == mod.WRITE_AFTER_ENTRY


def test_cas_zapisu_archivu_je_pozdejsi_z_ibkr_a_tasty(mod: Any, tmp_path: Path) -> None:
    export = tmp_path / "oi_times.txt"
    export.write_text(
        " symbol |  expiry  |    date    |  n  |       ibkr_ts       |      tasty_ts       |  oi\n"
        "--------+----------+------------+-----+---------------------+---------------------+----\n"
        " ES     | 20261125 | 2026-11-24 |  91 | 2026-11-24 14:00:05 | 2026-11-24 23:40:00 | 17\n"
        " ES     | 20261127 | 2026-11-24 |  80 | 2026-11-24 14:00:05 |                     | 12\n"
        " NQ     | 20261125 | 2026-11-24 |  56 |                     |                     |  9\n"
        "(3 rows)\n",
        encoding="utf-8",
    )
    times = mod.read_oi_times(export)
    assert times[("ES", NEXT, DAY)] == dt.datetime(2026, 11, 24, 23, 40, tzinfo=UTC)
    assert times[("ES", "20261127", DAY)] == dt.datetime(2026, 11, 24, 14, 0, 5, tzinfo=UTC)
    assert times[("NQ", NEXT, DAY)] is None  # klíč v archivu je, čas zápisu neznámý
    assert len(times) == 3


def test_max_pain_v_logu_cte_jen_radek_sveho_retezu_pred_koncem(mod: Any, tmp_path: Path) -> None:
    derived = tmp_path / "derived"
    path = derived / "ES" / "features" / f"{DAY}.parquet"
    last_ts = _ts(21, 59)
    assert mod.log_max_pain_state(derived, "ES", str(DAY), NEXT, last_ts) == (
        "bez partice logu",
        None,
    )
    _write(
        path,
        [
            {"ts": _ts(21, 40), "expiry": NEXT, "max_pain": 7250.0},
            {"ts": _ts(21, 58), "expiry": "20261124", "max_pain": 1.0},  # jiný řetěz
            {"ts": _ts(22, 0), "expiry": NEXT, "max_pain": 9999.0},  # vzniká až po konci
        ],
    )
    mod.audit._read.cache_clear()
    # jediný vlastní řádek před koncem je z 21:40, tedy 19 minut starý
    reason, age = mod.log_max_pain_state(derived, "ES", str(DAY), NEXT, last_ts)
    assert (reason, age) == ("řádek starší než 15 minut", 19.0)
    assert mod.log_max_pain_state(derived, "ES", str(DAY), "20261130", last_ts) == (
        "žádný řádek řetězu před koncem",
        None,
    )
    _write(
        path,
        [
            {"ts": _ts(21, 50), "expiry": NEXT, "max_pain": 7250.0},
            {"ts": _ts(21, 57), "expiry": NEXT, "max_pain": None},
        ],
    )
    mod.audit._read.cache_clear()
    assert mod.log_max_pain_state(derived, "ES", str(DAY), NEXT, last_ts) == (
        "řádek bez max pain",
        2.0,
    )
    assert mod.log_max_pain_state(derived, "ES", str(DAY), NEXT, _ts(21, 56)) == ("", 6.0)


def test_put_wall_z_konce_predchoziho_dne_cte_patek_pro_pondeli(mod: Any, tmp_path: Path) -> None:
    derived = tmp_path / "derived"
    monday, friday = dt.date(2026, 11, 23), dt.date(2026, 11, 20)
    assert mod.previous_trading_session(monday) == friday  # přes sobotu a neděli
    assert mod.previous_trading_session(dt.date(2026, 11, 27)) == dt.date(2026, 11, 25)  # svátek
    assert mod.day_put_wall_previous_end(derived, "ES", monday) == (None, "bez partice dne")
    _write(
        derived / "ES" / "20261123" / "levels" / f"{friday}.parquet",
        [
            _level(_ts(21, 50, friday), 7100.0),
            _level(_ts(21, 59, friday), 7110.0),  # poslední řádek před koncem pátku
            _level(_ts(22, 0, friday), 7000.0),  # vzniká až po konci obchodování
        ],
    )
    mod.audit._read.cache_clear()
    assert mod.day_put_wall_previous_end(derived, "ES", monday) == (7110.0, "")


def test_put_wall_z_konce_predchoziho_dne_bez_platneho_radku(mod: Any, tmp_path: Path) -> None:
    derived = tmp_path / "derived"
    previous = dt.date(2026, 11, 23)
    path = derived / "ES" / "20261124" / "levels" / f"{previous}.parquet"
    _write(path, [_level(_ts(21, 30, previous), 7100.0)])
    assert mod.day_put_wall_previous_end(derived, "ES", DAY) == (None, "řádek starší než 15 minut")
    _write(path, [_level(_ts(21, 59, previous), 7100.0, gex=0.0)])
    mod.audit._read.cache_clear()
    assert mod.day_put_wall_previous_end(derived, "ES", DAY) == (
        None,
        "prázdný profil (total GEX 0)",
    )
    _write(path, [_level(_ts(21, 59, previous), None)])
    mod.audit._read.cache_clear()
    assert mod.day_put_wall_previous_end(derived, "ES", DAY) == (None, "řádek bez put wall")


def test_zaver_na_zdi_neni_nad_zdi(mod: Any) -> None:
    assert mod.wall_vote(7200.25, 7200.0) == "nechá"
    assert mod.wall_vote(7200.0, 7200.0) == "vynechá"  # ostrá nerovnost
    assert mod.wall_vote(7199.75, 7200.0) == "vynechá"
    assert mod.wall_vote(None, 7200.0) == "bez dat"
    assert mod.wall_vote(7200.0, None) == "bez dat"


def _weak_day(derived: Path, day: dt.date) -> None:
    """Bar dne se závěrem u minima (IBS < 0,2): minuty 15:00 a 20:59 UTC."""
    _write(
        derived / "ES" / "bars" / f"{day}.parquet",
        [
            {
                "ts_min": _ts(15, 0, day),
                "open": 7300.0,
                "high": 7300.0,
                "low": 7250.0,
                "close": 7260.0,
            },
            {
                "ts_min": _ts(20, 59, day),
                "open": 7210.0,
                "high": 7215.0,
                "low": 7200.0,
                "close": 7205.0,
            },
        ],
    )


def test_stav_podminky_a_slaby_zaver_se_po_25_11_nepocita(
    mod: Any, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    derived = tmp_path / "derived"
    after = dt.date(2026, 12, 1)  # po konci změřených dat #2029
    _weak_day(derived, DAY)
    _weak_day(derived, after)
    mod.measure(derived, "ES", DAY, DAY, None)
    measured = capsys.readouterr().out
    assert "slabých závěrů: 1" in measured
    assert "dnů do 25. 11. se závěrem: 1" in measured
    mod.audit._read.cache_clear()
    mod.measure(derived, "ES", after, after, None)
    later = capsys.readouterr().out
    assert "obchodních dnů 1" in later
    assert "slabých závěrů" not in later  # žádný čítač slabého závěru ani stavu podmínky
    assert "se závěrem" not in later and "nechá" not in later and "vynechá" not in later
