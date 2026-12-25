"""Měření okna mezi rozhodnutím a vstupní minutou (#2094, ADR-0064 bod 6) na syntetických logech."""

from __future__ import annotations

import datetime as dt
import importlib.util
import sys
from pathlib import Path
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from gexlens_engine.storage.parquet_store import BARS_SCHEMA

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "measure_decision_window_2039.py"
THU = dt.date(2026, 11, 19)
#: Okno čtvrtečního baru: rozhodnutí o středě ve 22:15 UTC, vstupní minuta ve 23:00 UTC
DECISION = dt.datetime(2026, 11, 18, 22, 15, tzinfo=dt.UTC)
ENTRY = dt.datetime(2026, 11, 18, 23, 0, tzinfo=dt.UTC)


@pytest.fixture(scope="module")
def mod() -> Any:
    spec = importlib.util.spec_from_file_location("measure_decision_window_2039", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _log(path: Path, first: dt.datetime, last: dt.datetime, skip: tuple[int, ...] = ()) -> None:
    """Log s jedním řádkem na minutu od `first` do `last`; minuty `skip` (pořadí) řádek nemají."""
    lines = ["Traceback (most recent call last):"]  # řádek bez časové značky se nepočítá
    ts, index = first, 0
    while ts <= last:
        if index not in skip:
            # střídají se oba tvary značky: výpis Dockeru a logging Pythonu
            stamp = (
                ts.strftime("%Y-%m-%dT%H:%M:07.5Z")
                if index % 2
                else ts.strftime("%Y-%m-%d %H:%M:07,500")
            )
            lines.append(f"{stamp} INFO řádek")
        ts += dt.timedelta(minutes=1)
        index += 1
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _bars(derived: Path, symbol: str, rows: list[tuple[dt.datetime, str | None]]) -> None:
    folder = derived / symbol / "bars"
    folder.mkdir(parents=True)
    table = pa.Table.from_pylist(
        [
            {
                "ts_min": ts,
                "open": 1.0,
                "high": 1.0,
                "low": 1.0,
                "close": 1.0,
                "volume": 0.0,
                "source": source,
            }
            for ts, source in rows
        ],
        schema=BARS_SCHEMA,
    )
    pq.write_table(table, folder / f"{rows[0][0].date().isoformat()}.parquet")


def test_okno_v_jednom_logu_s_tichou_minutou(mod: Any, tmp_path: Path) -> None:
    logs, derived = tmp_path / "logs", tmp_path / "derived"
    logs.mkdir()
    # log běží od 22:00 do 23:10 UTC, minuty 22:20 a 22:21 řádek nemají
    _log(
        logs / "engine-a.log",
        DECISION - dt.timedelta(minutes=15),
        ENTRY + dt.timedelta(minutes=10),
        skip=(20, 21),
    )
    _bars(derived, "ES", [(ENTRY, "ibkr_hist")])
    _bars(derived, "NQ", [(ENTRY, None), (ENTRY + dt.timedelta(minutes=1), "ibkr")])
    minutes, spans = mod.read_logs(logs)
    assert spans == [("2026-11-18 22:00", "2026-11-18 23:10", "engine-a.log")]
    (window,) = mod.measure([THU], minutes, spans, derived, ["ES", "NQ", "YM"])
    assert (window.decision, window.entry) == (DECISION, ENTRY)
    assert (window.logged, window.silent, window.unknown, window.total) == (43, 2, 0, 45)
    assert window.one_file and window.first_logged == DECISION
    # doplněná minuta, živě změřená minuta bez původu a symbol bez partice
    assert window.sources == {"ES": "ibkr_hist", "NQ": None, "YM": "CHYBI"}
    assert window.sources["NQ"] in mod.LIVE and window.sources["ES"] not in mod.LIVE


def test_okno_s_vymenou_kontejneru_a_bez_logu(
    mod: Any, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    logs, derived = tmp_path / "logs", tmp_path / "derived"
    logs.mkdir()
    # starý kontejner končí ve 22:20, nový začíná ve 22:34: 13 minut okna žádný log nepokrývá
    _log(
        logs / "engine-a.log", DECISION - dt.timedelta(hours=1), DECISION + dt.timedelta(minutes=5)
    )
    _log(logs / "engine-b.log", DECISION + dt.timedelta(minutes=19), ENTRY + dt.timedelta(hours=1))
    _bars(derived, "ES", [(ENTRY - dt.timedelta(minutes=1), "ibkr")])
    minutes, spans = mod.read_logs(logs)
    friday = dt.date(2026, 11, 20)
    restart, later = mod.measure([THU, friday], minutes, spans, derived, ["ES"])
    assert (restart.logged, restart.silent, restart.unknown) == (32, 0, 13)
    assert not restart.one_file and restart.first_logged == DECISION
    assert restart.sources == {"ES": "CHYBI"}  # partice je, vstupní minuta v ní ne
    # okno pátečního baru žádný uložený log nepokrývá
    assert (later.logged, later.silent, later.unknown, later.first_logged) == (0, 0, 45, None)
    assert not later.one_file
    mod.report([restart, later], ["ES"])
    out = capsys.readouterr().out
    assert "okno celé v rozsahu jednoho uloženého souboru logu: 0" in out
    assert "log 32, ticho 0, bez logu 13 z 45 | první řádek v okně 2026-11-18 22:15" in out
    assert "log 0, ticho 0, bez logu 45 z 45 | první řádek v okně —" in out
