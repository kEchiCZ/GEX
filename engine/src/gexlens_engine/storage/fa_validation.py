"""Úložiště a job denní FA validace (#232, ADR-0011).

Job běží v pipeline po finálním OI archivu dne (#1314): pro každou expiraci
a seanci D bez bodu (posledních `CATCH_UP_SESSIONS` obchodních dnů, #1544)
spočítá open-ratio a rank korelaci (`compute.favalidation`) objemu seance D
proti ΔOI archivů D → D+1 a bod uloží do tabulky `fa_validation`. ΔOI bere jen
ze stran změřených po publikaci CME (#1605, `measured_oi_pair`), objem a platný
den ze snímků stejně jako kalibrace ρ (`snapshot_session_volumes`, #1668).

Sdílené pomůcky obou jobů (seance, objem seance ze snímků, strany změřené po
publikaci) žijí tady; `storage.fa_calibration` je importuje.
"""

import datetime as dt
import logging
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq
from sqlalchemy import Column, Date, Float, Integer, MetaData, String, Table, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.engine import Engine
from sqlalchemy.sql import Executable

from gexlens_engine.compute.facalibration import (
    SessionVolumeCoverage,
    session_coverage_from_summary,
)
from gexlens_engine.compute.favalidation import (
    FaValidationPoint,
    Key,
    compute_fa_validation,
)
from gexlens_engine.compute.marketclock import daily_close_utc
from gexlens_engine.compute.settle import is_trading_session, session_bounds
from gexlens_engine.storage.oi_archive import OIEodRepository

logger = logging.getLogger(__name__)

#: Ranní joby dopočítají nejvýš tolik obchodních dnů zpět (promeškaný den:
#: FA validace #1544, kalibrace ρ #1668); starší mezeru dorovná zpětný přepočet
CATCH_UP_SESSIONS = 5

metadata = MetaData()

fa_validation_table = Table(
    "fa_validation",
    metadata,
    Column("symbol", String(16), primary_key=True),
    Column("expiry", String(16), primary_key=True),
    Column("day", Date, primary_key=True),
    Column("next_day", Date, nullable=False),
    Column("contracts", Integer, nullable=False),
    Column("volume_sum", Float, nullable=False),
    Column("doi_abs_sum", Float, nullable=False),
    Column("doi_net_sum", Float, nullable=False),
    Column("open_ratio", Float, nullable=False),
    Column("spearman", Float, nullable=False),
    Column("silent_share", Float, nullable=False),
)

#: Čas publikace OI CME pro UTC den archivu (`Settings.oi_publication_utc`)
PublicationUtc = Callable[[dt.date], dt.datetime]


def measured_oi_pair(
    oi_repository: OIEodRepository,
    symbol: str,
    expiry: str,
    today: dt.date,
    previous: dt.date,
    publication_utc: PublicationUtc,
) -> tuple[dict[Key, float], dict[Key, float], frozenset[Key]]:
    """(oi_before, oi_after, strany D z tasty) ze stran změřených po publikaci (#1605).

    Finalita potvrzuje jen univerzum IBKR čtení; stranu, kterou archiv nese
    z tasty bez obnovy po publikaci nebo z IBKR čtení před publikací, nese
    předchozí publikace — ΔOI by vyšlo přesně 0 (NQ od 5. 10. 2026 medián α 0
    v 7 z 8 bodů). Taková strana je „nevíme", ne nula (#1172): volající bere
    jen klíče obou map.

    Varianta B+ (vlastník 19. 10. 2026): obě strany proti své publikaci.
    Strana D+1 jen z IBKR měření po publikaci D+1. Strana D bere navíc tasty
    řádky s `tasty_captured_ts` ≥ publikace D: tasty obnoví řádek jen při
    změně OI, takový řádek tedy nese publikaci D. Na straně D+1 by stejné
    pravidlo znamenalo „ΔOI ≠ 0" — vypadly by skutečné nuly a α by se
    vychýlila nahoru. Třetí prvek = strany D nesené (i) tasty řádkem, pro
    rozpad logu bodu.

    Limit (#1626, vlastník 19. 10. 2026 varianta A): tasty nese publikaci D
    už kolem 01:50 UTC dne D, ne až po publikaci CME v 07:00 CT. Řádek
    obnovený v noci má `tasty_captured_ts` před prahem a po něm se hodnota
    nemění, takže strana D z tasty se bere jen výjimečně (změna OI přes den)
    a B+ v praxi dává totéž co B. Data se nekazí, strana bez měření je
    „nevíme“.
    """

    def measured(day: dt.date, *, include_tasty: bool) -> dict[Key, float]:
        return {
            (r.strike, r.right): r.oi
            for r in oi_repository.measured_values_for(
                symbol, expiry, day, since=publication_utc(day), include_tasty=include_tasty
            )
        }

    before = measured(previous, include_tasty=True)
    before_tasty = frozenset(before.keys() - measured(previous, include_tasty=False).keys())
    return before, measured(today, include_tasty=False), before_tasty


@dataclass(frozen=True)
class FaValidationRecord:
    symbol: str
    expiry: str
    day: dt.date  # den, jehož volume se validuje
    next_day: dt.date  # den archivu, vůči němuž se počítá ΔOI
    point: FaValidationPoint


class FaValidationRepository:
    """Přístup k tabulce fa_validation; upsert je idempotentní vůči restartům."""

    def __init__(self, engine: Engine) -> None:
        self._engine = engine

    def ensure_schema(self) -> None:
        metadata.create_all(self._engine)

    def exists(self, symbol: str, expiry: str, day: dt.date) -> bool:
        """Má den `day` expirace platný bod (dedup jobu)?

        Bod, jehož `next_day` není obchodní den, se nepočítá (#1309): sobotní
        a nedělní běhy před opravou párovaly volume pátku s víkendovým archivem
        (kopie pátku nebo už pondělí) a takový řádek by dedupem zablokoval
        poctivý bod „pátek → pondělí". Pondělní běh ho proto přepočítá a upsert
        víkendový řádek přepíše — bez ručního zásahu do dat.
        """
        stmt = select(fa_validation_table.c.next_day).where(
            fa_validation_table.c.symbol == symbol,
            fa_validation_table.c.expiry == expiry,
            fa_validation_table.c.day == day,
        )
        with self._engine.connect() as conn:
            row = conn.execute(stmt).first()
        return row is not None and is_trading_session(row.next_day)

    def upsert(self, record: FaValidationRecord) -> None:
        row = {
            "symbol": record.symbol,
            "expiry": record.expiry,
            "day": record.day,
            "next_day": record.next_day,
            "contracts": record.point.contracts,
            "volume_sum": record.point.volume_sum,
            "doi_abs_sum": record.point.doi_abs_sum,
            "doi_net_sum": record.point.doi_net_sum,
            "open_ratio": record.point.open_ratio,
            "spearman": record.point.spearman,
            "silent_share": record.point.silent_share,
        }
        primary_key = ["symbol", "expiry", "day"]
        update_cols = {k: v for k, v in row.items() if k not in primary_key}
        dialect = self._engine.dialect.name
        stmt: Executable
        if dialect == "postgresql":
            pg_stmt = pg_insert(fa_validation_table).values([row])
            stmt = pg_stmt.on_conflict_do_update(
                index_elements=primary_key,
                set_={k: pg_stmt.excluded[k] for k in update_cols},
            )
        elif dialect == "sqlite":
            sqlite_stmt = sqlite_insert(fa_validation_table).values([row])
            stmt = sqlite_stmt.on_conflict_do_update(
                index_elements=primary_key,
                set_={k: sqlite_stmt.excluded[k] for k in update_cols},
            )
        else:
            raise ValueError(f"Nepodporovaný databázový dialekt pro upsert: {dialect!r}")
        with self._engine.begin() as conn:
            conn.execute(stmt)


def previous_session(today: dt.date) -> dt.date:
    """Poslední obchodní den před `today` (pondělí → pátek, svátky NYSE přeskočí)."""
    day = today - dt.timedelta(days=1)
    while not is_trading_session(day):
        day -= dt.timedelta(days=1)
    return day


def next_session(day: dt.date) -> dt.date:
    """První obchodní den po `day` (pátek → pondělí, svátky NYSE přeskočí)."""
    day += dt.timedelta(days=1)
    while not is_trading_session(day):
        day += dt.timedelta(days=1)
    return day


def recent_sessions(today: dt.date, *, limit: int = CATCH_UP_SESSIONS) -> list[dt.date]:
    """Posledních `limit` obchodních dnů před `today`, od nejstaršího (dopočet FA validace)."""
    sessions = [previous_session(today)]
    while len(sessions) < limit:
        sessions.append(previous_session(sessions[-1]))
    return sorted(sessions)


def snapshot_session_volumes(chain_dir: Path, session: dt.date) -> SessionVolumeCoverage:
    """Objem stran řetězu za seanci `session` a pokrytí seance ze snímků (ADR-0061 bod 3).

    Seance začíná v 17:00 CT předchozího dne, takže leží ve dvou UTC particích
    (#1002); čte se jen `ts_min`, strana a kumulativní `volume`. Jedno pravidlo
    objemu a platného dne pro kalibraci ρ i FA validaci (#1668).

    Souhrn stran a minut počítá pyarrow, do Pythonu jde jen výsledek po
    stranách (#1695): `to_pylist()` obou partic držel GIL 6–9 s a smyčka
    asyncio stála až 5,8 s. Pokrytí z něj spočítá táž čistá funkce
    (`session_coverage_from_summary`) jako z řádků.
    """
    start = session_bounds(session)[0]
    cutoff = daily_close_utc(session)
    peak: dict[Key, float] = {}
    last_volume: dict[Key, dt.datetime] = {}
    seen: set[Key] = set()
    minutes: set[dt.datetime] = set()
    for day in sorted({start.date(), session}):
        path = chain_dir / f"{day.isoformat()}.parquet"
        if not path.exists():
            continue
        table = rows_in_window(
            pq.read_table(path, columns=["ts_min", "strike", "right", "volume"]),
            start=start,
            end=cutoff,
        )
        minutes.update(pc.unique(table.column("ts_min")).to_pylist())
        seen.update(side_keys(table.group_by(["strike", "right"], use_threads=False).aggregate([])))
        measured = table.filter(pc.is_valid(table.column("volume")))
        sides = measured.group_by(["strike", "right"], use_threads=False).aggregate(
            [("volume", "max"), ("ts_min", "max")]
        )
        for key, volume, ts in zip(
            side_keys(sides),
            sides.column("volume_max").to_pylist(),
            sides.column("ts_min_max").to_pylist(),
            strict=True,
        ):
            peak[key] = max(peak.get(key, 0.0), float(volume))
            if key not in last_volume or ts > last_volume[key]:
                last_volume[key] = ts
    return session_coverage_from_summary(peak, last_volume, seen, minutes, start, cutoff)


def rows_in_window(
    table: pa.Table, *, end: dt.datetime, start: dt.datetime | None = None
) -> pa.Table:
    """Řádky snímku s `ts_min` v [start, end] (NULL čas vypadne), filtr v pyarrow (#1695)."""
    ts = table.column("ts_min")
    mask = pc.and_(pc.is_valid(ts), pc.less_equal(ts, pa.scalar(end, type=ts.type)))
    if start is not None:
        mask = pc.and_(mask, pc.greater_equal(ts, pa.scalar(start, type=ts.type)))
    return table.filter(mask)


def side_keys(table: pa.Table) -> list[Key]:
    """Klíče stran (strike, right) tabulky jako Python n-tice — jen pro výsledek po stranách."""
    strikes = table.column("strike").to_pylist()
    rights = table.column("right").to_pylist()
    return [(float(strike), str(right)) for strike, right in zip(strikes, rights, strict=True)]


def collect_fa_validation(
    symbol: str,
    snapshots_dir: Path,
    oi_repository: OIEodRepository,
    fa_repository: FaValidationRepository,
    today: dt.date,
    *,
    publication_utc: PublicationUtc,
) -> list[FaValidationRecord]:
    """Spočítá a uloží chybějící validační body symbolu k dnešnímu OI archivu.

    Seance D jsou posledních `CATCH_UP_SESSIONS` obchodních dnů před `today`
    (`recent_sessions`, #1544): den, kdy job neběžel (výpadek enginu, archiv
    bez finality), se dopočítá dalším během. Bod seance D páruje objem D
    s ΔOI archivů D → další obchodní den, nikdy přes dvě seance: chybí-li archiv
    jednoho z nich, bod nevznikne. Body expirací jsou nezávislé, dedup podle
    (expirace, D). Vrátí nově uložené záznamy v pořadí expirací a dnů.
    Blokující (parquet + DB) — volat přes to_thread.

    Jen obchodní den na obou koncích (#1309): víkendový archiv je kopie pátku
    (nebo už pondělí), sobotní běh proto nic nepočítá a pátek se páruje
    s pondělím.
    """
    records: list[FaValidationRecord] = []
    base = snapshots_dir / symbol
    if not is_trading_session(today) or not base.is_dir():
        return records
    sessions = recent_sessions(today)
    for exp_dir in sorted(p for p in base.iterdir() if p.is_dir()):
        for session in sessions:
            record = _validation_point(
                symbol, exp_dir, session, oi_repository, fa_repository, publication_utc
            )
            if record is not None:
                records.append(record)
    return records


def _validation_point(
    symbol: str,
    exp_dir: Path,
    session: dt.date,
    oi_repository: OIEodRepository,
    fa_repository: FaValidationRepository,
    publication_utc: PublicationUtc,
) -> FaValidationRecord | None:
    """Bod FA validace jedné expirace a seance; uloží ho a vrátí, jinak None.

    Porovnávají se jen strany změřené po publikaci v obou dnech
    (`measured_oi_pair`, #1605): volume, OI před i po se omezí na ně, jinak
    by chybějící hodnota platila jako 0 a dala ΔOI = −oi_before. Objem a platný
    den jsou ze snímků stejně jako u kalibrace ρ (`snapshot_session_volumes`,
    #1668): den, jehož snímky končí před řezem nebo mají mezeru, bod nedá;
    strana bez objemu v posledním úseku před řezem je „nevíme“, ne 0. Strana D
    z tasty bez řádku ve snímku D vypadne taky — její volume je neznámý.
    Expirace bez takových stran se neukládá a zkusí se při dalším běhu.
    """
    expiry = exp_dir.name
    if not (exp_dir / f"{session.isoformat()}.parquet").exists():
        return None
    if fa_repository.exists(symbol, expiry, session):
        return None
    next_day = next_session(session)
    if oi_repository.latest_trading_day_before(symbol, expiry, next_day) != session:
        return None  # archiv seance chybí: ΔOI by sčítala dvě seance
    oi_before, oi_after, before_tasty = measured_oi_pair(
        oi_repository, symbol, expiry, next_day, session, publication_utc
    )
    known = oi_after.keys() & oi_before.keys()
    if not known:
        # Mrtvá expirace (archiv dalšího dne ji nenese) se přeskakuje mlčky
        if oi_repository.values_for(symbol, expiry, next_day):
            logger.info(
                "FA validace %s %s %s: bez stran změřených po publikaci v obou dnech "
                "(D+1 %d, D %d stran) — bod se neukládá, zkusí se znovu",
                symbol,
                expiry,
                session,
                len(oi_after),
                len(oi_before),
            )
        return None
    coverage = snapshot_session_volumes(exp_dir, session)
    problem = coverage.problem()
    if problem is not None:
        logger.info(
            "FA validace %s %s %s: %s — den bez bodu (#1668)", symbol, expiry, session, problem
        )
        return None
    volumes = coverage.volumes
    # „Nevíme“, ne 0 (#1172): strana se snímkem bez objemu u řezu (#1668) a strana
    # D z tasty (B+) mimo univerzum IBKR dne D bez řádku snímku — jako tichá strana
    # by nafoukla open-ratio i silent_share. IBKR strany bez řádku snímku beze změny.
    no_volume_at_close = known & coverage.unknown
    tasty_no_volume = {
        key for key in known - coverage.unknown if key in before_tasty and key not in volumes
    }
    known -= no_volume_at_close | tasty_no_volume
    traded = [key for key, volume in volumes.items() if volume > 0]
    no_after = sum(1 for key in traded if key not in oi_after)
    no_before = sum(1 for key in traded if key in oi_after and key not in oi_before)
    tasty_before = sum(1 for key in traded if key in known and key in before_tasty)
    logger.info(
        "FA validace %s %s %s: %d obchodovaných stran, %d mimo strany změřené "
        "po publikaci (D+1 %d, D %d), D tasty %d, D tasty bez volume %d, "
        "bez objemu u řezu %d",
        symbol,
        expiry,
        session,
        len(traded),
        no_after + no_before,
        no_after,
        no_before,
        tasty_before,
        len(tasty_no_volume),
        len(no_volume_at_close),
    )
    point = compute_fa_validation(
        {key: volume for key, volume in volumes.items() if key in known},
        {key: oi_before[key] for key in known},
        {key: oi_after[key] for key in known},
    )
    if point is None:
        logger.info(
            "FA validace %s %s %s: nedostatečný vzorek — bod se neukládá",
            symbol,
            expiry,
            session,
        )
        return None
    record = FaValidationRecord(symbol, expiry, session, next_day, point)
    fa_repository.upsert(record)
    return record
