"""Kodek partic enginu: zstd 1 + BYTE_STREAM_SPLIT float sloupců (#1338 C1, dodatek ADR-0029).

Mění se jen kodek a kódování zápisu. Obsah partice (schéma, typy, pořadí
řádků a bity hodnot) zůstává stejný a starší snappy partice ve stejném
adresáři se čtou beze změny čtenářů. Float sloupcem je i prvek seznamu čísel
(profil, pole, žebřík, forward; Rozhodnuto 4. 12. v #1094).
"""

import datetime as dt
from collections.abc import Callable
from dataclasses import asdict
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from gexlens_engine.config import Settings
from gexlens_engine.storage import parquet_store
from gexlens_engine.storage.parquet_store import (
    FEATURES_SCHEMA,
    GEXFORWARD_SCHEMA,
    GEXPROFILE_SCHEMA,
    LADDER_SCHEMA,
    SNAPSHOT_SCHEMA,
    TASTY_TRADES_SCHEMA,
    FeatureRow,
    GexProfileRow,
    LadderRow,
    SnapshotRow,
    SnapshotWriter,
    TastyTradeRow,
    partition_write_options,
    read_session_features,
)

DAY = dt.date(2026, 12, 3)
PREV = dt.date(2026, 12, 2)
EXPIRY = "20261204"
#: Hodnoty, které musí projít bitově beze změny: záporná nula, nekonečna,
#: subnormální a největší double, NaN a null
SPECIAL = (-0.0, float("inf"), float("-inf"), 5e-324, 1.7976931348623157e308, float("nan"), None)

SCHEMAS = {
    name: value for name, value in vars(parquet_store).items() if isinstance(value, pa.Schema)
}


def float_paths(schema: pa.Schema) -> set[str]:
    """Float sloupce Parquetu: float nejvyšší úrovně a prvek seznamu čísel (cesta listu)."""
    paths = set()
    for field in schema:
        if pa.types.is_floating(field.type):
            paths.add(field.name)
        elif pa.types.is_list(field.type) and pa.types.is_floating(field.type.value_type):
            paths.add(f"{field.name}.list.element")
    return paths


def assert_same_bits(left: pa.Array, right: pa.Array, name: str) -> None:
    assert left.is_null().equals(right.is_null()), name
    assert left.view(pa.int64()).equals(right.view(pa.int64())), name


def assert_identical(actual: pa.Table, expected: pa.Table) -> None:
    """Schéma, počet a pořadí řádků a bitová shoda hodnot (NaN na stejném místě je shoda).

    `Table.equals` bere NaN ≠ NaN a −0,0 = 0,0, takže float sloupce i prvky
    seznamů čísel se porovnávají jako 64bitové vzory se stejnou maskou null.
    """
    assert actual.schema.equals(expected.schema)
    assert actual.num_rows == expected.num_rows
    for name in expected.column_names:
        left = actual.column(name).combine_chunks()
        right = expected.column(name).combine_chunks()
        if pa.types.is_floating(right.type):
            assert_same_bits(left, right, name)
        elif pa.types.is_list(right.type) and pa.types.is_floating(right.type.value_type):
            assert left.is_null().equals(right.is_null()), name
            assert left.value_lengths().equals(right.value_lengths()), name
            assert_same_bits(left.flatten(), right.flatten(), name)
        else:
            assert left.equals(right), name


def codecs(path: Path) -> set[str]:
    meta = pq.ParquetFile(path).metadata
    return {
        meta.row_group(group).column(index).compression
        for group in range(meta.num_row_groups)
        for index in range(meta.num_columns)
    }


def snapshot_rows(minute: int) -> list[SnapshotRow]:
    ts = dt.datetime(2026, 12, 3, 15, minute, tzinfo=dt.UTC)
    return [
        SnapshotRow(
            ts_min=ts,
            strike=strike,
            right=right,
            bid=10.0 + index,
            ask=10.5 + index,
            last=None,
            volume=100.0 * minute,
            iv=SPECIAL[index % len(SPECIAL)],
            delta=0.123456789012345 * (index + 1),
            gamma=0.01,
            theta=-0.5,
            vega=1.2,
            oi=1500.0,
            stale_age=0.0,
        )
        for index, (strike, right) in enumerate(
            (strike, right) for strike in (6800.0, 6805.0, 6810.0, 6812.5) for right in ("C", "P")
        )
    ]


def feature_row(ts: dt.datetime, index: int) -> FeatureRow:
    return FeatureRow(
        ts=ts,
        expiry=EXPIRY,
        open=6800.25,
        high=6801.0,
        low=6799.75,
        close=6800.5 + index,
        flip=6790.0,
        call_wall=6850.0,
        put_wall=None,
        max_pain=6800.0,
        cum_delta=SPECIAL[index % len(SPECIAL)],
        call_flow=12.0,
        put_flow=-3.5,
        opt_vol=420.0,
        minutes_to_expiry=1000.0 - index,
        call_wall_dom=0.42,
        put_wall_dom=None,
        gex_regime="positive",
        gamma_edge_up=6830.0,
        gamma_edge_dn=6770.0,
        atr=7.25,
        band_sharpness=0.3333333333333333,
        band_sharpness_pct=55.0,
        band_depth=None,
        band_metrics_version=2,
        thin_map=index % 2 == 0,
    )


def trade_rows() -> list[TastyTradeRow]:
    # Bez klíče: pořadí příchodu, ne času, musí zůstat zachované
    start = dt.datetime(2026, 12, 3, 15, 0, tzinfo=dt.UTC)
    return [
        TastyTradeRow(
            ts=start + dt.timedelta(seconds=(7 * index) % 5),
            streamer_symbol="/ESZ26:XCME",
            price=6800.25 + 0.25 * (index % 3),
            size=SPECIAL[index % len(SPECIAL)],
            aggressor=("BUY", "SELL", None)[index % 3],
            spread_leg=index % 4 == 0,
            eth=None,
        )
        for index in range(10)
    ]


def profile_rows() -> list[GexProfileRow]:
    values = [value for value in SPECIAL if value is not None]
    return [
        GexProfileRow(
            ts_min=dt.datetime(2026, 12, 3, 15, minute, tzinfo=dt.UTC),
            grid_start=6700.0,
            grid_step=0.25,
            values=[*values, 1.23456789e9 * minute, -4.2e-7] if minute else [],
        )
        for minute in range(3)
    ]


def ladder_rows() -> list[LadderRow]:
    return [
        LadderRow(
            ts_min=dt.datetime(2026, 12, 3, 15, minute, tzinfo=dt.UTC),
            call_strikes=[6850.0, 6812.5],
            call_shares=[0.4, 0.3333333333333333],
            put_strikes=[6750.0] if minute else [],
            put_shares=[-0.0] if minute else [],
        )
        for minute in range(2)
    ]


def forward_rows() -> list[dict[str, object]]:
    computed = dt.datetime(2026, 12, 3, 14, 5, tzinfo=dt.UTC)
    return [
        {
            "day": day,
            "grid_start": 6700.0,
            "grid_step": 0.25,
            "values": [1.5e9, float("nan"), -0.0, 5e-324],
            "dropped_expiries": ["20261204"] if index else [],
            "dropped_share": float("nan") if index == 0 else 0.125,
            "iv_fallback_share": 0.0,
            "computed_ts": computed,
        }
        for index, day in enumerate(("2026-12-04", "2026-12-07"))
    ]


def write_snapshots(writer: SnapshotWriter) -> tuple[Path, list[dict[str, object]]]:
    path = Path()
    for minute in (1, 2):
        path = writer.write_minute("ES", EXPIRY, DAY, snapshot_rows(minute))
    return path, [asdict(row) for minute in (1, 2) for row in snapshot_rows(minute)]


def write_features(writer: SnapshotWriter) -> tuple[Path, list[dict[str, object]]]:
    rows = [
        feature_row(dt.datetime(2026, 12, 3, 15, minute, tzinfo=dt.UTC), minute)
        for minute in range(8)
    ]
    return writer.write_features("ES", DAY, rows), [asdict(row) for row in rows]


def write_trades(writer: SnapshotWriter) -> tuple[Path, list[dict[str, object]]]:
    rows = trade_rows()
    return writer.write_tasty_trades("ES", DAY, rows), [asdict(row) for row in rows]


def write_profile(writer: SnapshotWriter) -> tuple[Path, list[dict[str, object]]]:
    rows = profile_rows()
    path = writer.write_gexprofile("ES", EXPIRY, DAY, rows)
    return path, [asdict(row) for row in rows]


def write_ladder(writer: SnapshotWriter) -> tuple[Path, list[dict[str, object]]]:
    rows = ladder_rows()
    return writer.write_ladder("ES", EXPIRY, DAY, rows), [asdict(row) for row in rows]


def write_forward(writer: SnapshotWriter) -> tuple[Path, list[dict[str, object]]]:
    rows = forward_rows()
    return writer.write_gexforward("ES", DAY, rows), rows


Written = tuple[Path, list[dict[str, object]]]
KINDS: dict[str, tuple[Callable[[SnapshotWriter], Written], pa.Schema]] = {
    "snapshots": (write_snapshots, SNAPSHOT_SCHEMA),
    "derived": (write_features, FEATURES_SCHEMA),
    "trades": (write_trades, TASTY_TRADES_SCHEMA),
    "gexprofile": (write_profile, GEXPROFILE_SCHEMA),
    "ladder": (write_ladder, LADDER_SCHEMA),
    "gexforward": (write_forward, GEXFORWARD_SCHEMA),
}


@pytest.mark.parametrize("name", sorted(SCHEMAS))
def test_volby_zapisu_podle_schematu(name: str) -> None:
    """Float sloupce a prvky seznamů čísel BSS bez slovníku, ostatní slovník, zstd 1."""
    schema = SCHEMAS[name]
    options = partition_write_options(schema)
    lists = {field.name for field in schema if pa.types.is_list(field.type)}
    scalars = {field.name for field in schema if field.name not in lists}

    assert options["compression"] == "zstd"
    assert options["compression_level"] == 1
    assert set(options["use_byte_stream_split"]) == float_paths(schema)
    assert set(options["use_dictionary"]) == scalars - float_paths(schema)


@pytest.mark.parametrize("kind", sorted(KINDS))
def test_roundtrip_partice_bitove_shodny(kind: str, tmp_path: Path) -> None:
    """AC C1: obsah partice je po zápisu zstd + BSS bitově týž, typy a pořadí řádků sedí."""
    write, schema = KINDS[kind]
    path, rows = write(SnapshotWriter(Settings(data_dir=tmp_path)))

    expected = pa.Table.from_pylist(rows, schema=schema)
    assert_identical(pq.read_table(path), expected)
    # Čtení se schématem (cesta čtenářů enginu) dává totéž
    assert_identical(pq.read_table(path, schema=schema), expected)


@pytest.mark.parametrize("kind", sorted(KINDS))
def test_metadata_partice_zstd_a_bss_u_float_sloupcu(kind: str, tmp_path: Path) -> None:
    """AC C1: kodek ZSTD u všech sloupců, BYTE_STREAM_SPLIT právě u float sloupců.

    U seznamu čísel je float sloupcem Parquetu prvek (`values.list.element`).
    Seznam řetězců (`dropped_expiries`) zůstává bez BSS i slovníku.
    """
    write, schema = KINDS[kind]
    path, _ = write(SnapshotWriter(Settings(data_dir=tmp_path)))
    floats = float_paths(schema)

    meta = pq.ParquetFile(path).metadata
    assert meta.num_columns == len(schema)
    for group in range(meta.num_row_groups):
        for index in range(meta.num_columns):
            column = meta.row_group(group).column(index)
            assert column.compression == "ZSTD", column.path_in_schema
            split = "BYTE_STREAM_SPLIT" in column.encodings
            assert split == (column.path_in_schema in floats), column.path_in_schema
            if column.path_in_schema in floats or column.path_in_schema.endswith(".list.element"):
                assert "RLE_DICTIONARY" not in column.encodings, column.path_in_schema


def test_stara_snappy_partice_seance_se_prepise_na_zstd(tmp_path: Path) -> None:
    """Partice běžící seance zapsaná před nasazením (snappy) se prvním zápisem přepíše na zstd.

    Engine po startu načte existující partici a přepisuje ji celou ze svého
    bufferu; obsah staré části zůstane bitově týž.
    """
    settings = Settings(data_dir=tmp_path)
    path = settings.snapshots_dir / "ES" / EXPIRY / f"{DAY.isoformat()}.parquet"
    path.parent.mkdir(parents=True)
    first = [asdict(row) for row in snapshot_rows(1)]
    pq.write_table(pa.Table.from_pylist(first, schema=SNAPSHOT_SCHEMA), path)
    assert codecs(path) == {"SNAPPY"}

    SnapshotWriter(settings).write_minute("ES", EXPIRY, DAY, snapshot_rows(2))

    assert codecs(path) == {"ZSTD"}
    second = [asdict(row) for row in snapshot_rows(2)]
    expected = pa.Table.from_pylist(first + second, schema=SNAPSHOT_SCHEMA)
    assert_identical(pq.read_table(path), expected)


def test_seance_pres_snappy_a_zstd_partici_cte_beze_zmeny(tmp_path: Path) -> None:
    """Seance leží ve dvou UTC particích (#1002, #1390); večer D−1 snappy, den D zstd.

    Čtenář enginu (`read_session_features`) dá tytéž minuty jako nad čistě
    zstd adresářem.
    """
    settings = Settings(data_dir=tmp_path)
    writer = SnapshotWriter(settings)
    evening = [
        feature_row(dt.datetime(2026, 12, 2, 23, minute, tzinfo=dt.UTC), minute)
        for minute in range(5)
    ]
    morning = [
        feature_row(dt.datetime(2026, 12, 3, 14, minute, tzinfo=dt.UTC), minute + 5)
        for minute in range(5)
    ]
    prev_path = writer.write_features("ES", PREV, evening)
    day_path = writer.write_features("ES", DAY, morning)
    start = dt.datetime(2026, 12, 2, 23, 0, tzinfo=dt.UTC)
    end = dt.datetime(2026, 12, 3, 23, 0, tzinfo=dt.UTC)
    before = read_session_features(settings.derived_dir, "ES", EXPIRY, start=start, end=end)

    # Večerní partice ve tvaru před nasazením C1: výchozí pyarrow = snappy
    pq.write_table(pq.read_table(prev_path), prev_path)
    assert codecs(prev_path) == {"SNAPPY"}
    assert codecs(day_path) == {"ZSTD"}
    after = read_session_features(settings.derived_dir, "ES", EXPIRY, start=start, end=end)

    assert len(after) == 10
    expected = pa.Table.from_pylist([asdict(row) for row in before], schema=FEATURES_SCHEMA)
    actual = pa.Table.from_pylist([asdict(row) for row in after], schema=FEATURES_SCHEMA)
    assert_identical(actual, expected)
