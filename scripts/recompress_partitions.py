"""Rekomprese starých partic enginu na zstd 1 + BYTE_STREAM_SPLIT (#1338 C5, dodatek ADR-0029).

Engine od C1 (#1949) zapisuje partice volbami `parquet_store.partition_write_options`,
partice zapsané dřív jsou snappy. Skript je jednorázově přepíše týmiž volbami,
aby první snapshot restic (F7a #1804) nenesl data dvakrát. Obsah se nemění:
každý přepis se před `os.replace` přečte zpátky a porovná bitově s originálem.

Rozsah: partice enginu pod `snapshots/`, `trades/` a `derived/` kromě
`derived/sentiment/` (zapisuje news-engine snappy, C1). Volby zápisu se berou ze
schématu souboru, ne z dnešního schématu řady: starší partice mají starší
schéma a obsah musí zůstat bitově týž.

Vynechá se:
- partice dne ≥ UTC den začátku poslední seance (`protected_from`): engine je
  drží v bufferu a přepisuje celé, o víkendu i partici běžícího UTC dne;
- soubor, který už je zstd: opakovaný běh dorovná jen nové snappy partice;
- prázdná partice a soubor bez dne v názvu.

Režimy:
- výchozí `--dry-run` nic nezapisuje: souhrn kandidátů a objemu, vzorek
  (`--sample-every`) přepsaný v paměti a ověřený, z něj odhad objemu a doby
  běhu; `--list-out` uloží seznam kandidátů pro zálohu;
- `--apply --manifest SHA256SUMS` přepíše jen soubory z manifestu zálohy, jejichž
  bajty mají v manifestu týž SHA-256. Kopii zálohy skript nečte, ověřuje ji
  předem `sha256sum -c` (ADMIN-MANUAL kap. 6);
- `--verify-backup DIR --manifest SHA256SUMS` po běhu porovná každý soubor
  manifestu se zálohou (bitová shoda obsahu, kodek). Soubor, který má dál bajty
  zálohy (běh zastavený bránou, soubor vynechaný), je nehotový a dá kód 1.
  Úspěch je podmínkou smazání zálohy.

Přechod souboru při `--apply`: bajty → SHA-256 proti manifestu → přepis v paměti
→ bitová shoda a kodek → dočasný soubor vedle originálu s fsync → jeho bajty =
ověřený přepis → originál se mezitím nezměnil (mtime a velikost) → mtime originálu na
nový soubor → `os.replace`. Chyba = hlášení, dočasný soubor pryč, originál beze
změny, návratový kód 1.

Běží jen při zavřeném trhu s rezervou `OPEN_HEADROOM` do otevření. Brána se
kontroluje i před každým souborem, takže se běh před otevřením sám zastaví.
Spouští se v image enginu nad bind mountem (`docker run --rm`; na PC Řízený
přístup ke složkám blokuje zápis pwsh do `data/` a pyarrow hostitele nemusí
odpovídat image), postup v ADMIN-MANUAL kap. 6.
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import os
import sys
import time
from collections import Counter
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq

from gexlens_engine.compute.marketclock import is_market_closed
from gexlens_engine.compute.settle import (
    is_trading_session,
    session_bounds,
    trading_session_date,
)
from gexlens_engine.storage.parquet_store import (
    PARTITION_COMPRESSION,
    partition_day,
    partition_write_options,
)

#: Kořeny partic enginu v `data/` (zápis `_PartitionBuffer._write`)
ROOTS = ("snapshots", "trades", "derived")
#: Partice jiného zapisovače pod kořeny enginu: news-engine `sentindex_job`
#: zůstává u snappy (C1) a dnešní partici přepisuje celou
EXCLUDED: tuple[tuple[str, ...], ...] = (("derived", "sentiment"),)
#: Rezerva do otevření trhu. Partice se přepíše za jednotky sekund, rezerva
#: drží běh dál od otevření i s pomalým bind mountem (jako purge retence)
OPEN_HEADROOM = dt.timedelta(minutes=15)
#: Značka dočasného souboru `<jméno>.c5-<pid>.tmp`. Engine píše `<jméno>.<pid>.tmp`
#: a každý kontejner má vlastní jmenný prostor PID s malými čísly, takže se pid
#: enginu a skriptu může shodovat; jména se proto lišit musí. Vzor
#: `<jméno>.*.tmp` zůstává, takže osiřelý soubor uklidí i engine.
TMP_TAG = "c5"
#: Kodek v metadatech Parquetu (`ColumnChunkMetaData.compression`)
CODEC = PARTITION_COMPRESSION.upper()
BSS = "BYTE_STREAM_SPLIT"
PROGRESS_EVERY_S = 60.0

EXIT_OK = 0
EXIT_FAILED = 1
EXIT_REFUSED = 2

REWRITTEN = "přepsáno"
SKIP_COMPRESSED = "už zstd"
SKIP_EMPTY = "prázdná"
SKIP_NO_DAY = "bez dne v názvu"
SKIP_SESSION = "poslední seance"
SKIP_CHANGED = "změněn od zálohy"
SKIP_FOREIGN = "mimo partice enginu"

Clock = Callable[[], dt.datetime]


class RecompressError(Exception):
    """Soubor se nepřepsal, originál zůstal beze změny."""


class ManifestError(Exception):
    """Manifest zálohy nejde použít."""


def protected_from(now: dt.datetime) -> dt.date:
    """První UTC den, jehož partice skript nepřepíše: den začátku poslední seance.

    Seance obchodního dne D leží ve dvou UTC particích (D−1 od 17:00 CT a D,
    #1002, #1390). Engine je drží v bufferu a přepisuje celé. Mimo obchodní den
    (víkend, svátek) se jde zpět k poslední seanci s US seancí, takže o víkendu
    zůstane i čtvrteční partice páteční seance a partice víkendu, do kterých
    engine píše dál. Svátek posune hranici do minulosti, nikdy dopředu.
    """
    session = trading_session_date(now)
    while not is_trading_session(session):
        session -= dt.timedelta(days=1)
    return session_bounds(session)[0].date()


def market_gate(now: dt.datetime) -> str | None:
    """Důvod, proč teď nepřepisovat, nebo None (trh zavřený i za `OPEN_HEADROOM`)."""
    if not is_market_closed(now):
        return "trh je otevřený"
    if not is_market_closed(now + OPEN_HEADROOM):
        minutes = int(OPEN_HEADROOM.total_seconds() // 60)
        return f"trh se otevře do {minutes} min"
    return None


def is_engine_partition(rel: Path) -> bool:
    """Relativní cesta leží pod kořenem enginu a ne pod cizím zapisovačem."""
    if not rel.parts or rel.parts[0] not in ROOTS or rel.suffix != ".parquet":
        return False
    return not any(rel.parts[: len(prefix)] == prefix for prefix in EXCLUDED)


def iter_partitions(data: Path) -> Iterator[Path]:
    """Relativní cesty partic enginu v `data`, seřazené."""
    for root in ROOTS:
        base = data / root
        if not base.is_dir():
            continue
        for path in sorted(base.rglob("*.parquet")):
            rel = path.relative_to(data)
            if is_engine_partition(rel) and path.is_file():
                yield rel


def is_compressed(meta: pq.FileMetaData) -> bool:
    """Všechny sloupce všech skupin řádků mají kodek enginu."""
    return all(
        meta.row_group(group).column(index).compression == CODEC
        for group in range(meta.num_row_groups)
        for index in range(meta.num_columns)
    )


def skip_reason(meta: pq.FileMetaData) -> str | None:
    """Proč soubor nepřepisovat podle jeho metadat; None = kandidát."""
    if meta.num_rows == 0:
        return SKIP_EMPTY
    if is_compressed(meta):
        return SKIP_COMPRESSED
    return None


_BITS = {16: pa.int16(), 32: pa.int32(), 64: pa.int64()}


def _same_array(left: pa.Array, right: pa.Array) -> bool:
    """Bitová shoda pole: float jako bitové vzory (NaN, −0,0), seznam po prvcích.

    `Array.equals` bere NaN ≠ NaN a −0,0 = 0,0, proto float a prvky seznamů
    čísel jdou přes pohled na celá čísla téže šířky se stejnou maskou null.
    """
    if not left.type.equals(right.type) or len(left) != len(right):
        return False
    if not left.is_null().equals(right.is_null()):
        return False
    if pa.types.is_floating(left.type):
        bits = _BITS[left.type.bit_width]
        return bool(left.view(bits).equals(right.view(bits)))
    if pa.types.is_list(left.type) or pa.types.is_large_list(left.type):
        return bool(left.value_lengths().equals(right.value_lengths())) and _same_array(
            left.flatten(), right.flatten()
        )
    return bool(left.equals(right))


def table_difference(original: pa.Table, written: pa.Table) -> str | None:
    """První rozdíl obsahu (schéma s metadaty, počet a pořadí řádků, bity), jinak None."""
    if not original.schema.equals(written.schema, check_metadata=True):
        return "schéma se liší"
    if original.num_rows != written.num_rows:
        return f"počet řádků {original.num_rows} → {written.num_rows}"
    for name in original.column_names:
        left = original.column(name).combine_chunks()
        right = written.column(name).combine_chunks()
        if not _same_array(left, right):
            return f"sloupec {name} se liší"
    return None


def layout_problem(meta: pq.FileMetaData, options: dict[str, Any]) -> str | None:
    """Přepis musí mít kodek enginu všude a BSS právě u sloupců z voleb zápisu."""
    split = set(options["use_byte_stream_split"])
    for group in range(meta.num_row_groups):
        row_group = meta.row_group(group)
        for index in range(meta.num_columns):
            column = row_group.column(index)
            if column.compression != CODEC:
                return f"{column.path_in_schema}: kodek {column.compression}"
            if (column.path_in_schema in split) != (BSS in column.encodings):
                return f"{column.path_in_schema}: kódování {column.encodings}"
    return None


def encode(raw: bytes) -> bytes:
    """Přepis partice volbami enginu, ověřený proti originálu; jinak RecompressError."""
    original = pq.read_table(pa.BufferReader(raw))
    options = partition_write_options(original.schema)
    sink = pa.BufferOutputStream()
    pq.write_table(original, sink, **options)
    encoded: bytes = sink.getvalue().to_pybytes()
    problem = layout_problem(pq.read_metadata(pa.BufferReader(encoded)), options)
    if problem is None:
        problem = table_difference(original, pq.read_table(pa.BufferReader(encoded)))
    if problem is not None:
        raise RecompressError(f"přepis není shodný s originálem: {problem}")
    return encoded


def read_manifest(path: Path) -> dict[Path, str]:
    """Výstup `sha256sum` (`<hash>  <cesta>` nebo `<hash> *<cesta>`) → {cesta: hash}."""
    entries: dict[Path, str] = {}
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError as exc:
        raise ManifestError(f"manifest {path} nejde přečíst: {exc}") from exc
    for number, line in enumerate(lines, 1):
        if not line.strip():
            continue
        digest, separator, name = line.partition(" ")
        valid = len(digest) == 64 and all(char in "0123456789abcdefABCDEF" for char in digest)
        if not valid or not separator or name[:1] not in (" ", "*") or len(name) < 2:
            raise ManifestError(f"{path}:{number}: řádek není výstup sha256sum")
        rel = Path(name[1:])
        if rel.is_absolute() or ".." in rel.parts:
            raise ManifestError(f"{path}:{number}: cesta {rel} není relativní k data/")
        entries[rel] = digest.lower()
    if not entries:
        raise ManifestError(f"manifest {path} je prázdný")
    return entries


def _discard(tmp: Path) -> None:
    try:
        tmp.unlink(missing_ok=True)
    except OSError as exc:
        print(f"VAROVÁNÍ dočasný soubor {tmp} nejde smazat: {exc}", file=sys.stderr)


@dataclass(frozen=True)
class Outcome:
    status: str
    before: int
    after: int = 0


def recompress(path: Path, expected_sha256: str) -> Outcome:
    """Přepíše jednu partici. RecompressError = originál zůstal beze změny."""
    stat = path.stat()
    raw = path.read_bytes()
    reason = skip_reason(pq.read_metadata(pa.BufferReader(raw)))
    if reason is not None:
        return Outcome(reason, len(raw))
    if hashlib.sha256(raw).hexdigest() != expected_sha256:
        return Outcome(SKIP_CHANGED, len(raw))
    encoded = encode(raw)
    tmp = path.with_name(f"{path.name}.{TMP_TAG}-{os.getpid()}.tmp")
    try:
        # Data na disk před `os.replace`: bez fsync může pád stroje nechat pod
        # jménem partice soubor plný nul (trades 7. 9. 2026, #1954)
        with tmp.open("wb") as handle:
            handle.write(encoded)
            handle.flush()
            os.fsync(handle.fileno())
        if tmp.read_bytes() != encoded:
            raise RecompressError("dočasný soubor se nepřečetl tak, jak se zapsal")
        current = path.stat()
        if (current.st_mtime_ns, current.st_size) != (stat.st_mtime_ns, stat.st_size):
            raise RecompressError("originál se během přepisu změnil")
        # Čas posledního zápisu dat zůstává (dodatek ADR-0029, C5)
        os.utime(tmp, ns=(stat.st_atime_ns, stat.st_mtime_ns))
        os.replace(tmp, path)
    except OSError as exc:
        _discard(tmp)
        raise RecompressError(f"zápis selhal: {exc}") from exc
    except BaseException:
        _discard(tmp)
        raise
    return Outcome(REWRITTEN, len(raw), len(encoded))


def remove_own_tmp(data: Path) -> list[Path]:
    """Smaže osiřelé dočasné soubory skriptu (`*.c5-<pid>.tmp`); cizí nechá být."""
    removed = []
    for root in ROOTS:
        base = data / root
        if base.is_dir():
            for tmp in sorted(base.rglob(f"*.parquet.{TMP_TAG}-*.tmp")):
                tmp.unlink()
                removed.append(tmp)
    return removed


@dataclass
class Totals:
    files: Counter[str] = field(default_factory=Counter)
    before: Counter[str] = field(default_factory=Counter)
    after: Counter[str] = field(default_factory=Counter)
    skipped: Counter[str] = field(default_factory=Counter)
    errors: list[str] = field(default_factory=list)

    def error(self, rel: Path, message: str) -> None:
        line = f"{rel.as_posix()}: {message}"
        self.errors.append(line)
        print(f"CHYBA {line}", file=sys.stderr, flush=True)


def _gb(value: float) -> str:
    return f"{value / 1e9:.2f} GB"


def _print_kinds(label: str, totals: Totals) -> None:
    for kind in ROOTS:
        if totals.files[kind]:
            line = f"  {label} {kind}: {totals.files[kind]} souborů, {_gb(totals.before[kind])}"
            if totals.after[kind]:
                after = totals.after[kind]
                saved = 1 - after / totals.before[kind]
                line += f" → {_gb(after)} (−{saved:.1%})"
            print(line)


def _print_skipped(totals: Totals) -> None:
    if totals.skipped:
        print("  přeskočeno: " + ", ".join(f"{k} {v}" for k, v in sorted(totals.skipped.items())))


def run_dry(data: Path, now: dt.datetime, sample_every: int, list_out: Path | None) -> int:
    """Souhrn bez zápisu do `data/`; vzorek přepsaný v paměti a ověřený."""
    cutoff = protected_from(now)
    gate = market_gate(now)
    print(f"Rekomprese partic (#1338 C5) — dry-run, data {data}")
    print(f"  vynechají se partice dne ≥ {cutoff} (poslední seance)")
    print(f"  ostrý běh teď: {'odmítne se — ' + gate if gate else 'trh zavřený, smí'}")
    totals = Totals()
    candidates: list[Path] = []
    sample_before: Counter[str] = Counter()
    sample_after: Counter[str] = Counter()
    sample_seconds = 0.0
    for rel in iter_partitions(data):
        day = partition_day(rel)
        if day is None:
            totals.skipped[SKIP_NO_DAY] += 1
            continue
        if day >= cutoff:
            totals.skipped[SKIP_SESSION] += 1
            continue
        path = data / rel
        try:
            reason = skip_reason(pq.read_metadata(path))
        except (OSError, pa.ArrowException) as exc:
            totals.error(rel, f"metadata nejdou přečíst: {exc}")
            continue
        if reason is not None:
            totals.skipped[reason] += 1
            continue
        kind = rel.parts[0]
        size = path.stat().st_size
        candidates.append(rel)
        totals.files[kind] += 1
        totals.before[kind] += size
        if sample_every > 0 and (len(candidates) - 1) % sample_every == 0:
            started = time.perf_counter()
            try:
                raw = path.read_bytes()
                encoded = encode(raw)
            except (OSError, pa.ArrowException, RecompressError) as exc:
                totals.error(rel, str(exc))
                continue
            sample_seconds += time.perf_counter() - started
            sample_before[kind] += len(raw)
            sample_after[kind] += len(encoded)
    if list_out is not None:
        list_out.write_text("".join(f"{rel.as_posix()}\n" for rel in candidates), encoding="utf-8")
        print(f"  seznam kandidátů ({len(candidates)}): {list_out}")
    _print_kinds("kandidáti", totals)
    _print_skipped(totals)
    sampled = sum(sample_before.values())
    if sampled:
        estimate = sum(
            totals.before[kind] * sample_after[kind] / sample_before[kind] for kind in sample_before
        )
        unsampled = sum(totals.before[kind] for kind in ROOTS if not sample_before[kind])
        total = sum(totals.before.values())
        print(
            f"  vzorek: {_gb(sampled)} → {_gb(sum(sample_after.values()))}, "
            f"bitově shodný, {sample_seconds:.1f} s"
        )
        print(
            f"  odhad po: {_gb(estimate + unsampled)} z {_gb(total)}; "
            f"doba přepisu bez zápisu na disk ~{total / sampled * sample_seconds / 60:.0f} min"
        )
    return EXIT_FAILED if totals.errors else EXIT_OK


def run_apply(data: Path, manifest: dict[Path, str], clock: Clock) -> int:
    """Přepíše soubory manifestu; před každým souborem znovu brána trhu."""
    started_at = clock()
    cutoff = protected_from(started_at)
    print(f"Rekomprese partic (#1338 C5) — apply, data {data}, {len(manifest)} souborů manifestu")
    print(f"  vynechají se partice dne ≥ {cutoff} (poslední seance)")
    for tmp in remove_own_tmp(data):
        print(f"  uklizen osiřelý dočasný soubor {tmp}")
    totals = Totals()
    stopped: str | None = None
    started = last_report = time.monotonic()
    for done, (rel, digest) in enumerate(sorted(manifest.items()), 1):
        gate = market_gate(clock())
        if gate is not None:
            stopped = gate
            break
        day = partition_day(rel)
        if not is_engine_partition(rel):
            totals.skipped[SKIP_FOREIGN] += 1
            continue
        if day is None:
            totals.skipped[SKIP_NO_DAY] += 1
            continue
        if day >= cutoff:
            totals.skipped[SKIP_SESSION] += 1
            continue
        try:
            outcome = recompress(data / rel, digest)
        except (OSError, pa.ArrowException, RecompressError) as exc:
            totals.error(rel, str(exc))
            continue
        if outcome.status != REWRITTEN:
            totals.skipped[outcome.status] += 1
            continue
        kind = rel.parts[0]
        totals.files[kind] += 1
        totals.before[kind] += outcome.before
        totals.after[kind] += outcome.after
        if time.monotonic() - last_report >= PROGRESS_EVERY_S:
            last_report = time.monotonic()
            print(
                f"  … {done}/{len(manifest)} souborů, {_gb(sum(totals.before.values()))} → "
                f"{_gb(sum(totals.after.values()))}, {(last_report - started) / 60:.0f} min",
                flush=True,
            )
    _print_kinds("přepsáno", totals)
    _print_skipped(totals)
    print(f"  doba {(time.monotonic() - started) / 60:.1f} min, chyb {len(totals.errors)}")
    if stopped is not None:
        print(f"  ZASTAVENO před dokončením: {stopped}; zbytek dorovná další běh")
    return EXIT_FAILED if totals.errors or stopped else EXIT_OK


def run_verify(data: Path, backup: Path, manifest: dict[Path, str]) -> int:
    """Každý soubor manifestu: záloha = manifest, obsah v `data/` = záloha bitově."""
    print(f"Ověření rekomprese (#1338 C5) — data {data}, záloha {backup}")
    totals = Totals()
    for rel, digest in sorted(manifest.items()):
        try:
            saved = (backup / rel).read_bytes()
            current = (data / rel).read_bytes()
        except OSError as exc:
            totals.error(rel, f"soubor nejde přečíst: {exc}")
            continue
        if hashlib.sha256(saved).hexdigest() != digest:
            totals.error(rel, "záloha nesedí s manifestem")
            continue
        if current == saved:
            totals.skipped["nepřepsáno (bajty zálohy)"] += 1
            continue
        try:
            difference = table_difference(
                pq.read_table(pa.BufferReader(saved)), pq.read_table(pa.BufferReader(current))
            )
            compressed = is_compressed(pq.read_metadata(pa.BufferReader(current)))
        except pa.ArrowException as exc:
            totals.error(rel, f"parquet nejde přečíst: {exc}")
            continue
        if difference is not None:
            totals.error(rel, f"obsah se liší od zálohy: {difference}")
        elif not compressed:
            totals.error(rel, "obsah shodný, ale soubor není zstd")
        else:
            kind = rel.parts[0]
            totals.files[kind] += 1
            totals.before[kind] += len(saved)
            totals.after[kind] += len(current)
    _print_kinds("shodné a zstd", totals)
    _print_skipped(totals)
    unfinished = sum(totals.skipped.values())
    if unfinished:
        print(f"  NEHOTOVO: {unfinished} souborů má dál bajty zálohy; dorovná je další --apply")
    print(f"  chyb {len(totals.errors)}")
    return EXIT_FAILED if totals.errors or unfinished else EXIT_OK


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Rekomprese starých partic enginu na zstd 1 + BSS (#1338 C5)."
    )
    parser.add_argument("--data", type=Path, required=True, help="kořen data/ (partice enginu)")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="výchozí: nic nezapisuje")
    mode.add_argument("--apply", action="store_true", help="přepsat soubory z --manifest")
    mode.add_argument(
        "--verify-backup", type=Path, metavar="DIR", help="porovnat data/ se zálohou v DIR"
    )
    parser.add_argument("--manifest", type=Path, help="sha256sum originálů (cesty vůči data/)")
    parser.add_argument("--list-out", type=Path, help="dry-run: seznam kandidátů pro zálohu")
    parser.add_argument(
        "--sample-every",
        type=int,
        default=50,
        help="dry-run: v paměti přepsat každý N-tý kandidát (0 = žádný)",
    )
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None, clock: Clock | None = None) -> int:
    args = parse_args(argv)
    now: Clock = clock or (lambda: dt.datetime.now(dt.UTC))
    data: Path = args.data
    if not data.is_dir():
        print(f"ODMÍTNUTO: {data} není adresář", file=sys.stderr)
        return EXIT_REFUSED
    if not (args.apply or args.verify_backup):
        return run_dry(data, now(), args.sample_every, args.list_out)
    if args.manifest is None:
        print("ODMÍTNUTO: --apply a --verify-backup potřebují --manifest zálohy", file=sys.stderr)
        return EXIT_REFUSED
    try:
        manifest = read_manifest(args.manifest)
    except ManifestError as exc:
        print(f"ODMÍTNUTO: {exc}", file=sys.stderr)
        return EXIT_REFUSED
    if args.verify_backup:
        return run_verify(data, args.verify_backup, manifest)
    gate = market_gate(now())
    if gate is not None:
        print(f"ODMÍTNUTO: {gate} (#1338 C5 běží jen při zavřeném trhu)", file=sys.stderr)
        return EXIT_REFUSED
    return run_apply(data, manifest, now)


if __name__ == "__main__":
    sys.exit(main())
