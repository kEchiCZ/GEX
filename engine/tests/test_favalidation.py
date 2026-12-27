"""Testy denní FA validace (#232): metriky, úložiště a sběrný job."""

import datetime as dt
import logging
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from sqlalchemy import create_engine

from gexlens_engine.compute.favalidation import (
    FaValidationPoint,
    compute_fa_validation,
)
from gexlens_engine.compute.marketclock import daily_close_utc
from gexlens_engine.compute.settle import session_bounds
from gexlens_engine.storage.fa_validation import (
    FaValidationRecord,
    FaValidationRepository,
    collect_fa_validation,
    recent_sessions,
)
from gexlens_engine.storage.oi_archive import OIEodRepository, OIRecord

DAY = dt.date(2026, 7, 23)
NEXT = dt.date(2026, 7, 24)
EXPIRY = "20260724"


def _publication(day: dt.date) -> dt.datetime:
    """Publikace OI CME (letní čas 12:00 UTC) — `Settings.oi_publication_utc` v malém."""
    return dt.datetime.combine(day, dt.time(12, 0), tzinfo=dt.UTC)


def _after_pub(day: dt.date) -> dt.datetime:
    """IBKR čtení po publikaci (#1605)."""
    return _publication(day) + dt.timedelta(hours=1)


def _collect(
    tmp_path: Path, oi_repo: OIEodRepository, fa_repo: FaValidationRepository, today: dt.date
) -> list[FaValidationRecord]:
    return collect_fa_validation(
        "ES", tmp_path, oi_repo, fa_repo, today, publication_utc=_publication
    )


def _sample_maps(
    n: int = 12,
) -> tuple[dict[tuple[float, str], float], dict[tuple[float, str], float]]:
    """n stran s volume 10·i a ΔOI = 0.4·volume (open-ratio přesně 0.4)."""
    volumes = {(7000.0 + 5 * i, "C"): 10.0 * (i + 1) for i in range(n)}
    oi_after = {key: 0.4 * volume for key, volume in volumes.items()}
    return volumes, oi_after


def test_compute_metriky_perfektni_korelace() -> None:
    volumes, oi_after = _sample_maps()
    point = compute_fa_validation(volumes, {}, oi_after)
    assert point is not None
    assert point.contracts == 12
    assert point.open_ratio == pytest.approx(0.4)
    assert point.spearman == pytest.approx(1.0)
    assert point.silent_share == 0.0
    assert point.doi_net_sum == pytest.approx(point.doi_abs_sum)


def test_compute_silent_share_a_net() -> None:
    volumes, oi_after = _sample_maps()
    # Tichá strana: ΔOI bez zachyceného volume (např. block trade mimo klasifikaci)
    oi_after[(6900.0, "P")] = 100.0
    # Zavírání: záporná ΔOI snižuje net, ale zvyšuje abs
    oi_before = {(7000.0, "C"): 50.0}
    point = compute_fa_validation(volumes, oi_before, oi_after)
    assert point is not None
    assert point.silent_share == pytest.approx(100.0 / point.doi_abs_sum)
    assert point.doi_net_sum < point.doi_abs_sum


def test_compute_nedostatecny_vzorek_vraci_none() -> None:
    volumes, oi_after = _sample_maps(n=5)  # < MIN_TRADED_CONTRACTS
    assert compute_fa_validation(volumes, {}, oi_after) is None
    assert compute_fa_validation({}, {}, {}) is None
    # Dost stran, ale volume pod prahem
    tiny = {(7000.0 + i, "C"): 1.0 for i in range(12)}
    assert compute_fa_validation(tiny, {}, {}) is None


def test_compute_nulova_variance_spearman_nula() -> None:
    volumes = {(7000.0 + i, "C"): 50.0 for i in range(12)}  # samé remízy
    oi_after = {key: 10.0 * i for i, key in enumerate(volumes)}
    point = compute_fa_validation(volumes, {}, oi_after)
    assert point is not None
    assert point.spearman == 0.0


def _write_snapshot(path: Path, day: dt.date, rows: list[tuple[int, float, str, float]]) -> None:
    """Zápis minimální snapshot partice: (hodina UTC, strike, right, volume)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    table = pa.table(
        {
            "ts_min": pa.array(
                [dt.datetime.combine(day, dt.time(h), tzinfo=dt.UTC) for h, _, _, _ in rows],
                type=pa.timestamp("us", tz="UTC"),
            ),
            "strike": pa.array([s for _, s, _, _ in rows], type=pa.float64()),
            "right": pa.array([r for _, _, r, _ in rows], type=pa.string()),
            "volume": pa.array([v for _, _, _, v in rows], type=pa.float64()),
        }
    )
    pq.write_table(table, path)


MIN = dt.timedelta(minutes=1)


def _write_session(
    base: Path,
    expiry: str,
    session: dt.date,
    volumes: dict[float, float],
    *,
    every: int = 3,
    end: dt.datetime | None = None,
    no_volume_from: dict[float, dt.datetime] | None = None,
) -> None:
    """Snímky seance (17:00 CT předchozího dne → řez 16:00 CT) jako píše sekundár.

    Call strany s kumulativem rostoucím k objemu v řezu (`volumes`: strike →
    objem), snímek každý `every`. cyklus a v minutě řezu; `end` = poslední
    minuta se snímkem, `no_volume_from` = strike → od kdy nese volume NULL.
    """
    start = session_bounds(session)[0]
    cutoff = daily_close_utc(session)
    last = end or cutoff
    total = (cutoff - start) / MIN
    by_day: dict[dt.date, dict[str, list[object]]] = {}
    moment = start
    while moment <= last:
        if ((moment - start) // MIN) % every == 0 or moment == cutoff:
            cols = by_day.setdefault(
                moment.date(), {"ts_min": [], "strike": [], "right": [], "volume": []}
            )
            for strike, final in volumes.items():
                frozen = no_volume_from is not None and moment >= no_volume_from.get(
                    strike, cutoff + MIN
                )
                cols["ts_min"].append(moment)
                cols["strike"].append(strike)
                cols["right"].append("C")
                cols["volume"].append(None if frozen else final * ((moment - start) / MIN) / total)
        moment += MIN
    for day, cols in by_day.items():
        path = base / "ES" / expiry / f"{day.isoformat()}.parquet"
        path.parent.mkdir(parents=True, exist_ok=True)
        table = pa.table(
            {
                "ts_min": pa.array(cols["ts_min"], type=pa.timestamp("us", tz="UTC")),
                "strike": pa.array(cols["strike"], type=pa.float64()),
                "right": pa.array(cols["right"], type=pa.string()),
                "volume": pa.array(cols["volume"], type=pa.float64()),
            }
        )
        if path.exists():  # UTC partice nese konec jedné seance a začátek další
            table = pa.concat_tables([pq.read_table(path), table])
        pq.write_table(table, path)


def _ladder(strikes: list[float]) -> dict[float, float]:
    """Objem 10·(i+1) po stranách — s ΔOI 0,4·objem dává open-ratio přesně 0,4."""
    return {strike: 10.0 * (i + 1) for i, strike in enumerate(strikes)}


def _repos() -> tuple[OIEodRepository, FaValidationRepository]:
    db = create_engine("sqlite://")
    oi_repo = OIEodRepository(db)
    oi_repo.ensure_schema()
    fa_repo = FaValidationRepository(db)
    fa_repo.ensure_schema()
    return oi_repo, fa_repo


def _archive(oi_repo: OIEodRepository, expiry: str, day: dt.date, oi: dict[float, float]) -> None:
    """IBKR archiv dne změřený po publikaci (#1605)."""
    oi_repo.upsert_many(
        [OIRecord("ES", expiry, strike, "C", day, value) for strike, value in oi.items()],
        _after_pub(day),
    )


def test_repository_upsert_a_exists() -> None:
    repo = FaValidationRepository(create_engine("sqlite://"))
    repo.ensure_schema()
    point = FaValidationPoint(
        contracts=12,
        volume_sum=780.0,
        doi_abs_sum=312.0,
        doi_net_sum=312.0,
        open_ratio=0.4,
        spearman=1.0,
        silent_share=0.0,
    )
    record = FaValidationRecord("ES", EXPIRY, DAY, NEXT, point)
    assert not repo.exists("ES", EXPIRY, DAY)
    repo.upsert(record)
    repo.upsert(record)  # idempotence vůči restartu
    assert repo.exists("ES", EXPIRY, DAY)
    assert not repo.exists("ES", EXPIRY, NEXT)


def test_collect_spocita_ulozi_a_dedupuje(tmp_path: Path) -> None:
    db = create_engine("sqlite://")
    oi_repo = OIEodRepository(db)
    oi_repo.ensure_schema()
    fa_repo = FaValidationRepository(db)
    fa_repo.ensure_schema()

    strikes = [7000.0 + 5 * i for i in range(12)]
    _write_session(tmp_path, EXPIRY, DAY, _ladder(strikes))
    oi_repo.upsert_many(
        [OIRecord("ES", EXPIRY, s, "C", DAY, 100.0) for s in strikes], _after_pub(DAY)
    )
    oi_repo.upsert_many(
        [
            OIRecord("ES", EXPIRY, s, "C", NEXT, 100.0 + 4.0 * (i + 1))
            for i, s in enumerate(strikes)
        ],
        _after_pub(NEXT),
    )
    # Mrtvá expirace: snapshot i včerejší OI, ale dnešní OI chybí → přeskočit
    dead = "20260723"
    _write_session(tmp_path, dead, DAY, dict.fromkeys(strikes, 20.0))
    oi_repo.upsert_many([OIRecord("ES", dead, s, "P", DAY, 50.0) for s in strikes], _after_pub(DAY))

    records = _collect(tmp_path, oi_repo, fa_repo, NEXT)
    assert [(r.expiry, r.day, r.next_day) for r in records] == [(EXPIRY, DAY, NEXT)]
    point = records[0].point
    assert point.open_ratio == pytest.approx(0.4)
    assert point.spearman == pytest.approx(1.0)
    assert fa_repo.exists("ES", EXPIRY, DAY)
    # Druhý běh (restart pipeline) už bod nepřepočítává
    assert _collect(tmp_path, oi_repo, fa_repo, NEXT) == []


def test_collect_vikend_nic_pondeli_proti_patku(tmp_path: Path) -> None:
    """#1309: sobotní běh ukládal bod „pátek → sobota" nad archivem, který je
    kopií pátku (ΔOI ≈ 0, open-ratio 0,007 u 21. 8. 2026), a dedup dne pak
    zablokoval poctivý bod „pátek → pondělí"; nedělní bod bral víkendovou
    partici. O víkendu se nepočítá nic, pondělí se páruje s pátkem."""
    db = create_engine("sqlite://")
    oi_repo = OIEodRepository(db)
    oi_repo.ensure_schema()
    fa_repo = FaValidationRepository(db)
    fa_repo.ensure_schema()
    friday, saturday, sunday = dt.date(2026, 9, 25), dt.date(2026, 9, 26), dt.date(2026, 9, 27)
    monday = dt.date(2026, 9, 28)
    expiry = "20261002"
    strikes = [7000.0 + 5 * i for i in range(12)]
    _write_session(tmp_path, expiry, friday, _ladder(strikes))
    # nedělní partice nese páteční volume bez obchodu
    _write_snapshot(
        tmp_path / "ES" / expiry / f"{sunday.isoformat()}.parquet",
        sunday,
        [(20, s, "C", 10.0 * (i + 1)) for i, s in enumerate(strikes)],
    )
    for day in (friday, saturday, sunday):  # víkendové klíče = kopie pátku
        oi_repo.upsert_many(
            [OIRecord("ES", expiry, s, "C", day, 100.0) for s in strikes], _after_pub(day)
        )
    oi_repo.upsert_many(
        [
            OIRecord("ES", expiry, s, "C", monday, 100.0 + 4.0 * (i + 1))
            for i, s in enumerate(strikes)
        ],
        _after_pub(monday),
    )

    assert _collect(tmp_path, oi_repo, fa_repo, saturday) == []
    assert _collect(tmp_path, oi_repo, fa_repo, sunday) == []
    assert not fa_repo.exists("ES", expiry, friday)

    records = _collect(tmp_path, oi_repo, fa_repo, monday)
    assert [(r.expiry, r.day, r.next_day) for r in records] == [(expiry, friday, monday)]
    assert records[0].point.open_ratio == pytest.approx(0.4)


def test_vikendovy_radek_neblokuje_pondelni_bod(tmp_path: Path) -> None:
    """#1309: produkce má ES/NQ 20260928 day=25. 9. → next_day=26. 9. (sobotní
    běh před opravou). Dedup podle `day` by pondělní bod „pátek → pondělí"
    přeskočil — víkendový řádek se nepočítá, pondělí ho přepočítá a upsert
    přepíše; poctivý pondělní bod už pak dedup drží."""
    db = create_engine("sqlite://")
    oi_repo = OIEodRepository(db)
    oi_repo.ensure_schema()
    fa_repo = FaValidationRepository(db)
    fa_repo.ensure_schema()
    friday, saturday, monday = dt.date(2026, 9, 25), dt.date(2026, 9, 26), dt.date(2026, 9, 28)
    expiry = "20260928"
    strikes = [7000.0 + 5 * i for i in range(12)]
    _write_session(tmp_path, expiry, friday, _ladder(strikes))
    oi_repo.upsert_many(
        [OIRecord("ES", expiry, s, "C", friday, 100.0) for s in strikes], _after_pub(friday)
    )
    oi_repo.upsert_many(
        [
            OIRecord("ES", expiry, s, "C", monday, 100.0 + 4.0 * (i + 1))
            for i, s in enumerate(strikes)
        ],
        _after_pub(monday),
    )
    stale = FaValidationPoint(
        contracts=462,
        volume_sum=1.0,
        doi_abs_sum=1.0,
        doi_net_sum=1.0,
        open_ratio=0.3825,
        spearman=-0.441,
        silent_share=0.0,
    )
    fa_repo.upsert(FaValidationRecord("ES", expiry, friday, saturday, stale))
    assert not fa_repo.exists("ES", expiry, friday)

    records = _collect(tmp_path, oi_repo, fa_repo, monday)
    assert [(r.expiry, r.day, r.next_day) for r in records] == [(expiry, friday, monday)]
    assert records[0].point.open_ratio == pytest.approx(0.4)
    assert fa_repo.exists("ES", expiry, friday)
    # Restart pipeline v pondělí: bod už je poctivý a dedup ho drží
    assert _collect(tmp_path, oi_repo, fa_repo, monday) == []


def test_collect_bere_jen_strany_s_ibkr_merenim_po_publikaci(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """#1605: obchodovaná strana, kterou archiv D+1 nese z tasty (předchozí
    publikace, ΔOI 0), nebo kterou v D po publikaci nezměřilo IBKR ani neobnovil
    tasty (B+), je „nevíme": vypadne z volume i z OI před/po. Jinak by ΔOI 0
    (nebo −oi_before) srazilo open-ratio a korelaci. Strana D z tasty bez řádku
    ve snímku D (mimo univerzum IBKR) má volume neznámý, ne 0 — vypadne taky."""
    db = create_engine("sqlite://")
    oi_repo = OIEodRepository(db)
    oi_repo.ensure_schema()
    fa_repo = FaValidationRepository(db)
    fa_repo.ensure_schema()
    measured = [7000.0 + 5 * i for i in range(12)]
    tasty_d1 = [7100.0, 7105.0, 7110.0]  # D změřeno, D+1 jen tasty z 00:00
    tasty_d = [7200.0]  # D jen tasty před publikací D, D+1 změřeno
    tasty_d_after = [7300.0]  # D tasty obnovené po publikaci D (B+), D+1 změřeno
    tasty_no_volume = [7400.0]  # jako 7300, ale bez řádku ve snímku D
    _write_session(
        tmp_path,
        EXPIRY,
        DAY,
        _ladder(measured + tasty_d_after) | dict.fromkeys(tasty_d1 + tasty_d, 100.0),
    )
    oi_repo.upsert_many(
        [OIRecord("ES", EXPIRY, s, "C", DAY, 100.0) for s in measured + tasty_d1], _after_pub(DAY)
    )
    oi_repo.upsert_many(
        [OIRecord("ES", EXPIRY, s, "C", DAY, 100.0) for s in tasty_d],
        tasty_captured_ts=dt.datetime.combine(DAY, dt.time(0, 0), tzinfo=dt.UTC),
    )
    oi_repo.upsert_many(
        [OIRecord("ES", EXPIRY, s, "C", DAY, 100.0) for s in tasty_d_after + tasty_no_volume],
        tasty_captured_ts=_after_pub(DAY) + dt.timedelta(hours=7),
    )
    oi_repo.upsert_many(
        [OIRecord("ES", EXPIRY, s, "C", NEXT, 100.0) for s in tasty_d1],
        tasty_captured_ts=dt.datetime.combine(NEXT, dt.time(0, 0), tzinfo=dt.UTC),
    )
    oi_repo.upsert_many(
        [
            OIRecord("ES", EXPIRY, s, "C", NEXT, 100.0 + 4.0 * (i + 1))
            for i, s in enumerate(measured + tasty_d_after)
        ]
        + [OIRecord("ES", EXPIRY, s, "C", NEXT, 160.0) for s in tasty_d]
        + [OIRecord("ES", EXPIRY, s, "C", NEXT, 600.0) for s in tasty_no_volume],
        _after_pub(NEXT),
    )

    with caplog.at_level(logging.INFO, logger="gexlens_engine.storage.fa_validation"):
        records = _collect(tmp_path, oi_repo, fa_repo, NEXT)

    assert [(r.expiry, r.day) for r in records] == [(EXPIRY, DAY)]
    point = records[0].point
    assert point.contracts == 13  # strany změřené v obou dnech, D i z tasty po publikaci
    assert point.open_ratio == pytest.approx(0.4)  # tichá strana 7400 by dala 0,95
    assert point.spearman == pytest.approx(1.0)
    assert point.silent_share == 0.0
    assert (
        "17 obchodovaných stran, 4 mimo strany změřené po publikaci (D+1 3, D 1), D tasty 1, "
        "D tasty bez volume 1, bez objemu u řezu 0" in caplog.text
    )


def test_collect_bez_ibkr_mereni_po_publikaci_bod_neulozi(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """#1605: D+1 zatím jen tasty → žádný bod (ani zámek dne), log zvlášť."""
    db = create_engine("sqlite://")
    oi_repo = OIEodRepository(db)
    oi_repo.ensure_schema()
    fa_repo = FaValidationRepository(db)
    fa_repo.ensure_schema()
    strikes = [7000.0 + 5 * i for i in range(12)]
    _write_session(tmp_path, EXPIRY, DAY, _ladder(strikes))
    oi_repo.upsert_many(
        [OIRecord("ES", EXPIRY, s, "C", DAY, 100.0) for s in strikes], _after_pub(DAY)
    )
    oi_repo.upsert_many(
        [OIRecord("ES", EXPIRY, s, "C", NEXT, 100.0) for s in strikes],
        tasty_captured_ts=dt.datetime.combine(NEXT, dt.time(0, 0), tzinfo=dt.UTC),
    )

    with caplog.at_level(logging.INFO, logger="gexlens_engine.storage.fa_validation"):
        assert _collect(tmp_path, oi_repo, fa_repo, NEXT) == []

    assert "bez stran změřených po publikaci v obou dnech" in caplog.text
    assert not fa_repo.exists("ES", EXPIRY, DAY)


def test_recent_sessions_obchodni_dny_pred_dneskem() -> None:
    """#1544: dopočet bere obchodní dny, ne kalendářní — svátek a víkend přeskočí."""
    monday = dt.date(2026, 12, 28)  # pá 25. 12. svátek, čt 24. 12. zkrácená seance
    assert recent_sessions(monday, limit=3) == [
        dt.date(2026, 12, 22),
        dt.date(2026, 12, 23),
        dt.date(2026, 12, 24),
    ]
    assert recent_sessions(dt.date(2026, 9, 28)) == [
        dt.date(2026, 9, 21),
        dt.date(2026, 9, 22),
        dt.date(2026, 9, 23),
        dt.date(2026, 9, 24),
        dt.date(2026, 9, 25),
    ]


def test_promeskany_den_dopocita_dalsi_beh(tmp_path: Path) -> None:
    """#1544: job v den D+1 neběžel (výpadek enginu, NQ 9. 10. 2026) — běh v D+2
    dopočítá bod D → D+1 vedle bodu D+1 → D+2."""
    oi_repo, fa_repo = _repos()
    monday, tuesday, wednesday = dt.date(2026, 7, 20), dt.date(2026, 7, 21), dt.date(2026, 7, 22)
    strikes = [7000.0 + 5 * i for i in range(12)]
    for session in (monday, tuesday):
        _write_session(tmp_path, EXPIRY, session, _ladder(strikes))
    _archive(oi_repo, EXPIRY, monday, dict.fromkeys(strikes, 100.0))
    _archive(oi_repo, EXPIRY, tuesday, {s: 100.0 + 4.0 * (i + 1) for i, s in enumerate(strikes)})
    _archive(oi_repo, EXPIRY, wednesday, {s: 100.0 + 8.0 * (i + 1) for i, s in enumerate(strikes)})

    records = _collect(tmp_path, oi_repo, fa_repo, wednesday)

    assert [(r.day, r.next_day) for r in records] == [(monday, tuesday), (tuesday, wednesday)]
    assert all(r.point.open_ratio == pytest.approx(0.4) for r in records)
    assert _collect(tmp_path, oi_repo, fa_repo, wednesday) == []


def test_chybejici_archiv_neparuje_pres_dve_seance(tmp_path: Path) -> None:
    """Archiv D+1 chybí (engine celý den stál): objem D se nepáruje s ΔOI D → D+2,
    ta by sčítala tok dvou seancí proti objemu jedné."""
    oi_repo, fa_repo = _repos()
    monday, wednesday = dt.date(2026, 7, 20), dt.date(2026, 7, 22)
    strikes = [7000.0 + 5 * i for i in range(12)]
    _write_session(tmp_path, EXPIRY, monday, _ladder(strikes))
    _archive(oi_repo, EXPIRY, monday, dict.fromkeys(strikes, 100.0))
    _archive(oi_repo, EXPIRY, wednesday, {s: 100.0 + 8.0 * (i + 1) for i, s in enumerate(strikes)})

    assert _collect(tmp_path, oi_repo, fa_repo, wednesday) == []
    assert not fa_repo.exists("ES", EXPIRY, monday)


def test_strana_bez_objemu_u_rezu_je_nevime(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """#1668 bod 2: strana bez objemu v posledním úseku před řezem (NQ 29. 9. 2026:
    18:16–21:33 UTC `volume` NULL) není tichá strana s objemem 0 — vypadne."""
    oi_repo, fa_repo = _repos()
    strikes = [7000.0 + 5 * i for i in range(12)]
    blind = 7200.0
    _write_session(
        tmp_path,
        EXPIRY,
        DAY,
        _ladder(strikes) | {blind: 500.0},
        no_volume_from={blind: dt.datetime(2026, 7, 23, 18, 16, tzinfo=dt.UTC)},
    )
    _archive(oi_repo, EXPIRY, DAY, dict.fromkeys([*strikes, blind], 100.0))
    _archive(
        oi_repo,
        EXPIRY,
        NEXT,
        {s: 100.0 + 4.0 * (i + 1) for i, s in enumerate(strikes)} | {blind: 400.0},
    )

    with caplog.at_level(logging.INFO, logger="gexlens_engine.storage.fa_validation"):
        records = _collect(tmp_path, oi_repo, fa_repo, NEXT)

    assert len(records) == 1
    point = records[0].point
    assert point.contracts == 12
    assert point.open_ratio == pytest.approx(0.4)  # jako tichá strana by dala 1,17
    assert point.silent_share == 0.0
    assert "bez objemu u řezu 1" in caplog.text


def test_useknuty_den_bez_bodu(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    """#1668 bod 3: snímky dne končí před řezem (9. 10. 2026 ve 14:18 UTC) — den bod
    nedá (open-ratio NQ by vyšlo 4,9) a nezamkne se."""
    oi_repo, fa_repo = _repos()
    strikes = [7000.0 + 5 * i for i in range(12)]
    _write_session(
        tmp_path,
        EXPIRY,
        DAY,
        _ladder(strikes),
        every=1,
        end=dt.datetime(2026, 7, 23, 14, 18, tzinfo=dt.UTC),
    )
    _archive(oi_repo, EXPIRY, DAY, dict.fromkeys(strikes, 100.0))
    _archive(oi_repo, EXPIRY, NEXT, {s: 100.0 + 4.0 * (i + 1) for i, s in enumerate(strikes)})

    with caplog.at_level(logging.INFO, logger="gexlens_engine.storage.fa_validation"):
        assert _collect(tmp_path, oi_repo, fa_repo, NEXT) == []

    assert "snímky končí 14:18, obchod do 21:00 UTC — den bez bodu (#1668)" in caplog.text
    assert not fa_repo.exists("ES", EXPIRY, DAY)
