"""Dopad nové definice výsledku signálu na `signal_outcomes` (#1796).

Do #1796 měřil `SignalJob._evaluate_outcomes` od close baru minuty signálu
(cena až po signálu) do close baru M + w, vyhodnoceného ještě před uzavřením.
Nově jde výsledek přes `signal_job.signal_window_return`, tedy touž čistou funkci
jako reakce zprávy (`compute_reactions`, #1502 = V2). Skript přepočítá uložené
outcomes novou definicí a vypíše rozdíl po oknech: hit-rate, změněné `correct`
a znaménko, medián |Δ ret_bp|, okna, která nově nejde změřit.

Bez `--apply` jen čte (PG s `default_transaction_read_only`, partice barů z `--data-dir`).
`--apply` přepíše `ret_bp`, `realized_dir`, `correct` a `computed_at` řádků, kde
nová definice dá jinou hodnotu (idempotentní, nic nemaže ani nezakládá). Spouštět
jen se svolením vlastníka a po `pwsh scripts/backup-postgres.ps1`.

Spuštění z kořene repa (heslo PG z prostředí, nevypisuje se):
    python -X utf8 scripts/measure_signal_outcomes_1796.py --data-dir data
"""

from __future__ import annotations

import argparse
import datetime as dt
import statistics
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from reclassify_news_rules import database_url, make_engine  # noqa: E402
from sqlalchemy import select, update  # noqa: E402

from gexlens_engine.storage.sentiment import signal_outcomes, signals  # noqa: E402
from gexlens_news.bars import CachedBars  # noqa: E402
from gexlens_news.signal_job import signal_window_return  # noqa: E402


def _utc(ts: dt.datetime) -> dt.datetime:
    return ts if ts.tzinfo else ts.replace(tzinfo=dt.UTC)


def _sign(value: float) -> int:
    return 1 if value > 0 else -1 if value < 0 else 0


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    parser.add_argument("--db", help="SQLAlchemy URL; jinak z prostředí (nevypisuje se)")
    parser.add_argument("--data-dir", type=Path, default=ROOT / "data", help="kořen archivu")
    parser.add_argument("--apply", action="store_true", help="přepsat změněné řádky")
    args = parser.parse_args()

    engine = make_engine(database_url(args.db), read_only=not args.apply)
    now = dt.datetime.now(dt.UTC)
    with engine.connect() as conn:
        sig = {
            int(r.id): (_utc(r.ts), r.symbol, r.direction)
            for r in conn.execute(
                select(signals.c.id, signals.c.ts, signals.c.symbol, signals.c.direction)
            )
        }
        stored = conn.execute(select(signal_outcomes)).fetchall()

    bars_repo = CachedBars(args.data_dir)
    bars_cache: dict[int, list] = {}
    stats: dict[int, dict[str, list | int]] = defaultdict(
        lambda: {
            "n": 0,
            "old_hit": 0,
            "new_hit": 0,
            "new_n": 0,
            "flip": 0,
            "sign": 0,
            "none": 0,
            "delta": [],
        }
    )
    changes: list[tuple[int, int, float, int, bool]] = []
    for row in stored:
        signal_id, window = int(row.signal_id), int(row.window_min)
        ts, symbol, direction = sig[signal_id]
        bars = bars_cache.get(signal_id)
        if bars is None:
            bars = bars_repo.load_range(
                symbol, ts - dt.timedelta(minutes=5), ts + dt.timedelta(minutes=65)
            )
            bars_cache[signal_id] = bars
        entry = stats[window]
        entry["n"] += 1
        old_correct = bool(row.correct)
        entry["old_hit"] += old_correct
        new_ret = signal_window_return(bars, ts, window, now)
        if new_ret is None:
            entry["none"] += 1
            continue
        realized = _sign(new_ret)
        correct = realized == (1 if direction == "long" else -1)
        entry["new_n"] += 1
        entry["new_hit"] += correct
        entry["flip"] += correct != old_correct
        entry["sign"] += realized != int(row.realized_dir)
        entry["delta"].append(abs(new_ret - float(row.ret_bp)))
        if abs(new_ret - float(row.ret_bp)) > 1e-9 or correct != old_correct:
            changes.append((signal_id, window, new_ret, realized, correct))

    print(f"Signálů {len(sig)}, uložených outcomes {len(stored)}, teď {now:%Y-%m-%d %H:%M} UTC")
    print("okno | n | hit dřív | hit nově (n) | jiné correct | jiné znam. | nejde | med |Δ ret| bp")
    for window in sorted(stats):
        e = stats[window]
        n, new_n = int(e["n"]), int(e["new_n"])
        delta = e["delta"]
        med = statistics.median(delta) if delta else 0.0
        print(
            f"{window:>4} | {n} | {e['old_hit'] / n:.3f} | "
            f"{(e['new_hit'] / new_n if new_n else 0):.3f} ({new_n}) | {e['flip']} | {e['sign']} | "
            f"{e['none']} | {med:.2f}"
        )
    print(f"Řádků ke změně: {len(changes)}")
    if not args.apply:
        print("Dry-run: nic nezapsáno (--apply přepíše změněné řádky)")
        return
    with engine.begin() as conn:
        for signal_id, window, ret_bp, realized, correct in changes:
            conn.execute(
                update(signal_outcomes)
                .where(
                    signal_outcomes.c.signal_id == signal_id,
                    signal_outcomes.c.window_min == window,
                )
                .values(ret_bp=ret_bp, realized_dir=realized, correct=correct, computed_at=now)
            )
    print(f"Zapsáno {len(changes)} řádků")


if __name__ == "__main__":
    main()
