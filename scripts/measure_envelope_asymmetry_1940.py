"""Měření #1940: asymetrie obálky striků proti spotu v RTH (jen čtení partic).

Pro každou RTH minutu (14:30–20:59 UTC) seance D a primární expiraci D (0DTE):
- obálka = nejnižší a nejvyšší strike v řádcích snímku `snapshots/{sym}/{D}/{D}.parquet` té minuty;
- spot = close baru téže minuty z `derived/{sym}/bars/{D}.parquet` (odchylka proti spotu cyklu
  je nejvýš pohyb za minutu);
- pod = spot − nejnižší strike, nad = nejvyšší strike − spot;
- zdi = `call_wall` a `put_wall` z `derived/{sym}/{D}/levels/{D}.parquet`; „u okraje“ = do 25 b
  od nejnižšího nebo nejvyššího striku obálky.

Čte jen sloupce ts_min a strike snímku a jen soubory jedné seance naráz; po každé seanci vypíše
řádek a volnou RAM hostitele a pod `--min-free-gb` skončí.

Výstup na seanci a symbol: podíl minut s |nad − pod| > 50 b, s kratší stranou pod 200 b a pod
100 b (práh rozšíření 0,25 × 400 b, ADR-0002), nejkratší a mediánová kratší strana a počet minut,
kdy put wall nebo call wall leží do 25 b od okraje obálky.

Argumenty: data (kořen data/), seznam dnů YYYY-MM-DD; volitelně --symbols ES NQ, --min-free-gb 0.7.
Použití (Git Bash, kořen repa):
    .venv/Scripts/python.exe -I -X utf8 scripts/measure_envelope_asymmetry_1940.py
        "$(cygpath -w data)" 2026-12-03 2026-12-04 --min-free-gb 1.0
(jeden řádek příkazu, zalomený jen pro čitelnost)
"""

import argparse
import ctypes
import datetime as dt
import gc
import statistics
import sys
from pathlib import Path

import pyarrow.compute as pc
import pyarrow.parquet as pq

UTC = dt.UTC
ASYM_POINTS = 50.0
SHORT_SIDE_POINTS = 200.0
WALL_EDGE_POINTS = 25.0


def free_gb() -> float:
    """Volná fyzická RAM hostitele Windows v GB (GlobalMemoryStatusEx)."""

    class MemStatus(ctypes.Structure):
        _fields_ = [
            ("dwLength", ctypes.c_ulong),
            ("dwMemoryLoad", ctypes.c_ulong),
            ("ullTotalPhys", ctypes.c_ulonglong),
            ("ullAvailPhys", ctypes.c_ulonglong),
            ("ullTotalPageFile", ctypes.c_ulonglong),
            ("ullAvailPageFile", ctypes.c_ulonglong),
            ("ullTotalVirtual", ctypes.c_ulonglong),
            ("ullAvailVirtual", ctypes.c_ulonglong),
            ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
        ]

    st = MemStatus()
    st.dwLength = ctypes.sizeof(MemStatus)
    if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(st)):  # type: ignore[attr-defined]
        raise OSError("GlobalMemoryStatusEx selhalo")
    return st.ullAvailPhys / 1024**3


def session(data: Path, sym: str, day: dt.date) -> str:
    exp = day.strftime("%Y%m%d")
    lo = dt.datetime.combine(day, dt.time(14, 30), UTC)
    hi = dt.datetime.combine(day, dt.time(21, 0), UTC)
    snap_path = data / "snapshots" / sym / exp / f"{day}.parquet"
    bars_path = data / "derived" / sym / "bars" / f"{day}.parquet"
    lv_path = data / "derived" / sym / exp / "levels" / f"{day}.parquet"
    for p in (snap_path, bars_path, lv_path):
        if not p.exists():
            return f"{sym} {day}: chybí {p.relative_to(data)}"
    t = pq.read_table(snap_path, columns=["ts_min", "strike"])
    t = t.filter(pc.and_(pc.greater_equal(t["ts_min"], lo), pc.less(t["ts_min"], hi)))
    g = t.group_by("ts_min").aggregate([("strike", "min"), ("strike", "max")])
    env = {
        ts: (a, b)
        for ts, a, b in zip(
            g["ts_min"].to_pylist(),
            g["strike_min"].to_pylist(),
            g["strike_max"].to_pylist(),
            strict=True,
        )
    }
    del t, g
    b = pq.read_table(bars_path, columns=["ts_min", "close"])
    spot = dict(zip(b["ts_min"].to_pylist(), b["close"].to_pylist(), strict=True))
    lv = pq.read_table(lv_path, columns=["ts_min", "call_wall", "put_wall"])
    walls = {
        ts: (c, p)
        for ts, c, p in zip(
            lv["ts_min"].to_pylist(),
            lv["call_wall"].to_pylist(),
            lv["put_wall"].to_pylist(),
            strict=True,
        )
    }
    n = asym = short = short100 = put_edge = call_edge = no_spot = 0
    diffs: list[float] = []
    shorter: list[float] = []
    for ts, (lo_k, hi_k) in sorted(env.items()):
        s = spot.get(ts)
        if s is None:
            no_spot += 1
            continue
        n += 1
        below, above = s - lo_k, hi_k - s
        diffs.append(above - below)
        shorter.append(min(below, above))
        asym += abs(above - below) > ASYM_POINTS
        short += min(below, above) < SHORT_SIDE_POINTS
        short100 += min(below, above) < SHORT_SIDE_POINTS / 2
        c, p = walls.get(ts, (None, None))
        if p is not None and (p - lo_k <= WALL_EDGE_POINTS or hi_k - p <= WALL_EDGE_POINTS):
            put_edge += 1
        if c is not None and (c - lo_k <= WALL_EDGE_POINTS or hi_k - c <= WALL_EDGE_POINTS):
            call_edge += 1
    if not n:
        return f"{sym} {day}: 0 minut s obálkou a spotem (bez spotu {no_spot})"
    return (
        f"{sym} {day}: minut {n}/390"
        + (f" (bez spotu {no_spot})" if no_spot else "")
        + f" | |nad−pod|>50: {asym} ({asym / n:.0%}) medián nad−pod {statistics.median(diffs):+.0f}"
        f" | kratší strana <200: {short} ({short / n:.0%}), <100: {short100} ({short100 / n:.0%}),"
        f" min {min(shorter):.0f} medián {statistics.median(shorter):.0f}"
        f" | put wall ≤25 b od okraje {put_edge}, call wall {call_edge}"
    )


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("data", type=Path)
    ap.add_argument("days", nargs="+")
    ap.add_argument("--symbols", nargs="+", default=["ES", "NQ"])
    ap.add_argument("--min-free-gb", type=float, default=0.7)
    a = ap.parse_args()
    for d in a.days:
        day = dt.date.fromisoformat(d)
        for sym in a.symbols:
            print(session(a.data, sym, day), flush=True)
            gc.collect()
        free = free_gb()
        print(f"  RAM volná {free:.2f} GB", flush=True)
        if free < a.min_free_gb:
            print(f"STOP: volná RAM {free:.2f} GB pod {a.min_free_gb} GB po {d}", flush=True)
            return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
