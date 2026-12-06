"""Rekomprese starých partic `scripts/recompress_partitions.py` (#1338 C5, dodatek ADR-0029).

Staré partice (snappy, jak je psal engine před C1) se přepíší volbami enginu
a obsah zůstane bitově týž. Nic se nepřepíše bez zálohy s manifestem, za
otevřeného trhu, v particích běžící nebo poslední seance ani když se originál
mezitím změnil; chyba zápisu nechá originál beze změny.
"""

from __future__ import annotations

import datetime as dt
import errno
import hashlib
import importlib.util
import os
import sys
from collections.abc import Callable, Iterator
from dataclasses import asdict
from pathlib import Path
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from gexlens_engine.config import Settings
from gexlens_engine.storage.parquet_store import (
    LEVELS_SCHEMA,
    GexProfileRow,
    LadderRow,
    SnapshotRow,
    SnapshotWriter,
    TastyTradeRow,
    partition_write_options,
)

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "recompress_partitions.py"
#: Sobota 5. 12. 2026 odpoledne: poslední seance je páteční (čt 23:00 – pá 22:00 UTC)
SATURDAY = dt.datetime(2026, 12, 5, 14, 0, tzinfo=dt.UTC)
#: Pondělí 7. 12. 2026 v US RTH
MONDAY_RTH = dt.datetime(2026, 12, 7, 15, 0, tzinfo=dt.UTC)
OLD_DAYS = (dt.date(2026, 11, 30), dt.date(2026, 12, 1), dt.date(2026, 12, 2))
#: Partice páteční seance (čt a pá), víkendu a pondělní seance
SESSION_DAYS = (
    dt.date(2026, 12, 3),
    dt.date(2026, 12, 4),
    dt.date(2026, 12, 5),
    dt.date(2026, 12, 7),
)
EXPIRY = "20261204"
#: Hodnoty, které musí projít bitově: záporná nula, nekonečna, subnormální
#: a největší double, NaN a null
SPECIAL = (-0.0, float("inf"), float("-inf"), 5e-324, 1.7976931348623157e308, float("nan"), None)
LEGACY = Path("snapshots/ES/20261127/2026-11-26.parquet")
EMPTY = Path(f"derived/ES/{EXPIRY}/levels/2026-11-30.parquet")
SENTIMENT = Path("derived/sentiment/ES/2026-12-01.parquet")
ZSTD = Path(f"snapshots/NQ/{EXPIRY}/2026-11-30.parquet")


@pytest.fixture(scope="module")
def mod() -> Any:
    spec = importlib.util.spec_from_file_location("recompress_partitions", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def at(day: dt.date, hour: int, minute: int = 0) -> dt.datetime:
    return dt.datetime.combine(day, dt.time(hour, minute), dt.UTC)


def snapshot_rows(day: dt.date) -> list[SnapshotRow]:
    return [
        SnapshotRow(
            ts_min=at(day, 15),
            strike=6800.0 + 5 * index,
            right="C" if index % 2 else "P",
            bid=10.0 + index,
            ask=10.5 + index,
            last=None,
            volume=100.0,
            iv=SPECIAL[index % len(SPECIAL)],
            delta=0.123456789012345 * (index + 1),
            gamma=0.01,
            theta=-0.5,
            vega=1.2,
            oi=1500.0,
            stale_age=0.0,
        )
        for index in range(8)
    ]


def profile_rows(day: dt.date) -> list[GexProfileRow]:
    values = [value for value in SPECIAL if value is not None]
    return [
        GexProfileRow(
            ts_min=at(day, 15, minute),
            grid_start=6700.0,
            grid_step=0.25,
            values=[*values, 1.23456789e9 * minute] if minute else [],
        )
        for minute in range(3)
    ]


def ladder_rows(day: dt.date) -> list[LadderRow]:
    return [
        LadderRow(
            ts_min=at(day, 15, minute),
            call_strikes=[6850.0, 6812.5],
            call_shares=[0.4, 0.3333333333333333],
            put_strikes=[6750.0] if minute else [],
            put_shares=[-0.0] if minute else [],
        )
        for minute in range(2)
    ]


def forward_rows(day: dt.date) -> list[dict[str, object]]:
    return [
        {
            "day": (day + dt.timedelta(days=offset)).isoformat(),
            "grid_start": 6700.0,
            "grid_step": 0.25,
            "values": [1.5e9, float("nan"), -0.0, 5e-324],
            "dropped_expiries": ["20261204"] if offset else [],
            "dropped_share": float("nan") if offset == 0 else 0.125,
            "iv_fallback_share": 0.0,
            "computed_ts": at(day, 14, 5),
        }
        for offset in (1, 2)
    ]


def trade_rows(day: dt.date) -> list[TastyTradeRow]:
    return [
        TastyTradeRow(
            ts=at(day, 15) + dt.timedelta(seconds=(7 * index) % 5),
            streamer_symbol="/ESZ26:XCME",
            price=6800.25 + 0.25 * (index % 3),
            size=SPECIAL[index % len(SPECIAL)],
            aggressor=("BUY", "SELL", None)[index % 3],
            spread_leg=index % 4 == 0,
            eth=None,
        )
        for index in range(10)
    ]


def to_snappy(path: Path) -> None:
    """Partice tak, jak ji psal engine před C1: výchozí pyarrow (snappy, slovník všude)."""
    pq.write_table(pq.read_table(path), path)


def build_tree(root: Path) -> Path:
    """Strom `data/` se starými snappy particemi, particemi seance a soubory mimo rozsah."""
    data = root / "data"
    writer = SnapshotWriter(Settings(data_dir=data))
    for day in OLD_DAYS + SESSION_DAYS:
        for path in (
            writer.write_minute("ES", EXPIRY, day, snapshot_rows(day)),
            writer.write_gexprofile("ES", EXPIRY, day, profile_rows(day)),
            writer.write_ladder("ES", EXPIRY, day, ladder_rows(day)),
            writer.write_gexforward("ES", day, forward_rows(day)),
            writer.write_tasty_trades("ES", day, trade_rows(day)),
        ):
            to_snappy(path)
    # Partice zapsaná už enginem s C1
    writer.write_minute("NQ", EXPIRY, OLD_DAYS[0], snapshot_rows(OLD_DAYS[0]))
    # Starší schéma řady: snapshot bez sloupce stale_age
    legacy = pa.Table.from_pylist(
        [
            {key: value for key, value in asdict(row).items() if key != "stale_age"}
            for row in snapshot_rows(dt.date(2026, 11, 26))
        ]
    )
    (data / LEGACY).parent.mkdir(parents=True)
    pq.write_table(legacy, data / LEGACY)
    (data / EMPTY).parent.mkdir(parents=True)
    pq.write_table(LEVELS_SCHEMA.empty_table(), data / EMPTY)
    # news-engine (sentindex_job) zůstává snappy
    (data / SENTIMENT).parent.mkdir(parents=True)
    pq.write_table(pa.table({"ts_min": [at(OLD_DAYS[1], 15)], "value": [0.5]}), data / SENTIMENT)
    return data


def expected_candidates(data: Path) -> list[Path]:
    rels = [LEGACY]
    old = {day.isoformat() for day in OLD_DAYS}
    for path in data.rglob("*.parquet"):
        rel = path.relative_to(data)
        if rel.stem in old and rel not in (EMPTY, ZSTD, SENTIMENT):
            rels.append(rel)
    return sorted(rels)


def state(data: Path) -> dict[Path, tuple[bytes, int]]:
    """Bajty a mtime každého souboru stromu."""
    return {
        path.relative_to(data): (path.read_bytes(), path.stat().st_mtime_ns)
        for path in data.rglob("*")
        if path.is_file()
    }


def backup(data: Path, rels: list[Path], target: Path) -> Path:
    """Záloha jako v ADMIN-MANUAL kap. 6: sha256sum originálů a kopie se stejnými cestami."""
    lines = []
    for rel in rels:
        raw = (data / rel).read_bytes()
        copy = target / "data" / rel
        copy.parent.mkdir(parents=True, exist_ok=True)
        copy.write_bytes(raw)
        lines.append(f"{hashlib.sha256(raw).hexdigest()}  {rel.as_posix()}\n")
    manifest = target / "SHA256SUMS"
    manifest.write_text("".join(lines), encoding="utf-8")
    return manifest


def fixed(now: dt.datetime) -> Callable[[], dt.datetime]:
    return lambda: now


def codecs(path: Path) -> set[str]:
    meta = pq.ParquetFile(path).metadata
    return {
        meta.row_group(group).column(index).compression
        for group in range(meta.num_row_groups)
        for index in range(meta.num_columns)
    }


def split_paths(path: Path) -> set[str]:
    meta = pq.ParquetFile(path).metadata
    return {
        meta.row_group(group).column(index).path_in_schema
        for group in range(meta.num_row_groups)
        for index in range(meta.num_columns)
        if "BYTE_STREAM_SPLIT" in meta.row_group(group).column(index).encodings
    }


def float_paths(schema: pa.Schema) -> set[str]:
    paths = set()
    for field in schema:
        if pa.types.is_floating(field.type):
            paths.add(field.name)
        elif pa.types.is_list(field.type) and pa.types.is_floating(field.type.value_type):
            paths.add(f"{field.name}.list.element")
    return paths


def assert_identical(actual: pa.Table, expected: pa.Table) -> None:
    """Nezávisle na skriptu: schéma s metadaty, pořadí řádků, float jako 64bitové vzory."""
    assert actual.schema.equals(expected.schema, check_metadata=True)
    assert actual.num_rows == expected.num_rows
    for name in expected.column_names:
        left = actual.column(name).combine_chunks()
        right = expected.column(name).combine_chunks()
        if pa.types.is_list(right.type):
            assert left.value_lengths().equals(right.value_lengths()), name
            left, right = left.flatten(), right.flatten()
        assert left.is_null().equals(right.is_null()), name
        if pa.types.is_floating(right.type):
            left, right = left.view(pa.int64()), right.view(pa.int64())
        assert left.equals(right), name


@pytest.fixture()
def tree(tmp_path: Path) -> Iterator[Path]:
    yield build_tree(tmp_path)


def dry_run(mod: Any, data: Path, tmp_path: Path, now: dt.datetime = SATURDAY) -> list[Path]:
    listing = tmp_path / "kandidati.txt"
    argv = ["--data", str(data), "--list-out", str(listing), "--sample-every", "1"]
    assert mod.main(argv, clock=fixed(now)) == mod.EXIT_OK
    return [Path(line) for line in listing.read_text(encoding="utf-8").splitlines()]


def apply(mod: Any, data: Path, manifest: Path, clock: Callable[[], dt.datetime]) -> int:
    argv = ["--data", str(data), "--apply", "--manifest", str(manifest)]
    return int(mod.main(argv, clock=clock))


@pytest.mark.parametrize(
    ("now", "first_protected"),
    [
        pytest.param(SATURDAY, dt.date(2026, 12, 3), id="sobota-patecni-seance-od-ctvrtka"),
        pytest.param(
            dt.datetime(2026, 12, 6, 20, 0, tzinfo=dt.UTC),
            dt.date(2026, 12, 3),
            id="nedele-pred-otevrenim",
        ),
        pytest.param(
            dt.datetime(2026, 12, 4, 22, 30, tzinfo=dt.UTC),
            dt.date(2026, 12, 3),
            id="patek-po-zavreni",
        ),
        pytest.param(
            dt.datetime(2026, 12, 7, 22, 30, tzinfo=dt.UTC),
            dt.date(2026, 12, 6),
            id="pondeli-v-pauze-seance-od-nedele",
        ),
        pytest.param(
            dt.datetime(2026, 12, 26, 12, 0, tzinfo=dt.UTC),
            dt.date(2026, 12, 23),
            id="sobota-po-svatku-25-12",
        ),
    ],
)
def test_hranice_bezici_a_posledni_seance(
    mod: Any, now: dt.datetime, first_protected: dt.date
) -> None:
    """Obě UTC partice poslední seance a všechno po nich zůstávají enginu."""
    assert mod.protected_from(now) == first_protected


def test_brana_trhu(mod: Any) -> None:
    assert mod.market_gate(SATURDAY) is None
    assert mod.market_gate(MONDAY_RTH) == "trh je otevřený"
    # Neděle 22:50 UTC, Globex otevírá v 23:00 UTC (17:00 CST)
    near_open = dt.datetime(2026, 12, 6, 22, 50, tzinfo=dt.UTC)
    assert mod.market_gate(near_open) == "trh se otevře do 15 min"


def test_dry_run_nic_nezapise_a_vypise_kandidaty(
    mod: Any, tree: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    before = state(tree)

    candidates = dry_run(mod, tree, tmp_path)

    assert state(tree) == before
    assert sorted(candidates) == expected_candidates(tree)
    out = capsys.readouterr().out
    assert "vynechají se partice dne ≥ 2026-12-03" in out
    assert "bitově shodný" in out
    assert "už zstd 1" in out and "prázdná 1" in out and "poslední seance 20" in out


def test_rekomprese_zachova_obsah_a_prepise_na_zstd_bss(
    mod: Any, tree: Path, tmp_path: Path
) -> None:
    """AC C5: každá stará partice je zstd s BSS u float sloupců a obsahem bitově týž."""
    candidates = dry_run(mod, tree, tmp_path)
    manifest = backup(tree, candidates, tmp_path / "zaloha")
    before = state(tree)

    assert apply(mod, tree, manifest, fixed(SATURDAY)) == mod.EXIT_OK

    after = state(tree)
    for rel in candidates:
        original = pq.read_table(pa.BufferReader(before[rel][0]))
        assert_identical(pq.read_table(tree / rel), original)
        assert codecs(tree / rel) == {"ZSTD"}
        assert split_paths(tree / rel) == float_paths(original.schema)
        assert after[rel][0] != before[rel][0]
        # Čas posledního zápisu dat zůstává
        assert after[rel][1] == before[rel][1]
    untouched = set(before) - set(candidates)
    assert {rel: after[rel] for rel in untouched} == {rel: before[rel] for rel in untouched}
    assert not list(tree.rglob("*.tmp"))


def test_volby_zapisu_jsou_volby_enginu(mod: Any, tree: Path, tmp_path: Path) -> None:
    """DRY: přepis nese přesně `partition_write_options` schématu souboru."""
    candidates = dry_run(mod, tree, tmp_path)
    manifest = backup(tree, candidates, tmp_path / "zaloha")
    assert apply(mod, tree, manifest, fixed(SATURDAY)) == mod.EXIT_OK

    legacy = pq.read_table(tree / LEGACY)
    assert "stale_age" not in legacy.column_names
    options = partition_write_options(legacy.schema)
    assert split_paths(tree / LEGACY) == set(options["use_byte_stream_split"])


def test_druhy_beh_nic_nezmeni(
    mod: Any, tree: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    candidates = dry_run(mod, tree, tmp_path)
    first = backup(tree, candidates, tmp_path / "z1")
    assert apply(mod, tree, first, fixed(SATURDAY)) == mod.EXIT_OK
    after_first = state(tree)
    capsys.readouterr()

    assert dry_run(mod, tree, tmp_path) == []
    # Týž manifest i manifest nových bajtů: všechno se přeskočí jako už zstd
    assert apply(mod, tree, first, fixed(SATURDAY)) == mod.EXIT_OK
    again = backup(tree, candidates, tmp_path / "z2")
    assert apply(mod, tree, again, fixed(SATURDAY)) == mod.EXIT_OK

    assert state(tree) == after_first
    assert "změněn od zálohy" not in capsys.readouterr().out


@pytest.mark.parametrize(
    "now",
    [
        pytest.param(SATURDAY, id="sobota"),
        pytest.param(dt.datetime(2026, 12, 6, 20, 0, tzinfo=dt.UTC), id="nedele"),
        pytest.param(dt.datetime(2026, 12, 7, 22, 30, tzinfo=dt.UTC), id="pondeli-pauza"),
    ],
)
def test_partice_posledni_seance_zustanou_nedotcene(
    mod: Any, tree: Path, tmp_path: Path, now: dt.datetime
) -> None:
    """Manifest se všemi particemi: dny od hranice se nepřepíšou (sobota, neděle, pondělí)."""
    everything = sorted(
        path.relative_to(tree) for path in tree.rglob("*.parquet") if path.is_file()
    )
    manifest = backup(tree, everything, tmp_path / "zaloha")
    before = state(tree)

    assert apply(mod, tree, manifest, fixed(now)) == mod.EXIT_OK

    after = state(tree)
    cutoff = mod.protected_from(now)
    session = [rel for rel in everything if dt.date.fromisoformat(rel.stem) >= cutoff]
    assert session
    for rel in session:
        assert after[rel] == before[rel], rel
    assert after[SENTIMENT] == before[SENTIMENT]
    assert after[ZSTD] == before[ZSTD]


def test_otevreny_trh_beh_odmitne(mod: Any, tree: Path, tmp_path: Path) -> None:
    candidates = expected_candidates(tree)
    manifest = backup(tree, candidates, tmp_path / "zaloha")
    before = state(tree)

    assert apply(mod, tree, manifest, fixed(MONDAY_RTH)) == mod.EXIT_REFUSED

    assert state(tree) == before


def test_otevreni_trhu_behem_behu_zastavi(
    mod: Any, tree: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Brána před každým souborem: po otevření se už nic nepřepíše."""
    candidates = expected_candidates(tree)
    manifest = backup(tree, candidates, tmp_path / "zaloha")
    before = state(tree)
    # main a start běhu, dva soubory, pak otevřený trh
    times = iter([SATURDAY] * 4)

    def clock() -> dt.datetime:
        return next(times, MONDAY_RTH)

    assert apply(mod, tree, manifest, clock) == mod.EXIT_FAILED

    after = state(tree)
    rewritten = [rel for rel in candidates if after[rel] != before[rel]]
    assert len(rewritten) == 2
    assert "ZASTAVENO" in capsys.readouterr().out


def test_zmeneny_original_se_neprepise(
    mod: Any, tree: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Zápis enginu mezi čtením a `os.replace`: vyhraje engine, ne starší přepis."""
    target = tree / LEGACY
    manifest = backup(tree, [LEGACY], tmp_path / "zaloha")
    newer = pq.read_table(target).slice(0, 3)
    real_encode = mod.encode

    def encode_while_engine_writes(raw: bytes) -> bytes:
        encoded: bytes = real_encode(raw)
        pq.write_table(newer, target)
        return encoded

    monkeypatch.setattr(mod, "encode", encode_while_engine_writes)

    assert apply(mod, tree, manifest, fixed(SATURDAY)) == mod.EXIT_FAILED

    assert pq.read_table(target).equals(newer)
    assert not list(target.parent.glob("*.tmp"))


def test_original_zmeneny_od_zalohy_se_preskoci(
    mod: Any, tree: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    manifest = backup(tree, [LEGACY], tmp_path / "zaloha")
    pq.write_table(pq.read_table(tree / LEGACY).slice(0, 2), tree / LEGACY)
    before = state(tree)

    assert apply(mod, tree, manifest, fixed(SATURDAY)) == mod.EXIT_OK

    assert state(tree) == before
    assert "změněn od zálohy 1" in capsys.readouterr().out


def test_chyba_zapisu_necha_original(
    mod: Any,
    tree: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """`os.replace` přes bind mount na soubor, který drží jiný proces: hlášení, originál zůstane."""
    manifest = backup(tree, [LEGACY], tmp_path / "zaloha")
    before = state(tree)

    def busy(src: str | os.PathLike[str], dst: str | os.PathLike[str]) -> None:
        raise OSError(errno.EBUSY, "Device or resource busy", str(dst))

    monkeypatch.setattr(mod.os, "replace", busy)

    assert apply(mod, tree, manifest, fixed(SATURDAY)) == mod.EXIT_FAILED

    assert state(tree) == before
    assert not list(tree.rglob("*.tmp"))
    assert f"CHYBA {LEGACY.as_posix()}: zápis selhal" in capsys.readouterr().err


def test_prepis_je_na_disku_pred_replace(
    mod: Any, tree: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """fsync dočasného souboru před `os.replace`: pád stroje nenechá partici plnou nul."""
    manifest = backup(tree, [LEGACY], tmp_path / "zaloha")
    calls: list[str] = []
    real_fsync, real_replace = os.fsync, os.replace

    def fsync(fd: int) -> None:
        calls.append("fsync")
        real_fsync(fd)

    def replace(src: str | os.PathLike[str], dst: str | os.PathLike[str]) -> None:
        calls.append("replace")
        real_replace(src, dst)

    monkeypatch.setattr(mod.os, "fsync", fsync)
    monkeypatch.setattr(mod.os, "replace", replace)

    assert apply(mod, tree, manifest, fixed(SATURDAY)) == mod.EXIT_OK

    assert calls == ["fsync", "replace"]


def test_neshodny_prepis_necha_original(
    mod: Any, tree: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Přepis, který obsah nezachová (tady chybí řádek), se nezveřejní."""
    manifest = backup(tree, [LEGACY], tmp_path / "zaloha")
    before = state(tree)
    real_write = pq.write_table

    def lossy(table: pa.Table, where: Any, **kwargs: Any) -> None:
        real_write(table.slice(0, table.num_rows - 1), where, **kwargs)

    monkeypatch.setattr(mod.pq, "write_table", lossy)

    assert apply(mod, tree, manifest, fixed(SATURDAY)) == mod.EXIT_FAILED

    assert state(tree) == before


@pytest.mark.parametrize(
    ("change", "expected"),
    [
        pytest.param(lambda v: [v[1], v[0], *v[2:]], "sloupec delta se liší", id="poradi-radku"),
        pytest.param(lambda v: [0.0, *v[1:]], "sloupec delta se liší", id="minus-nula"),
        pytest.param(lambda v: [None, *v[1:]], "sloupec delta se liší", id="nan-za-null"),
        pytest.param(lambda v: v, None, id="nan-na-stejnem-miste"),
    ],
)
def test_bitova_shoda_tabulek(
    mod: Any, change: Callable[[list[float | None]], list[float | None]], expected: str | None
) -> None:
    values: list[float | None] = [-0.0, float("nan"), 1.5, None]
    original = pa.table({"delta": pa.array(values, type=pa.float64())})
    written = pa.table({"delta": pa.array(change(values), type=pa.float64())})
    assert mod.table_difference(original, written) == expected


def test_bitova_shoda_prvku_seznamu_a_metadat(mod: Any) -> None:
    schema = pa.schema([("values", pa.list_(pa.float64()))])
    original = pa.table({"values": [[0.0, float("nan")], []]}, schema=schema)
    minus_zero = pa.table({"values": [[-0.0, float("nan")], []]}, schema=schema)
    assert mod.table_difference(original, original) is None
    assert mod.table_difference(original, minus_zero) == "sloupec values se liší"
    tagged = original.replace_schema_metadata({"zdroj": "jiný"})
    assert mod.table_difference(original, tagged) == "schéma se liší"


def test_overeni_proti_zaloze(
    mod: Any, tree: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    candidates = dry_run(mod, tree, tmp_path)
    manifest = backup(tree, candidates, tmp_path / "zaloha")
    verify = ["--data", str(tree), "--verify-backup", str(tmp_path / "zaloha" / "data")]
    verify += ["--manifest", str(manifest)]

    # Před ostrým během mají soubory bajty zálohy → nehotovo, ne úspěch
    capsys.readouterr()
    assert mod.main(verify) == mod.EXIT_FAILED
    assert f"NEHOTOVO: {len(candidates)} souborů" in capsys.readouterr().out

    assert apply(mod, tree, manifest, fixed(SATURDAY)) == mod.EXIT_OK
    assert mod.main(verify) == mod.EXIT_OK

    # Obsah v data/ se liší od zálohy → chyba
    table = pq.read_table(tree / LEGACY).slice(1)
    pq.write_table(table, tree / LEGACY, **partition_write_options(table.schema))
    assert mod.main(verify) == mod.EXIT_FAILED


def test_soubor_plny_nul_se_ohlasi_a_neprepise(
    mod: Any, tree: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Partice plná nul (trades 7. 9. 2026, #1954): CHYBA, mezi kandidáty není, bajty zůstanou."""
    zeros = Path("trades/ES/2026-11-20.parquet")
    (tree / zeros).write_bytes(bytes(4096))
    listing = tmp_path / "kandidati.txt"
    argv = ["--data", str(tree), "--list-out", str(listing), "--sample-every", "0"]

    assert mod.main(argv, clock=fixed(SATURDAY)) == mod.EXIT_FAILED
    assert f"CHYBA {zeros.as_posix()}: metadata nejdou přečíst" in capsys.readouterr().err
    assert zeros.as_posix() not in listing.read_text(encoding="utf-8").splitlines()

    manifest = backup(tree, [zeros], tmp_path / "zaloha")
    before = state(tree)
    assert apply(mod, tree, manifest, fixed(SATURDAY)) == mod.EXIT_FAILED
    assert f"CHYBA {zeros.as_posix()}" in capsys.readouterr().err
    assert state(tree) == before


def test_vlastni_osirely_tmp_se_uklidi_cizi_ne(mod: Any, tree: Path, tmp_path: Path) -> None:
    own = tree / f"{LEGACY}.c5-99.tmp"
    engine = tree / f"{LEGACY}.1.tmp"
    own.write_bytes(b"x")
    engine.write_bytes(b"y")
    manifest = backup(tree, [LEGACY], tmp_path / "zaloha")

    assert apply(mod, tree, manifest, fixed(SATURDAY)) == mod.EXIT_OK

    assert not own.exists()
    assert engine.read_bytes() == b"y"


def test_manifest_cizi_cesta_se_neprepise(mod: Any, tree: Path, tmp_path: Path) -> None:
    """Partice news-engine v manifestu zůstane snappy (C1: ostatní zapisovače)."""
    manifest = backup(tree, [SENTIMENT], tmp_path / "zaloha")
    before = state(tree)

    assert apply(mod, tree, manifest, fixed(SATURDAY)) == mod.EXIT_OK

    assert state(tree) == before


def test_bez_manifestu_nebo_se_spatnym_manifestem_odmitne(
    mod: Any, tree: Path, tmp_path: Path
) -> None:
    before = state(tree)
    assert mod.main(["--data", str(tree), "--apply"], clock=fixed(SATURDAY)) == mod.EXIT_REFUSED
    broken = tmp_path / "SHA256SUMS"
    broken.write_text("abc  snapshots/x.parquet\n", encoding="utf-8")
    assert apply(mod, tree, broken, fixed(SATURDAY)) == mod.EXIT_REFUSED
    escaping = tmp_path / "SHA256SUMS2"
    escaping.write_text(f"{'0' * 64}  ../x.parquet\n", encoding="utf-8")
    assert apply(mod, tree, escaping, fixed(SATURDAY)) == mod.EXIT_REFUSED
    assert state(tree) == before


def test_manifest_v_binarnim_rezimu_sha256sum(mod: Any, tmp_path: Path) -> None:
    manifest = tmp_path / "SHA256SUMS"
    manifest.write_text(f"{'A' * 64} *snapshots/ES/x/2026-11-30.parquet\n", encoding="utf-8")
    assert mod.read_manifest(manifest) == {Path("snapshots/ES/x/2026-11-30.parquet"): "a" * 64}
