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


@pytest.fixture(autouse=True)
def _fresh_cache(mod: Any) -> None:
    mod._read.cache_clear()  # čtení partic se pamatuje podle cesty; testy píší vlastní soubory


def _ts(hour: int, minute: int, day: dt.date = DAY) -> dt.datetime:
    return dt.datetime(day.year, day.month, day.day, hour, minute, tzinfo=UTC)


def _write(path: Path, rows: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(rows).to_parquet(path)


def _bar(ts: dt.datetime, high: float, low: float, close: float) -> dict[str, Any]:
    return {"ts_min": ts, "open": close, "high": high, "low": low, "close": close}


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
            _bar(_ts(14, 29), 7262.0, 7255.0, 7260.0),  # poslední minuta před US openem
            _bar(_ts(20, 58), 7300.0, 7180.0, 7190.0),
            _bar(_ts(20, 59), 7201.0, 7190.0, 7200.0),  # poslední minuta před settle
            _bar(_ts(21, 0), 7200.0, 7140.0, 7150.0),  # hodina po settle patří do baru
            _bar(_ts(22, 30), 9000.0, 1.0, 5000.0),  # po konci obchodování do baru nepatří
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
    _write(  # řetěz téhož dne: put wall známá při US openu (14:30 UTC)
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
            {"ts": _ts(21, 50), "expiry": NEXT, "max_pain": 7250.0},
        ],
    )
    return derived


def test_okamzik_rozhodnuti_v_zime_v_lete_a_ve_zkracene_seanci(mod: Any) -> None:
    assert mod.decision_ts(DAY, "settle") == _ts(21, 0)
    assert mod.decision_ts(DAY, "konec") == _ts(22, 0)
    summer = dt.date(2026, 7, 21)  # letní čas: settle 20:00 UTC, konec 21:00 UTC
    assert mod.decision_ts(summer, "settle") == _ts(20, 0, summer)
    assert mod.decision_ts(summer, "konec") == _ts(21, 0, summer)
    early = dt.date(2026, 11, 27)  # zkrácená seance: settle 13:00 ET, Globex do 13:15 ET
    assert mod.decision_ts(early, "settle") == _ts(18, 0, early)
    assert mod.decision_ts(early, "konec") == _ts(18, 15, early)


def test_dalsi_obchodni_den_zacatek_baru_a_tyden_rollu(mod: Any) -> None:
    assert mod.next_trading_session(dt.date(2026, 11, 20)) == dt.date(2026, 11, 23)  # přes víkend
    assert mod.next_trading_session(dt.date(2026, 11, 25)) == dt.date(2026, 11, 27)  # Díkůvzdání
    # běžný den začíná v 18:00 ET předchozího dne (23:00 UTC v zimě)
    assert mod.bar_start(DAY) == _ts(23, 0, dt.date(2026, 11, 23))
    # den po svátku v pondělí (Labor Day 7. 9.) začíná sváteční seancí v neděli 22:00 UTC
    assert mod.bar_start(dt.date(2026, 9, 8)) == _ts(22, 0, dt.date(2026, 9, 6))
    # pondělí po svátku v pátek (3. 7.) začíná až nedělní seancí
    assert mod.bar_start(dt.date(2026, 7, 6)) == _ts(22, 0, dt.date(2026, 7, 5))
    assert not mod.in_roll_week(dt.date(2026, 12, 9))
    assert mod.in_roll_week(dt.date(2026, 12, 10)) and mod.in_roll_week(dt.date(2026, 12, 18))
    assert not mod.in_roll_week(dt.date(2026, 12, 21))


def test_snimek_cte_jen_radek_dostupny_pred_rozhodnutim(mod: Any, tmp_path: Path) -> None:
    derived = _store(tmp_path)
    at_settle = mod.snapshot(derived, "ES", DAY, "settle")
    assert (at_settle.reason, at_settle.next_expiry, at_settle.close) == ("", NEXT, 7200.0)
    assert (at_settle.flip, at_settle.put_wall, at_settle.age_min) == (7210.0, 7110.0, 0.0)
    assert at_settle.max_pain_log is None  # log features má k settle jen expirující řetěz
    assert at_settle.day_put_wall == 7205.0  # řádek 14:29, ne 14:30
    assert at_settle.day_put_wall_gap == pytest.approx((7260.0 - 7205.0) / 7260.0 * 100)
    at_end = mod.snapshot(derived, "ES", DAY, "konec")
    assert (at_end.flip, at_end.put_wall, at_end.total_gex, at_end.age_min) == (
        None,
        7130.0,
        -50.0,
        0.0,
    )
    assert (at_end.max_pain_log, at_end.max_pain_log_age_min) == (7250.0, 9.0)


def test_slaby_zaver_jen_do_konce_zmerenych_dat(mod: Any, tmp_path: Path) -> None:
    derived = _store(tmp_path)
    # bar: maximum 7300, minimum 7140 (i z hodiny po settle), závěr 7200 → IBS 0,375
    assert mod.daily_bar(derived, "ES", DAY) == (7200.0, False)
    later = dt.date(2026, 11, 27)  # po 25. 11. 2026 se stav nepočítá
    _write(
        derived / "ES" / "bars" / f"{later}.parquet",
        [_bar(_ts(15, 0, later), 110.0, 100.0, 101.0)],
    )
    assert mod.daily_bar(derived, "ES", later) == (101.0, None)
    assert mod.daily_bar(derived, "ES", dt.date(2026, 11, 23)) == (None, None)  # bez barů
    weak = dt.date(2026, 11, 20)
    _write(
        derived / "ES" / "bars" / f"{weak}.parquet",
        [_bar(_ts(15, 0, weak), 110.0, 100.0, 109.0), _bar(_ts(20, 59, weak), 102.0, 100.0, 101.0)],
    )
    assert mod.daily_bar(derived, "ES", weak) == (101.0, True)  # IBS 0,1


def test_podminky_kandidatu(mod: Any, tmp_path: Path) -> None:
    derived = _store(tmp_path)
    at_settle = mod.conditions(mod.snapshot(derived, "ES", DAY, "settle"))
    assert at_settle == {
        "gamma_rezim_kladny": False,  # závěr 7200 pod flipem 7210
        "zaver_nad_put_wall_dne": False,  # 7200 pod put wall dne 7205
        "max_pain_nad_cenou": None,
        "zaver_nad_put_wall_dalsi_seance": True,
        "max_pain_log_nad_cenou": None,
        "dva_ze_tri": None,  # bez max pain se nehlasuje
    }
    at_end = mod.conditions(mod.snapshot(derived, "ES", DAY, "konec"))
    assert at_end["gamma_rezim_kladny"] is False  # bez flipu rozhoduje znaménko total GEX (−50)
    assert (at_end["max_pain_nad_cenou"], at_end["max_pain_log_nad_cenou"]) == (True, True)
    assert at_end["dva_ze_tri"] is False  # jen jeden hlas ze tří
    snap = mod.snapshot(derived, "ES", DAY, "konec")
    above = mod.replace(snap, close=7100.0, flip=7000.0, day_put_wall=7050.0)
    assert mod.conditions(above) == {
        "gamma_rezim_kladny": True,
        "zaver_nad_put_wall_dne": True,
        "max_pain_nad_cenou": True,
        "zaver_nad_put_wall_dalsi_seance": False,  # 7100 pod put wall dalšího dne 7130
        "max_pain_log_nad_cenou": True,
        "dva_ze_tri": True,
    }
    assert set(mod.conditions(mod.replace(snap, close=None)).values()) == {None}


def test_neplatny_radek_ma_duvod(mod: Any, tmp_path: Path) -> None:
    derived = _store(tmp_path)
    prev = dt.date(2026, 11, 23)  # další den je 24. 11., jeho řetěz nemá partici dne 23. 11.
    snap = mod.snapshot(derived, "ES", prev, "settle")
    assert snap.reason == "bez partice dne"
    assert (snap.close, snap.flip, snap.day_put_wall_reason) == (None, None, "bez partice dne")
    far = dt.date(2026, 11, 25)  # další den 27. 11., složka řetězu neexistuje
    assert mod.snapshot(derived, "ES", far, "konec").reason == "řetěz dalšího dne se nesleduje"
    roll = dt.date(2026, 12, 14)  # týden kvartální expirace 18. 12. 2026
    assert mod.snapshot(derived, "ES", roll, "settle").reason.endswith("(týden rollu)")
    levels = pd.DataFrame(
        [_level(_ts(20, 0), 7000.0, 6900.0, 10.0), _level(_ts(20, 30), 7000.0, 6900.0, 0.0)]
    )
    assert mod.last_valid_row(None, _ts(21, 0))[2] == "bez partice dne"
    assert mod.last_valid_row(levels, _ts(19, 0))[2] == "žádný řádek před rozhodnutím"
    row, age, reason = mod.last_valid_row(levels, _ts(20, 20))
    assert (row is None, age, reason) == (True, 20.0, "řádek starší než 15 minut")
    assert mod.last_valid_row(levels, _ts(20, 40))[2] == "prázdný profil (total GEX 0)"
    row, age, reason = mod.last_valid_row(levels, _ts(20, 10))
    assert (row["put_wall"], age, reason) == (6900.0, 10.0, "")


def test_stejny_stitek_bere_pozdeji_zapsany_radek(mod: Any, tmp_path: Path) -> None:
    path = tmp_path / "levels.parquet"
    _write(path, [_level(_ts(20, 0), 1.0, 10.0, 5.0), _level(_ts(20, 0), 2.0, 20.0, 5.0)])
    row, _age, _reason = mod.last_valid_row(mod._read(path, "ts_min"), _ts(20, 5))
    assert row["put_wall"] == 20.0


def test_max_pain_z_exportu_archivu_oi(mod: Any, tmp_path: Path) -> None:
    derived = _store(tmp_path)
    export = tmp_path / "oi.txt"
    export.write_text(
        " symbol |  expiry  |    date    | strike | right |  oi   |     last_ts      \n"
        "--------+----------+------------+--------+-------+-------+------------------\n"
        f" ES     | {NEXT} | 2026-11-24 |   7100 | C     |   500 | 2026-11-24 20:10\n"
        f" ES     | {NEXT} | 2026-11-24 |   7300 | P     |   500 | 2026-11-24 21:30\n"
        f" ES     | {NEXT} | 2026-11-24 |   7200 | C     |   300 | \n"
        f" ES     | {NEXT} | 2026-11-24 |   7200 | P     |   300 | \n"
        "(4 rows)\n",
        encoding="utf-8",
    )
    oi = mod.read_oi_export(export)
    assert oi.oi[("ES", NEXT, DAY)] == {
        (7100.0, "C"): 500.0,
        (7300.0, "P"): 500.0,
        (7200.0, "C"): 300.0,
        (7200.0, "P"): 300.0,
    }
    assert oi.captured[("ES", NEXT, DAY)] == _ts(21, 30)  # poslední čas pořízení
    at_settle = mod.snapshot(derived, "ES", DAY, "settle", oi)
    assert (at_settle.max_pain_oi, at_settle.oi_captured_before) == (7200.0, False)  # až po settle
    at_end = mod.snapshot(derived, "ES", DAY, "konec", oi)
    assert (at_end.max_pain_oi, at_end.oi_captured_before) == (7200.0, True)
    # archiv má před logem přednost: 7200 není nad závěrem 7200, log (7250) ano
    cond = mod.conditions(at_end)
    assert (cond["max_pain_nad_cenou"], cond["max_pain_log_nad_cenou"]) == (False, True)
    empty = tmp_path / "empty.txt"
    empty.write_text("(0 rows)\n", encoding="utf-8")
    with pytest.raises(SystemExit, match="žádný řádek archivu OI"):
        mod.read_oi_export(empty)


def test_sber_vypis_a_posledni_dokonceny_den(
    mod: Any, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    derived = _store(tmp_path)
    df = mod.collect(derived, "ES", DAY, DAY)
    assert list(df["moment"]) == ["settle", "konec"]
    assert list(df["reason"]) == ["", ""]
    mod.report("ES", df, 5)
    out = capsys.readouterr().out
    assert "platný řádek 1 ze 1" in out
    assert "zaver_nad_put_wall_dne: 0 / 1 / 1" in out
    assert "z archivu OI: bez exportu" in out
    mod.report("ES", mod.collect(derived, "ES", dt.date(2026, 11, 28), dt.date(2026, 11, 29)), 5)
    assert "obchodních dnů 0" in capsys.readouterr().out  # víkend: prázdný výběr nespadne
    before_end = dt.datetime(2026, 11, 24, 21, 59, tzinfo=UTC)
    assert mod.last_finished_session(before_end) == dt.date(2026, 11, 23)
    assert mod.last_finished_session(_ts(22, 0)) == DAY
    sunday = dt.datetime(2026, 11, 29, 12, 0, tzinfo=UTC)
    assert mod.last_finished_session(sunday) == dt.date(2026, 11, 27)


def test_bar_po_svatku_cte_i_svatecni_seanci_z_jine_partice(mod: Any, tmp_path: Path) -> None:
    derived = tmp_path / "derived"
    bars = derived / "ES" / "bars"
    holiday_eve, monday, day = dt.date(2026, 9, 6), dt.date(2026, 9, 7), dt.date(2026, 9, 8)
    # úterý po Labor Day: bar začíná sváteční seancí v neděli ve 22:00 UTC (letní čas)
    _write(bars / f"{holiday_eve}.parquet", [_bar(_ts(22, 0, holiday_eve), 200.0, 100.0, 150.0)])
    _write(bars / f"{monday}.parquet", [_bar(_ts(23, 0, monday), 105.0, 99.0, 104.0)])
    _write(bars / f"{day}.parquet", [_bar(_ts(19, 59, day), 103.0, 101.0, 102.0)])
    # se sváteční seancí: maximum 200, minimum 99, závěr 102 → IBS 0,03; bez ní by bylo 0,5
    assert mod.daily_bar(derived, "ES", day) == (102.0, True)
    flat = dt.date(2026, 9, 9)
    _write(bars / f"{flat}.parquet", [_bar(_ts(19, 59, flat), 50.0, 50.0, 50.0)])
    assert mod.daily_bar(derived, "ES", flat) == (50.0, None)  # bar bez rozpětí stav nemá


def test_zastaraly_log_a_radek_bez_put_wall(mod: Any, tmp_path: Path) -> None:
    derived = _store(tmp_path)
    args = (derived, "ES", DAY.isoformat(), NEXT)
    assert mod.log_max_pain(*args, _ts(21, 59)) == (7250.0, 9.0)
    assert mod.log_max_pain(*args, _ts(22, 30)) == (None, None)  # 40 minut starý řádek
    assert mod.log_max_pain(*args, _ts(21, 40)) == (None, None)  # řádek ještě nevznikl
    assert mod.log_max_pain(derived, "NQ", DAY.isoformat(), NEXT, _ts(21, 59)) == (None, None)
    bare = dt.date(2026, 11, 20)
    row = {**_level(_ts(14, 29, bare), 7000.0, 0.0, 50.0), "put_wall": None}
    _write(derived / "ES" / "20261120" / "levels" / f"{bare}.parquet", [row])
    assert mod.day_put_wall(derived, "ES", bare) == (None, "řádek bez put wall", None)


def test_wilson_a_vypis_s_archivem(
    mod: Any, tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    low, high = mod.wilson(5, 16)
    assert (round(37 * low), round(37 * high)) == (5, 21)
    assert mod.wilson(0, 0) == (0.0, 1.0)
    derived = _store(tmp_path)
    export = tmp_path / "oi.txt"
    export.write_text(
        f" ES | {NEXT} | 2026-11-24 | 7100 | C | 500 | 2026-11-24 20:10\n"
        f" ES | {NEXT} | 2026-11-24 | 7300 | P | 500 | 2026-11-24 20:10\n",
        encoding="utf-8",
    )
    argv = ["audit", "--derived-dir", str(derived), "--from", str(DAY), "--to", str(DAY)]
    monkeypatch.setattr(sys, "argv", [*argv, "--symbols", "ES", "--oi-export", str(export)])
    mod.main()
    out = capsys.readouterr().out
    assert "z archivu OI: 1 dnů" in out
    assert "čas pořízení známý u 1, z toho před rozhodnutím 1" in out
    assert "slabých závěrů (IBS < 0,2, jen do 2026-11-25): 0 z 1 dnů" in out
