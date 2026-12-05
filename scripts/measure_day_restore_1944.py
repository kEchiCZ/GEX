"""Doba navázání denního stavu pipeline F17c (#1944) nad skutečnými particemi.

`daystate.read_day_state` běží při založení pipeline mimo smyčku (to_thread),
ale před první minutou: minutový cyklus nesmí čekat déle než sweep (#1337,
#1646). Měří se na hostiteli i v kontejneru (bind mount ~20 ms/soubor):

    python scripts/measure_day_restore_1944.py --data data \
        --case 2026-12-04T20:10:30Z=20261204 --case 2026-12-04T21:30:00Z=20261207

V kontejneru image produkce s kódem větve přes PYTHONPATH, data jen ke čtení
(ADMIN-MANUAL kap. 5). Jen čte; nic nezapisuje.
"""

import argparse
import datetime as dt
import statistics
import time
from pathlib import Path

from gexlens_engine.compute.cumdelta import SOURCE_AGGRESSOR
from gexlens_engine.daystate import read_day_state


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path, default=Path("data"))
    parser.add_argument("--symbol", action="append", dest="symbols")
    parser.add_argument(
        "--case", action="append", required=True, help="okamžik startu UTC=expirace"
    )
    parser.add_argument("--repeat", type=int, default=3)
    args = parser.parse_args()
    for symbol in args.symbols or ["ES", "NQ"]:
        for case in args.case:
            moment, expiry = case.split("=")
            now = dt.datetime.fromisoformat(moment.replace("Z", "+00:00"))
            times: list[float] = []
            for _ in range(args.repeat):
                started = time.perf_counter()
                state = read_day_state(
                    args.data, symbol, expiry, now, flow_sources=frozenset({SOURCE_AGGRESSOR})
                )
                times.append((time.perf_counter() - started) * 1000)
            samples = state.map_samples
            print(
                f"{symbol} {now:%Y-%m-%d %H:%M} UTC exp {expiry}: první {times[0]:.0f} ms, "
                f"medián dalších {statistics.median(times[1:] or times):.0f} ms; "
                f"okno expirace od {state.window.start:%H:%M} UTC, maximum objemu "
                f"{len(state.volume_max)} kontraktů, zdi {len(state.walls)}, IV {len(state.ivs)}, "
                f"tok {len(state.flow_rows)}, cena {len(state.prices)}, vzorky mapy "
                f"{len(samples.gex_abs) if samples is not None else 0}"
            )


if __name__ == "__main__":
    main()
