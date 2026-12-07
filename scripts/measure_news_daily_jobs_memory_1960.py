"""Paměť denních jobů news-engine `model stats` a `track record` (#1960) — jen čtení.

Ověřuje předpoklad varianty A v #1960: vrchol paměti news-engine po půlnoci
dělají tyto dva joby. `--job weights` měří přepočet vah z klouzavého okna
predikcí (`prediction_job`, každý cyklus reakcí à 300 s). Každý job běží ve
vlastním procesu (`--job`), měří se
paměť procesu před jobem, její vrchol během jobu, co zůstalo po jobu a doba
běhu. Výsledek se nezapisuje: `model stats` končí agregací bez `store`,
`track record` běží nad spojením, na kterém PG zápis odmítne, a chyba zápisu
na konci je očekávaná.

Paměť procesu: na Windows pracovní sada (`PeakWorkingSetSize`), na Linuxu
`ru_maxrss`. Běží na hostiteli, ne v kontejneru, protože VM Dockeru má málo
volné paměti (#1960). Alokátor Windows není glibc: číslo ukazuje řád vrcholu,
fragmentaci v kontejneru ukazuje log `malloc_trim` news-engine. `tracemalloc`
se nepoužívá, nad ~2 M vzorky běžel déle než 9 min.

Spuštění (PG publikované na 55432; URL se nikdy nevypisuje):
    export GEXLENS_PG_PASSWORD=...   # bez výpisu, např. grep|cut z .env
    python scripts/measure_news_daily_jobs_memory_1960.py --job model-stats
    python scripts/measure_news_daily_jobs_memory_1960.py --job track-record --data-dir data
URL: `--db`, jinak `GEXLENS_HOST_DATABASE_URL`, jinak z `GEXLENS_PG_PASSWORD`.
"""

from __future__ import annotations

import argparse
import ctypes
import datetime as dt
import gc
import sys
import time
from collections.abc import Iterator
from pathlib import Path

from sqlalchemy.exc import InternalError

sys.path.insert(0, str(Path(__file__).resolve().parent))
from measure_news_anomaly import database_url, read_only_engine  # noqa: E402

from gexlens_news.bars import BarsRepository  # noqa: E402
from gexlens_news.model_stats import ReactionSample, aggregate_by_regime  # noqa: E402
from gexlens_news.model_stats_job import ModelStatsJob  # noqa: E402
from gexlens_news.prediction_job import PredictionJob  # noqa: E402
from gexlens_news.predictions import compute_weights  # noqa: E402
from gexlens_news.track_record import TrackRecordJob  # noqa: E402

MB = 1024 * 1024


def memory_mb() -> tuple[float, float]:
    """(teď, vrchol) paměti procesu v MB."""
    if sys.platform == "win32":

        class Counters(ctypes.Structure):
            _fields_ = [  # noqa: RUF012 — rozložení PROCESS_MEMORY_COUNTERS
                ("cb", ctypes.c_ulong),
                ("PageFaultCount", ctypes.c_ulong),
                ("PeakWorkingSetSize", ctypes.c_size_t),
                ("WorkingSetSize", ctypes.c_size_t),
                ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                ("PagefileUsage", ctypes.c_size_t),
                ("PeakPagefileUsage", ctypes.c_size_t),
            ]

        counters = Counters()
        counters.cb = ctypes.sizeof(Counters)
        # Bez restype/argtypes ctypes ořízne 64bitový HANDLE na int a volání selže
        current_process = ctypes.windll.kernel32.GetCurrentProcess  # type: ignore[attr-defined]
        current_process.restype = ctypes.c_void_p
        memory_info = ctypes.windll.psapi.GetProcessMemoryInfo  # type: ignore[attr-defined]
        memory_info.argtypes = [ctypes.c_void_p, ctypes.POINTER(Counters), ctypes.c_ulong]
        if not memory_info(current_process(), ctypes.byref(counters), counters.cb):
            raise OSError("GetProcessMemoryInfo selhalo")
        return counters.WorkingSetSize / MB, counters.PeakWorkingSetSize / MB
    import resource

    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024
    with open("/proc/self/statm") as statm:
        current = int(statm.read().split()[1]) * resource.getpagesize() / MB
    return current, peak


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--job", choices=("model-stats", "track-record", "weights"), required=True)
    parser.add_argument("--db", help="URL PG (jinak z prostředí, nikdy se nevypisuje)")
    parser.add_argument("--data-dir", type=Path, default=Path("data"))
    args = parser.parse_args()
    engine = read_only_engine(database_url(args.db))
    with engine.connect():
        pass  # spojení a import ovladače před měřením základu
    gc.collect()
    base, _ = memory_mb()
    started = time.monotonic()

    if args.job == "model-stats":
        job = ModelStatsJob(engine)
        seen = 0

        def counted() -> Iterator[ReactionSample]:
            nonlocal seen
            for sample in job.iter_samples():
                seen += 1
                yield sample

        stats = aggregate_by_regime(counted())
        detail = f"{len(stats)} bucketů z {seen} oken (bez store)"
        del stats
    elif args.job == "weights":
        # Přepočet vah z klouzavého okna (prediction_job.recompute_weights) bez zápisu
        predictions = PredictionJob(engine)
        now = dt.datetime.now(dt.UTC)
        counts = []
        for symbol in ("ES", "NQ"):
            outcomes = predictions.load_outcomes(now, symbol)
            weights = compute_weights(outcomes)
            counts.append(f"{symbol} {len(outcomes)} outcomes → {len(weights)} vah")
            del outcomes, weights
        detail = ", ".join(counts) + " (bez zápisu)"
    else:
        track = TrackRecordJob(engine, BarsRepository(args.data_dir))
        try:
            rows = track.run(dt.datetime.now(dt.UTC))
            detail = f"{rows} řádků, job skončil před zápisem"
        except InternalError as exc:
            # Spojení je jen pro čtení: PG odmítne až zápis na konci, výpočet proběhl celý
            if "read-only transaction" not in str(exc):
                raise
            detail = "výpočet celý, zápis odmítnut (read-only)"

    elapsed = time.monotonic() - started
    gc.collect()
    current, peak = memory_mb()
    print(
        f"{args.job}: základ {base:.0f} MB, vrchol {peak:.0f} MB (+{peak - base:.0f}), "
        f"po jobu {current:.0f} MB, {elapsed:.0f} s — {detail}",
        flush=True,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
