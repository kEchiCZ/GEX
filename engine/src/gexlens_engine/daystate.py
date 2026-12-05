"""Navázání denního stavu pipeline uprostřed seance (F17c #1944, dodatek ADR-0024).

Stav minutového cyklu žije jen v paměti a pipeline vzniká znovu při startu,
pádu, přepojení IBKR i rollu v settle. Dnešní partice a PG jsou checkpoint
(Rozhodnuto 3. 12., 1 A v #1094; soubor `engine_state` nevzniká). Tady se
při založení pipeline čte:

- maximum denního kumulativu objemu kontraktů (#1602) pro tři `SessionVolumes`
  (tracker CumΔ, setupy, tendence) ze snímků aktivní expirace;
- okna tendence: 10 min (flowΔ a cena minuty) z flow a barů symbolu, 30 min
  (zdi, ATM IV) z levels a snímků aktivní expirace; hysterezi pásma z PG
  čte `tendency_seed`;
- vzorky stavu mapy (#1245) z minut US RTH před startem.

Okno je seance okamžiku startu (`session_bounds`, obě UTC partice), takže
stav včerejší, sobotní ani nedělní seance se nenačte a nedělní otevření
začíná od nuly. Řady expirace se berou jen z minut pipeline: od začátku
seance, po settle seance (roll, #1331) až od minuty po settle. Sekundární
runtime téže expirace před rollem píše snímky a levels taky, ale jeho minuty
živá pipeline neviděla. Tok a cena patří symbolu a přes roll jdou spojitě.

Cena minuty je close baru minuty před ní (živý spot se neukládá, Rozhodnuto
5. 12. A v #1094); vzorky gammy stavu mapy jdou týmž čtením jako backfill
(`mapstate.read_session_stats`). Chyba čtení se ohlásí do logu a pipeline
startuje bez navázání (volá `__main__.create_pipeline`).
"""

import asyncio
import datetime as dt
import logging
import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import NamedTuple

import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

from gexlens_engine.compute.cumdelta import stored_sources
from gexlens_engine.compute.settle import session_bounds, settle_ts, trading_session_date
from gexlens_engine.mapstate import (
    MapStateCollector,
    _read_dominance,
    _read_gamma_abs,
    _rth_minutes,
)
from gexlens_engine.probes import T9ProbeCollector
from gexlens_engine.runtime import EngineRuntime
from gexlens_engine.setups import SetupEngine
from gexlens_engine.storage.parquet_store import (
    FLOW_SCHEMA,
    LEVELS_SCHEMA,
    read_bars,
    read_session_features,
)
from gexlens_engine.storage.tendency_store import TendencyRepository
from gexlens_engine.tendency import (
    IV_LOOKBACK_MIN,
    SLOPE_LOOKBACK_MIN,
    WALL_LOOKBACK_MIN,
    TendencyEngine,
    TendencySeed,
    atm_iv,
)

logger = logging.getLogger(__name__)

_MINUTE = dt.timedelta(minutes=1)


@dataclass(frozen=True)
class PipelineWindow:
    """Seance startu a první minuta pipeline aktivní expirace v ní; `end` = start (bez něj)."""

    session: dt.date
    session_start: dt.datetime
    start: dt.datetime
    end: dt.datetime

    @property
    def days(self) -> list[dt.date]:
        """UTC dny partic okna seance (večer D−1 a D, #1002, #1390)."""
        first = self.session_start.date()
        last = (self.end - dt.timedelta(microseconds=1)).date()
        return [first + dt.timedelta(days=n) for n in range((last - first).days + 1)]


def pipeline_window(now: dt.datetime) -> PipelineWindow:
    """Okno navázání pro start v `now` (UTC).

    Pipeline aktivní expirace běží od začátku seance; po settle seance je
    aktivní nová expirace, a to od minuty po settle (roll až po cyklu minuty
    settle, `backtest_setups.active_window`). Do té doby její řady psal jen
    sekundární runtime. Limit: řetěz vypořádaný v SOQ 9:30 ET (pinovaný kvartální
    kontrakt, #1366) roluje dopoledne; restart mezi rollem a settle seance by
    vzal i minuty sekundáru nové expirace z doby před rollem.
    """
    session = trading_session_date(now)
    session_start, _ = session_bounds(session)
    settle = settle_ts(session)
    start = settle + _MINUTE if now >= settle else session_start
    return PipelineWindow(session=session, session_start=session_start, start=start, end=now)


class _LevelsMinute(NamedTuple):
    ts: dt.datetime
    call_wall: float | None
    put_wall: float | None
    total_gex: float | None


@dataclass(frozen=True)
class MapSamples:
    """Vzorky stavu mapy minut US RTH před startem (`MapStateCollector.seed`)."""

    gex_abs: list[float]
    gamma_abs: list[float]
    dominance: list[float]
    thin_flags: list[bool]


@dataclass(frozen=True)
class DayState:
    """Stav seance z partic; prázdný = start bez navázání (nová seance, bez dat)."""

    window: PipelineWindow
    #: Maximum denního kumulativu objemu per (strike, right) z minut pipeline
    volume_max: dict[tuple[float, str], float] = field(default_factory=dict)
    flow_rows: tuple[tuple[dt.datetime, float | None], ...] = ()
    prices: tuple[tuple[dt.datetime, float], ...] = ()
    walls: tuple[tuple[dt.datetime, float | None, float | None], ...] = ()
    ivs: tuple[tuple[dt.datetime, float], ...] = ()
    map_samples: MapSamples | None = None


def _filter_window(table: pa.Table, column: str, start: dt.datetime, end: dt.datetime) -> pa.Table:
    ts_type = table.schema.field(column).type
    mask = pc.and_(
        pc.greater_equal(table.column(column), pa.scalar(start, type=ts_type)),
        pc.less(table.column(column), pa.scalar(end, type=ts_type)),
    )
    return table.filter(mask)


def _read_levels(
    derived_dir: Path, symbol: str, expiry: str, window: PipelineWindow
) -> list[_LevelsMinute]:
    """Minuty pipeline expirace v okně: levels píše jen runtime IBKR řetězu (#1849)."""
    rows: dict[dt.datetime, _LevelsMinute] = {}
    for day in window.days:
        path = derived_dir / symbol / expiry / "levels" / f"{day.isoformat()}.parquet"
        if not path.exists():
            continue
        table = _filter_window(
            pq.read_table(path, schema=LEVELS_SCHEMA), "ts_min", window.start, window.end
        )
        for row in table.to_pylist():
            rows[row["ts_min"]] = _LevelsMinute(
                row["ts_min"], row["call_wall"], row["put_wall"], row["total_gex"]
            )
    return [rows[ts] for ts in sorted(rows)]


def _read_snapshots(
    snapshots_dir: Path,
    symbol: str,
    expiry: str,
    window: PipelineWindow,
    minutes: Sequence[dt.datetime],
    iv_minutes: set[dt.datetime],
) -> tuple[dict[tuple[float, str], float], dict[dt.datetime, list[tuple[float, float | None]]]]:
    """Maximum objemu per kontrakt přes minuty pipeline a kotace minut okna IV."""
    maxima: dict[tuple[float, str], float] = {}
    quotes: dict[dt.datetime, list[tuple[float, float | None]]] = {}
    if not minutes:
        return maxima, quotes
    for day in window.days:
        path = snapshots_dir / symbol / expiry / f"{day.isoformat()}.parquet"
        if not path.exists():
            continue
        table = pq.read_table(path, columns=["ts_min", "strike", "right", "volume", "iv"])
        ts_type = table.schema.field("ts_min").type
        table = table.filter(pc.is_in(table.column("ts_min"), pa.array(minutes, type=ts_type)))
        fed = table.filter(pc.is_valid(table.column("volume")))
        if fed.num_rows:
            grouped = fed.group_by(["strike", "right"]).aggregate([("volume", "max")])
            for strike, right, volume in zip(
                grouped.column("strike").to_pylist(),
                grouped.column("right").to_pylist(),
                grouped.column("volume_max").to_pylist(),
                strict=True,
            ):
                if strike is None or right is None or volume is None:
                    continue
                key = (float(strike), str(right))
                maxima[key] = max(maxima.get(key, 0.0), float(volume))
        if iv_minutes:
            recent = table.filter(
                pc.is_in(table.column("ts_min"), pa.array(sorted(iv_minutes), type=ts_type))
            )
            for row in recent.select(["ts_min", "strike", "iv"]).to_pylist():
                if row["strike"] is not None:
                    quotes.setdefault(row["ts_min"], []).append((float(row["strike"]), row["iv"]))
    return maxima, quotes


def _read_flow_rows(
    derived_dir: Path,
    symbol: str,
    window: PipelineWindow,
    since: dt.datetime,
    sources: frozenset[str | None],
) -> list[tuple[dt.datetime, float | None]]:
    """Řádky flow symbolu zdroje běžícího trackeru (#1460) v [since, start)."""
    rows: dict[dt.datetime, float | None] = {}
    for day in window.days:
        path = derived_dir / symbol / "flow" / f"{day.isoformat()}.parquet"
        if not path.exists():
            continue
        table = _filter_window(pq.read_table(path, schema=FLOW_SCHEMA), "ts_min", since, window.end)
        for ts, value, source in zip(
            table.column("ts_min").to_pylist(),
            table.column("flow_delta").to_pylist(),
            table.column("source").to_pylist(),
            strict=True,
        ):
            if source in sources:
                rows[ts] = None if value is None else float(value)
    return sorted(rows.items())


def _map_samples(
    data_dir: Path,
    symbol: str,
    expiry: str,
    window: PipelineWindow,
    levels: Sequence[_LevelsMinute],
) -> MapSamples | None:
    """Vzorky stavu mapy z minut US RTH okna (start uprostřed RTH, #1245).

    |GEX| z levels, dominance z walldom, gamma z profilu × close baru téže
    minuty (`read_session_stats`), tenká mapa z feature logu. Start mimo RTH
    nic nevrací: vzorky seance se sbírají jen v RTH a před settle ji vlastní
    pipeline expirace seance.
    """
    rth_open, settle = _rth_minutes(window.session)
    start = max(rth_open, window.start)
    # Minuta startu se nenaváže: počítá ji živý cyklus, jinak by šla do vzorků dvakrát
    end = min(settle, window.end.replace(second=0, microsecond=0))
    if start >= end:
        return None
    derived = data_dir / "derived"
    expiry_dir = derived / symbol / expiry
    day = rth_open.date().isoformat()
    gex_abs = [
        abs(row.total_gex) for row in levels if row.total_gex is not None and start <= row.ts < end
    ]
    if not gex_abs:
        return None  # agregát seance bez |GEX| nevzniká (`session_stats`)
    dominance = _read_dominance(expiry_dir / "walldom" / f"{day}.parquet", start, end)
    gamma_abs = _read_gamma_abs(
        expiry_dir / "gexprofile" / f"{day}.parquet",
        derived / symbol / "bars" / f"{day}.parquet",
        start,
        end,
    )
    thin_flags = [
        bool(row.thin_map)
        for row in read_session_features(derived, symbol, expiry, start=start, end=end)
        if row.thin_map is not None
    ]
    return MapSamples(gex_abs, gamma_abs, dominance, thin_flags)


def read_day_state(
    data_dir: Path,
    symbol: str,
    expiry: str,
    now: dt.datetime,
    *,
    flow_sources: frozenset[str | None],
    map_state: bool = True,
) -> DayState:
    """Stav seance startu v `now` z partic (blokující čtení — volat přes to_thread)."""
    window = pipeline_window(now)
    derived = data_dir / "derived"
    levels = _read_levels(derived, symbol, expiry, window)
    minutes = [row.ts for row in levels]
    minute = now.replace(second=0, microsecond=0)
    # Okna 30 min jen z minut, které by živá deque (31 záznamů) ještě držela: po výpadku
    # delším než okno zůstanou prázdná a hodnota „před 30 min“ nevznikne z doby před ním
    recent = [
        row for row in levels if row.ts >= minute - dt.timedelta(minutes=WALL_LOOKBACK_MIN + 1)
    ]
    iv_minutes = [ts for ts in minutes if ts >= minute - dt.timedelta(minutes=IV_LOOKBACK_MIN + 1)][
        -(IV_LOOKBACK_MIN + 1) :
    ]
    volume_max, quotes = _read_snapshots(
        data_dir / "snapshots", symbol, expiry, window, minutes, set(iv_minutes)
    )
    # Okno 10 min: tok a cena symbolu, přes roll spojité; o minutu víc na hraniční minutu
    since = max(window.session_start, minute - dt.timedelta(minutes=SLOPE_LOOKBACK_MIN + 1))
    flow_rows = _read_flow_rows(derived, symbol, window, since, flow_sources)
    # Cena minuty t = close baru t − 1: týž bar, jehož close nese feature log minuty t
    earliest = min([since, *iv_minutes])
    bars = read_bars(derived, symbol, earliest - 2 * _MINUTE, now)
    price_at = {bar.ts + _MINUTE: bar.close for bar in bars}
    prices = tuple((ts, price) for ts, price in sorted(price_at.items()) if since <= ts < now)
    ivs: list[tuple[dt.datetime, float]] = []
    for ts in iv_minutes:
        price = price_at.get(ts)
        value = atm_iv(quotes.get(ts, ()), price) if price is not None else None
        if value is not None:
            ivs.append((ts, value))
    walls = tuple(
        (row.ts, row.call_wall, row.put_wall) for row in recent[-(WALL_LOOKBACK_MIN + 1) :]
    )
    return DayState(
        window=window,
        volume_max=volume_max,
        flow_rows=tuple(flow_rows),
        prices=prices,
        walls=walls,
        ivs=tuple(ivs),
        map_samples=_map_samples(data_dir, symbol, expiry, window, levels) if map_state else None,
    )


async def restore_day_state(
    now: dt.datetime,
    data_dir: Path,
    runtime: EngineRuntime,
    *,
    setup_engine: SetupEngine | None = None,
    tendency_engine: TendencyEngine | None = None,
    tendency_repository: TendencyRepository | None = None,
    map_state: MapStateCollector | None = None,
    t9_probes: T9ProbeCollector | None = None,
) -> None:
    """Naváže denní stav nové pipeline (start, pád, přepojení, roll) — F17c #1944.

    Čtení běží mimo smyčku (`to_thread`) při založení pipeline, před první
    minutou. Každá část má vlastní ošetření: chyba čtení se ohlásí do logu
    a část začne prázdná jako před #1944, start pipeline nezastaví.
    """
    symbol, expiry = runtime.symbol, runtime.expiry
    tracker = runtime.cum_delta
    started = time.perf_counter()
    state: DayState | None = None
    try:
        state = await asyncio.to_thread(
            read_day_state,
            data_dir,
            symbol,
            expiry,
            now,
            flow_sources=stored_sources(tracker.source) if tracker is not None else frozenset(),
            map_state=map_state is not None,
        )
    except Exception:
        logger.exception(
            "%s %s: denní stav z partic seance nejde přečíst — maximum objemu, okna "
            "tendence a vzorky stavu mapy začínají prázdné (#1944)",
            symbol,
            expiry,
        )
    window = state.window if state is not None else pipeline_window(now)
    scores: list[tuple[dt.datetime, float, str]] = []
    if tendency_engine is not None and tendency_repository is not None:
        try:
            scores = await asyncio.to_thread(
                tendency_repository.session_scores,
                symbol,
                window.session_start,
                now,
                tendency_engine.version,
            )
        except Exception:
            logger.exception(
                "%s: tendence seance nejde přečíst — hystereze pásma začíná prázdná (#1944)",
                symbol,
            )
    read_ms = (time.perf_counter() - started) * 1000

    volumes = 0
    if state is not None:
        specs = {(float(spec.strike), spec.right): spec for spec in runtime.contracts}
        maxima = {specs[key]: value for key, value in state.volume_max.items() if key in specs}
        volumes = len(maxima)
        if tracker is not None:
            tracker.restore_volumes(window.session, maxima)
        if setup_engine is not None:
            setup_engine.restore_volumes(window.session, maxima)
        if tendency_engine is not None:
            tendency_engine.restore_volumes(window.session, maxima)
        if map_state is not None and state.map_samples is not None:
            samples = state.map_samples
            map_state.seed(
                window.session,
                samples.gex_abs,
                samples.gamma_abs,
                samples.dominance,
                samples.thin_flags,
            )
    if tendency_engine is not None:
        tendency_engine.seed(
            TendencySeed(
                session=window.session,
                scores=tuple(scores),
                flow_rows=state.flow_rows if state is not None else (),
                prices=state.prices if state is not None else (),
                walls=state.walls if state is not None else (),
                ivs=state.ivs if state is not None else (),
            )
        )
    if state is not None or scores:
        samples_count = (
            len(state.map_samples.gex_abs)
            if state is not None and state.map_samples is not None
            else 0
        )
        logger.info(
            "%s %s: stav seance %s navázán z partic a PG (#1944) — maximum objemu %d kontraktů, "
            "okna tendence %d/%d/%d/%d minut (tok/cena/zdi/IV), hystereze %d minut, vzorky "
            "stavu mapy %d, okno expirace od %s UTC, čtení %.0f ms",
            symbol,
            expiry,
            window.session,
            volumes,
            len(state.flow_rows) if state is not None else 0,
            len(state.prices) if state is not None else 0,
            len(state.walls) if state is not None else 0,
            len(state.ivs) if state is not None else 0,
            len(scores),
            samples_count,
            f"{window.start:%Y-%m-%d %H:%M}",
            read_ms,
        )
    if t9_probes is not None:
        try:
            await asyncio.to_thread(t9_probes.restore_active, now)
        except Exception:
            logger.exception(
                "Sondy T9 %s: aktivní sondy nejde převzít z DB — zůstávají active (#1944)",
                symbol,
            )
