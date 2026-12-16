"""Testy SnapshotWriteru (issue #11): schéma dle SPEC, čitelnost pandasem, atomický zápis."""

import datetime as dt
from dataclasses import asdict
from pathlib import Path

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from gexlens_engine.compute.cumdelta import SOURCE_AGGRESSOR, SOURCE_MIDPOINT, stored_sources
from gexlens_engine.config import Settings
from gexlens_engine.ibkr.underlying import Bar
from gexlens_engine.storage.parquet_store import (
    LEVELS_SCHEMA,
    SNAPSHOT_SCHEMA,
    LevelsRow,
    NetFlowRow,
    PrintVolRow,
    SnapshotRow,
    SnapshotWriter,
    read_last_pipeline_strikes,
    read_netflow_latest,
)

DAY = dt.date(2026, 7, 16)

SNAPSHOT_COLUMNS = [
    "ts_min",
    "strike",
    "right",
    "bid",
    "ask",
    "last",
    "volume",
    "iv",
    "delta",
    "gamma",
    "theta",
    "vega",
    "oi",
    "stale_age",
]


def snapshot_rows(minute: int, strikes: list[float]) -> list[SnapshotRow]:
    ts = dt.datetime(2026, 7, 16, 15, minute, tzinfo=dt.UTC)
    return [
        SnapshotRow(
            ts_min=ts,
            strike=strike,
            right=right,
            bid=10.0,
            ask=10.5,
            last=10.25,
            volume=100.0,
            iv=0.15,
            delta=0.5,
            gamma=0.01,
            theta=-0.5,
            vega=1.2,
            oi=1500.0,
            stale_age=0.0,
        )
        for strike in strikes
        for right in ("C", "P")
    ]


@pytest.fixture
def writer(tmp_path: Path) -> SnapshotWriter:
    return SnapshotWriter(Settings(data_dir=tmp_path))


def test_day_of_snapshots_readable_by_pandas(writer: SnapshotWriter, tmp_path: Path) -> None:
    strikes = [7590.0, 7595.0, 7600.0]
    for minute in range(3):  # simulovaný den po minutách
        path = writer.write_minute("ES", "20260716", DAY, snapshot_rows(minute, strikes))

    assert path == tmp_path / "snapshots" / "ES" / "20260716" / "2026-07-16.parquet"
    frame = pd.read_parquet(path)
    # AC: schéma odpovídá SPEC 5.1
    assert list(frame.columns) == SNAPSHOT_COLUMNS
    assert len(frame) == 3 * len(strikes) * 2
    assert set(frame["right"].unique()) == {"C", "P"}
    assert frame["ts_min"].dt.tz is not None  # UTC timestampy


def test_write_minute_upsert_same_minute_last_writer_wins(
    writer: SnapshotWriter, tmp_path: Path
) -> None:
    """#1047: minutu předání zapíše extended tasty větev i IBKR řetěz — jeden řádek, pozdější."""
    strikes = [7590.0, 7595.0]
    first = snapshot_rows(0, strikes)
    second = [
        SnapshotRow(**{**asdict(row), "volume": 7.0, "gamma": 0.02})
        for row in snapshot_rows(0, strikes)
    ]
    writer.write_minute("ES", "20260716", DAY, first)
    path = writer.write_minute("ES", "20260716", DAY, second)

    frame = pd.read_parquet(path)
    assert len(frame) == len(strikes) * 2
    assert not frame.duplicated(["ts_min", "strike", "right"]).any()
    assert set(frame["volume"]) == {7.0}
    assert set(frame["gamma"]) == {0.02}
    # pivot heatmapy (api/heatmap.py) na téhle partici nesmí spadnout
    frame[frame["right"] == "C"].pivot(index="ts_min", columns="strike", values="oi")


def test_existing_partition_with_duplicates_is_repaired_on_next_write(tmp_path: Path) -> None:
    """#1047: partice ze starého enginu s duplicitami se opraví prvním zápisem po nasazení."""
    strikes = [7590.0]
    rows = snapshot_rows(0, strikes)
    stale = [asdict(row) for row in rows] + [
        {**asdict(row), "volume": 7.0} for row in rows
    ]  # duplicita klíče; pozdější řádek nese volume IBKR řetězu
    path = tmp_path / "snapshots" / "ES" / "20260716" / "2026-07-16.parquet"
    path.parent.mkdir(parents=True)
    pq.write_table(pa.Table.from_pylist(stale, schema=SNAPSHOT_SCHEMA), path)

    writer = SnapshotWriter(Settings(data_dir=tmp_path))
    writer.write_minute("ES", "20260716", DAY, snapshot_rows(1, strikes))

    frame = pd.read_parquet(path)
    assert not frame.duplicated(["ts_min", "strike", "right"]).any()
    minute_zero = frame[frame["ts_min"] == rows[0].ts_min]
    assert len(minute_zero) == 2
    assert set(minute_zero["volume"]) == {7.0}


def test_reload_bez_duplicit_nejde_pres_python_a_upsert_sedi(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """#1782: partice načtená zpět (po evikci nebo restartu) hledá duplicity v Arrow.

    `dedupe_last` přes `to_pylist` celé partice držel GIL 2–9 s a smyčka po evikci
    stála; u partice bez duplicit nesmí běžet. Klíč z načtení (čas přes int64)
    musí sedět s klíčem příchozí minuty: upsert nesmí zdvojit, starší minuta se zařadí.
    """
    import logging

    from gexlens_engine.storage import parquet_store

    strikes = [7590.0, 7595.0]
    first = SnapshotWriter(Settings(data_dir=tmp_path))
    for minute in (0, 1, 3):
        path = first.write_minute("ES", "20260716", DAY, snapshot_rows(minute, strikes))

    def forbidden(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("dedupe_last u partice bez duplicit (#1782)")

    monkeypatch.setattr(parquet_store, "dedupe_last", forbidden)
    monkeypatch.setattr(parquet_store, "RELOAD_LOG_S", 0.0)
    reloaded = SnapshotWriter(Settings(data_dir=tmp_path))  # prázdný buffer jako po evikci
    replaced = [SnapshotRow(**{**asdict(row), "volume": 7.0}) for row in snapshot_rows(1, strikes)]
    with caplog.at_level(logging.INFO, logger="gexlens_engine.storage.parquet_store"):
        reloaded.write_minute("ES", "20260716", DAY, replaced)
    reloaded.write_minute("ES", "20260716", DAY, snapshot_rows(2, strikes))

    frame = pd.read_parquet(path)
    assert len(frame) == 4 * len(strikes) * 2
    assert not frame.duplicated(["ts_min", "strike", "right"]).any()
    assert frame["ts_min"].is_monotonic_increasing
    assert set(frame[frame["ts_min"] == replaced[0].ts_min]["volume"]) == {7.0}
    assert any(
        "načtena do paměti" in record.getMessage() and str(path) in record.getMessage()
        for record in caplog.records
    )


def test_derived_dir_reserved_for_compute(tmp_path: Path) -> None:
    """Sanity: cesty partic odpovídají SPEC 5.1 rozvržení data adresáře."""
    settings = Settings(data_dir=tmp_path)
    assert settings.snapshots_dir == tmp_path / "snapshots"
    assert settings.derived_dir == tmp_path / "derived"


def test_read_last_futures_cvd_bez_filtru_zdroje_a_preskoci_null(tmp_path: Path) -> None:
    """#1603: CVD podkladu navazuje z posledního ne-null řádku okna, ať ho psal
    kterýkoli zdroj CumΔ (bump v6 nasazený v pauze nad midpointovou partici)."""
    import datetime as dt

    from gexlens_engine.compute.cumdelta import SOURCE_AGGRESSOR, FlowRow
    from gexlens_engine.storage.parquet_store import read_last_futures_cvd

    writer = SnapshotWriter(Settings(data_dir=tmp_path))
    day = dt.date(2026, 7, 16)
    writer.write_flow(
        "ES",
        day,
        [
            FlowRow(dt.datetime(2026, 7, 16, 20, 50, tzinfo=dt.UTC), 1.0, 1.0, 5.0, 4360.0),
            FlowRow(
                dt.datetime(2026, 7, 16, 20, 51, tzinfo=dt.UTC),
                None,
                None,
                None,
                None,
                source=SOURCE_AGGRESSOR,
            ),
        ],
    )
    paths = [tmp_path / "derived" / "ES" / "flow" / f"{day.isoformat()}.parquet"]
    start = dt.datetime(2026, 7, 15, 22, 0, tzinfo=dt.UTC)
    end = dt.datetime(2026, 7, 16, 22, 0, tzinfo=dt.UTC)
    assert read_last_futures_cvd(paths, start=start, end=end) == 4360.0
    # Okno jiné seance → None
    assert read_last_futures_cvd(paths, start=end, end=end + dt.timedelta(days=1)) is None


def test_read_last_cum_delta_okno_seance(tmp_path: Path) -> None:
    """#638: seed CumΔ čte jen řádky v okně seance, přes dvě UTC partice."""
    import datetime as dt

    from gexlens_engine.compute.cumdelta import FlowRow
    from gexlens_engine.storage.parquet_store import read_last_cum_delta

    midpoint = stored_sources(SOURCE_MIDPOINT)  # FlowRow bez zdroje = NULL = midpoint
    writer = SnapshotWriter(Settings(data_dir=tmp_path))
    sunday = dt.date(2026, 7, 19)
    monday = dt.date(2026, 7, 20)
    # Neděle: řádek PŘED openem (mimo okno) + večer po openu (v okně)
    writer.write_flow(
        "ES",
        sunday,
        [
            FlowRow(dt.datetime(2026, 7, 19, 21, 30, tzinfo=dt.UTC), 5.0, 999.0),
            FlowRow(dt.datetime(2026, 7, 19, 23, 0, tzinfo=dt.UTC), 5.0, 5.0),
        ],
    )
    writer.write_flow(
        "ES",
        monday,
        [
            FlowRow(dt.datetime(2026, 7, 20, 15, 0, tzinfo=dt.UTC), 3.0, 8.0),
            FlowRow(dt.datetime(2026, 7, 20, 22, 30, tzinfo=dt.UTC), 4.0, 12.0),  # už úterní seance
        ],
    )
    paths = [
        tmp_path / "derived" / "ES" / "flow" / f"{day.isoformat()}.parquet"
        for day in (sunday, monday)
    ]
    start = dt.datetime(2026, 7, 19, 22, 0, tzinfo=dt.UTC)
    end = dt.datetime(2026, 7, 20, 22, 0, tzinfo=dt.UTC)
    assert read_last_cum_delta(paths, start=start, end=end, sources=midpoint) == 8.0
    # Jen večerní část (restart v neděli v noci)
    assert read_last_cum_delta(paths[:1], start=start, end=end, sources=midpoint) == 5.0
    # Řádek 21:30 (před openem) patří PŘEDCHOZÍ seanci — do pondělního okna nesmí
    prev_start = dt.datetime(2026, 7, 18, 22, 0, tzinfo=dt.UTC)
    assert read_last_cum_delta(paths, start=prev_start, end=start, sources=midpoint) == 999.0
    # Okno bez jediného řádku → None
    empty_end = dt.datetime(2026, 7, 18, 22, 0, tzinfo=dt.UTC)
    assert (
        read_last_cum_delta(
            paths,
            start=dt.datetime(2026, 7, 17, 22, 0, tzinfo=dt.UTC),
            end=empty_end,
            sources=midpoint,
        )
        is None
    )


SEED_START = dt.datetime(2026, 7, 15, 22, 0, tzinfo=dt.UTC)  # open seance 16. 7. (CDT)
SEED_END = dt.datetime(2026, 7, 16, 22, 0, tzinfo=dt.UTC)


def _minute(hour: int, minute: int) -> dt.datetime:
    return dt.datetime(2026, 7, 16, hour, minute, tzinfo=dt.UTC)


def test_read_last_cum_delta_bere_posledni_mereny_radek_zdroje(writer: SnapshotWriter) -> None:
    """#1460: seed CumΔ přeskočí NULL (mezeru) i jiný zdroj; hybrid `dxfeed` nebere nikdo."""
    from gexlens_engine.compute.cumdelta import FlowRow
    from gexlens_engine.storage.parquet_store import read_last_cum_delta

    path = writer.write_flow(
        "ES",
        DAY,
        [
            FlowRow(_minute(14, 0), 1.0, 40.0, source=SOURCE_MIDPOINT),
            FlowRow(_minute(14, 1), 1.0, 7.0, source=SOURCE_AGGRESSOR),
            FlowRow(_minute(14, 2), None, None, source=SOURCE_AGGRESSOR),  # mezera trade větve
            FlowRow(_minute(14, 3), None, None, source=SOURCE_MIDPOINT),
            FlowRow(_minute(14, 4), 1.0, 999.0, source="dxfeed"),  # hybrid do #1460
        ],
    )

    def last(source: str) -> float | None:
        return read_last_cum_delta(
            [path], start=SEED_START, end=SEED_END, sources=stored_sources(source)
        )

    assert last(SOURCE_MIDPOINT) == 40.0
    assert last(SOURCE_AGGRESSOR) == 7.0


def test_read_last_cum_delta_stara_partice_bez_zdroje(tmp_path: Path) -> None:
    """#1460: flow partice před #615 (bez sloupce `source`) se čte jako midpoint a nespadne."""
    from gexlens_engine.storage.parquet_store import read_last_cum_delta

    path = tmp_path / "flow.parquet"
    pq.write_table(
        pa.table(
            {
                "ts_min": pa.array([_minute(14, 0)], pa.timestamp("us", tz="UTC")),
                "flow_delta": [2.0],
                "cum_delta": [12.0],
            }
        ),
        path,
    )

    def last(source: str) -> float | None:
        return read_last_cum_delta(
            [path], start=SEED_START, end=SEED_END, sources=stored_sources(source)
        )

    assert last(SOURCE_MIDPOINT) == 12.0
    assert last(SOURCE_AGGRESSOR) is None


def test_netflow_nese_zdroj_a_seed_ho_filtruje(writer: SnapshotWriter) -> None:
    """#1460: řada netflow nese `source`; seed bere poslední ne-NULL řádek strany téhož zdroje."""
    path = writer.write_netflow(
        "ES",
        "20260716",
        DAY,
        [
            NetFlowRow(_minute(14, 0), 7600.0, "C", 40.0, source=SOURCE_MIDPOINT),
            NetFlowRow(_minute(14, 0), 7600.0, "P", -5.0, source=SOURCE_MIDPOINT),
            NetFlowRow(_minute(14, 1), 7600.0, "C", 6.0, source=SOURCE_AGGRESSOR),
            NetFlowRow(_minute(14, 2), 7600.0, "C", 999.0, source="dxfeed"),
        ],
    )
    assert path is not None
    assert list(pd.read_parquet(path).columns) == [
        "ts_min",
        "strike",
        "right",
        "net_volume",
        "source",
    ]

    def latest(sources: frozenset[str | None] | None) -> dict[tuple[float, str], float]:
        return read_netflow_latest(path, start=SEED_START, end=SEED_END, sources=sources)

    assert latest(stored_sources(SOURCE_MIDPOINT)) == {(7600.0, "C"): 40.0, (7600.0, "P"): -5.0}
    assert latest(stored_sources(SOURCE_AGGRESSOR)) == {(7600.0, "C"): 6.0}
    assert latest(None) == {(7600.0, "C"): 999.0, (7600.0, "P"): -5.0}  # bez filtru zdroje


def test_read_netflow_latest_stara_partice_a_null_net(tmp_path: Path) -> None:
    """#1460: partice netflow bez sloupce `source` = midpoint; NULL net není nula, přeskočí se."""
    path = tmp_path / "netflow.parquet"
    pq.write_table(
        pa.table(
            {
                "ts_min": pa.array(
                    [_minute(14, 0), _minute(14, 0), _minute(14, 1)],
                    pa.timestamp("us", tz="UTC"),
                ),
                "strike": [7600.0, 7610.0, 7600.0],
                "right": ["C", "C", "C"],
                "net_volume": pa.array([30.0, 8.0, None], pa.float64()),
            }
        ),
        path,
    )

    def latest(source: str) -> dict[tuple[float, str], float]:
        return read_netflow_latest(
            path, start=SEED_START, end=SEED_END, sources=stored_sources(source)
        )

    assert latest(SOURCE_MIDPOINT) == {(7600.0, "C"): 30.0, (7610.0, "C"): 8.0}
    assert latest(SOURCE_AGGRESSOR) == {}


def test_printvol_partition_roundtrip(writer: SnapshotWriter, tmp_path: Path) -> None:
    """#1007: řada printvol per expirace, NULL zůstává NULL (ne 0)."""
    ts = dt.datetime(2026, 9, 4, 14, 0, tzinfo=dt.UTC)
    rows = [
        PrintVolRow(
            ts_min=ts, strike=7600.0, right="C", volume_delta=15.0, printed=7.0, structured=8.0
        ),
        PrintVolRow(
            ts_min=ts, strike=7600.0, right="P", volume_delta=4.0, printed=None, structured=None
        ),
    ]
    assert writer.write_printvol("ES", "20260904", DAY, []) is None  # prázdno se nezapisuje
    path = writer.write_printvol("ES", "20260904", DAY, rows)

    assert (
        path == tmp_path / "derived" / "ES" / "20260904" / "printvol" / f"{DAY.isoformat()}.parquet"
    )
    frame = pd.read_parquet(path)
    assert list(frame.columns) == [
        "ts_min",
        "strike",
        "right",
        "volume_delta",
        "printed",
        "structured",
    ]
    assert list(frame["printed"].isna()) == [False, True]
    assert float(frame["structured"].iloc[0]) == 8.0


def test_partition_buffer_slozeny_klic_presne_a_keep_existing(tmp_path: Path) -> None:
    """#1105 A: upsert nad Arrow tabulkou — shoda n-tice klíče je přesná (ne kartézský
    součin per sloupec) a `keep_existing` chrání změřený řádek před doplněným."""
    import pyarrow as pa
    import pyarrow.parquet as pq

    from gexlens_engine.storage.parquet_store import _PartitionBuffer

    schema = pa.schema([("ts", pa.int64()), ("strike", pa.float64()), ("v", pa.float64())])
    buffer = _PartitionBuffer(tmp_path / "p.parquet", schema)
    key = ("ts", "strike")
    buffer.append_and_write(
        [{"ts": 1, "strike": 10.0, "v": 1.0}, {"ts": 1, "strike": 20.0, "v": 2.0}], key
    )
    # (2, 10) a (1, 20) mají per-sloupcově společné hodnoty s (1, 10) — ta zůstat MUSÍ
    buffer.append_and_write(
        [{"ts": 2, "strike": 10.0, "v": 3.0}, {"ts": 1, "strike": 20.0, "v": 9.0}], key
    )
    rows = pq.read_table(tmp_path / "p.parquet").to_pylist()
    assert rows == [
        {"ts": 1, "strike": 10.0, "v": 1.0},
        {"ts": 1, "strike": 20.0, "v": 9.0},
        {"ts": 2, "strike": 10.0, "v": 3.0},
    ]
    # keep_existing: změřený (v > 0) řádek nepřepíše doplněný (v == 0)
    buffer.append_and_write(
        [{"ts": 1, "strike": 10.0, "v": 0.0}, {"ts": 3, "strike": 10.0, "v": 0.0}],
        key,
        keep_existing=lambda existing, incoming: incoming["v"] == 0.0 and existing["v"] != 0.0,
    )
    rows = pq.read_table(tmp_path / "p.parquet").to_pylist()
    assert rows[0] == {"ts": 1, "strike": 10.0, "v": 1.0}
    assert rows[-1] == {"ts": 3, "strike": 10.0, "v": 0.0}
    assert buffer.rows == 4
    # Restart uprostřed dne: partice s duplicitou se při načtení opraví (poslední vítězí)
    dup = pa.Table.from_pylist(
        [{"ts": 5, "strike": 1.0, "v": 1.0}, {"ts": 5, "strike": 1.0, "v": 2.0}], schema=schema
    )
    pq.write_table(dup, tmp_path / "q.parquet")
    fresh = _PartitionBuffer(tmp_path / "q.parquet", schema)
    fresh.append_and_write([{"ts": 6, "strike": 1.0, "v": 0.5}], key)
    assert pq.read_table(tmp_path / "q.parquet").to_pylist() == [
        {"ts": 5, "strike": 1.0, "v": 2.0},
        {"ts": 6, "strike": 1.0, "v": 0.5},
    ]


def test_measured_bar_closes_vynechava_doplnene(tmp_path: Path) -> None:
    """#1232: reference pro kontrolu backfillu = jen měřené minuty (živé / NULL zdroj)."""
    from gexlens_engine.ibkr.underlying import Bar

    writer = SnapshotWriter(Settings(data_dir=tmp_path))
    day = dt.date(2026, 9, 15)
    t0 = dt.datetime(2026, 9, 15, 13, 30, tzinfo=dt.UTC)
    live = Bar(ts=t0, open=1, high=1, low=1, close=29100.0, volume=1, source=None)
    hist = Bar(
        ts=t0 + dt.timedelta(minutes=1),
        open=1,
        high=1,
        low=1,
        close=29530.0,
        volume=1,
        source="ibkr_hist",
    )
    writer.write_bars("NQ", day, [live, hist])
    assert writer.measured_bar_closes("NQ", day) == {t0: 29100.0}
    assert writer.measured_bar_closes("NQ", dt.date(2026, 9, 16)) == {}


def test_measured_bar_closes_partice_bez_sloupce_source(tmp_path: Path) -> None:
    """#1390: partice z doby před #1055 sloupec `source` nemají (14.–16. 7. 2026).

    Čtení bez schématu spadlo na ArrowInvalid a oprava barů #1300 se nespustila;
    chybějící původ = NULL = živá cesta, tedy měřená minuta.
    """
    writer = SnapshotWriter(Settings(data_dir=tmp_path))
    day = dt.date(2026, 7, 14)
    t0 = dt.datetime(2026, 7, 14, 13, 30, tzinfo=dt.UTC)
    path = tmp_path / "derived" / "ES" / "bars" / f"{day.isoformat()}.parquet"
    path.parent.mkdir(parents=True)
    legacy = pa.table(
        {
            "ts_min": pa.array([t0, t0 + dt.timedelta(minutes=1)], pa.timestamp("us", tz="UTC")),
            "open": [1.0, 1.0],
            "high": [1.0, 1.0],
            "low": [1.0, 1.0],
            "close": [6300.0, 6301.25],
            "volume": [1.0, 1.0],
        }
    )
    pq.write_table(legacy, path)
    assert writer.measured_bar_closes("ES", day) == {
        t0: 6300.0,
        t0 + dt.timedelta(minutes=1): 6301.25,
    }


def test_doplneni_jen_existujicich_minut_nespadne_a_partici_nezmeni(tmp_path: Path) -> None:
    """#1343: všechny doplňované minuty už partice nese jako změřené — `keep_existing`
    je vyřadí a prázdný `value_set` typu null shodil rekonstrukci (ArrowTypeError)."""
    from gexlens_engine.ibkr.underlying import Bar

    writer = SnapshotWriter(Settings(data_dir=tmp_path))
    day = dt.date(2026, 10, 1)
    t0 = dt.datetime(2026, 10, 1, 5, 30, tzinfo=dt.UTC)
    path = writer.write_bars("NQ", day, [_bar_row(t0, 25000.0)])
    before = path.read_bytes()
    candle = Bar(ts=t0, open=1, high=1, low=1, close=24990.0, volume=1, source="tasty_candle")
    assert writer.write_bars("NQ", day, [candle]) == path
    assert path.read_bytes() == before
    assert writer.measured_bar_closes("NQ", day) == {t0: 25000.0}
    # Další živý bar se zapíše normálně (buffer zůstal konzistentní)
    writer.write_bars("NQ", day, [_bar_row(t0 + dt.timedelta(minutes=1), 25001.0)])
    assert len(writer.measured_bar_closes("NQ", day)) == 2


def _bar_row(ts: dt.datetime, close: float) -> Bar:
    return Bar(ts=ts, open=close, high=close, low=close, close=close, volume=1.0, source=None)


def test_buffery_starych_dnu_se_uvolni_a_soubor_zustane(tmp_path: Path) -> None:
    """#1247: partice starší než dnes−1 se z paměti zahodí; na disku zůstává kompletní."""
    writer = SnapshotWriter(Settings(data_dir=tmp_path))
    days = [dt.date(2026, 9, 20), dt.date(2026, 9, 21), dt.date(2026, 9, 22)]
    for index, day in enumerate(days):
        ts = dt.datetime.combine(day, dt.time(13, 30), tzinfo=dt.UTC)
        writer.write_bars("NQ", day, [_bar_row(ts, 30000.0 + index)])

    stats = writer.buffer_stats()
    assert stats["partitions"] == 2  # 21. a 22. 9.; 20. 9. uvolněno
    first = tmp_path / "derived" / "NQ" / "bars" / "2026-09-20.parquet"
    assert first.exists()
    assert len(pd.read_parquet(first)) == 1

    # Pozdní zápis do uvolněného dne si particii načte a řádek nepřepíše
    late = dt.datetime.combine(days[0], dt.time(14, 0), tzinfo=dt.UTC)
    writer.write_bars("NQ", days[0], [_bar_row(late, 29999.0)])
    reloaded = pd.read_parquet(first)
    assert len(reloaded) == 2
    assert set(reloaded["close"]) == {30000.0, 29999.0}


def test_strop_velikosti_evikuje_nejdele_nepouzity(tmp_path: Path) -> None:
    """#1247: druhá pojistka — nad stropem se zahazuje od nejdéle nepoužívaného."""
    writer = SnapshotWriter(Settings(data_dir=tmp_path))
    writer.buffer_max_bytes = 1  # každý neprázdný buffer strop překročí
    day = dt.date(2026, 9, 22)
    ts = dt.datetime.combine(day, dt.time(13, 30), tzinfo=dt.UTC)
    for symbol in ("ES", "NQ", "QQQ"):
        writer.write_bars(symbol, day, [_bar_row(ts, 100.0)])
    # Zůstává jen poslední zapisovaná partice
    assert writer.buffer_stats()["partitions"] == 1
    for symbol in ("ES", "NQ", "QQQ"):
        path = tmp_path / "derived" / symbol / "bars" / f"{day.isoformat()}.parquet"
        assert len(pd.read_parquet(path)) == 1


def test_casova_straz_uklidi_i_bez_vzniku_nove_partice(tmp_path: Path) -> None:
    """#1247: buffery rostou i mezi vznikem partic — stráž musí běžet i časově.

    Noc 23. 9. 2026: 6,5 h bez nové partice a paměť mezitím driftovala
    416 → 536 MB, než ji srovnal první ranní vznik partice.
    """
    writer = SnapshotWriter(Settings(data_dir=tmp_path))
    writer.buffer_evict_every_s = 0.0  # stráž při každém zápisu
    day = dt.date(2026, 9, 23)
    ts = dt.datetime.combine(day, dt.time(13, 30), tzinfo=dt.UTC)
    writer.write_bars("ES", day, [_bar_row(ts, 7800.0)])
    writer.write_bars("NQ", day, [_bar_row(ts, 30000.0)])
    assert writer.buffer_stats()["partitions"] == 2

    # Strop se sníží za provozu; další zápis do UŽ EXISTUJÍCÍ partice musí
    # přebytek uklidit, i když žádná nová partice nevzniká
    writer.buffer_max_bytes = 1
    writer.write_bars("NQ", day, [_bar_row(ts + dt.timedelta(minutes=1), 30001.0)])
    assert writer.buffer_stats()["partitions"] == 1

    # Uvolněná partice zůstala na disku celá
    es_path = tmp_path / "derived" / "ES" / "bars" / f"{day.isoformat()}.parquet"
    assert len(pd.read_parquet(es_path)) == 1


def test_bez_casove_strazi_se_neevikuje_pri_kazdem_zapisu(tmp_path: Path) -> None:
    """Stráž nesmí běžet na každý zápis — jinak by se evikce dostala na horkou cestu."""
    writer = SnapshotWriter(Settings(data_dir=tmp_path))
    day = dt.date(2026, 9, 23)
    ts = dt.datetime.combine(day, dt.time(13, 30), tzinfo=dt.UTC)
    writer.write_bars("ES", day, [_bar_row(ts, 7800.0)])
    writer.write_bars("NQ", day, [_bar_row(ts, 30000.0)])
    writer.buffer_max_bytes = 1
    # Výchozí interval 60 s ještě neuplynul → zápis do existující partice neuklízí
    writer.write_bars("NQ", day, [_bar_row(ts + dt.timedelta(minutes=1), 30001.0)])
    assert writer.buffer_stats()["partitions"] == 2


def test_buffer_a_evikce_prezijou_soubeh_vlaken(tmp_path: Path) -> None:
    """#1261: dvě vlákna střídavě zakládají partice a evikují — bez zámku
    `_evict` iteroval slovník, do kterého druhé vlákno právě vkládalo
    (23. 9. 2026 21:45 UTC: extended snapshoty minuty ztraceny)."""
    import threading

    writer = SnapshotWriter(Settings(data_dir=tmp_path))
    writer.buffer_keep_days = 0
    writer.buffer_evict_every_s = 0.0  # evikce při každém volání
    errors: list[BaseException] = []

    def worker(offset: int) -> None:
        try:
            for i in range(300):
                day = dt.date(2026, 1, 1) + dt.timedelta(days=(i + offset) % 40)
                path = tmp_path / "derived" / f"S{offset}" / "levels" / f"{day.isoformat()}.parquet"
                writer._buffer(path, LEVELS_SCHEMA)
                writer.buffer_stats()
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(k,)) for k in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert errors == []
    assert writer.buffer_stats()["partitions"] >= 1


def _band_minute(
    writer: SnapshotWriter, ts: dt.datetime, strikes: list[float], *, levels: bool
) -> None:
    """Minuta snímků expirace 20260716; `levels` = minuta zapsaná pipeline IBKR."""
    rows = [
        SnapshotRow(ts, k, right, 1.0, 1.5, 1.2, 10.0, 0.2, 0.5, 0.01, -0.1, 0.3, 100.0, 0.0)
        for k in strikes
        for right in ("C", "P")
    ]
    writer.write_minute("ES", "20260716", ts.date(), rows)
    if levels:
        writer.write_levels(
            "ES", "20260716", ts.date(), [LevelsRow(ts, 7600.0, 7700.0, 7500.0, 7600.0, 1.0)]
        )


def test_pasmo_seance_z_posledni_minuty_pipeline(tmp_path: Path) -> None:
    """#1849/#1940: striky poslední minuty s levels v okně seance, ne extended ani jiná seance.

    Seance 16. 7. (CDT) = [15. 7. 22:00 UTC, 16. 7. 21:00 UTC). Pipeline rostla
    7500–7700 → 7450–7700; minuta 15:02 bez levels nese extended větev tasty
    v celé šířce (start bez TWS) a navázat se nesmí. Řádky seance 15. 7. leží
    v téže UTC partici 15. 7. před oknem.
    """
    settings = Settings(data_dir=tmp_path / "data")
    writer = SnapshotWriter(settings)
    start = dt.datetime(2026, 7, 15, 22, 0, tzinfo=dt.UTC)
    end = dt.datetime(2026, 7, 16, 21, 0, tzinfo=dt.UTC)
    band = [7500.0 + 10 * i for i in range(21)]
    grown = [7450.0 + 10 * i for i in range(26)]
    _band_minute(
        writer, dt.datetime(2026, 7, 15, 20, 0, tzinfo=dt.UTC), [7000.0, 7900.0], levels=True
    )
    _band_minute(writer, dt.datetime(2026, 7, 15, 23, 0, tzinfo=dt.UTC), band, levels=True)
    _band_minute(writer, dt.datetime(2026, 7, 16, 15, 1, tzinfo=dt.UTC), grown, levels=True)
    _band_minute(
        writer,
        dt.datetime(2026, 7, 16, 15, 2, tzinfo=dt.UTC),
        [6800.0, 7600.0, 8400.0],
        levels=False,
    )
    days = [dt.date(2026, 7, 15), dt.date(2026, 7, 16)]

    def read(window_end: dt.datetime) -> tuple[float, ...]:
        return read_last_pipeline_strikes(
            settings.derived_dir,
            settings.snapshots_dir,
            "ES",
            "20260716",
            days,
            start=start,
            end=window_end,
        )

    assert read(end) == tuple(grown)
    # Okno končí před 15:01: poslední minuta pipeline je večerní 23:00 v partici 15. 7.
    assert read(dt.datetime(2026, 7, 16, 15, 0, tzinfo=dt.UTC)) == tuple(band)
    # Jen minuta předchozí seance (20:00 UTC 15. 7.) → nic
    assert read(dt.datetime(2026, 7, 15, 22, 30, tzinfo=dt.UTC)) == ()
    # Expirace bez levels (dosud extended) → nic
    assert (
        read_last_pipeline_strikes(
            settings.derived_dir,
            settings.snapshots_dir,
            "ES",
            "20260717",
            days,
            start=start,
            end=end,
        )
        == ()
    )
