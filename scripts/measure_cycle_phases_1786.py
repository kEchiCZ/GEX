"""Rozklad minutové iterace enginu na fáze z logu (#1786, #1782) — jen čtení logu.

Iterace startuje `CYCLE_PHASE_S` (10 s) po štítku a cykly pipeline běží za sebou
(`gather_metrics`): primár ES → moduly a sekundár ES → primár NQ → sekundár NQ.
Z řádků „Cyklus …“ skript spočítá konec ES a NQ proti štítku, délku sweepů, vliv
repairu a evikcí bufferu partic a řádky lagu smyčky (#1786) po hodinách.

Log připrav bez šumu, např.:
    docker logs --since 2026-12-15T14:30:00Z --until 2026-12-15T21:05:00Z gex-engine-1 2>&1 \
        | grep -v "HTTP Request\\|execDetails\\|account=" > engine.log
    python scripts/measure_cycle_phases_1786.py engine.log --date 2026-12-15
"""

import argparse
import re
import statistics
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

CYCLE_PHASE_S = 10.0
LINE = re.compile(r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}),(\d{3}) \S+ (.*)$")
PRIMARY = re.compile(
    r"Cyklus (ES|NQ) (\d{4}-\d{2}-\d{2}T\d{2}:\d{2}):00\+00:00: .*sweep ([0-9.]+)s"
)
SECONDARY = re.compile(r"Cyklus (ES|NQ) \d{8} \(sekundární\)")
REPAIR = re.compile(r"Repair: (\d+) nekompletních")
EVICT = re.compile(r"Uvolněno (\d+) partic z paměti \((\d+) MB\)")
LAG = re.compile(r"Lag smyčky asyncio až ([0-9.]+) s")
RELOAD = re.compile(r"načtena do paměti za ([0-9.]+) s")


@dataclass
class Minute:
    ends: dict[str, datetime] = field(default_factory=dict)
    sweeps: dict[str, float] = field(default_factory=dict)
    repair: dict[str, int] = field(default_factory=dict)


def _q(values: list[float]) -> str:
    if len(values) < 2:
        return f"{values[0]:.1f}" if values else "—"
    p95 = statistics.quantiles(values, n=20)[18]
    return f"medián {statistics.median(values):5.1f}  p95 {p95:5.1f}  max {max(values):5.1f}"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("log", type=Path)
    parser.add_argument("--date", required=True, help="den RTH (UTC), např. 2026-12-15")
    parser.add_argument("--rth", default="14:30-21:00", help="okno štítků v UTC")
    args = parser.parse_args()
    lo_s, hi_s = args.rth.split("-")
    lo = datetime.fromisoformat(f"{args.date}T{lo_s}")
    hi = datetime.fromisoformat(f"{args.date}T{hi_s}")

    minutes: dict[datetime, Minute] = defaultdict(Minute)
    hourly: dict[int, list[float]] = defaultdict(lambda: [0, 0, 0.0, 0, 0.0, 0, 0.0])
    current: datetime | None = None
    pending_repair: int | None = None
    for raw in args.log.read_text(encoding="utf-8").splitlines():
        match = LINE.match(raw)
        if not match:
            continue
        at = datetime.strptime(match.group(1), "%Y-%m-%d %H:%M:%S") + timedelta(
            milliseconds=int(match.group(2))
        )
        msg = match.group(3)
        if (rep := REPAIR.search(msg)) is not None:
            pending_repair = int(rep.group(1))
        elif (prim := PRIMARY.search(msg)) is not None:
            current = datetime.fromisoformat(prim.group(2))
            row = minutes[current]
            row.ends[f"{prim.group(1)}_p"] = at
            row.sweeps[prim.group(1)] = float(prim.group(3))
            if pending_repair is not None:
                row.repair[prim.group(1)] = pending_repair
            pending_repair = None
        elif (sec := SECONDARY.search(msg)) is not None and current is not None:
            minutes[current].ends.setdefault(f"{sec.group(1)}_s", at)
        if not lo <= at < hi + timedelta(minutes=2):
            continue
        bucket = hourly[at.hour]
        if (ev := EVICT.search(msg)) is not None:
            bucket[0] += 1
            bucket[1] += int(ev.group(1))
            bucket[2] += int(ev.group(2))
        elif (lag := LAG.search(msg)) is not None:
            bucket[3] += 1
            bucket[4] = max(bucket[4], float(lag.group(1)))
        elif (rel := RELOAD.search(msg)) is not None:
            bucket[5] += 1
            bucket[6] = max(bucket[6], float(rel.group(1)))

    rows = []
    for label in sorted(minutes):
        row = minutes[label]
        if not lo <= label < hi or "ES_p" not in row.ends or "NQ_p" not in row.ends:
            continue
        start = label + timedelta(seconds=CYCLE_PHASE_S)
        es_after = row.ends.get("ES_s", row.ends["ES_p"])
        rows.append(
            {
                "label": label,
                "es_end": (row.ends["ES_p"] - label).total_seconds(),
                "nq_end": (row.ends["NQ_p"] - label).total_seconds(),
                "es_rest": (row.ends["ES_p"] - start).total_seconds() - row.sweeps["ES"],
                "es_sec": (es_after - row.ends["ES_p"]).total_seconds(),
                "nq_p": (row.ends["NQ_p"] - es_after).total_seconds(),
                "es_sweep": row.sweeps["ES"],
                "nq_sweep": row.sweeps["NQ"],
                "secondary": "ES_s" in row.ends,
                "es_repair": "ES" in row.repair,
            }
        )
    expected = int((hi - lo).total_seconds() // 60)
    print(f"minut s cyklem ES i NQ: {len(rows)}/{expected}")
    if not rows:
        return
    print(f"konec ES proti štítku     {_q([r['es_end'] for r in rows])}")
    print(f"konec NQ proti štítku     {_q([r['nq_end'] for r in rows])}")
    print(f"sweep ES                  {_q([r['es_sweep'] for r in rows])}")
    print(f"zbytek primáru ES         {_q([r['es_rest'] for r in rows])}")
    sec = [r["es_sec"] for r in rows if r["secondary"]]
    print(f"moduly + sekundár ES      {_q(sec)}  ({len(sec)} minut se sekundárem)")
    print(f"primár NQ od konce ES     {_q([r['nq_p'] for r in rows])}")
    print(f"sweep NQ                  {_q([r['nq_sweep'] for r in rows])}")
    with_rep = [r["es_sweep"] for r in rows if r["es_repair"]]
    without = [r["es_sweep"] for r in rows if not r["es_repair"]]
    print(f"sweep ES s repairem       {_q(with_rep)}  ({len(with_rep)}×)")
    print(f"sweep ES bez repairu      {_q(without)}  ({len(without)}×)")
    for limit in (45.0, 60.0):
        over = [r for r in rows if r["nq_end"] >= limit]
        span = f" ({over[0]['label']:%H:%M}–{over[-1]['label']:%H:%M})" if over else ""
        print(f"konec NQ ≥ {limit:.0f} s: {len(over)}×{span}")
    print(
        "\nhodina UTC | konec NQ medián / max | repair ES | evikcí / partic / MB "
        "| řádků lagu ≥ 1 s (max) | načtení ≥ 1 s (max)"
    )
    for hour in sorted({r["label"].hour for r in rows}):
        hr = [r for r in rows if r["label"].hour == hour]
        ev, parts, mb, lags, lag_max, reloads, reload_max = hourly[hour]
        print(
            f"{hour:02d} | {statistics.median(r['nq_end'] for r in hr):5.1f} / "
            f"{max(r['nq_end'] for r in hr):5.1f} | {sum(r['es_repair'] for r in hr):3d} | "
            f"{ev:.0f} / {parts:.0f} / {mb:.0f} | {lags:.0f} ({lag_max:.1f} s) | "
            f"{reloads:.0f} ({reload_max:.1f} s)"
        )


if __name__ == "__main__":
    main()
