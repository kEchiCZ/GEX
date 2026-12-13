"""Paměť denních jobů news-engine `model stats` a `track record` (#1960) — jen čtení.

Ověřuje předpoklad varianty A v #1960: vrchol paměti news-engine po půlnoci
dělají tyto dva joby. `--job weights` měří přepočet vah z klouzavého okna
predikcí (`prediction_job`, každý cyklus reakcí à 300 s): od #1962 agregaci
počtů tref v PG (`load_hit_counts`) a shodu výsledku s `news_weights`
posledního cyklu. `--job evaluate` měří vyhodnocení predikcí (#1996): denní
cestu, s `--full` noční průchod celou historií; spočítá dávky outcomes bez
zápisu. Na revizi před #1996 (bez `candidate_ids`) měří starý průchod celou
historií, který odmítne až zápis na konci. Každý job běží ve vlastním procesu (`--job`), měří se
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
    python scripts/measure_news_daily_jobs_memory_1960.py --job weights [--as-of-stored]
    python scripts/measure_news_daily_jobs_memory_1960.py --job evaluate [--full]
URL: `--db`, jinak `GEXLENS_HOST_DATABASE_URL`, jinak z `GEXLENS_PG_PASSWORD`.
"""

from __future__ import annotations

import argparse
import ctypes
import datetime as dt
import gc
import math
import sys
import time
from collections.abc import Iterator
from pathlib import Path

from sqlalchemy import func, select
from sqlalchemy.engine import Engine
from sqlalchemy.exc import InternalError

sys.path.insert(0, str(Path(__file__).resolve().parent))
from measure_news_anomaly import database_url, read_only_engine  # noqa: E402

from gexlens_engine.storage.sentiment import news_weights  # noqa: E402
from gexlens_news import prediction_job  # noqa: E402
from gexlens_news.bars import BarsRepository  # noqa: E402
from gexlens_news.model_stats import ReactionSample, aggregate_by_regime  # noqa: E402
from gexlens_news.model_stats_job import ModelStatsJob  # noqa: E402
from gexlens_news.prediction_job import PredictionJob  # noqa: E402
from gexlens_news.predictions import PredictorWeight, compute_weights  # noqa: E402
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


def stored_computed_at(engine: Engine, symbol: str) -> dt.datetime:
    """Čas posledního přepočtu vah symbolu v `news_weights`."""
    with engine.connect() as conn:
        at = conn.execute(
            select(func.max(news_weights.c.computed_at)).where(news_weights.c.symbol == symbol)
        ).scalar_one()
    if at is None:
        raise SystemExit(f"news_weights nemá řádek {symbol}, --as-of-stored nejde použít")
    return at  # type: ignore[no-any-return]


def stored_match(engine: Engine, symbol: str, weights: list[PredictorWeight]) -> str:
    """Shoda spočtených vah s `news_weights` z posledního cyklu news-engine (#1962).

    Porovná n, hit_rate, hit_rate_lb i váhu. Bez `--as-of-stored` se mezi
    cyklem a měřením posune klouzavé okno a mohou přibýt outcomes, takže
    rozdíl v `n` o pár kusů není chyba; vypíše se, kde se liší.
    """
    with engine.connect() as conn:
        rows = conn.execute(select(news_weights).where(news_weights.c.symbol == symbol)).fetchall()
    stored = {(row.category, row.predictor): row for row in rows}
    diff = []
    for weight in weights:
        row = stored.pop((weight.category, weight.predictor), None)
        if row is None:
            diff.append(f"{weight.category}/{weight.predictor} chybí v news_weights")
        elif row.n != weight.n or not all(
            math.isclose(float(a), b, rel_tol=0.0, abs_tol=1e-12)
            for a, b in (
                (row.hit_rate, weight.hit_rate),
                (row.hit_rate_lb, weight.hit_rate_lb),
                (row.weight, weight.weight),
            )
        ):
            diff.append(
                f"{weight.category}/{weight.predictor} n {row.n}→{weight.n}, "
                f"hit_rate {row.hit_rate:.6f}→{weight.hit_rate:.6f}, "
                f"váha {row.weight:.6f}→{weight.weight:.6f}"
            )
    diff += [f"{category}/{predictor} navíc v news_weights" for category, predictor in stored]
    return f"shoda s news_weights {len(weights) - len(diff)}/{len(weights)}" + (
        f" ({'; '.join(diff)})" if diff else ""
    )


def measure_evaluate(job: PredictionJob, *, full: bool) -> str:
    """Vyhodnocení predikcí bez zápisu (#1996): kandidáti a dávky outcomes."""
    now = dt.datetime.now(dt.UTC)
    if not hasattr(job, "candidate_ids"):
        # Revize před #1996: celá historie v jednom průchodu, zápis na konci odmítne PG
        try:
            written = job.evaluate(now)
            return f"starý průchod celou historií, {written} oken"
        except InternalError as exc:
            if "read-only transaction" not in str(exc):
                raise
            return "starý průchod celou historií, výpočet celý, zápis odmítnut (read-only)"
    ids = job.candidate_ids(now, full=full)
    pending = 0
    batch = prediction_job.EVALUATE_BATCH
    for start in range(0, len(ids), batch):
        pending += len(job.pending_outcomes(ids[start : start + batch], now))
    path = "noční průchod" if full else "denní cesta"
    return f"{path}: {len(ids)} predikcí, {pending} oken k zápisu (bez zápisu)"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--job", choices=("model-stats", "track-record", "weights", "evaluate"), required=True
    )
    parser.add_argument("--db", help="URL PG (jinak z prostředí, nikdy se nevypisuje)")
    parser.add_argument("--data-dir", type=Path, default=Path("data"))
    parser.add_argument(
        "--as-of-stored",
        action="store_true",
        help="weights: počítat k času posledního přepočtu v news_weights (shoda bez posunu okna)",
    )
    parser.add_argument(
        "--full", action="store_true", help="evaluate: noční průchod celou historií (#1996)"
    )
    args = parser.parse_args()
    engine = read_only_engine(database_url(args.db))
    with engine.connect():
        pass  # spojení a import ovladače před měřením základu
    gc.collect()
    base, _ = memory_mb()
    computed: dict[str, tuple[int, list[PredictorWeight]]] = {}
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
        for symbol in ("ES", "NQ"):
            now = (
                stored_computed_at(engine, symbol) if args.as_of_stored else dt.datetime.now(dt.UTC)
            )
            counts = predictions.load_hit_counts(now, symbol)
            computed[symbol] = (sum(count.n for count in counts), compute_weights(counts))
            del counts
        detail = "bez zápisu"
    elif args.job == "evaluate":
        detail = measure_evaluate(PredictionJob(engine), full=args.full)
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
    # Srovnání s news_weights až po měření, do vrcholu ani doby nevstupuje
    for symbol, (outcomes, weights) in computed.items():
        detail += (
            f"; {symbol} {outcomes} outcomes primárního okna → {len(weights)} vah, "
            + stored_match(engine, symbol, weights)
        )
    print(
        f"{args.job}: základ {base:.0f} MB, vrchol {peak:.0f} MB (+{peak - base:.0f}), "
        f"po jobu {current:.0f} MB, {elapsed:.0f} s — {detail}",
        flush=True,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
