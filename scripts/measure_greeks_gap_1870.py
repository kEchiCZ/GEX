"""Podíl striků bez Greeks podle vzdálenosti od spotu po 10 min (#1870).

Alert `greeks_stalled` 20. 11. 2026 vystřelil pětkrát za 70 min jen u ES 20261120
(třetí pátek, EW3) a pokaždé se stav sám obnovil. Hypotéza 1 z issue: v den
expirace TWS nepočítá modelGreeks pro část striků u vnitřní hodnoty. Skript to
porovná mezi dny: z jedné snapshot partice spočítá po 10minutových oknech podíl
řádků bez Greeks (`gamma` NULL nebo NaN) a podíl řádků s kotací starší než 60 s
(`stale_age`), rozdělený podle peněžnosti:

- spot v minutě z parity: S = K + (C_mid − P_mid) na striku s nejmenším |C − P|
  (0DTE, úrok zanedbaný; potřebuje bid i ask obou stran);
- ATM = |K − S| ≤ `--atm` bodů, dál OTM a ITM po pásmech `--bands`.

Čte jen potřebné sloupce jedné partice a jen řádky okna (filtr pyarrow při čtení,
bez pandas), nic nezapisuje. Partice se čtou po jedné seanci a podle pravidel RAM
vlastníka. Okno je v UTC: RTH je v zimním čase USA 14:30–21:00, v letním čase
13:30–20:00 (16. 10. 2026 ještě CDT, settle EW3 20:00 UTC).

    python -I -X utf8 scripts/measure_greeks_gap_1870.py \
        --file data/snapshots/ES/20261120/2026-11-20.parquet --from 14:30 --to 21:00
"""

from __future__ import annotations

import argparse
import datetime as dt
import math
from collections import defaultdict
from pathlib import Path

import pyarrow.parquet as pq

COLUMNS = ["ts_min", "strike", "right", "bid", "ask", "gamma", "stale_age"]
STALE_S = 60.0


def _mid(bid: float | None, ask: float | None) -> float | None:
    if bid is None or ask is None or math.isnan(bid) or math.isnan(ask) or ask < bid:
        return None
    return (bid + ask) / 2


def _missing(value: float | None) -> bool:
    return value is None or math.isnan(value)


def spot_from_parity(quotes: dict[float, dict[str, float]]) -> float | None:
    """Spot minuty z parity na striku s nejmenším |C − P| (#1870)."""
    pairs = [(k, q["C"] - q["P"]) for k, q in quotes.items() if "C" in q and "P" in q]
    if not pairs:
        return None
    strike, diff = min(pairs, key=lambda pair: abs(pair[1]))
    return strike + diff


def bucket(strike: float, right: str, spot: float, atm: float, bands: list[float]) -> str:
    """Peněžnost řádku: ATM, nebo OTM/ITM s horní hranicí pásma v bodech."""
    distance = abs(strike - spot)
    if distance <= atm:
        return "ATM"
    itm = strike < spot if right == "C" else strike > spot
    side = "ITM" if itm else "OTM"
    for upper in bands:
        if distance <= upper:
            return f"{side}≤{upper:g}"
    return f"{side}>{bands[-1]:g}"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--file", type=Path, required=True)
    parser.add_argument("--from", dest="start", default="14:30", help="UTC HH:MM")
    parser.add_argument("--to", dest="end", default="21:00", help="UTC HH:MM (bez)")
    parser.add_argument("--atm", type=float, default=10.0, help="ATM pásmo v bodech")
    parser.add_argument("--bands", default="30,60", help="hranice pásem OTM/ITM v bodech")
    parser.add_argument("--window", type=int, default=10, help="okno v minutách")
    args = parser.parse_args()
    bands = [float(b) for b in args.bands.split(",")]
    start = dt.time.fromisoformat(args.start)
    end = dt.time.fromisoformat(args.end)

    day = dt.date.fromisoformat(args.file.stem)  # partice = UTC den
    window_start = dt.datetime.combine(day, start, tzinfo=dt.UTC)
    window_end = dt.datetime.combine(day, end, tzinfo=dt.UTC)
    table = pq.read_table(
        args.file,
        columns=COLUMNS,
        filters=[("ts_min", ">=", window_start), ("ts_min", "<", window_end)],
    )
    rows = zip(*(table.column(name).to_pylist() for name in COLUMNS), strict=True)
    by_minute: dict[dt.datetime, list[tuple[float, str, float | None, float | None, float | None]]]
    by_minute = defaultdict(list)
    for ts, strike, right, bid, ask, gamma, stale_age in rows:
        by_minute[ts].append((strike, right, _mid(bid, ask), gamma, stale_age))
    del table

    # okno → bucket → [řádků, bez greeks, stale > 60 s]
    stats: dict[dt.datetime, dict[str, list[int]]] = defaultdict(
        lambda: defaultdict(lambda: [0, 0, 0])
    )
    no_spot = 0
    for minute in sorted(by_minute):
        rows_min = by_minute[minute]
        quotes: dict[float, dict[str, float]] = defaultdict(dict)
        for strike, right, mid, _, _ in rows_min:
            if mid is not None:
                quotes[strike][right] = mid
        spot = spot_from_parity(quotes)
        if spot is None:
            no_spot += 1
            continue
        window = minute.replace(minute=minute.minute - minute.minute % args.window)
        for strike, right, _, gamma, stale_age in rows_min:
            cell = stats[window][bucket(strike, right, spot, args.atm, bands)]
            cell[0] += 1
            cell[1] += _missing(gamma)
            cell[2] += stale_age is not None and stale_age > STALE_S

    names = ["ATM"] + [f"{s}≤{b:g}" for s in ("OTM", "ITM") for b in bands]
    names += [f"OTM>{bands[-1]:g}", f"ITM>{bands[-1]:g}"]
    print(f"{args.file} {args.start}–{args.end} UTC, okno {args.window} min, ATM ±{args.atm:g} b")
    print("bez greeks % (stale > 60 s %) [řádků]; minut bez spotu z parity:", no_spot)
    print("okno UTC | " + " | ".join(names))
    total: dict[str, list[int]] = defaultdict(lambda: [0, 0, 0])
    for window in sorted(stats):
        cells = []
        for name in names:
            n, missing, stale = stats[window].get(name, [0, 0, 0])
            for i, value in enumerate((n, missing, stale)):
                total[name][i] += value
            cells.append(f"{100 * missing / n:.0f} ({100 * stale / n:.0f}) [{n}]" if n else "—")
        print(f"{window:%H:%M} | " + " | ".join(cells))
    cells = []
    for name in names:
        n, missing, stale = total[name]
        cells.append(f"{100 * missing / n:.1f} ({100 * stale / n:.1f}) [{n}]" if n else "—")
    print("celkem | " + " | ".join(cells))


if __name__ == "__main__":
    main()
