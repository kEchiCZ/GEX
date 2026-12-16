"""Cena znovunačtení partice do bufferu a shoda se starou cestou (#1782) — jen čtení.

Partice se po evikci nad stropem bufferu (#1247) načítá znovu. Do #1782 šla celá přes
`to_pylist()` kvůli `dedupe_last` a klíč počítala převodem času s časovou zónou na text;
smyčka asyncio přitom stála 2–9 s. Skript nad KOPIEMI partic (ne nad `data/`, do které
engine zapisuje) změří:

- čas `_ensure_loaded` s klíčem a nejdelší lag smyčky během něj (sonda `sleep(0.05)`,
  práce přes `asyncio.to_thread` jako v enginu);
- s `--parity` shodu se starou cestou: tytéž duplicity a po upsertu poslední minuty
  (část řádků přepsaná, část nová) tytéž řádky v souboru. `to_pylist` velké partice
  potřebuje ~1 GB RAM — `--parity` pouštět na menších particích nebo v kontejneru
  s dost pamětí.

Použití (v kontejneru produkčního image, kód větve přes PYTHONPATH):
    python scripts/measure_partition_reload_1782.py [--parity] KOPIE.parquet ...
"""

import argparse
import asyncio
import datetime as dt
import shutil
import tempfile
import time
from collections.abc import Callable
from functools import partial
from pathlib import Path
from typing import Any

import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

from gexlens_engine.storage import parquet_store
from gexlens_engine.storage.parquet_store import SNAPSHOT_KEY, _PartitionBuffer, dedupe_last

PROBE_S = 0.05


async def _probe(stop: asyncio.Event, out: list[float]) -> None:
    while not stop.is_set():
        started = time.perf_counter()
        await asyncio.sleep(PROBE_S)
        out.append(time.perf_counter() - started - PROBE_S)


async def _timed(fn: Callable[[], Any]) -> tuple[float, float]:
    """(trvání, nejdelší lag smyčky) práce ve vlákně."""
    stop = asyncio.Event()
    lags: list[float] = []
    task = asyncio.create_task(_probe(stop, lags))
    await asyncio.sleep(0.2)
    started = time.perf_counter()
    await asyncio.to_thread(fn)
    elapsed = time.perf_counter() - started
    stop.set()
    await task
    return elapsed, max(lags, default=0.0)


def _old_key_part(column: pa.ChunkedArray) -> pa.ChunkedArray:
    """Klíč do #1782: každý sloupec přímo na text (čas s časovou zónou pomalu)."""
    return pc.cast(column, pa.string())


def _upsert_rows(table: pa.Table) -> list[dict[str, object]]:
    """Poslední minuta znovu (polovina s jiným `volume`) + táž minuta posunutá o +1."""
    last = pc.max(table.column("ts_min")).as_py()
    rows = table.filter(pc.equal(table.column("ts_min"), last)).to_pylist()
    replaced = [dict(row, volume=-1.0) for row in rows[: len(rows) // 2]]
    later = [dict(row, ts_min=row["ts_min"] + dt.timedelta(minutes=1)) for row in rows]
    return replaced + later


def _write_with(path: Path, rows: list[dict[str, object]], old: bool) -> pa.Table:
    """Načtení + upsert novou, nebo starou cestou; vrací zapsanou tabulku."""
    work = Path(tempfile.mkdtemp()) / path.name
    shutil.copy(path, work)
    original = parquet_store._key_part
    if old:
        parquet_store._key_part = _old_key_part
        buffer = _PartitionBuffer(work, pq.read_schema(work))
        table = pq.read_table(work, schema=buffer._schema)
        existing, _ = dedupe_last(table.to_pylist(), SNAPSHOT_KEY)
        buffer._table = buffer._to_table(existing)
        buffer._loaded = True
    else:
        buffer = _PartitionBuffer(work, pq.read_schema(work))
    try:
        buffer.append_and_write(rows, key=SNAPSHOT_KEY)
        return pq.read_table(work)
    finally:
        parquet_store._key_part = original
        shutil.rmtree(work.parent, ignore_errors=True)


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("paths", nargs="+", type=Path)
    parser.add_argument("--parity", action="store_true", help="shoda se starou cestou")
    args = parser.parse_args()
    for path in args.paths:
        schema = pq.read_schema(path)
        rows = pq.ParquetFile(path).metadata.num_rows
        work = Path(tempfile.mkdtemp()) / path.name
        shutil.copy(path, work)
        buffer = _PartitionBuffer(work, schema)
        elapsed, lag = await _timed(partial(buffer._ensure_loaded, SNAPSHOT_KEY))
        shutil.rmtree(work.parent, ignore_errors=True)
        line = f"{path.name}: {rows} ř. | načtení {elapsed:.2f} s, lag smyčky max {lag:.2f} s"
        if args.parity:
            table = pq.read_table(path, schema=schema)
            _, dropped = dedupe_last(table.to_pylist(), SNAPSHOT_KEY)
            keys = buffer._key_column(table, SNAPSHOT_KEY)
            distinct = pc.count_distinct(keys, mode="all").as_py()
            upsert = _upsert_rows(table)
            new, old = _write_with(path, upsert, old=False), _write_with(path, upsert, old=True)
            line += (
                f" | duplicit stará {dropped}, nová {table.num_rows - distinct}"
                f" | upsert {len(upsert)} ř.: shoda {new.equals(old)} ({new.num_rows} ř.)"
            )
        print(line, flush=True)


if __name__ == "__main__":
    asyncio.run(main())
