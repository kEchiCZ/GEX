"""Vstupní bod enginu: `python -m gexlens_engine` (SPEC kap. 8, headless u IB Gateway).

Sestaví produkční závislosti (ib_async, PostgreSQL, Parquet, HTTP publisher)
a spustí multi-instrument orchestrátor (ADR-0003): cílová sada podkladů =
GEXLENS_SYMBOLS + watchlist z DB, pipeline per instrument, sweepy sekvenčně.
Ranní OI archiv se doplňuje per instrument, noční retention purge běží globálně.
"""

import asyncio
import contextlib
import datetime as dt
import logging
import os
import sys
import time
from collections.abc import Awaitable, Callable, Coroutine, Mapping, Sequence
from functools import partial
from typing import Any

from ib_async import IB, Contract, Future, RealTimeBarList, Ticker
from sqlalchemy import create_engine
from sqlalchemy.engine import Engine

from gexlens_engine.adapters import (
    QUALIFY_TIMEOUT_S,
    HttpPublisher,
    IbContractHistoryClient,
    IbkrProvider,
    count_ib_lines,
)
from gexlens_engine.background import BackgroundJob
from gexlens_engine.briefing_verdicts import BriefingVerdictCollector
from gexlens_engine.compute.cumdelta import LIVE_SOURCE, SOURCE_AGGRESSOR, CumDeltaTracker
from gexlens_engine.compute.expiry_calendar import front_contract_eligible, front_since
from gexlens_engine.compute.futures_bars import FuturesBarAggregator, FuturesMinuteBar
from gexlens_engine.compute.futures_cvd import FuturesCvdTracker
from gexlens_engine.compute.marketclock import is_market_closed, outside_us_rth
from gexlens_engine.compute.option_plan import ACCOUNT_KEYS as OPTION_PLAN_ACCOUNT_KEYS
from gexlens_engine.compute.option_plan import AccountParams
from gexlens_engine.compute.settle import session_bounds, trading_session_date
from gexlens_engine.compute.setups import CUMDELTA_PRINTS, SetupParams
from gexlens_engine.compute.spot import PriceAt, SpotReading, bar_close_at, resolve_spot
from gexlens_engine.config import ConfigError, Settings, load_settings
from gexlens_engine.daily_setups import (
    DECEMBER_2026_ROLLS,
    DailySetupJob,
    DailySetupPass,
    StoredPositioning,
    daily_setup_pass,
    micro_fee_at,
    partition_reader,
    pipeline_views,
)
from gexlens_engine.daystate import restore_day_state
from gexlens_engine.diagnostics import install_stack_dump
from gexlens_engine.discovery_cache import (
    CACHE_FILENAME,
    SOURCE_TASTY,
    CachedDiscovery,
    DiscoveryCache,
    FrontFuture,
    tasty_discovery,
)
from gexlens_engine.emrespect import EmRespectCollector
from gexlens_engine.expiry_alerts import ExpiryCalendarAlerts
from gexlens_engine.gammacliff import GammaCliffCollector
from gexlens_engine.ibkr.account import classify_accounts
from gexlens_engine.ibkr.connection import (
    COMPETING_SESSION_ERROR_CODE,
    DELAYED_DATA_ERROR_CODES,
    ConnectionManager,
    ConnectionState,
    StatusEvent,
)
from gexlens_engine.ibkr.contract_history import ContractHistoryReader
from gexlens_engine.ibkr.deepbars import RejectedBlock, plan_engine_backfill
from gexlens_engine.ibkr.discovery import (
    ChainDiscovery,
    ExpiryInfo,
    OptionContractSpec,
    StrikeBand,
    Underlying,
    band_covering,
    build_contracts,
    restored_band,
)
from gexlens_engine.ibkr.lines import LineGauge
from gexlens_engine.ibkr.newsticks import (
    ArticleFetcher,
    NewsTickCollector,
    NewsTickLike,
    broad_tape_providers,
    subscribe_broad_tape,
    tape_symbol,
)
from gexlens_engine.ibkr.pacing import PacingGuard
from gexlens_engine.ibkr.probe import FarmProbe
from gexlens_engine.ibkr.scheduler import CachedQuote, QuoteSnapshot, SubscriptionScheduler
from gexlens_engine.ibkr.subscription import (
    NOT_SUBSCRIBED_ERROR_CODE,
    ReqIdTombstones,
    SubscriptionErrorAlert,
    SubscriptionErrorTracker,
    contract_label,
)
from gexlens_engine.ibkr.underlying import (
    BACKFILL_CONTRACT_TOLERANCE,
    Bar,
    IncompleteMinute,
    RealTimeBarAggregator,
    UnderlyingBackfiller,
    UnderlyingSubscriptions,
    contract_mismatch,
)
from gexlens_engine.instance import (
    InstanceError,
    Role,
    RoleGate,
    install_stop_signal,
    overlay_machine_settings,
    read_instance,
    read_machine_settings,
    run_viewer,
    stop_point,
    write_service_version,
)
from gexlens_engine.instruments import (
    RECONNECT_GRACE_S,
    InstrumentPipeline,
    InstrumentSetupError,
    ReconnectGrace,
    SetupCooldown,
    WatchlistReader,
    advance_oi_archives,
    aggregate_status,
    cycle_minute,
    expiry_expired,
    gather_metrics,
    log_cycle_gap,
    merge_symbols,
    next_cycle_wait,
    parse_multiplier,
    partial_run_symbols,
    plan_instruments,
    read_watchlist,
)
from gexlens_engine.ivrank import IvRankCollector, TastyMetricsLike
from gexlens_engine.mapstate import MapStateCollector
from gexlens_engine.memwatch import MemoryWatch
from gexlens_engine.option_plan_eval import OptionPlanCollector
from gexlens_engine.option_plan_job import OptionPlanMaker, account_params
from gexlens_engine.option_plan_live import OptionPlanLiveWatcher
from gexlens_engine.paper import PaperBroker
from gexlens_engine.probes import T9ProbeCollector
from gexlens_engine.provider import MarketDataProviderLike
from gexlens_engine.runtime import EngineRuntime, PublisherLike
from gexlens_engine.runtime_settings import (
    CONNECTION_SETTINGS,
    RECONNECT_TARGETS,
    RUNTIME_SETTINGS,
    apply_connection_settings,
    apply_runtime_settings,
    pending_reconnects,
    seed_reconnects,
    should_poll_settings,
)
from gexlens_engine.scenario_auto import (
    ApiReader,
    CreatedScenario,
    ScenarioGenerator,
    gather_day_levels,
)
from gexlens_engine.scenarios import ScenarioCollector
from gexlens_engine.setups import SetupEngine, setup_params_from_settings
from gexlens_engine.spot_stream import SpotStreamer
from gexlens_engine.storage.briefing_verdicts_store import BriefingVerdictRepository
from gexlens_engine.storage.daily_setups_store import DailySetupRepository
from gexlens_engine.storage.diskwatch import DiskSnapshot, DiskWatch, utcnow_ts
from gexlens_engine.storage.emrespect_store import EmRespectRepository
from gexlens_engine.storage.fa_calibration import FaAlphaRepository
from gexlens_engine.storage.fa_validation import FaValidationRepository
from gexlens_engine.storage.feed_comparison import FeedComparisonRepository
from gexlens_engine.storage.gammacliff_store import GammaCliffRepository
from gexlens_engine.storage.ivrank_store import IvRankRepository
from gexlens_engine.storage.mapstate_store import MapStateRepository
from gexlens_engine.storage.meta import ADHOC_CHANNEL
from gexlens_engine.storage.notify import WatchlistListener
from gexlens_engine.storage.oi_archive import LoopLagProbe, OIArchiver, OIEodRepository
from gexlens_engine.storage.option_plans_store import OptionPlansRepository
from gexlens_engine.storage.paper_store import PaperRepository
from gexlens_engine.storage.parquet_store import (
    LevelsRow,
    SnapshotWriter,
    bar_partition_day,
    read_bars,
    read_last_pipeline_strikes,
    read_session_features,
)
from gexlens_engine.storage.probes_store import ProbeRepository
from gexlens_engine.storage.retention import RetentionJob, RetentionReport, purge_day_due
from gexlens_engine.storage.scenarios_store import ScenariosRepository
from gexlens_engine.storage.sentiment import LegacyNewsReactionsError, ensure_sentiment_schema
from gexlens_engine.storage.setup_params_store import SetupParamsRepository
from gexlens_engine.storage.setups_store import SetupsRepository
from gexlens_engine.storage.t6_store import T6Repository
from gexlens_engine.storage.tendency_store import TendencyRepository
from gexlens_engine.storage.volregime_store import VolRegimeRepository
from gexlens_engine.t6 import T6Collector, recompute_stale_candidates
from gexlens_engine.tasty.adhoc import AdhocViewer
from gexlens_engine.tasty.budget import DistanceGroup, order_by_distance, plan_subscriptions
from gexlens_engine.tasty.candles import CandleBar, CandleFetcher, backfill_gaps, partition_days
from gexlens_engine.tasty.chain_fallback import (
    ChainFallback,
    fallback_alert_message,
    tasty_chain_quotes,
    universe_alive_ts,
)
from gexlens_engine.tasty.crosscheck import CrossCheckDetector, CrossCheckVerdict
from gexlens_engine.tasty.cumdelta_dx import DxCumDeltaShadow, plan_dx_flush
from gexlens_engine.tasty.devrun import run_tasty_only
from gexlens_engine.tasty.extended import (
    build_snapshot_rows,
    cadence_due,
    extended_streamers,
    plan_extended_expiries,
    snapshot_minute,
    validate_disjoint,
)
from gexlens_engine.tasty.grant_watch import GrantWatch
from gexlens_engine.tasty.greeks_validator import GreeksAlert, GreeksValidator
from gexlens_engine.tasty.kpi import StreamKpi
from gexlens_engine.tasty.monitor import MAX_AGE_MS, FeedMonitor, tracked_symbols
from gexlens_engine.tasty.plan_chain import PURPOSE as PLAN_CHAIN_PURPOSE
from gexlens_engine.tasty.plan_chain import REFERENCE as PLAN_CHAIN_REFERENCE
from gexlens_engine.tasty.plan_chain import (
    PlanChainSnapshotter,
    missed_slots,
    missing_data_level,
    next_snapshot,
    snapshot_boundary,
    wait_until,
)
from gexlens_engine.tasty.plan_quotes import PURPOSE as PLAN_QUOTES_PURPOSE
from gexlens_engine.tasty.plan_quotes import PlanQuoteRecorder
from gexlens_engine.tasty.provider import TastyChainCache, _number
from gexlens_engine.tasty.session import TastyCredentials, TastySession
from gexlens_engine.tasty.spot_fallback import SpotFallback
from gexlens_engine.tasty.stream import DxLinkStream
from gexlens_engine.tasty.symbols import ChainSymbols, SymbolMap, front_epoch
from gexlens_engine.tasty.trade_branch import (
    TradeBranchMonitor,
    TradeRoutes,
    build_routes,
    observe_without_branch,
    pending_handovers,
    route_trade,
)
from gexlens_engine.tasty.trades_recorder import TradesRecorder
from gexlens_engine.tasty.watchdog import (
    SilentStreamWatchdog,
    SilentUniverseWatchdog,
    UniverseSample,
    check_universes,
    silent_alert_message,
    silent_universe_alert_message,
)
from gexlens_engine.tasty.wideoi import wide_oi_pass, wide_streamers
from gexlens_engine.tendency import TendencyEngine
from gexlens_engine.ticker import is_futures, parse_ticker
from gexlens_engine.verdict_writer import DayVerdictWriter
from gexlens_engine.volregime import VolRegimeCollector

logger = logging.getLogger("gexlens.engine")

#: Jak často se kontroluje mlčící IBKR spot (#614). Musí být výrazně kratší
#: než práh výpadku, jinak by se fallback zapínal se zpožděním celé periody.
SPOT_FALLBACK_POLL_S = 5.0

# Hlavní US futures burzy — filtr discovery podkladu (QBALGO apod. vynecháváme)
FUTURES_EXCHANGES = ("CME", "CBOT", "NYMEX", "COMEX")
#: reqSecDefOptParams nemá vlastní timeout; při mrtvé sec-def farmě by setup
#: visel donekonečna a cooldown by se nikdy nedostal ke slovu (#1153)
CHAIN_DISCOVERY_TIMEOUT_S = 30.0
#: Perioda reconcileru subskripce (`shadow_symbols_loop`). Průchod je čistě
#: v paměti (řetěz je cachovaný per den), takže se dá probudit i dřív — viz
#: `wait_for_plan_tick` a `AdhocViewer.on_change` (#206).
SHADOW_REFRESH_S = 60.0
#: Od kolika sekund jde nejhorší lag smyčky asyncio za minutu do logu (#1786).
#: Zastavená smyčka nezpracuje ticky, takže kontrakty sweepu nestihnou limit
#: `batch_timeout_s` a jdou do repairu (#1782).
LOOP_LAG_LOG_S = 1.0


async def wait_for_plan_tick(stop: asyncio.Event, wake: asyncio.Event, timeout: float) -> None:
    """Počká na další tik reconcileru subskripce: timeout, probuzení, nebo stop (#206).

    Probuzení posílá ad-hoc pohled hned, jak vznikne nebo zmizí — jeho striky
    tak nečekají na periodu smyčky. `stop` musí zůstat okamžitý, aby restart
    enginu nedržel shutdown celou periodu.
    """
    waiters = [asyncio.create_task(stop.wait()), asyncio.create_task(wake.wait())]
    try:
        await asyncio.wait(waiters, timeout=timeout, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for task in waiters:
            task.cancel()
    wake.clear()


def _contract_expiry(contract: Contract) -> dt.date | None:
    """Expirace kontraktu IBKR (`lastTradeDateOrContractMonth`); akcie a nečitelné → None."""
    try:
        return dt.datetime.strptime(str(contract.lastTradeDateOrContractMonth)[:8], "%Y%m%d").date()
    except ValueError:
        return None


def _warn_front_mismatch(
    symbol: str,
    ibkr_expiry: dt.date | None,
    tasty_expiry: dt.date | None,
    reported: set[tuple[str, dt.date, dt.date]],
) -> bool:
    """Pojistka #1991: front kontrakt IBKR a tasty mají jinou expiraci.

    Srovnává se datum, ne ticker (`ESH7` × `/ESH27:XCME`). Varuje jednou za
    dvojici expirací; vrací, zda neshoda trvá.
    """
    if ibkr_expiry is None or tasty_expiry is None or ibkr_expiry == tasty_expiry:
        return False
    key = (symbol, ibkr_expiry, tasty_expiry)
    if key not in reported:
        reported.add(key)
        logger.warning(
            "Front future %s: IBKR expirace %s, tasty %s — CVD podkladu, bary a fallback "
            "spotu z tasty měří jiný kontrakt než IBKR (#1991)",
            symbol,
            ibkr_expiry,
            tasty_expiry,
        )
    return True


def _front_to_cache(front: Contract, symbol: str) -> FrontFuture:
    return FrontFuture(
        symbol=symbol,
        con_id=int(front.conId),
        exchange=str(front.exchange),
        multiplier=str(front.multiplier),
        last_trade_date=str(front.lastTradeDateOrContractMonth),
        local_symbol=str(front.localSymbol),
        trading_class=str(front.tradingClass),
    )


#: Zástupná „nikdy nekótovaná" IBKR strana pro křížovou kontrolu (#1153):
#: updated_at hluboko v minulosti (ne −∞: `int(inf)` by spadl) + stale → nikdy
#: čerstvá, hodnoty se nečtou (NaN jen pro typ)
_DEAD_IBKR_QUOTE = CachedQuote(
    snapshot=QuoteSnapshot(
        bid=float("nan"),
        ask=float("nan"),
        last=None,
        volume=None,
        iv=float("nan"),
        delta=float("nan"),
        gamma=float("nan"),
        theta=float("nan"),
        vega=float("nan"),
    ),
    updated_at=-1e9,
    stale=True,
)


def _cancel_quietly(ib: IB, contract: Contract) -> None:
    """Odhlášení podkladu při neúspěšném setupu — bez spojení nemá co rušit."""
    if not ib.isConnected():
        return
    try:
        ib.cancelMktData(contract)
    except Exception:
        logger.debug("cancelMktData %s při neúspěšném setupu selhal", contract.localSymbol)


def _contract_from_cache(front: FrontFuture) -> Contract:
    """ib_async kontrakt z cache — conId stačí pro reqMktData/reqRealTimeBars,
    ostatní pole nese kvůli logům a `parse_multiplier`. Podklad z definic tasty
    má conId 0 a před IBKR subskripcí se kvalifikuje (`_qualify_front`, #1986)."""
    return Future(
        symbol=front.symbol,
        lastTradeDateOrContractMonth=front.last_trade_date,
        exchange=front.exchange,
        multiplier=front.multiplier,
        localSymbol=front.local_symbol,
        tradingClass=front.trading_class,
        conId=front.con_id,
    )


#: Definice z tastytrade pro degradovaný start (#1986): (symbol, okamžik, localSymbol
#: podkladu od IBKR, nebo None) → podklad a řetěz, nebo None
TastyDefinitionsLookup = Callable[[str, dt.datetime, str | None], CachedDiscovery | None]


def _fallback_discovery(
    symbol: str,
    now: dt.datetime,
    *,
    discovery_cache: DiscoveryCache | None,
    tasty_definitions: TastyDefinitionsLookup | None,
    front_roll_days: int,
    front_local_symbol: str | None = None,
) -> CachedDiscovery | None:
    """Definice pro degradovaný start: poslední IBKR discovery z cache, jinak tasty (#1986).

    Cache nejde použít od roll date front kontraktu (nese jen jeden kontrakt
    a jeho řetěz) ani po `MAX_AGE_DAYS` bez IBKR; tasty definice obnovuje denně.
    """
    cached = (
        discovery_cache.load(symbol, now=now, front_roll_days=front_roll_days)
        if discovery_cache is not None
        else None
    )
    if cached is None and tasty_definitions is not None:
        cached = tasty_definitions(symbol, now, front_local_symbol)
    return cached


async def _qualify_front(ib: IB, front: Contract, symbol: str) -> bool:
    """Doplní conId podkladu z definic tasty (#1986); vrací, zda se to povedlo.

    ib_async bez conId ticker nezaloží (hash kontraktu), kvalifikace kontrakt
    doplní na místě — tentýž objekt drží `UnderlyingSubscriptions` i backfill.
    """
    try:
        await asyncio.wait_for(ib.qualifyContractsAsync(front), timeout=QUALIFY_TIMEOUT_S)
    except (TimeoutError, ConnectionError) as exc:
        logger.warning(
            "Podklad %s %s z definic tastytrade: kvalifikace v IBKR selhala (%s) — spot "
            "a bary dál z tasty, další pokus s další obnovou subskripcí (#1986)",
            symbol,
            front.localSymbol,
            type(exc).__name__,
        )
        return False
    if not front.conId:
        logger.warning(
            "Podklad %s %s z definic tastytrade IBKR nezná — spot a bary dál z tasty (#1986)",
            symbol,
            front.localSymbol,
        )
        return False
    logger.info(
        "Podklad %s %s z definic tastytrade kvalifikován v IBKR (conId %d, #1986)",
        symbol,
        front.localSymbol,
        front.conId,
    )
    return True


async def _verify_tasty_chain(
    discovery: ChainDiscovery,
    front: Contract,
    symbol: str,
    info: ExpiryInfo,
    discovery_cache: DiscoveryCache | None,
) -> None:
    """Pojistka #1986: třída řetězu z tasty proti IBKR discovery po návratu IBKR.

    Shoda `option-root-symbol` s IBKR `tradingClass` je ověřená (14. 12. 2026,
    49/49 dvojic), API ji nezaručuje. Při neshodě IBKR opční kontrakty
    nekvalifikuje a řetěz jede dál z tasty — proto varování. Úspěšné
    discovery zároveň obnoví cache.
    """
    underlying = Underlying(
        symbol=symbol, sec_type="FUT", exchange=front.exchange, con_id=front.conId
    )
    try:
        infos = await asyncio.wait_for(
            discovery.discover(underlying), timeout=CHAIN_DISCOVERY_TIMEOUT_S
        )
    except (TimeoutError, ConnectionError) as exc:
        logger.warning(
            "Řetěz %s z definic tastytrade: IBKR discovery selhalo (%s), třída se neověří (#1986)",
            symbol,
            type(exc).__name__,
        )
        return
    if not infos:
        logger.warning("Řetěz %s z definic tastytrade: IBKR discovery prázdné (#1986)", symbol)
        return
    if discovery_cache is not None:
        discovery_cache.store(_front_to_cache(front, symbol), infos)
    if any(i.trading_class == info.trading_class and i.expiry == info.expiry for i in infos):
        logger.info(
            "Řetěz %s z definic tastytrade odpovídá IBKR: %s %s (#1986)",
            symbol,
            info.trading_class,
            info.expiry,
        )
        return
    logger.warning(
        "Řetěz %s z definic tastytrade: třídu %s %s IBKR nezná (IBKR v ten den: %s) — IBKR "
        "kotace opcí nepřijdou, řetěz jede z tasty do další pipeline (#1986)",
        symbol,
        info.trading_class,
        info.expiry,
        ", ".join(sorted({i.trading_class for i in infos if i.expiry == info.expiry})) or "nic",
    )


async def _resolve_front_future(ib: IB, symbol: str, *, front_roll_days: int = 0) -> Contract:
    """Front futures kontrakt podkladu; timeout + omezený retry (sec-def farm výpadky).

    Roll pravidlo (#1189, ADR-0039): kontrakt musí mít do expirace víc než
    `front_roll_days` dní — od CME roll date je front ten další.
    """
    today = dt.datetime.now(dt.UTC).date()
    ticker = parse_ticker(symbol)
    for attempt in range(3):
        try:
            details = await asyncio.wait_for(
                ib.reqContractDetailsAsync(Future(ticker.root, exchange="")), timeout=30.0
            )
        except TimeoutError:
            logger.warning("Discovery %s timeout (pokus %d/3)", symbol, attempt + 1)
            details = []
        contracts = [
            d.contract
            for d in details
            if d.contract is not None and d.contract.exchange in FUTURES_EXCHANGES
        ]
        if contracts:
            contracts.sort(key=lambda c: c.lastTradeDateOrContractMonth)
            if ticker.pinned:
                # Pinovaný kontrakt (#1191): přesně ten, žádné roll pravidlo —
                # expirovaný/neexistující je chyba setupu, ne tichý fallback
                for contract in contracts:
                    if str(contract.localSymbol) != ticker.local_symbol:
                        continue
                    if str(contract.lastTradeDateOrContractMonth)[:8] < today.strftime("%Y%m%d"):
                        raise InstrumentSetupError(
                            f"{symbol}: kontrakt expiroval {contract.lastTradeDateOrContractMonth}"
                        )
                    logger.info(
                        "Pinovaný kontrakt %s (expirace %s)",
                        contract.localSymbol,
                        contract.lastTradeDateOrContractMonth,
                    )
                    return contract
                raise InstrumentSetupError(
                    f"{symbol}: kontrakt {ticker.local_symbol} IBKR nezná "
                    f"(k dispozici: {', '.join(str(c.localSymbol) for c in contracts[:6])})"
                )
            for contract in contracts:
                try:
                    last_trade = dt.datetime.strptime(
                        str(contract.lastTradeDateOrContractMonth)[:8], "%Y%m%d"
                    ).date()
                except ValueError:
                    continue
                if front_contract_eligible(last_trade, today, front_roll_days):
                    logger.info(
                        "Front future %s: %s (expirace %s, roll okno %d d)",
                        symbol,
                        contract.localSymbol,
                        last_trade,
                        front_roll_days,
                    )
                    return contract
            return contracts[0]
        await asyncio.sleep(5)
    raise InstrumentSetupError(
        f"{symbol}: podklad nenalezen jako futures na {'/'.join(FUTURES_EXCHANGES)} "
        "(podporovány jsou futures opce — ADR-0003)"
    )


def _watch_subscription_errors(
    ib: IB,
    manager: ConnectionManager,
    settings: Settings,
    publisher: PublisherLike,
    alert_enabled: Callable[[], bool],
    tombstones: ReqIdTombstones | None = None,
    *,
    utc_now: Callable[[], dt.datetime] = lambda: dt.datetime.now(dt.UTC),
) -> SubscriptionErrorTracker:
    """Zapojení `ib.errorEvent` (#417): delayed data → fail-fast, 354 → hlídání shluků.

    Do #417 se errorEvent neodebíral vůbec a `ConnectionManager.report_error` byl
    mrtvý kód. Rozdělení kódů je záměrné: delayed data znamenají, že celý engine
    počítá nad nespolehlivými Greeks (SPEC 3.1 fail-fast), zatímco error 354 se
    týká JEDNOHO requestu a v provozu chodí sporadicky i s platnou subskripcí —
    shodit kvůli němu stav spojení by z výpadku farmy udělalo trvalou chybu.

    Při zavřeném trhu podle rozvrhu CME (#1307) jdou 354 i 10197 jen do
    diagnostiky, do alertovacího prahu ne: data se neočekávají (sobotní roll,
    mobilní aplikace otevřená o víkendu). Trvá-li stav po otevření, práh se
    naplní od nuly a ohlásí ho.
    """
    tracker = SubscriptionErrorTracker(
        threshold=settings.subscription_error_threshold,
        window_s=settings.subscription_error_window_s,
        cooldown_s=settings.subscription_error_cooldown_s,
    )
    # Konkurenční relace (#451) má vlastní počítadlo A vlastní práh (#495):
    # 10197 chodí ~2× za minutu, takže sdílený práh 5/60 s nešel nikdy naplnit
    # a alert se neodpálil. Hlásit ji každou minutu by ale bylo k ničemu —
    # proto delší cooldown.
    competing_sessions = SubscriptionErrorTracker(
        threshold=settings.competing_session_threshold,
        window_s=settings.competing_session_window_s,
        cooldown_s=max(settings.subscription_error_cooldown_s, 3600.0),
    )
    # `create_task` bez držené reference může GC uklidit před doběhem (#499,
    # RUF006) — alert by pak tiše nedorazil. Reference se drží do dokončení.
    pending_publishes: set[asyncio.Task[None]] = set()

    def spawn_publish(coro: Coroutine[Any, Any, None]) -> None:
        task = asyncio.create_task(coro)
        pending_publishes.add(task)
        task.add_done_callback(pending_publishes.discard)

    async def publish(alert: SubscriptionErrorAlert) -> None:
        await publisher.publish(
            "alerts",
            {
                "kind": "subscription_error",
                "symbol": alert.symbol,
                "message": alert.message,
                "ts": dt.datetime.now(dt.UTC).timestamp(),
            },
        )

    async def publish_competing(alert: SubscriptionErrorAlert) -> None:
        await publisher.publish(
            "alerts",
            {
                "kind": "competing_session",
                "symbol": alert.symbol,
                "message": (
                    f"Stejný IBKR účet je přihlášený jinde a přetahuje si market data "
                    f"({alert.count}× za {alert.window_s:g} s). Data můžou vypadávat — "
                    "odhlas účet z mobilní aplikace, Client Portal nebo druhé TWS."
                ),
                "ts": dt.datetime.now(dt.UTC).timestamp(),
            },
        )

    def _resolve_contract(req_id: int, contract: object) -> tuple[str, str, bool]:
        """Popisek, symbol a příznak „po cancelu"; bez kontraktu zkusí náhrobky (#863).

        `contract=None` znamená, že ib_async reqId už nezná — request byl
        zrušen dřív, než TWS odpověděla (#1088: sekundární sweep, 354 chodí
        ~10 s po cancelu). Taková chyba není mrtvá subskripce a do alertu
        nepatří; jméno kontraktu dodá náhrobek, jinak poctivé „neznámý kontrakt".
        """
        if contract is not None:
            return contract_label(contract), str(getattr(contract, "symbol", "") or ""), False
        if tombstones is not None:
            hit = tombstones.lookup(req_id, now=time.monotonic())
            if hit is not None:
                label, symbol = hit
                return f"{label} (po cancelu)", symbol, True
        return contract_label(None), "", True

    def on_error(reqId: int, code: int, message: str, contract: object = None) -> None:
        if code in DELAYED_DATA_ERROR_CODES:
            manager.report_error(code, message)
            return
        if code == COMPETING_SESSION_ERROR_CODE:
            # Konkurenční relace (#451): stav spojení se NEMĚNÍ — data můžou téct
            # dál. Uživatel se to ale dozvědět má, protože při horším průběhu
            # feed mizí úplně (4. 8. tak vypadla data ve 14 cyklech ze 192).
            # Symbol se předává (#495) — alert v UI je vázaný na instrument.
            label, symbol, _after_cancel = _resolve_contract(reqId, contract)
            alert = competing_sessions.observe(
                label, symbol, now=time.monotonic(), market_closed=is_market_closed(utc_now())
            )
            if alert is not None:
                logger.warning("Konkurenční relace odebírá market data: %s", message)
                if alert_enabled():
                    spawn_publish(publish_competing(alert))
            return
        if code != NOT_SUBSCRIBED_ERROR_CODE:
            return  # ostatní kódy loguje ib_async samo
        label, symbol, after_cancel = _resolve_contract(reqId, contract)
        alert = tracker.observe(
            label,
            symbol,
            now=time.monotonic(),
            after_cancel=after_cancel,
            market_closed=is_market_closed(utc_now()),
        )
        if after_cancel:
            # Diagnostika ano, alert ne (#1088): request už neběží, subskripce žijí
            logger.debug("IBKR error 354 po cancelu (reqId %s): %s", reqId, label)
            return
        if alert is None:
            # Ojedinělý výskyt = přechodný výpadek farmy; sweep si kontrakt vezme příště
            logger.debug("IBKR error 354 (reqId %s): %s — %s", reqId, label, message)
            return
        logger.error(
            "TWS odmítla market data %d× za %g s: %s",
            alert.count,
            alert.window_s,
            ", ".join(alert.contracts),
        )
        if alert_enabled():
            spawn_publish(publish(alert))

    ib.errorEvent += on_error
    return tracker


async def _publish_outage_alert(
    publisher: PublisherLike, kind: str, symbol: str, message: str, now: dt.datetime
) -> bool:
    """Upozornění „IBKR nedodává" jen při otevřeném trhu (#1307); vrací, zda odešlo.

    Při zavřeném trhu podle rozvrhu CME (víkend, denní pauza) se data
    neočekávají — výpadek jde jen do logu. Sobotní roll v 00:00 UTC se kryje
    s denním odpojením IBKR (25. 9. 00:00:54 a 26. 9. 00:00:36 UTC), takže
    z něj vznikal `degraded_start` nebo `instrument_error`. Trvá-li stav po
    otevření, ohlásí ho `disconnect` z API a další pokus o setup instrumentu.
    """
    if is_market_closed(now):
        logger.info(
            "%s %s: trh je zavřený (rozvrh CME) — bez upozornění, jen log: %s",
            kind,
            symbol,
            message,
        )
        return False
    await publisher.publish(
        "alerts",
        {"kind": kind, "symbol": symbol, "message": message, "ts": now.timestamp()},
    )
    return True


#: Eskalace upozornění na výpadek IBKR (#1317) v násobcích `reconnect_stall_alert_s`:
#: 5 min, 15 min, 1 h a pak jednou za 4 h (při výchozích 300 s)
STALL_ALERT_STEPS = (1, 3, 12)
STALL_ALERT_REPEAT = 48


def stall_alert_stage(offline_s: float, first_s: float) -> int:
    """Kolik milníků eskalace výpadek už překročil (0 = žádný) — čistá funkce."""
    if offline_s < first_s:
        return 0
    stage = sum(1 for step in STALL_ALERT_STEPS if offline_s >= step * first_s)
    last = STALL_ALERT_STEPS[-1] * first_s
    if offline_s < last:
        return stage
    return stage + int((offline_s - last) // (STALL_ALERT_REPEAT * first_s))


def _watch_connection_stall(
    manager: ConnectionManager,
    settings: Settings,
    publisher: PublisherLike,
    *,
    utc_now: Callable[[], dt.datetime] = lambda: dt.datetime.now(dt.UTC),
    backup_active: Callable[[], bool] = lambda: False,
) -> None:
    """Dlouhý výpadek IBKR spojení do zvonečku (#770) — eskalací, ne intervalem (#1317).

    Watchdog v ConnectionManageru volá `on_stall` každých
    `reconnect_stall_alert_s`, dokud se spojení nevrátí — 18. 8. byl engine
    osm hodin offline a poznalo se to jen tím, že si člověk všiml zamrzlého
    grafu. Log ERROR píše watchdog sám; tady se výpadek publikuje.

    Upozornění jde jen při překročení milníku (`stall_alert_stage`: 5 min,
    15 min, 1 h, pak à 4 h): 28. 9. odešlo za 35 min 15 zpráv s počtem
    sekund v textu, který dedup Telegramu nechytil. Text říká pravdu: běží-li
    záloha tastytrade (`backup_active`), data se sbírají dál. Po obnovení
    spojení odejde „IBKR zpět“, pokud se o výpadku hlásilo.

    Při zavřeném trhu (#1307) se nepublikuje: žádná data nejsou (víkend
    12.–13. 9. 2026: ~216 upozornění à 5 min během údržby IBKR). Trvá-li
    výpadek i po otevření, první hlášení po otevření nese celou délku výpadku.
    """
    # RUF006: create_task bez držené reference může GC uklidit před doběhem
    # (#499) — alert by pak tiše nedorazil
    pending: set[asyncio.Task[None]] = set()
    episode = {"stage": 0, "alerted": False}

    def publish(message: str) -> None:
        task = asyncio.create_task(
            publisher.publish(
                "alerts",
                {
                    "kind": "connection_stall",
                    "symbol": "*",
                    "message": message,
                    "ts": utc_now().timestamp(),
                },
            )
        )
        pending.add(task)
        task.add_done_callback(pending.discard)

    def on_stall(offline_s: float) -> None:
        if is_market_closed(utc_now()):
            logger.info(
                "IBKR spojení chybí %.0f min, trh je ale zavřený (rozvrh CME) — bez upozornění",
                offline_s / 60,
            )
            return
        stage = stall_alert_stage(offline_s, settings.reconnect_stall_alert_s)
        if stage <= episode["stage"]:
            return
        episode["stage"] = stage
        episode["alerted"] = True
        minutes = offline_s / 60
        duration = f"{minutes / 60:.1f} h" if minutes >= 120 else f"{minutes:.0f} min"
        if backup_active():
            message = (
                f"IBKR nedostupné už {duration} — data jedou ze zálohy tastytrade. "
                f"Zkontroluj TWS a API port {settings.ibkr_host}:{settings.ibkr_port}."
            )
        else:
            message = (
                f"IBKR spojení chybí už {duration} — sběr dat stojí. Zkontroluj TWS "
                f"a API port {settings.ibkr_host}:{settings.ibkr_port}."
            )
        publish(message)

    def on_status(event: StatusEvent) -> None:
        if event.state is not ConnectionState.CONNECTED:
            return
        if episode["alerted"]:
            publish("IBKR spojení je zpět — data jedou znovu z IBKR.")
        episode["stage"] = 0
        episode["alerted"] = False

    manager.on_stall(on_stall)
    manager.on_status(on_status)


def _connection_offline_status(manager: ConnectionManager) -> dict[str, object]:
    """Délka výpadku IBKR spojení do /status (#770).

    Stejná konvence jako feed_crosscheck (#517 A): klíč CHYBÍ, když spojení
    drží — nepřítomnost znamená „nic k hlášení", ne „neměří se". Posílá se
    doba, ne timestamp (zdroj je monotonic, viz ConnectionManager.offline_for_s).
    """
    offline_for = manager.offline_for_s
    if offline_for is None:
        return {}
    return {"connection_offline_for_s": round(offline_for)}


async def _start_broker_news(
    ib: IB,
    manager: ConnectionManager,
    collector: NewsTickCollector,
    publisher: PublisherLike,
    article_fetcher: ArticleFetcher | None = None,
) -> None:
    """Broad tape všech news providerů + okamžitý zápis příchozích headlines (#334).

    Odebírá se jednou na spojení, ne per symbol: páska providera není vázaná na
    podklad, takže druhá subskripce by jen zdvojila tytéž ticky.
    """

    def make_contract(provider: str) -> Contract:
        return Contract(secType="NEWS", exchange=provider, symbol=tape_symbol(provider))

    async def resubscribe_news() -> None:
        # Reconnect zahazuje serverové subskripce; bez obnovy by páska po prvním
        # výpadku tiše umlkla
        codes = [p.code for p in await ib.reqNewsProvidersAsync()]
        # Kódy z reqNewsProviders jsou pro článkové API; broad tape zná jen
        # kořeny (#546) — bez normalizace pět requestů spadne a `DJ` chybí
        providers = broad_tape_providers(codes)
        if providers != codes:
            logger.info(
                "Broker news: %d kódů z IBKR → %d pásek (%s)",
                len(codes),
                len(providers),
                ", ".join(providers),
            )
        subscribe_broad_tape(ib.client, providers, make_contract=make_contract)

    async def store(tick: NewsTickLike, now: dt.datetime) -> None:
        try:
            written = await asyncio.to_thread(collector.write, [tick], now=now)
        except Exception:
            logger.exception("Okamžitý zápis headline selhal — dožene minutový cyklus")
            return
        # Push hned po zápisu (#335): čekat na klasifikaci v news-engine by
        # zprávu zdrželo o minuty, a syrový titulek je použitelný sám o sobě
        for stored in written:
            await publisher.publish("news", stored.as_news_row())
        # Plné znění článku (#743) až PO pushi — titulek nesmí čekat na fetch
        if article_fetcher is not None and written:
            await article_fetcher.fetch_for(written)

    store_tasks: set[asyncio.Task[None]] = set()

    def _report_store(task: asyncio.Task[None]) -> None:
        store_tasks.discard(task)
        if not task.cancelled() and task.exception() is not None:
            # Bez callbacku by pád zápisu (např. restart PG) skončil jen
            # „Task exception was never retrieved" při GC — tichá ztráta
            logger.error("Zápis broker headline selhal: %r", task.exception())

    def on_news_tick(tick: NewsTickLike) -> None:
        # Zápis do DB je blokující; z handleru se jen odpálí úloha, ať se
        # nebrzdí síťová smyčka ib_async. Reference se drží (RUF006).
        task = asyncio.create_task(store(tick, dt.datetime.now(dt.UTC)))
        store_tasks.add(task)
        task.add_done_callback(_report_store)

    ib.tickNewsEvent += on_news_tick
    manager.on_resubscribe(resubscribe_news)
    # Engine smí startovat bez TWS (#756) — eager odběr by na nepřipojeném
    # klientovi spadl ConnectionError a vzal celý main() s sebou (#778: proces
    # pak zůstal viset a kontejner vypadal zdravě). Zárukou odběru je registrace
    # výš: `on_resubscribe` běží po KAŽDÉM úspěšném (re)connectu; eager volání
    # je jen zkratka pro start s už běžícím TWS.
    if manager.state is not ConnectionState.CONNECTED:
        logger.info("IBKR nepřipojen — broker news se odebere s prvním connectem")
        return
    try:
        await resubscribe_news()
    except ConnectionError:
        # Spojení spadlo mezi kontrolou stavu a odběrem — obnoví ho reconnect
        logger.warning("Odběr broker news selhal (spojení spadlo) — obnoví se po reconnectu")


def _crosscheck_status(detector: CrossCheckDetector | None) -> dict[str, object]:
    """Pole křížové kontroly do /status (#517 A).

    Bez shadow větve (nebo než doběhne první minuta) se do statusu nepřidá nic
    — UI tak pozná „neměří se" od „měří se a je ticho" (chybějící klíč vs.
    stav `ok`), místo aby vypnutý detektor vypadal jako zdravý feed.
    """
    if detector is None or detector.last is None:
        return {}
    verdict = detector.last
    return {
        "feed_crosscheck": verdict.state,
        "feed_crosscheck_detail": verdict.message,
        "feed_crosscheck_ibkr_dead_share": round(verdict.tally.ibkr_dead_share, 3),
        "feed_crosscheck_contracts": verdict.tally.contracts,
        # Rozlišovač „hýbe se trh?" (#764) — kontrola kalibrace prahu naživo
        "feed_crosscheck_ibkr_changed_share": round(verdict.tally.ibkr_changed_share, 3),
    }


def _setup_farm_probe(
    ib: IB,
    manager: ConnectionManager,
    settings: Settings,
    publisher: PublisherLike,
    pipelines: dict[str, InstrumentPipeline],
) -> Callable[[str], None] | None:
    """Aktivní IBKR sonda (#517 fáze B) — vrátí spouštěč, nebo None (vypnuto).

    Spouštěč se volá z alert cesty fáze A na verdikt `ibkr_suspect`; sonda pak
    mimo tick monitoru rozliší výpadek farmy od mrtvých subskripcí (a ty
    rovnou cíleně obnoví přes `manager.resubscribe_now`). Výsledek jde do
    zvonečku jako `feed_probe`.
    """
    if not settings.probe_enabled:
        return None

    async def snapshot_probe() -> bool:
        """Snapshot referenčního front future — test DORUČENÍ dat.

        Kontrakt se bere z běžící pipeline (verdikt `ibkr_suspect` předpokládá
        ≥ min_contracts sledovaných kontraktů, takže pipeline existuje).
        Živost = přišla použitelná hodnota, ne „request nespadl" — lekce
        z fáze A: zmrzlou kotaci TWS ochotně vrací pořád dokola.
        """
        pipeline = next(iter(pipelines.values()), None)
        contract = None if pipeline is None else getattr(pipeline.ticker, "contract", None)
        if contract is None:
            raise RuntimeError("žádná běžící pipeline s kontraktem podkladu")
        tickers = await ib.reqTickersAsync(contract)
        ticker = tickers[0] if tickers else None
        if ticker is None:
            return False
        values = (ticker.bid, ticker.ask, ticker.last, ticker.close)
        # `v == v` vyřazuje NaN (ib_async jím značí chybějící pole), `> 0`
        # sentinel -1, kterým IBKR hlásí prázdnou stranu knihy
        return any(v is not None and v == v and v > 0 for v in values)

    probe = FarmProbe(
        snapshot_probe,
        manager.resubscribe_now,
        # Sonda nesmí být poslední kapkou přes strop lines (ADR-0001)
        lines_free=lambda: max(0, settings.market_data_lines - count_ib_lines(ib)),
    )

    async def probe_and_report(reason: str) -> None:
        report = await probe.trigger(reason)
        if report is None:
            return
        await publisher.publish(
            "alerts",
            {
                "kind": "feed_probe",
                "symbol": "*",
                "message": report.message,
                "ts": dt.datetime.now(dt.UTC).timestamp(),
            },
        )

    # RUF006: reference na běžící sondu se drží do dokončení (#499)
    pending: set[asyncio.Task[None]] = set()

    def spawn(reason: str) -> None:
        task = asyncio.create_task(probe_and_report(reason))
        pending.add(task)
        task.add_done_callback(pending.discard)

    return spawn


def _spot_source_status(running: Sequence[InstrumentPipeline]) -> dict[str, object]:
    """Zdroj spotu do /status (#614 fáze 2a).

    Agreguje se pesimisticky: stačí JEDEN instrument na fallbacku a status
    hlásí `tasty`. Výpadek market data je vlastnost účtu, takže „půlka
    instrumentů z IBKR" je stav, o kterém se uživatel má dozvědět celý,
    ne průměrovaný do zdravě vypadající většiny.
    """
    sources = {pipeline.spot_source() for pipeline in running}
    if not sources:
        return {}
    return {"spot_source": "tasty" if "tasty" in sources else sorted(sources)[0]}


def _bs_fallback_status(running: Sequence[InstrumentPipeline]) -> dict[str, object]:
    """Podíl BS fallback greeks per symbol (#877) — bouře #862 musí být vidět."""
    shares = {
        pipeline.symbol: status
        for pipeline in running
        if (status := pipeline.runtime.bs_fallback_status()) is not None
    }
    return {"greeks_bs_share": shares} if shares else {}


def _wide_oi_status(running: Sequence[InstrumentPipeline]) -> dict[str, object]:
    """Stáří tasty křídel OI per symbol (#1611) z posledního cyklu; klíče chybí bez stavu."""
    states = {
        pipeline.symbol: pipeline.wide_oi_state
        for pipeline in running
        if pipeline.wide_oi_state is not None
    }
    if not states:
        return {}
    return {
        "wide_oi_last_change_ts": {
            symbol: last.isoformat() if last is not None else None
            for symbol, (last, _) in states.items()
        },
        "wide_oi_published": {symbol: fresh for symbol, (_, fresh) in states.items()},
    }


def _ibkr_oi_status(running: Sequence[InstrumentPipeline]) -> dict[str, object]:
    """Nese IBKR archiv aktivní expirace dnešní publikaci OI? Per symbol (#1952)."""
    if not running:
        return {}
    return {
        "ibkr_oi_published": {pipeline.symbol: pipeline.ibkr_oi_published for pipeline in running}
    }


def _map_state_status(running: Sequence[InstrumentPipeline]) -> dict[str, object]:
    """Stav mapy per symbol (#1245): thin + důvody + změřené podmínky."""
    states = {
        pipeline.symbol: pipeline.map_state.state.as_dict()
        for pipeline in running
        if pipeline.map_state is not None and pipeline.map_state.state is not None
    }
    return {"map_state": states} if states else {}


def _chain_source_status(fallback: "ChainFallback | None") -> dict[str, object]:
    """Zdroj opčního řetězu do /status (#614 fáze 2b).

    Bez zapnutého fallbacku se klíč nepřidá vůbec — stejná logika jako
    u křížové kontroly: chybějící klíč znamená „tahle ochrana neběží",
    ne „běží a je vše v pořádku". Tiché přepnutí zdroje zakazuje ADR-0025
    pravidlo 5, takže stav musí být čitelný i bez alertu.
    """
    if fallback is None:
        return {}
    return {"chain_source": fallback.active_source}


def _apply_setup_params(
    running: Sequence[InstrumentPipeline], params: SetupParams, version: int | None
) -> None:
    """Nová verze parametrů setupů (#794 fáze 2) všem spotřebitelům pipeline: prahy
    detektoru a poplatky paperu podle instrumentu (#1402 — paper dřív četl poplatek
    jen při startu enginu, takže po params v2 počítal dál 10 $)."""
    for pipeline in running:
        if pipeline.setup_engine is not None:
            pipeline.setup_engine.apply_params(params, version)
        if pipeline.paper_broker is not None:
            pipeline.paper_broker.apply_params(params)


async def session_band(
    settings: Settings,
    symbol: str,
    info: ExpiryInfo,
    fallback: StrikeBand,
    now: dt.datetime,
) -> StrikeBand:
    """Denní obálka expirace navázaná z dnešních partic téže seance (#1849, #1940).

    Obálka žije jen v paměti a jen roste (ADR-0002); nový proces ji dřív postavil
    znovu kolem spotu a levels skočily bez tržní příčiny. Navazuje se z poslední
    minuty, kterou pipeline expirace v seanci zapsala (`read_last_pipeline_strikes`),
    po řádném zastavení, pádu i přepojení stejně. `fallback` (spot ± strike_range_points)
    zůstává na začátku seance, u expirace bez minuty pipeline (dosud extended)
    a při chybě čtení, která se ohlásí do logu a start nezastaví.
    """
    start, end = session_bounds(trading_session_date(now))
    try:
        held = await asyncio.to_thread(
            read_last_pipeline_strikes,
            settings.derived_dir,
            settings.snapshots_dir,
            symbol,
            info.expiry,
            sorted({start.date(), end.date()}),
            start=start,
            end=end,
        )
    except Exception:
        logger.exception(
            "Pásmo %s %s z partic seance nejde přečíst — obálka kolem spotu (#1849)",
            symbol,
            info.expiry,
        )
        return fallback
    band = restored_band(info.strikes, held, settings.strike_range_max_points)
    if band is None:
        if held:
            logger.warning(
                "Pásmo %s %s z partic seance (%g–%g) je širší než strop %g b — obálka "
                "kolem spotu (#1849)",
                symbol,
                info.expiry,
                held[0],
                held[-1],
                settings.strike_range_max_points,
            )
        return fallback
    logger.info(
        "Pásmo %s %s navázáno z partic seance: %g–%g (%d striků) místo %g–%g kolem spotu "
        "(#1849, #1940)",
        symbol,
        info.expiry,
        band.low,
        band.high,
        len(band.strikes),
        fallback.low,
        fallback.high,
    )
    return band


async def create_pipeline(
    ib: IB,
    manager: ConnectionManager,
    settings: Settings,
    publisher: PublisherLike,
    writer: SnapshotWriter,
    oi_repository: OIEodRepository,
    symbol: str,
    setups_repository: SetupsRepository | None = None,
    # Prahy šablon z parameter store (#794 fáze 2); None = z .env/defaultů
    setup_params: tuple[SetupParams, int | None] | None = None,
    tendency_repository: TendencyRepository | None = None,
    t6_repository: T6Repository | None = None,
    gamma_cliff_repository: GammaCliffRepository | None = None,
    map_state_repository: MapStateRepository | None = None,
    scenarios_repository: ScenariosRepository | None = None,
    paper_repository: PaperRepository | None = None,
    scenario_api: ApiReader | None = None,
    scenario_auto_minutes: int = 15,
    vol_regime_repository: VolRegimeRepository | None = None,
    em_respect_repository: EmRespectRepository | None = None,
    briefing_verdict_repository: BriefingVerdictRepository | None = None,
    iv_rank_repository: IvRankRepository | None = None,
    probe_repository: ProbeRepository | None = None,
    tasty_metrics: TastyMetricsLike | None = None,
    db: Engine | None = None,
    pacing_guard: PacingGuard | None = None,
    fa_repository: FaValidationRepository | None = None,
    alpha_repository: FaAlphaRepository | None = None,
    news_ticks: NewsTickCollector | None = None,
    provider: MarketDataProviderLike | None = None,
    line_gauge: LineGauge | None = None,
    oi_fallback: Callable[[OptionContractSpec], float | None] | None = None,
    spot_fallback_source: Callable[[str], tuple[float | None, bool]] | None = None,
    chain_fallback_source: (
        Callable[[Sequence[OptionContractSpec]], dict[OptionContractSpec, CachedQuote] | None]
        | None
    ) = None,
    futures_cvd: FuturesCvdTracker | None = None,
    bar_gap_fill: Callable[[str, dt.datetime, dt.datetime], Awaitable[int]] | None = None,
    tasty_bar: Callable[[str, dt.datetime], FuturesMinuteBar | None] | None = None,
    discovery_cache: DiscoveryCache | None = None,
    tasty_definitions: TastyDefinitionsLookup | None = None,
    handover: EngineRuntime | None = None,
    restore_band: bool = True,
    on_scenario_created: Callable[[CreatedScenario], object] | None = None,
    on_minute_levels: Callable[[LevelsRow], object] | None = None,
    option_plan_collector: OptionPlanCollector | None = None,
) -> InstrumentPipeline:
    """Produkční sestavení pipeline jednoho podkladu nad ib_async.

    Degradovaný start (#1153 A): když IBKR discovery selže (sec-def farma
    „broken" při Error 1100 = souběh s mobilem), pipeline se založí z posledního
    úspěšného discovery v `discovery_cache` a z tasty spotu; opční řetěz, OI
    i svíčky dodají fallbacky #614/#1154, IBKR převezme po zotavení. Když cache
    nejde použít (roll date, stáří), definice dodá tasty (`tasty_definitions`,
    #1986). Bez obojího se chová jako dřív — chyba a další pokus.

    `handover` = sekundární runtime pipeline zastavené v rollu v settle (#1460,
    varianta C, jen pod tisky): je-li jeho expirace novou aktivní, převezme
    aktivní runtime jeho tracker (`EngineRuntime.take_over`).

    `restore_band` False = obálka kolem spotu bez navázání z partic seance (#1849): pipeline
    překlopená změnou `strike_range_points` ze Settings má dostat novou šíři hned.
    """
    # Provider (#613): svazek datových zdrojů; default = IBKR (jediný zapojený
    # do výpočtů, dokud shadow fáze M7 neskončí)
    if provider is None:
        provider = IbkrProvider(ib, line_gauge)
    started = dt.datetime.now(dt.UTC)
    cached: CachedDiscovery | None = None
    degraded_reasons: list[str] = []
    # API socket k TWS/Gateway dolů (Gateway vyhozená souběhem s mobilem,
    # zavřená): každé IBKR volání by hodilo ConnectionError — jde se rovnou
    # do cache a IBKR subskripce se založí až v `resubscribe` po reconnectu
    ib_connected = ib.isConnected()

    def fallback(front_local_symbol: str | None = None) -> CachedDiscovery | None:
        return _fallback_discovery(
            symbol,
            started,
            discovery_cache=discovery_cache,
            tasty_definitions=tasty_definitions,
            front_roll_days=settings.front_roll_days,
            front_local_symbol=front_local_symbol,
        )

    if not ib_connected:
        cached = fallback()
        if cached is None:
            raise InstrumentSetupError(
                f"{symbol}: IBKR odpojeno a bez cache discovery ani definic tastytrade "
                "není z čeho pipeline založit"
            )
        degraded_reasons.append("IBKR API odpojeno")
        front = _contract_from_cache(cached.front)
    else:
        try:
            front = await _resolve_front_future(
                ib, symbol, front_roll_days=settings.front_roll_days
            )
        except InstrumentSetupError as exc:
            cached = fallback()
            if cached is None:
                raise
            degraded_reasons.append(f"discovery podkladu ({exc})")
            front = _contract_from_cache(cached.front)
    if cached is not None:
        logger.warning(
            "IBKR discovery %s nedostupné — beru kontrakt %s z %s (%s)",
            symbol,
            cached.front.local_symbol,
            cached.source_label,
            cached.stored_at.date(),
        )
    multiplier = parse_multiplier(front.multiplier)
    if pacing_guard is None:
        pacing_guard = PacingGuard()

    # Bary podkladu: 5s realtime bary → 1min agregace
    minute_bars: list[Bar] = []
    # Minuty, které 5s bary nepokryly celé (#1876) — rozhodne o nich cyklus
    incomplete_minutes: list[IncompleteMinute] = []
    aggregator = RealTimeBarAggregator(minute_bars.append, incomplete_minutes.append)
    # Zdroje spotu se stářím pro minutový cyklus pod v6 (#1600, `compute/spot`):
    # poslední cena IBKR tickeru, close posledního 5s baru (čas = konec baru)
    # a poslední čerstvá kotace tasty — vždy s okamžikem, ke kterému platí
    ibkr_spot_at: PriceAt | None = None
    bar_spot_at: PriceAt | None = None
    tasty_spot_at: PriceAt | None = None

    def on_bar_update(bars: RealTimeBarList, has_new: bool) -> None:
        nonlocal bar_spot_at
        latest = bars[-1]
        bar_spot_at = bar_close_at(latest.time, latest.close)
        aggregator.add_5s_bar(
            Bar(
                ts=latest.time,
                open=latest.open_,
                high=latest.high,
                low=latest.low,
                close=latest.close,
                volume=float(latest.volume),
            )
        )

    stopped = False
    loop = asyncio.get_running_loop()
    # Živý spot (#128): throttlovaný publish spot.{symbol} z ticker.updateEvent (~5 Hz)
    spot_streamer = SpotStreamer(publisher, symbol)
    # Fallback na tasty (#614) — jen když je zapnutý A je z čeho brát
    tasty_spot = spot_fallback_source
    spot_fallback = (
        SpotFallback(
            stale_after_s=settings.tasty_spot_stale_after_s,
            recover_after_s=settings.tasty_spot_recover_after_s,
        )
        if settings.tasty_spot_fallback and tasty_spot is not None
        else None
    )

    def _publish_spot(price: float, source: str) -> None:
        loop.create_task(
            publisher.publish(
                f"spot.{symbol}",
                {
                    "ts": dt.datetime.now(dt.UTC).isoformat(),
                    "price": price,
                    # Zdroj jde s každým tickem (#614): tichý fallback je
                    # zakázaný, uživatel musí poznat, odkud se dívá
                    "source": source,
                },
            )
        )

    # Poslední cena z tasty během fallbacku — minutový cyklus pipeline ji bere
    # místo zamrzlého IBKR tickeru (#614): jinak by GEX i hlídač barů počítaly
    # nad cenou z doby výpadku, zatímco UI už vidí živý spot z tasty
    fallback_price: float | None = None

    def spot_override() -> float | None:
        if spot_fallback is None or spot_fallback.active_source != "tasty":
            return None
        return fallback_price

    def on_spot_tick(ticker: Ticker) -> None:
        nonlocal fallback_price, ibkr_spot_at
        if stopped:
            return
        price = ticker.last if ticker.last == ticker.last else ticker.marketPrice()
        # Spot se stářím (#1600) jen z ceny obchodu — mid je symptom #1623
        if ticker.last == ticker.last:
            ibkr_spot_at = PriceAt(ticker.last, dt.datetime.now(dt.UTC))
        if spot_fallback is not None:
            decision = spot_fallback.on_ibkr(price, loop.time())
            if decision.switched:
                fallback_price = None
                logger.info("Spot %s: zpět na IBKR (feed se zotavil, #614)", symbol)
            if decision.price is None:
                return  # během fallbacku se IBKR ticky nepublikují
            price = decision.price
        published = spot_streamer.sample(price, loop.time())
        if published is None:
            return
        _publish_spot(published, spot_fallback.active_source if spot_fallback else "ibkr")

    async def spot_fallback_loop() -> None:
        """Hlídá mlčící IBKR i mimo jeho ticky (#614).

        Bez vlastní smyčky by se výpadek nepoznal: `on_spot_tick` se při
        mlčícím feedu prostě nevolá, takže rozhodnutí musí přijít odjinud.
        """
        nonlocal fallback_price, tasty_spot_at
        while not stopped and spot_fallback is not None and tasty_spot is not None:
            await asyncio.sleep(SPOT_FALLBACK_POLL_S)
            try:
                price, fresh = tasty_spot(symbol)
                if fresh and price is not None:
                    tasty_spot_at = PriceAt(price, dt.datetime.now(dt.UTC))
                decision = spot_fallback.resolve(
                    loop.time(),
                    tasty_price=price,
                    tasty_fresh=fresh,
                    # Rozvrh CME (#1307): o víkendu a v denní pauze IBKR mlčí
                    # legitimně a snímek DXLink po reconnectu tasty jen „oživí"
                    market_closed=is_market_closed(dt.datetime.now(dt.UTC)),
                )
                if decision.source == "tasty" and decision.price is not None:
                    fallback_price = decision.price
                if decision.switched:
                    logger.warning(
                        "Spot %s: IBKR při otevřeném trhu mlčí ≥ %g s, přebírá tastytrade "
                        "(#614) — souběh s mobilem (error 10197), výpadek farmy nebo "
                        "zaseknutá subskripce",
                        symbol,
                        settings.tasty_spot_stale_after_s,
                    )
                    await publisher.publish(
                        "alerts",
                        {
                            "kind": "spot_fallback",
                            "symbol": symbol,
                            "message": (
                                f"{symbol}: IBKR přestal posílat cenu, spot přebírá "
                                f"tastytrade. Data běží dál, jen z jiného zdroje."
                            ),
                            "ts": dt.datetime.now(dt.UTC).timestamp(),
                        },
                    )
                if decision.price is not None:
                    published = spot_streamer.sample(decision.price, loop.time())
                    if published is not None:
                        _publish_spot(published, decision.source)
            except Exception:
                logger.exception("Spot fallback selhal — příští cyklus jede dál")

    # Trvalé subskripce podkladu (spot ticker, 5s bary) mají jednoho vlastníka (#1919):
    # start, reconnect, vynucená obnova i hlídač stall jdou přes něj, takže starý
    # stream se vždy zruší dřív, než vznikne nový
    underlying_subs = UnderlyingSubscriptions(ib, front, on_bar=on_bar_update, on_tick=on_spot_tick)

    def subscribe_underlying() -> Ticker:
        """Trvalé subskripce podkladu — při startu a po každém reconnectu.

        Reconnect zahazuje serverové subskripce; rotační sweep opcí se obnoví
        sám dalším cyklem, ale spot ticker a realtime bary jsou trvalé a bez
        obnovy by po prvním výpadku zamrzly (spot) a přestaly chodit (bary).
        """
        # Headlines se NEodebírají tady: na futures je IBKR odmítá (#334),
        # jede se přes broad tape providerů v `main()`.
        return underlying_subs.subscribe()

    async def restart_bars() -> None:
        """Obnova mrtvého reqRealTimeBars streamu po stall (#1082).

        Error 1100/1102 (TWS ztratí a obnoví spojení s IBKR) zabije stream
        barů, aniž by spadlo API spojení — `resubscribe` po reconnectu tedy
        neběží. Spot ticker se nechává být (tiky chodí, jinak by detektor
        stall nehlásil); obnovuje se jen stream barů.
        """
        if stopped:
            return
        if not ib.isConnected():
            return  # bez socketu není co obnovovat — nasadí `resubscribe` po reconnectu
        if not front.conId:
            # Podklad z definic tasty (#1986) bez kvalifikace: stream nikdy nevznikl,
            # založí ho `resubscribe`, až se kvalifikace povede
            logger.debug("Obnova barů %s přeskočena — podklad bez conId (#1986)", symbol)
            return
        underlying_subs.restart_bars()
        logger.info("Obnoven reqRealTimeBars stream %s po stall", symbol)

    if ib_connected:
        fut_ticker = subscribe_underlying()
        await asyncio.sleep(3)
    else:
        # Prázdný ticker (samé NaN) — spot dodá tasty, IBKR ticker nasadí
        # `resubscribe` po reconnectu
        fut_ticker = Ticker(contract=front)
    # Spot: live cena → marketPrice → poslední závěrečná (víkend/zavřený trh,
    # jinak by pipeline nešla založit mimo obchodní hodiny)
    spot = next(
        (
            value
            for value in (fut_ticker.last, fut_ticker.marketPrice(), fut_ticker.close)
            if value == value
        ),
        float("nan"),
    )
    if spot != spot and tasty_spot is not None:
        # IBKR ticker mlčí (souběh s mobilem / 1100) — úvodní spot z tasty,
        # ale jen čerstvý: stará cena z cache by pipeline založila vedle trhu
        tasty_price, tasty_fresh = tasty_spot(symbol)
        if tasty_price is not None and tasty_fresh:
            spot = tasty_price
            degraded_reasons.append("úvodní spot z tasty")
    if spot != spot:
        _cancel_quietly(ib, front)
        raise InstrumentSetupError(f"{symbol}: nedorazila cena podkladu (subskripce dat?)")

    discovery = ChainDiscovery(ib, settings)
    underlying = Underlying(
        symbol=symbol, sec_type="FUT", exchange=front.exchange, con_id=front.conId
    )
    infos: list[ExpiryInfo] = []
    # Podklad z definic tasty (conId 0, #1986): IBKR discovery řetězu potřebuje conId
    if ib_connected and front.conId:
        try:
            infos = await asyncio.wait_for(
                discovery.discover(underlying), timeout=CHAIN_DISCOVERY_TIMEOUT_S
            )
        except TimeoutError:
            logger.warning(
                "Discovery řetězu %s timeout (%.0f s)", symbol, CHAIN_DISCOVERY_TIMEOUT_S
            )
        except ConnectionError as exc:
            logger.warning("Discovery řetězu %s bez spojení (%s)", symbol, exc)
    if infos and discovery_cache is not None:
        discovery_cache.store(_front_to_cache(front, symbol), infos)
    # Roll v settle (#1331): IBKR vrací dnešní expiraci i po jejím settle —
    # bez filtru by pipeline založená v rollu vzala znovu tutéž vypršelou
    # expiraci a orchestrátor by ji co minutu zastavil a založil
    infos = [
        info
        for info in infos
        if not expiry_expired(info.expiry, started, info.trading_class, symbol)
    ]
    if not infos:
        if cached is None:
            # IBKR podklad našlo, jen řetěz ne: tasty řetěz téhož kontraktu
            cached = fallback(str(front.localSymbol))
        if cached is None:
            _cancel_quietly(ib, front)
            raise InstrumentSetupError(f"{symbol}: žádný FOP řetězec na {front.exchange}")
        infos = list(cached.unexpired(started))
        degraded_reasons.append(f"řetěz z {cached.source_label} ({cached.stored_at.date()})")
    if degraded_reasons:
        logger.warning(
            "Degradovaný start %s (#1153): %s — IBKR převezme po zotavení",
            symbol,
            "; ".join(degraded_reasons),
        )
        await _publish_outage_alert(
            publisher,
            "degraded_start",
            symbol,
            f"{symbol}: IBKR neodpovídá, pipeline založena z "
            + (
                "definic tastytrade"
                if cached is not None and cached.source == SOURCE_TASTY
                else "posledního známého discovery a tastytrade"
            )
            + f" ({'; '.join(degraded_reasons)}). Spot, řetěz, "
            "OI i svíčky jedou z tasty, IBKR převezme po zotavení.",
            dt.datetime.now(dt.UTC),
        )
    info = infos[0]
    band = discovery.initial_band(info, spot)
    if handover is not None and handover.expiry == info.expiry:
        # Pásmo řetězu D+1 přes roll jen roste (#1460, varianta C): strany, které
        # sekundár měřil, dostávají tisky dál až do řezu dne
        band = band_covering(info.strikes, band, [spec.strike for spec in handover.contracts])
    elif restore_band:
        # Start uprostřed seance (#1849, #1940): obálka z poslední minuty téže seance
        band = await session_band(settings, symbol, info, band, started)
    contracts = build_contracts(underlying, info, band)
    # OI archiv pokrývá N nejbližších expirací — ΔOI vs. včera potřebuje stejný
    # kontrakt archivovaný ve dvou dnech (0DTE řetěz jinak srovnání nemá)
    archive_contracts = [
        spec
        for extra in infos[: settings.oi_archive_expiries]
        for spec in build_contracts(underlying, extra, discovery.initial_band(extra, spot))
    ]
    logger.info(
        "Řetězec %s %s %s: %d kontraktů, spot %.2f, multiplikátor %g",
        symbol,
        info.trading_class,
        info.expiry,
        len(contracts),
        spot,
        multiplier,
    )

    streamer = provider.quote_streamer()
    # Následující expirace (čtení positioningu příští seance): sekundární runtime
    # sweepuje v nižší kadenci, píše jen snapshots + levels své expirace
    next_runtime: EngineRuntime | None = None
    next_info: ExpiryInfo | None = None
    next_band: StrikeBand | None = None
    if settings.sweep_next_expiry and len(infos) > 1:
        next_info = infos[1]
        # Pásmo se dál roztahuje v run_cycle (#442) — bez toho zamrzlo na startu
        next_band = discovery.initial_band(next_info, spot)
        if restore_band:
            next_band = await session_band(settings, symbol, next_info, next_band, started)
        next_contracts = build_contracts(underlying, next_info, next_band)
        next_runtime = EngineRuntime(
            settings=settings,
            scheduler=SubscriptionScheduler(streamer, settings),
            writer=writer,
            oi_repository=oi_repository,
            publisher=publisher,
            symbol=symbol,
            expiry=next_info.expiry,
            multiplier=multiplier,
            contracts=next_contracts,
            # Stejná klasifikace toku jako aktivní řetěz (#1182) — netflow sekundáru
            # je vstup kalibrace α
            cum_delta=CumDeltaTracker(multiplier=multiplier, source=LIVE_SOURCE),
            push_status=False,
            secondary=True,
            oi_fallback=oi_fallback,
            chain_fallback=chain_fallback_source,
        )
        logger.info(
            "Sekundární řetěz %s %s %s: %d kontraktů (kadence 1/%d)",
            symbol,
            next_info.trading_class,
            next_info.expiry,
            len(next_contracts),
            settings.next_expiry_sweep_every,
        )

    runtime = EngineRuntime(
        settings=settings,
        scheduler=SubscriptionScheduler(streamer, settings),
        writer=writer,
        oi_repository=oi_repository,
        publisher=publisher,
        symbol=symbol,
        expiry=info.expiry,
        multiplier=multiplier,
        contracts=contracts,
        cum_delta=CumDeltaTracker(multiplier=multiplier, source=LIVE_SOURCE),
        futures_cvd=futures_cvd,  # CVD podkladu (#829) — jen primární runtime
        push_status=False,  # agregovaný status pushuje orchestrátor
        oi_fallback=oi_fallback,
        chain_fallback=chain_fallback_source,
    )
    if handover is not None:
        if handover.expiry == info.expiry:
            runtime.take_over(handover)
            logger.info(
                "Roll %s: aktivní řetěz %s převzal tracker sekundáru (net %d stran) — "
                "tisky bez mezery (#1460)",
                symbol,
                info.expiry,
                len(runtime.cum_delta.net_volumes()) if runtime.cum_delta else 0,
            )
        else:
            logger.warning(
                "Roll %s: sekundár %s není nová aktivní expirace %s — tracker se "
                "nepředá, první minuta nového je mezera (#1460)",
                symbol,
                handover.expiry,
                info.expiry,
            )

    # Historical backfill 1min barů (SPEC 3.6, #221): aktuální den + retention
    # okno při startu, jednodenní re-backfill po výpadku real-time streamu
    backfiller = UnderlyingBackfiller(provider.historical(front), pacing_guard, settings)

    # Od kdy je kontrakt backfillu front podle pravidla rollu (#1997, B): blok bez
    # měřené minuty téže seance se zapíše jen v seanci po tomto dni
    backfill_expiry = _contract_expiry(front)
    backfill_front_since = (
        front_since(backfill_expiry, settings.front_roll_days)
        if backfill_expiry is not None
        else None
    )

    def plan_backfilled(
        day: dt.date, day_bars: list[Bar], prior_bars: Sequence[Bar]
    ) -> tuple[list[Bar], list[RejectedBlock]]:
        start = dt.datetime.combine(day, dt.time(0, 0), tzinfo=dt.UTC)
        # read_bars bere `since < ts ≤ until`; o mikrosekundu dřív = včetně 00:00
        tick = dt.timedelta(microseconds=1)
        existing = {
            bar.ts: bar
            for bar in read_bars(
                settings.derived_dir, symbol, start - tick, start + dt.timedelta(days=1) - tick
            )
        }
        # Seance dne začíná večer předchozí partice (#1390) — ověří stranu od půlnoci
        prior_measured = (
            {
                ts: close
                for ts, close in writer.measured_bar_closes(
                    symbol, day - dt.timedelta(days=1)
                ).items()
                if trading_session_date(ts) == day
            }
            if prior_bars
            else None
        )
        return plan_engine_backfill(
            existing,
            day_bars,
            measured=writer.measured_bar_closes(symbol, day),
            front_since=backfill_front_since,
            prior_measured=prior_measured,
            prior_incoming=prior_bars,
        )

    async def write_backfilled(
        day: dt.date, day_bars: list[Bar], origin: str, prior_bars: Sequence[Bar] = ()
    ) -> bool:
        """Zápis doplněných barů po blocích ověřených na měřené minuty téže seance.

        Roll týden září 2026 (#1232): pipeline měřila NQU6, historical vracel
        NQZ6 — o 430 b jinde. Medián přes den ale pustil partici bez měřených
        minut a den rollu s přepnutím ráno (#1997); blok bez měřené minuty téže
        seance rozhodne pravidlo rollu (`plan_engine_backfill`). Vrací, zda se
        něco zapsalo.
        """
        bars, rejected = await asyncio.to_thread(plan_backfilled, day, day_bars, prior_bars)
        if rejected:
            mismatch = [block for block in rejected if block.deviation is not None]
            logger.warning(
                "Backfill %s %s (%s): nezapsáno %d bloků / %d min — %d jiný kontrakt "
                "(max odchylka %.2f %%), %d bez měřené minuty seance a kontrakt je front "
                "až od %s (#1232, #1997)",
                symbol,
                day,
                origin,
                len(rejected),
                sum(block.minutes for block in rejected),
                len(mismatch),
                max((block.deviation or 0.0 for block in mismatch), default=0.0) * 100,
                len(rejected) - len(mismatch),
                backfill_front_since,
            )
        if not bars:
            return False
        await asyncio.to_thread(writer.write_bars, symbol, day, bars)
        return True

    async def backfill_today() -> None:
        day = dt.datetime.now(dt.UTC).date()
        day_bars = await backfiller.backfill_day(symbol, day)
        if day_bars:
            await write_backfilled(day, day_bars, "re-backfill")
        logger.info("Re-backfill %s %s: %d barů", symbol, day, len(day_bars))

    # Doplnění díry, na které stojí vyhodnocení setupu (#1320). Re-backfill
    # výše spouští jen stall detektor, a ten bez pohybu spotu nečítá: 3. 9. stál
    # stream i spot 72 min a díru v době vyhodnocení nedoplnil nikdo. Jedno
    # doplnění naráz, IBKR historical UTC dnů díry přes zápisovou stráž
    # `write_backfilled` (měřená minuta se nepřepíše, jiný kontrakt se zahodí).
    setup_fill_task: asyncio.Task[None] | None = None

    async def backfill_setup_gap(since: dt.datetime, until: dt.datetime) -> None:
        day = bar_partition_day(since)
        while day <= bar_partition_day(until):
            try:
                day_bars = await backfiller.backfill_day(symbol, day)
                written = bool(day_bars) and await write_backfilled(day, day_bars, "díra setupu")
            except Exception:
                logger.exception("Doplnění díry %s %s pro vyhodnocení setupů selhalo", symbol, day)
                return
            logger.info(
                "Doplnění díry %s %s:%s–%s pro vyhodnocení setupů: %d barů%s",
                symbol,
                day,
                f"{since:%H:%M}",
                f"{until:%H:%M}",
                len(day_bars),
                "" if written else " (nezapsáno)",
            )
            day += dt.timedelta(days=1)

    def request_setup_bars(since: dt.datetime, until: dt.datetime) -> bool:
        nonlocal setup_fill_task
        if setup_fill_task is not None and not setup_fill_task.done():
            return False
        if not ib.isConnected():
            # Bez spojení IBKR historical jen selže (#2099): odpojení je stav, ne pád.
            # Odmítnutou žádost SetupEngine zopakuje příští cyklus a setup zatím čeká.
            return False
        setup_fill_task = asyncio.ensure_future(backfill_setup_gap(since, until))
        return True

    async def initial_backfill() -> None:
        try:
            by_day = await backfiller.backfill(symbol, dt.datetime.now(dt.UTC).date())
        except Exception:
            logger.exception("Backfill barů %s selhal — svíčky jen z živého streamu", symbol)
            return
        for day, day_bars in by_day.items():
            if day_bars:
                prior = by_day.get(day - dt.timedelta(days=1), [])
                await write_backfilled(day, day_bars, "start", prior)
        logger.info(
            "Backfill %s: %d dní, %d barů",
            symbol,
            sum(1 for day_bars in by_day.values() if day_bars),
            sum(len(day_bars) for day_bars in by_day.values()),
        )

    backfill_task = asyncio.create_task(initial_backfill())
    if degraded_reasons and bar_gap_fill is not None:
        # IBKR historical backfill teď selže — díru od začátku seance doplní
        # tasty svíčky hned, ne až po 3 min stall (#1154 kryje jen čerstvé minuty)
        now_utc = dt.datetime.now(dt.UTC).replace(second=0, microsecond=0)
        session_start, _ = session_bounds(trading_session_date(now_utc))

        async def _degraded_gap_fill() -> None:
            try:
                filled = await bar_gap_fill(
                    symbol, max(session_start, now_utc - dt.timedelta(hours=24)), now_utc
                )
                logger.info("Degradovaný start %s: z tasty doplněno %d barů", symbol, filled)
            except Exception:
                logger.exception("Doplnění barů %s při degradovaném startu selhalo", symbol)

        asyncio.create_task(_degraded_gap_fill())
    # Hlídač mlčícího IBKR spotu (#614); bez fallbacku se úloha nezakládá
    fallback_task = asyncio.create_task(spot_fallback_loop()) if spot_fallback is not None else None

    def on_stop() -> None:
        nonlocal stopped
        stopped = True
        backfill_task.cancel()
        if setup_fill_task is not None:
            setup_fill_task.cancel()
        if fallback_task is not None:
            fallback_task.cancel()
        spot_streamer.stop()
        underlying_subs.stop()

    def spot_reading() -> SpotReading:
        """Spot cyklu se stářím (#1600): IBKR → 5s bar → tasty, jinak chybí."""
        return resolve_spot(
            dt.datetime.now(dt.UTC), ibkr=ibkr_spot_at, bar=bar_spot_at, tasty=tasty_spot_at
        )

    setup_engine = (
        SetupEngine(
            symbol=symbol,
            repository=setups_repository,
            oi_repository=oi_repository,
            publisher=publisher,
            params=(
                setup_params[0]
                if setup_params is not None
                else setup_params_from_settings(settings)
            ),
            params_version=setup_params[1] if setup_params is not None else None,
            feature_writer=writer if settings.feature_log_enabled else None,
            # Díry v živých barech si vyžádá a dotahuje z partic (#1320)
            bar_reader=lambda since, until: read_bars(settings.derived_dir, symbol, since, until),
            request_bars=request_setup_bars,
        )
        if setups_repository is not None
        else None
    )
    if setup_engine is not None:
        # Start, přepojení i roll uprostřed seance (#1943): historie detektorů
        # z feature logu aktivní expirace a cooldowny, série stopů a blokace
        # směru ze setupů téže seance — dnešní partice a PG jsou checkpoint
        await setup_engine.restore_session(
            dt.datetime.now(dt.UTC),
            info.expiry,
            lambda expiry, start, end: read_session_features(
                settings.derived_dir, symbol, expiry, start=start, end=end
            ),
        )
    pipeline = InstrumentPipeline(
        symbol=symbol,
        settings=settings,
        publisher=publisher,
        discovery=discovery,
        info=info,
        band=band,
        runtime=runtime,
        archiver=OIArchiver(oi_repository, provider.oi_fetcher(), settings),
        oi_repository=oi_repository,
        ticker=fut_ticker,
        front_expiry=_contract_expiry(front),
        minute_bars=minute_bars,
        incomplete_minutes=incomplete_minutes,
        forming_bar=lambda: aggregator.current,
        on_stop=on_stop,
        spot=spot,
        spot_source=(lambda: spot_fallback.active_source if spot_fallback else "ibkr"),
        spot_override=spot_override,
        spot_reading=spot_reading,
        bar_gap_fill=(
            (lambda since, until: bar_gap_fill(symbol, since, until))
            if bar_gap_fill is not None
            else None
        ),
        # Bar minuty z tisků tasty za výpadku barů IBKR (#1772)
        tasty_bar=((lambda minute: tasty_bar(symbol, minute)) if tasty_bar is not None else None),
        archive_contracts=archive_contracts,
        next_runtime=next_runtime,
        next_info=next_info,
        next_band=next_band,
        backfill_today=backfill_today,
        startup_backfill_done=backfill_task.done,
        restart_bars=restart_bars,
        fa_repository=fa_repository,
        alpha_repository=alpha_repository,
        setup_engine=setup_engine,
        tendency_engine=(
            TendencyEngine(
                symbol=symbol,
                repository=tendency_repository,
                oi_repository=oi_repository,
                publisher=publisher,
                data_dir=settings.data_dir,
            )
            if tendency_repository is not None
            else None
        ),
        t6_collector=(
            T6Collector(
                symbol=symbol,
                repository=t6_repository,
                oi_repository=oi_repository,
                publisher=publisher,
                data_dir=settings.data_dir,
                trigger_pct=settings.t6_trigger_pct,
            )
            if t6_repository is not None
            else None
        ),
        gamma_cliff=(
            GammaCliffCollector(
                symbol=symbol,
                repository=gamma_cliff_repository,
                db=db,
                data_dir=settings.data_dir,
            )
            if gamma_cliff_repository is not None and db is not None
            else None
        ),
        map_state=(
            MapStateCollector(
                symbol=symbol,
                repository=map_state_repository,
                data_dir=settings.data_dir,
            )
            if map_state_repository is not None
            else None
        ),
        scenario_collector=(
            ScenarioCollector(
                symbol=symbol,
                repository=scenarios_repository,
                db=db,
                data_dir=settings.data_dir,
                publisher=publisher,
            )
            if scenarios_repository is not None and db is not None
            else None
        ),
        option_plan_collector=option_plan_collector,
        paper_broker=(
            PaperBroker(
                symbol=symbol,
                repository=paper_repository,
                publisher=publisher,
                # Díry v živých barech dotahuje z partic jako SetupEngine (#1345)
                bar_reader=lambda since, until: [
                    Bar(
                        ts=stored.ts,
                        open=stored.open,
                        high=stored.high,
                        low=stored.low,
                        close=stored.close,
                        volume=stored.volume,
                        source=stored.source,
                    )
                    for stored in read_bars(settings.derived_dir, symbol, since, until)
                ],
                # Poplatky podle instrumentu z platné verze (#1402); novou verzi
                # předá smyčka nastavení za běhu (`apply_params`)
                params=(
                    setup_params[0]
                    if setup_params is not None
                    else setup_params_from_settings(settings)
                ),
            )
            if paper_repository is not None
            else None
        ),
        verdict_writer=(
            DayVerdictWriter(
                symbol=symbol,
                repository=briefing_verdict_repository,
                api=scenario_api,
                tendency_required=tendency_repository is not None,
            )
            if briefing_verdict_repository is not None and scenario_api is not None
            else None
        ),
        scenario_generator=(
            ScenarioGenerator(
                symbol=symbol,
                repository=scenarios_repository,
                publisher=publisher,
                minutes_before_open=scenario_auto_minutes,
                on_created=on_scenario_created,
            )
            # Verdikt dodá zapisovač (#1595 d1) — bez něj scénář nevzniká
            if scenarios_repository is not None
            and briefing_verdict_repository is not None
            and scenario_api is not None
            and scenario_auto_minutes > 0
            else None
        ),
        on_minute_levels=on_minute_levels,
        vol_regime=(
            VolRegimeCollector(
                symbol=symbol,
                repository=vol_regime_repository,
                data_dir=settings.data_dir,
            )
            if vol_regime_repository is not None
            else None
        ),
        em_respect=(
            EmRespectCollector(
                symbol=symbol,
                repository=em_respect_repository,
                db=db,
                data_dir=settings.data_dir,
            )
            if em_respect_repository is not None and db is not None
            else None
        ),
        briefing_verdicts=(
            BriefingVerdictCollector(
                symbol=symbol,
                repository=briefing_verdict_repository,
                db=db,
                data_dir=settings.data_dir,
            )
            if briefing_verdict_repository is not None and db is not None
            else None
        ),
        iv_rank=(
            IvRankCollector(
                symbol=symbol,
                repository=iv_rank_repository,
                db=db,
                ib=ib,
                tasty=tasty_metrics,
                front_roll_days=settings.front_roll_days,
            )
            if iv_rank_repository is not None and db is not None
            else None
        ),
        t9_probes=(
            T9ProbeCollector(
                symbol=symbol,
                repository=probe_repository,
                # Díry v živých barech dotahuje z partic jako SetupEngine (#1345)
                bar_reader=lambda since, until: read_bars(
                    settings.derived_dir, symbol, since, until
                ),
            )
            if probe_repository is not None
            else None
        ),
        news_ticks=news_ticks,
        read_news_ticks=(lambda: list(ib.newsTicks())) if news_ticks else None,
    )
    # Start, přepojení i roll uprostřed seance (#1944): maximum objemu seance,
    # okna a hystereze tendence, vzorky stavu mapy a aktivní sondy T9
    await restore_day_state(
        dt.datetime.now(dt.UTC),
        settings.data_dir,
        runtime,
        setup_engine=setup_engine,
        tendency_engine=pipeline.tendency_engine,
        tendency_repository=tendency_repository,
        map_state=pipeline.map_state,
        t9_probes=pipeline.t9_probes,
    )

    async def resubscribe() -> None:
        """Po reconnectu obnoví trvalé subskripce podkladu (spot + realtime bary)."""
        if stopped:
            return
        if not front.conId:
            # Pipeline z definic tasty (#1986): podklad nejdřív kvalifikovat, pak
            # na pozadí ověřit třídu řetězu proti IBKR (cyklus na to nečeká)
            if not await _qualify_front(ib, front, symbol):
                return
            asyncio.create_task(
                _verify_tasty_chain(discovery, front, symbol, info, discovery_cache)
            )
        pipeline.ticker = subscribe_underlying()
        logger.info("Obnoveny subskripce podkladu %s po reconnectu", symbol)

    manager.on_resubscribe(resubscribe)

    # První OI archiv dne se tu jen otevře a čte se po dávkách mezi cykly
    # (#1674): celý průchod naráz tady blokoval založení dalšího instrumentu
    # (NQ startoval 11 min po ES, #1208) a na pozadí běžel souběžně se sweepy
    # i s druhým symbolem (#1649, po rollu 23. 10. lag smyčky 8 s)
    await pipeline.start_oi_archive(dt.datetime.now(dt.UTC).date())
    return pipeline


async def wait_for_connection(manager: ConnectionManager, timeout_s: float) -> bool:
    """Počká na IBKR nejvýš `timeout_s`; vrací, jestli se povedlo (#756).

    Návrat `False` NENÍ chyba — supervisor `ConnectionManager` se pokouší
    připojovat dál a hlavní smyčka pipelines založí, jakmile spojení bude.
    Smysl časového stropu je jen ten, aby se za čekáním nezasekly části
    enginu, které na IBKR vůbec nestojí.
    """
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout_s
    while manager.state is not ConnectionState.CONNECTED:
        if loop.time() >= deadline:
            return False
        await asyncio.sleep(0.5)
    return True


async def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    # Hned po logování, ať je dump k dispozici i pro pád při startu (#771)
    install_stack_dump()
    try:
        settings = load_settings()
    except ConfigError as exc:
        print(exc, file=sys.stderr)
        raise SystemExit(2) from exc

    # Dev laboratoř jen s tastytrade (#623): bez IBKR, bez výpočtů, bez zápisů —
    # celý zbytek main() (TWS connect, pipelines) se přeskočí
    if settings.tasty_only:
        await run_tasty_only(settings)
        return

    api_base = os.environ.get("GEXLENS_API_BASE", "http://127.0.0.1:8000")
    api_token = os.environ.get("GEXLENS_API_TOKEN", "").strip()
    if not api_token:
        # Bez tokenu API interní ingest odmítá (#542) — stav i kanály by tiše
        # přestaly chodit, tak ať je důvod vidět hned při startu
        logger.error(
            "GEXLENS_API_TOKEN není nastaven — API odmítne /internal/*, "
            "UI zůstane bez živých dat (vygeneruj přes scripts/init-secrets.ps1)"
        )
    publisher = HttpPublisher(api_base, api_token)
    # Role stroje (#1847, ADR-0063 bod 2): bez data/local/instance.json aktivní jako dřív.
    # V prohlížení se nezaloží nic z aktivního běhu (IBKR, tasty, PG, joby); smyčka jen
    # publikuje /status, a jakmile je role aktivní, pokračuje start níž, tedy start jako
    # dnes včetně degradovaného startu z cache discovery bez IBKR (#1153)
    # Revize image pro `/instance` (#1848) v obou rolích: na stroji v prohlížení ji potřebuje
    # aktualizace PC (#1807) i synchronizace (#1851)
    write_service_version(settings.data_dir, "engine")
    try:
        instance_state = read_instance(settings.data_dir)
        machine_settings = read_machine_settings(settings.data_dir)
    except InstanceError as exc:
        print(exc, file=sys.stderr)
        raise SystemExit(2) from exc
    if instance_state.role is Role.VIEWER:
        activated = await run_viewer(settings.data_dir, instance_state, publisher=publisher)
        if activated is None:  # bez `stop` se run_viewer vrací jen s rolí aktivní
            raise RuntimeError("run_viewer skončil bez role aktivní")
        instance_state = activated
        try:
            machine_settings = read_machine_settings(settings.data_dir)
        except InstanceError as exc:
            print(exc, file=sys.stderr)
            raise SystemExit(2) from exc
    role_gate = RoleGate(settings.data_dir, instance_state)
    # Nastavení stroje přebíjí .env i PG (#1847, past #446/#992): adresa IBKR patří stroji,
    # obnova DB z druhého stroje ji nesmí přepsat. Bez souboru beze změny
    if machine_settings and apply_connection_settings(settings, machine_settings):
        logger.warning(
            "Nastavení stroje (data/local/instance_settings.json) přebíjí .env i Settings: "
            "engine jde na %s:%d (clientId %d)",
            settings.ibkr_host,
            settings.ibkr_port,
            settings.ibkr_client_id,
        )
    ib = IB()
    # Náhrobky reqId → kontrakt (#863): plní se týmž hookem jako LineGauge
    # (streamer volá sample() po každé subskripci), škrcení řeší třída sama
    reqid_tombstones = ReqIdTombstones()

    def _sample_active_lines() -> int:
        reqid_tombstones.record_from(ib, now=time.monotonic())
        return count_ib_lines(ib)

    # Obsazené market data lines (#630): měřené z registru subskripcí,
    # jediný gauge nad sdíleným spojením — strop účtu platí napříč pipeline
    line_gauge = LineGauge(_sample_active_lines)
    # Náhrobky plní i streamer přímo při requestu (#1088) — vzorkování výše
    # zachytí z dávky nejvýš první kontrakt
    provider = IbkrProvider(ib, line_gauge, tombstones=reqid_tombstones)
    manager = ConnectionManager(
        ib,
        settings,
        heartbeat_interval_s=settings.heartbeat_interval_s,
        heartbeat_timeout_s=settings.heartbeat_timeout_s,
    )
    # Alert subscription_error jde vypnout v Settings UI (#417); hodnota se
    # obnovuje v hlavním cyklu, handler errorEvent nesmí sahat do DB
    subscription_alerts = {"enabled": True}
    subscription_errors = _watch_subscription_errors(
        ib,
        manager,
        settings,
        publisher,
        lambda: subscription_alerts["enabled"],
        tombstones=reqid_tombstones,
    )
    pipelines: dict[str, InstrumentPipeline] = {}
    # Sekundární runtime pipeline zastavené v rollu v settle → nová pipeline
    # převezme jeho tracker (#1460, varianta C). Do založení nové pipeline drží
    # subskripci tisků i trasy řetězu D+1 (`pending_handovers`); platí jen do
    # konce plánu další iterace
    roll_handovers: dict[str, EngineRuntime] = {}
    # Symboly překlopené změnou šíře obálky ze Settings (#1849): nová pipeline postaví
    # obálku kolem spotu s novou šíří, ne navázanou z partic seance. Do úspěšného založení
    fresh_band_symbols: set[str] = set()
    # Dlouhý výpadek spojení hlásí zvoneček (#770) — registrace PŘED start(),
    # ať dozor platí od první vteřiny (i pro „TWS po startu stroje neběží")
    _watch_connection_stall(
        manager,
        settings,
        publisher,
        # Záloha tastytrade drží spot aspoň jednoho instrumentu (#614) — sběr
        # dat nestojí (#1317)
        backup_active=lambda: any(
            pipeline.spot_source() == "tasty" for pipeline in pipelines.values()
        ),
    )
    await manager.start()
    # Čekání na IBKR je OHRANIČENÉ (#756). Dokud tu byla nekonečná smyčka,
    # zůstal za ní celý zbytek main() — schéma DB, pipelines, tastytrade větev
    # i spot fallback z #614. Bez běžícího TWS tak neběželo NIC: engine se
    # dvacet minut po startu Windows dokola pokoušel připojit a v logu nebyl
    # jediný řádek `tasty`. Fallback z #614 přitom má chránit právě proti
    # mlčícímu IBKR — jen doteď uměl jen ten případ, kdy spojení nejdřív bylo.
    if not await wait_for_connection(manager, settings.startup_connect_wait_s):
        logger.warning(
            "IBKR se za %.0f s nepřipojil — engine startuje bez něj. Opční řetěz "
            "a výpočty naskočí samy, jakmile spojení bude; do té doby jede jen "
            "tastytrade větev (cena podkladu). Typicky: nespuštěná TWS po startu stroje.",
            settings.startup_connect_wait_s,
        )

    writer = SnapshotWriter(settings)
    db = create_engine(settings.database_url)
    oi_repository = OIEodRepository(db)
    await asyncio.to_thread(oi_repository.ensure_schema)
    # Denní FA validace (#232): body open-ratio se sbírají samy po OI archivu
    fa_repository = FaValidationRepository(db)
    await asyncio.to_thread(fa_repository.ensure_schema)
    # Ranní kalibrace α (#232 fáze 2): netflow vs. skutečné ΔOI z archivu
    alpha_repository = FaAlphaRepository(db)
    await asyncio.to_thread(alpha_repository.ensure_schema)
    watchlist_reader = WatchlistReader(db)
    await asyncio.to_thread(watchlist_reader.ensure_schema)
    # LISTEN na změny watchlistu (#207): nový symbol startuje do sekund;
    # poll à WATCHLIST_POLL_CYCLES zůstává jako fallback
    watchlist_listener = WatchlistListener(settings.database_url)
    # Požadavky ad-hoc pohledu (#206): NOTIFY z API místo pollu à 30 s
    adhoc_listener = WatchlistListener(settings.database_url, channel=ADHOC_CHANNEL)
    watchlist_listener.start()
    adhoc_listener.start()
    setups_repository: SetupsRepository | None = None
    setup_params_repository: SetupParamsRepository | None = None
    # Platná verze prahů šablon (#794 fáze 2, ADR-0033); None = bez store
    setup_params_current: tuple[SetupParams, int | None] | None = None
    if settings.setups_enabled:
        setups_repository = SetupsRepository(db)
        await asyncio.to_thread(setups_repository.ensure_schema)
        setup_params_repository = SetupParamsRepository(db)
        await asyncio.to_thread(setup_params_repository.ensure_schema)
        stored_params = await asyncio.to_thread(setup_params_repository.latest)
        if stored_params is None:
            # První start se store: seed = přesně to, s čím by engine jel bez
            # něj (.env + defaulty) → nasazení nezmění chování ani o vlas
            stored_params = await asyncio.to_thread(
                setup_params_repository.save,
                setup_params_from_settings(settings),
                note="seed při startu enginu z .env a defaultů (#794 fáze 2)",
                created_by="engine",
            )
            logger.info("Parametry setupů: založena verze %d (seed)", stored_params.version)
        else:
            logger.info(
                "Parametry setupů: verze %d z %s (%s: %s)",
                stored_params.version,
                stored_params.created_ts.isoformat(),
                stored_params.created_by,
                stored_params.note,
            )
        setup_params_current = (stored_params.params, stored_params.version)
    tendency_repository: TendencyRepository | None = None
    if settings.tendency_enabled:
        tendency_repository = TendencyRepository(db)
        await asyncio.to_thread(tendency_repository.ensure_schema)
    t6_repository: T6Repository | None = None
    if settings.t6_collector_enabled:
        t6_repository = T6Repository(db)
        await asyncio.to_thread(t6_repository.ensure_schema)
        # Kandidáti uložení starou konvencí UTC půlnoci se při startu dorovnají
        # na settle konvenci z věčného archivu barů (#498)
        await asyncio.to_thread(
            recompute_stale_candidates,
            t6_repository,
            settings.data_dir,
            settings.t6_trigger_pct,
        )
    gamma_cliff_repository: GammaCliffRepository | None = None
    if settings.gamma_cliff_enabled:
        gamma_cliff_repository = GammaCliffRepository(db)
        await asyncio.to_thread(gamma_cliff_repository.ensure_schema)
    # Stav „tenká mapa" (#1245): historie prahů per seance, backfill z partic
    map_state_repository: MapStateRepository | None = None
    if settings.map_state_enabled:
        map_state_repository = MapStateRepository(db)
        await asyncio.to_thread(map_state_repository.ensure_schema)
    # Scénáře dne (#1173): tabulku zakládá i API, tady jen pro jistotu při startu
    scenarios_repository = ScenariosRepository(db)
    await asyncio.to_thread(scenarios_repository.ensure_schema)
    # Plán opce QQQ ke scénáři dne NQ v 9:15 ET a přecenění v 9:31 ET (ADR-0062 K2 A a K4 C,
    # #1742, #1769): scénář a úrovně minuty předá pipeline NQ, snímky `plan_chain_loop`;
    # spojení i přecenění běží v úlohách mimo minutový cyklus
    # Vstupy verdiktu dne z API (svíčky, bary, ΔOI, sentiment, kalendář) — #1173 A; plán opce
    # QQQ z něj v 9:31 ET čte ONH/ONL a PDH/PDL/PDC (#1769)
    scenario_api = ApiReader(api_base)
    option_plans_repository = OptionPlansRepository(db)
    await asyncio.to_thread(option_plans_repository.ensure_schema)

    def option_plan_account() -> AccountParams:
        return account_params(watchlist_reader.settings_map(OPTION_PLAN_ACCOUNT_KEYS))

    option_plan_maker = OptionPlanMaker(
        repository=option_plans_repository,
        account=option_plan_account,
        scenarios=scenarios_repository,
        day_levels=lambda session: gather_day_levels(scenario_api, PLAN_CHAIN_REFERENCE, session),
        publisher=publisher,
    )
    # Vyhodnocení plánu po close (F3 #1748): úlohy po settle pipeline NQ, rozpočet P4 jen pro
    # třídu varianty (hodnota se neloguje)
    option_plan_collector = OptionPlanCollector(
        repository=option_plans_repository,
        derived_dir=settings.derived_dir,
        account=option_plan_account,
        publisher=publisher,
    )
    # Živý stav plánu (F3b #1757): po každé minutě odběru plánu (F1b) úloha na pozadí,
    # přechody do zvonku a na Telegram; rozpočet P4 jen pro třídu varianty
    option_plan_live = OptionPlanLiveWatcher(
        repository=option_plans_repository,
        derived_dir=settings.derived_dir,
        account=option_plan_account,
        publisher=publisher,
    )
    try:
        # Restart po vzniku scénáře dne: plán bez opce s důvodem, jen do exitu seance
        await option_plan_maker.recover()
    except Exception:
        logger.exception("Plán opce QQQ: kontrola scénáře dne bez plánu po startu selhala")
    # Paper účet (#1187 fáze 1): účet + ordery; fily dělá PaperBroker per symbol
    paper_repository = PaperRepository(db)
    await asyncio.to_thread(paper_repository.ensure_schema)

    # Volatilitní režim (ADR-0028): čte jen bary, žádná IBKR linka navíc
    vol_regime_repository = VolRegimeRepository(db)
    await asyncio.to_thread(vol_regime_repository.ensure_schema)

    # Respektování pásma EM (#872): bary + snapshoty + oi_eod, žádná linka navíc
    em_respect_repository = EmRespectRepository(db)
    await asyncio.to_thread(em_respect_repository.ensure_schema)

    # Verdikty dne (#1091): výsledek seance k uloženému verdiktu, jen bary + em_respect
    briefing_verdict_repository = BriefingVerdictRepository(db)
    await asyncio.to_thread(briefing_verdict_repository.ensure_schema)

    # IV Rank (#871): tři denní řady IV; historické requesty, žádná linka navíc
    iv_rank_repository = IvRankRepository(db)
    await asyncio.to_thread(iv_rank_repository.ensure_schema)

    # Sběr výskytů kandidáta T9 (#577, fáze 1): čte jen profil + bary
    probe_repository = ProbeRepository(db)
    await asyncio.to_thread(probe_repository.ensure_schema)

    # Broker headlines z ticku 292 (#291): schéma SentimentLensu sdílí obě
    # služby, engine do něj jen zapisuje
    news_ticks: NewsTickCollector | None = None
    article_catch_up: asyncio.Task[int] | None = None
    if settings.ibkr_news_enabled:
        try:
            await asyncio.to_thread(ensure_sentiment_schema, db)
        except LegacyNewsReactionsError as error:
            # Engine do reakcí nepíše (jen headlines do `news_events`, které
            # migrace #998 nemění) — sběr dat nesmí spadnout kvůli tabulce,
            # kterou nepoužívá; chyba se ale hlasitě hlásí
            logger.error("SentimentLens: %s", error)
        news_ticks = NewsTickCollector(db)
        # Plné znění článků (#743): živé headlines hned po pushi, historie
        # (vč. eventů z doby před #743 a z výpadků) catch-upem po KAŽDÉM
        # (re)connectu — jednorázová kontrola při startu by při startu bez
        # TWS (#756) nechala backlog neplněný do konce běhu procesu
        article_fetcher = ArticleFetcher(ib, db) if settings.ibkr_news_articles_enabled else None
        await _start_broker_news(ib, manager, news_ticks, publisher, article_fetcher)
        if article_fetcher is not None:
            fetcher = article_fetcher

            def _report_catch_up(task: asyncio.Task[int]) -> None:
                if not task.cancelled() and task.exception() is not None:
                    logger.error("Catch-up článků selhal: %r", task.exception())

            async def _article_catch_up() -> None:
                nonlocal article_catch_up
                if article_catch_up is not None and not article_catch_up.done():
                    return  # předchozí catch-up ještě běží — druhý nefrontovat
                # Reference se drží (RUF006); výjimku hlásí callback
                article_catch_up = asyncio.create_task(fetcher.catch_up())
                article_catch_up.add_done_callback(_report_catch_up)

            manager.on_resubscribe(_article_catch_up)
            if manager.state is ConnectionState.CONNECTED:
                await _article_catch_up()

    retention = RetentionJob(settings)
    last_purge_date: dt.date | None = None
    # Měření disku a purge běží na pozadí, cyklus na ně nečeká (#1337)
    disk_job: BackgroundJob[DiskSnapshot] = BackgroundJob("Měření disku (#773)")
    purge_job: BackgroundJob[RetentionReport] = BackgroundJob("Retention purge")
    # Denní setup „Slabý závěr“ (#2039, ADR-0064 bod 9): čte jen partice barů a PG, na pozadí
    daily_setups: DailySetupJob | None = None
    daily_setup_job: BackgroundJob[None] = BackgroundJob("Denní setupy (#2039)")
    if settings.daily_setups_enabled:
        daily_setup_repository = DailySetupRepository(db)
        await asyncio.to_thread(daily_setup_repository.ensure_schema)
        # Prosincové přepnutí 2026 úloha nezjistila (ještě neexistovala): doplní se jednou,
        # symbolu bez řádku. Hranici a mezeru změří ověření (#2056, ADR-0064 bod 5)
        for known in await asyncio.to_thread(
            daily_setup_repository.seed_rolls, DECEMBER_2026_ROLLS
        ):
            logger.info(
                "Denní setup %s: doplněno přepnutí kontraktu %s → %s zjištěné %s",
                known.symbol,
                known.old_contract,
                known.new_contract,
                known.detected_at.isoformat(),
            )
        daily_setups = DailySetupJob(
            daily_setup_repository,
            read_minutes=partition_reader(settings.derived_dir),
            positioning=StoredPositioning(settings.derived_dir, oi_repository),
            fee_at=micro_fee_at(setup_params_repository, setup_params_from_settings(settings)),
        )
    # Dohled nad volným místem (#773): měří datový disk (bind mount = čísla
    # hostitele) a velikost PostgreSQL; alerty do zvonečku, úklid řeší #757
    disk_watch = DiskWatch(
        settings.data_dir,
        db,
        warn_free_gb=settings.disk_free_warn_gb,
        crit_free_gb=settings.disk_free_crit_gb,
        db_alert_gb=settings.db_size_alert_gb,
    )
    # Globální rate limiter historical requestů (SPEC 3.6) — sdílený všemi pipeline
    pacing_guard = PacingGuard()
    # Minutová historie kontraktů pro ověření přepnutí kontraktu denního setupu (#2056): čte
    # se na pozadí pod stejným limitem a s nižší prioritou než doplnění barů
    roll_history: ContractHistoryReader | None = None
    run_daily_setups: DailySetupPass | None = None
    if daily_setups is not None:
        roll_history = ContractHistoryReader(
            IbContractHistoryClient(ib).fetch_day_bars, pacing_guard, connected=ib.isConnected
        )
        run_daily_setups = daily_setup_pass(daily_setups, roll_history, asyncio.get_running_loop())
    # Poslední úspěšné discovery per symbol (#1153) — start bez IBKR sec-def
    discovery_cache = DiscoveryCache(settings.derived_dir / CACHE_FILENAME)

    def degraded_start_possible(symbol: str) -> bool:
        """Pipeline jde založit i bez API socketu: cache discovery nebo definice
        tastytrade (#1986) + čerstvý tasty spot.

        Bez toho by se při vyhozené Gateway (souběh s mobilem) nezaložila žádná
        pipeline, i když tasty má spot, řetěz, OI i svíčky (#1153).
        """
        if tasty_spot_lookup is None:
            return False
        if (
            _fallback_discovery(
                symbol,
                dt.datetime.now(dt.UTC),
                discovery_cache=discovery_cache,
                tasty_definitions=tasty_definitions_lookup,
                front_roll_days=settings.front_roll_days,
            )
            is None
        ):
            return False
        price, fresh = tasty_spot_lookup(symbol)
        return price is not None and fresh

    # Cílová sada instrumentů (konfigurace + watchlist) — pro tasty větev, ať
    # front future a řetěz drží i pro symbol, jehož pipeline zrovna neběží
    desired_symbols: list[str] = []

    # ── tastytrade shadow (#613) — měří do feed_comparison; k tomu OI fill
    # (#664, předsunutý kus #614): chybějící archivní OI doplní Summary ──
    shadow_stop = asyncio.Event()
    shadow_tasks: list[asyncio.Task[None]] = []
    shadow_chain: dict[str, ChainSymbols] = {}
    # Streamer symbol front futures per instrument (#614) — zdroj spotu, když
    # IBKR přestane posílat (mobil přetáhl market data, výpadek farmy)
    shadow_front_future: dict[str, str] = {}
    # Nahlášené neshody expirace front future IBKR × tasty (#1991): jednou za dvojici
    front_mismatches: set[tuple[str, dt.date, dt.date]] = set()
    # Rekonstrukce děr po pozdním startu (#617) — jednorázově per symbol.
    # Doplněk k IBKR historical, ne náhrada (ADR-0025).
    candle_backfilled: set[str] = set()

    # Jedno pomocné DXLink spojení naráz: souběžné fetche ES a NQ (každou minutu
    # při stall obou) nechávaly druhý handshake bez odpovědi → TimeoutError 60 s
    # a NQ svíčky se nedoplňovaly (14. 9. 17:58 UTC), ES 3 s předtím prošel
    candle_fetch_lock = asyncio.Lock()

    async def _fill_bar_gaps(
        symbol: str, streamer_symbol: str, since: dt.datetime, until: dt.datetime
    ) -> int:
        """Doplní z dxFeed Candle minuty [since, until), které v particích chybí (#617).

        Doplněk k IBKR, ne náhrada (ADR-0025): měřené minuty se nepřepisují
        (`bar_source_rank`), doplněné nesou `source` rekonstrukce a UI je odliší.
        Vlastní krátké spojení mimo hlavní datovou cestu — sběr nesmí ohrozit.
        Vrací počet zapsaných barů.
        """
        if tasty_session is None:
            return 0  # bez tasty větve není z čeho rekonstruovat
        # Seance sahá do partice D−1 (od 22:00 UTC) — „co už máme" se musí
        # číst ze všech partic okna, jinak se večerní blok doplní podruhé
        # a skončí v partici D vedle měřených barů v D−1 (#1002)
        async with candle_fetch_lock:
            existing = await asyncio.to_thread(
                writer.bar_minutes_for_days, symbol, partition_days(since, until)
            )
            bars = await backfill_gaps(
                CandleFetcher(tasty_session.quote_token),
                streamer_symbol=streamer_symbol,
                existing=existing,
                since=since,
                until=until,
            )
            if bars:
                # Táž stráž jako u IBKR historical (#1232): svíčky dxFeed jdou
                # z front future tasty, který se od kontraktu pipeline může lišit
                kept: list[CandleBar] = []
                by_partition: dict[dt.date, list[CandleBar]] = {}
                for bar in bars:
                    by_partition.setdefault(bar_partition_day(bar.ts), []).append(bar)
                for day, group in by_partition.items():
                    measured = await asyncio.to_thread(writer.measured_bar_closes, symbol, day)
                    deviation = contract_mismatch(measured, group)
                    if deviation is not None and deviation > BACKFILL_CONTRACT_TOLERANCE:
                        logger.warning(
                            "Rekonstrukce %s %s zahozena: %d svíček %s se od měřených "
                            "liší o %.2f %% — jiný kontrakt (#1232)",
                            symbol,
                            day,
                            len(group),
                            streamer_symbol,
                            deviation * 100,
                        )
                        continue
                    kept.extend(group)
                bars = kept
            if bars:
                await asyncio.to_thread(writer.write_bars_by_day, symbol, bars)
        return len(bars)

    async def _candle_gap_backfill(symbol: str, streamer_symbol: str) -> None:
        """Doplní minuty, které IBKR historical nedodal (#617).

        Běží JEDNOU po startu. Selhání se jen zaloguje: díra v barech
        je horší stav, ale pořád lepší než shozená pipeline.
        """
        try:
            now = dt.datetime.now(dt.UTC).replace(second=0, microsecond=0)
            day = trading_session_date(now)
            session_start, _ = session_bounds(day)
            since = max(session_start, now - dt.timedelta(hours=24))
            await _fill_bar_gaps(symbol, streamer_symbol, since, now)
        except Exception:
            logger.exception("Rekonstrukce barů %s selhala — díra zůstává", symbol)

    async def _live_bar_gap_fill(symbol: str, since: dt.datetime, until: dt.datetime) -> int:
        """Živý fallback barů při mlčícím IBKR (#614 doplněk): svíčky z dxFeed.

        Volá pipeline z hlídače stall (`_watch_bars`), dokud real-time bary
        z TWS nechodí — typicky souběh s mobilem (10197) nebo Error 1100, kdy
        IBKR mlčí celý (spot i bary) a spot už dávno jede z tasty. Bez tohoto
        by graf během výpadku stál, i když druhý zdroj data má.
        """
        streamer_symbol = shadow_front_future.get(symbol)
        if streamer_symbol is None:
            return 0
        return await _fill_bar_gaps(symbol, streamer_symbol, since, until)

    # CVD podkladu (#829): jedna instance pro celý engine, runtimes z ní čtou
    # minutu. Bez tasty větve zůstane bez registrací → řada je prostě NULL.
    futures_cvd = FuturesCvdTracker()
    # Bary podkladu z týchž tisků (#1772): záložní bar minuty za výpadku barů IBKR
    futures_bars = FuturesBarAggregator()
    tasty_bar: Callable[[str, dt.datetime], FuturesMinuteBar | None] | None = None
    # Extended expirace z tasty (#616 4a): plán per symbol, plní ho denní
    # obnova chain map; snapshot smyčka z něj čte
    extended_plan: dict[str, list[str]] = {}
    tasty_spot_lookup: Callable[[str], tuple[float | None, bool]] | None = None
    # Definice podkladu a řetězu z tasty pro degradovaný start, když cache nejde použít (#1986)
    tasty_definitions_lookup: TastyDefinitionsLookup | None = None
    tasty_oi_lookup: Callable[[OptionContractSpec], float | None] | None = None
    # Fallback celého řetězu (#614 fáze 2b): jedna instance pro celý engine —
    # market data lines jsou vlastnost účtu, takže výpadek bere ES i NQ naráz
    chain_fallback: ChainFallback | None = None
    chain_quotes_lookup: (
        Callable[[Sequence[OptionContractSpec]], dict[OptionContractSpec, CachedQuote] | None]
        | None
    ) = None
    chain_verdict_hook: Callable[[CrossCheckVerdict], Awaitable[None]] | None = None
    # Stav tastytrade větve pro /status a Settings (#706) — None = větev neběží;
    # nepřítomnost polí je pro UI jiný stav než „běží a je odpojená"
    tasty_status_fields: Callable[[], dict[str, object]] | None = None

    # Běží trade větev pro instrument? (#1007) Bez tasty větve nikdy — rozklad
    # přírůstků objemu pak zůstává NULL, ne „100 % struktura"
    def _dx_print_inactive(_symbol: str) -> bool:
        return False

    dx_print_active: Callable[[str], bool] = _dx_print_inactive
    # Vzorek trade větve pro trackery CumΔ obou řetězů (ADR-0057 bod 3, #1460)
    # a stav do /status; bez tasty větve neběží nikdy (stav „off")
    trade_branch_sample: Callable[
        [dt.datetime, Mapping[str, InstrumentPipeline]], dict[str, str]
    ] = observe_without_branch
    # Probuzení plánu subskripcí po založení pipeline (#1460): trasy tisků nového
    # řetězu (roll v settle, restart) se přestaví do sekund, ne až za minutu —
    # spolu s odběrem tisků, ne dřív (trasa bez odběru by neúplnou minutu
    # potvrdila). None bez tasty větve; volá se jen pod zdrojem tisků — pod
    # midpointem by dřívější obnova univerza změnila stín `cumdelta_dx`
    on_pipeline_created: Callable[[], None] | None = None
    # Křížová kontrola (#517 A) — None, dokud neběží shadow větev; status ji
    # čte z hlavní smyčky, proto musí být viditelná i při vypnutém shadow
    crosscheck: CrossCheckDetector | None = None
    publish_crosscheck: Callable[[CrossCheckVerdict], Awaitable[None]] | None = None
    tasty_session: TastySession | None = None
    # Hlídač neplatného grantu (#2103) — tik z hlavní smyčky, jen s tasty větví
    grant_watch = GrantWatch(cumdelta_prints=CUMDELTA_PRINTS)
    # Hlídač mlčícího streamu (#1228) — tik z hlavní smyčky; None bez tasty větve
    tasty_silence_tick: Callable[[dt.datetime], Awaitable[None]] | None = None
    # Živý fallback barů (#614 doplněk): funkce sama bez tasty větve vrací 0
    bar_gap_fill: Callable[[str, dt.datetime, dt.datetime], Awaitable[int]] = _live_bar_gap_fill
    if settings.tasty_enabled and settings.tasty_client_secret and settings.tasty_refresh_token:
        tasty_session = TastySession(
            TastyCredentials(
                client_secret=settings.tasty_client_secret,
                refresh_token=settings.tasty_refresh_token,
            )
        )
        symbol_map = SymbolMap(tasty_session, front_roll_days=settings.front_roll_days)

        def _tasty_definitions(
            symbol: str, now: dt.datetime, front_local_symbol: str | None
        ) -> CachedDiscovery | None:
            definitions = symbol_map.definitions(symbol)
            if definitions is None:
                return None
            return tasty_discovery(
                symbol,
                definitions,
                now=now,
                front_roll_days=settings.front_roll_days,
                front_local_symbol=front_local_symbol,
            )

        tasty_definitions_lookup = _tasty_definitions
        tasty_cache = TastyChainCache()
        # Recorder surových opčních printů (#795): učicí data, která jinak
        # nenávratně mizí. Fan-out callbacku — cache i recorder vidí tytéž eventy.
        trades_recorder = TradesRecorder() if settings.tasty_trades_record else None
        # Stínové CumΔ z TimeAndSale (#615 fáze 3, varianta B — rozhodnutí
        # uživatele 27. 8.): samostatná měřicí řada per symbol vedle živého
        # CumΔ; od v6 vstup replaye a brány parity (ADR-0057 bod 7)
        dx_shadows: dict[str, DxCumDeltaShadow] = {}
        # Živá trade větev (ADR-0057 body 3 a 6, #1460): trasy streamer symbol
        # → spec aktivního i sekundárního řetězu per instrument; tisky jdou do
        # CumDeltaTrackeru řetězu. Pod midpointem tracker tisky jen měří (pokrytí).
        trade_routes: dict[str, TradeRoutes] = {}
        trade_monitor = TradeBranchMonitor()
        # Ad-hoc pohled přes tasty (#521, varianta C): žádné IBKR linky
        # Probuzení reconcileru subskripce (#206): ad-hoc pohled vznikne do
        # sekund, ale jeho striky posílá do DXLinku až `shadow_symbols_loop`.
        # Bez probuzení čekaly na jeho šedesátisekundový tik a první snapshot
        # přišel po ~70 s místo jednotek sekund (měřeno 22. 9.).
        plan_wakeup = asyncio.Event()
        adhoc_viewer = AdhocViewer(
            db=db,
            symbol_map=symbol_map,
            cache=tasty_cache,
            writer=writer,
            is_watched=lambda product: product in pipelines,
            # Svíčky podkladu do minulosti při založení pohledu (#206)
            candles=CandleFetcher(tasty_session.quote_token),
            on_change=plan_wakeup.set,
            # Symbol mimo futures z watchlistu je trvalý pohled (#2065, dodatek ADR-0003)
            pinned=lambda: [symbol for symbol in desired_symbols if not is_futures(symbol)],
        )

        def _plan_reference_spot() -> SpotReading:
            """Spot NQ pro poměr plánu QQQ (#1740): spot pipeline (IBKR → 5s bar → tasty)."""
            pipe = pipelines.get(PLAN_CHAIN_REFERENCE)
            if pipe is None or pipe.spot_reading is None:
                return SpotReading(None, None, None, False)
            return pipe.spot_reading()

        # Snímky řetězu QQQ pro plán opce (ADR-0062 K4 C, #1740, #1768): striky jen po dobu
        # snímků v 9:15 a 9:31 ET, z rezervy ad-hoc; probuzení reconcileru jako u ad-hoc
        plan_chain_snapshotter = PlanChainSnapshotter(
            symbol_map=symbol_map,
            cache=tasty_cache,
            writer=writer,
            reference_spot=_plan_reference_spot,
            on_change=plan_wakeup.set,
        )
        # Odběr kontraktů plánu opce QQQ a podkladu od vzniku plánu do close (ADR-0062 K2 A,
        # #1747): kontrakty z platného plánu dne v PG, kotace a bary ve vlastní úloze,
        # z rezervy ad-hoc; probuzení reconcileru jako u ad-hoc
        plan_quote_recorder = PlanQuoteRecorder(
            repository=option_plans_repository,
            symbol_map=symbol_map,
            cache=tasty_cache,
            writer=writer,
            on_change=plan_wakeup.set,
            on_minute=option_plan_live.on_minute,
        )

        def _tasty_event(event_type: str, values: list[object]) -> None:
            tasty_cache.on_event(event_type, values)
            if trades_recorder is not None:
                trades_recorder.on_event(event_type, values)
            if (dx_shadows or trade_routes) and event_type == "TimeAndSale" and values:
                streamer = str(values[0])
                state = tasty_cache.state(streamer)
                trade_size = _number(values[3]) if len(values) > 3 else None
                trade_aggressor = values[4] if len(values) > 4 else None
                trade_side = trade_aggressor if isinstance(trade_aggressor, str) else None
                trade_delta = state.greeks.delta if state is not None else None
                # spreadLeg se záměrně nečte: CME ho pro FOP nenese (ADR-0027)
                for dx_shadow in dx_shadows.values():
                    dx_shadow.on_trade(
                        streamer, size=trade_size, aggressor=trade_side, delta=trade_delta
                    )
                # Živé CumΔ (ADR-0057 bod 6): tisk patří kontraktu jednoho řetězu
                # jednoho instrumentu — aktivního, nebo pod tisky sekundárního (vstup α);
                # midpoint (v5) jen aktivní část jako dřív, pravidla v `route_trade`.
                # Pod tisky jde tisk do trackeru tras i bez běžící pipeline: po
                # rollu v settle ho převezme nová pipeline (#1460, varianta C).
                # Seance podle času příjmu (jako vzorek trade větve): roll trackeru
                # v `run_cycle` přijde až po sweepu a tisky od openu do té doby
                # čekají stranou, místo aby je reset smazal (#1460)
                trade_session = trading_session_date(dt.datetime.now(dt.UTC))
                for dx_symbol, routes in trade_routes.items():
                    dx_pipe = pipelines.get(dx_symbol)
                    if dx_pipe is None and dx_symbol not in roll_handovers:
                        continue
                    target = route_trade(routes, dx_pipe, streamer)
                    if target is not None:
                        dx_tracker, dx_spec = target
                        dx_tracker.add_dx_trade(
                            dx_spec,
                            size=trade_size,
                            aggressor=trade_side,
                            delta=trade_delta,
                            session_date=trade_session,
                        )
            # CVD podkladu (#829): tracker si sám vybere jen printy
            # registrovaných front futures, opční projdou bez práce
            futures_cvd.on_event(event_type, values)
            futures_bars.on_event(event_type, values)

        tasty_stream = DxLinkStream(
            tasty_session.quote_token,
            _tasty_event,
            # Cílený heal (#936): po rate limitu resubscribe jen mlčících
            heal_targets=lambda candidates: tasty_cache.silent_symbols(candidates),
            rate_entries_s=settings.tasty_subscribe_rate_entries_s,
        )
        # Minuta CVD podkladu je změřená jen na spojení bez výpadku od minulé
        # uzávěrky (#2077), jinak mezera
        futures_cvd.stream_subscribed_at = lambda: tasty_stream.subscribed_at

        def _tasty_bar(symbol: str, minute: dt.datetime) -> FuturesMinuteBar | None:
            # Úplnost minuty stojí i na spojení bez reconnectu od jejího začátku
            return futures_bars.take(symbol, minute, tasty_stream.subscribed_at)

        tasty_bar = _tasty_bar

        def _dx_print_active(active_symbol: str) -> bool:
            # Okamžitý stav pro rozklad objemu pod midpointem (#1007, v5 beze
            # změny); zdroj tisků čte verdikt minuty z `trade_monitor`
            return bool(tasty_stream.connected) and active_symbol in trade_routes

        dx_print_active = _dx_print_active

        def _trade_branch_sample(
            now: dt.datetime, pipes: Mapping[str, InstrumentPipeline]
        ) -> dict[str, str]:
            return trade_monitor.sample(
                now,
                pipes,
                trade_routes,
                connected=tasty_stream.connected,
                reconnects=tasty_stream.reconnects,
                last_event_among=tasty_cache.last_event_among,
            )

        trade_branch_sample = _trade_branch_sample
        on_pipeline_created = plan_wakeup.set

        stream_kpi = StreamKpi(
            report_path=settings.derived_dir.parent / "reports" / "tasty-kpi.jsonl",
            # Rozpracovaná seance přežije restart (#1214)
            state_path=settings.derived_dir.parent / "reports" / "tasty-kpi-current.json",
        )

        if settings.tasty_silent_watchdog:
            silent_watchdog = SilentStreamWatchdog()
            # Hlídač opčního univerza per instrument (#1604): stav zvlášť, aby
            # zásah i alert šly jen za mlčícím instrumentem
            universe_watchdogs: dict[str, SilentUniverseWatchdog] = {}
            # Resubskripce běží mimo minutový cyklus: čeká na zámek streamu,
            # který drží i plná subskripce po reconnectu (minuty, #1646)
            pending_resubscribes: set[asyncio.Task[int]] = set()

            async def _tasty_silence_tick(now: dt.datetime) -> None:
                """Socket žije, eventy ne (#1228), nebo mlčí jen opce instrumentu (#1604)."""
                action = silent_watchdog.check(
                    now,
                    connected=tasty_stream.connected,
                    last_event_at=tasty_cache.last_event_at,
                )
                if action is not None:
                    logger.warning("Hlídač tasty streamu (#1228): %s", action.reason)
                    await tasty_stream.force_reconnect("mlčící stream (#1228)")
                    if action.alert:
                        await publisher.publish(
                            "alerts",
                            {
                                "kind": "feed_silent",
                                "symbol": "*",
                                # Dopad na CumΔ jen pod tisky (v6, ADR-0057 bod 3)
                                "message": silent_alert_message(
                                    action.silence_s, cumdelta_prints=CUMDELTA_PRINTS
                                ),
                                "ts": dt.datetime.now(dt.UTC).timestamp(),
                            },
                        )
                    return  # přepojení přihlásí i všechna univerza
                universe_actions = check_universes(
                    now,
                    universe_watchdogs,
                    [
                        UniverseSample(symbol, routes.active_expiry, frozenset(routes.active))
                        for symbol, routes in trade_routes.items()
                    ],
                    running_expiry={
                        symbol: pipe.runtime.expiry for symbol, pipe in pipelines.items()
                    },
                    last_event_among=tasty_cache.last_event_among,
                    connected=tasty_stream.connected,
                    subscribed_at=tasty_stream.subscribed_at,
                    stream_last_event_at=tasty_cache.last_event_at,
                )
                for universe, universe_action in universe_actions:
                    logger.warning("Hlídač opčního univerza (#1604): %s", universe_action.reason)
                    reason = f"mlčící univerzum {universe.symbol} (#1604)"
                    if universe_action.remedy == "resubscribe":
                        task = asyncio.create_task(
                            tasty_stream.resubscribe(universe.streamers, reason)
                        )
                        pending_resubscribes.add(task)
                        task.add_done_callback(pending_resubscribes.discard)
                    else:
                        await tasty_stream.force_reconnect(reason)
                    if universe_action.alert:
                        await publisher.publish(
                            "alerts",
                            {
                                "kind": "feed_silent",
                                "symbol": universe.symbol,
                                "message": silent_universe_alert_message(
                                    universe.symbol,
                                    universe_action.silence_s,
                                    cumdelta_prints=CUMDELTA_PRINTS,
                                ),
                                "ts": dt.datetime.now(dt.UTC).timestamp(),
                            },
                        )

            tasty_silence_tick = _tasty_silence_tick

        def _tasty_status() -> dict[str, object]:
            """Stav větve do /status (#706): spojení, subskripce, pokrytí, čerstvost."""
            counts = tasty_cache.field_counts()
            # KPI stability streamu (#1214): jeden vzorek za minutu z hotových počítadel
            tracked = tasty_cache.symbols_tracked()
            tally = crosscheck.last.tally if crosscheck is not None and crosscheck.last else None
            stream_kpi.observe(
                dt.datetime.now(dt.UTC),
                connected=tasty_stream.connected,
                reconnects=tasty_stream.reconnects,
                rate_limited=tasty_stream.rate_limited,
                heals=tasty_stream.heals,
                errors=tasty_stream.errors,
                last_event_at=tasty_cache.last_event_at,
                rate_limit_active=tasty_stream.rate_limit_active,
                tasty_dead_share=(
                    tally.tasty_only_dead / tally.contracts if tally and tally.contracts else None
                ),
                greeks_share=(counts["greeks"] / tracked) if tracked else None,
            )
            fields: dict[str, object] = {
                "tasty_kpi": stream_kpi.status_fields(),
                "tasty_connected": tasty_stream.connected,
                # Odmítnutí ze serveru (#845) — dřív se tiše zahazovala
                "tasty_stream_errors": tasty_stream.errors,
                "tasty_stream_last_error": tasty_stream.last_error,
                "tasty_reconnects": tasty_stream.reconnects,
                # Rate limit subskripcí (#863): počet odmítnutí serverem
                "tasty_rate_limited": tasty_stream.rate_limited,
                "tasty_heals": tasty_stream.heals,
                "tasty_subscribe_rate": round(tasty_stream.rate_entries_s),
                "tasty_symbols": tasty_cache.symbols_tracked(),
                # Ad-hoc pohledy (#521 C) — UI badge zdroje
                # Vždy, i prázdný seznam: API status slévá jen poslané klíče, takže
                # vynechaný klíč nechal v UI chip „ad-hoc" i po úklidu pohledu (4. 9.)
                "tasty_adhoc": adhoc_viewer.active(),
                # Stínové CumΔ (#615): denní pokrytí tisků stranou (aggressorSide)
                **(
                    {
                        "tasty_dx_shadow": {
                            dx_symbol: dx_shadow.day_stats()
                            for dx_symbol, dx_shadow in sorted(dx_shadows.items())
                        }
                    }
                    if dx_shadows
                    else {}
                ),
                # Rozpad plánu subskripcí per účel (#863) — až po prvním refreshi
                **({"tasty_symbol_breakdown": dict(symbol_breakdown)} if symbol_breakdown else {}),
                # Rozpočet položek DXLink (#982): kolik ze stropu 25 000 se
                # využívá, co se oříznulo a kolikrát server strop nahlásil
                **(
                    {
                        "tasty_budget": {
                            **budget_state,
                            "size_exceeded": tasty_stream.size_exceeded,
                        }
                    }
                    if budget_state
                    else {}
                ),
                "tasty_quotes": counts["quotes"],
                "tasty_greeks": counts["greeks"],
                "tasty_oi": counts["summary"],
                "tasty_trades": counts["trades"],
            }
            if tasty_cache.last_event_at is not None:
                fields["tasty_last_event_ts"] = tasty_cache.last_event_at.isoformat()
            if trades_recorder is not None:
                fields["tasty_trades_recorded"] = trades_recorder.recorded
            if greeks_validator is not None:
                fields.update(greeks_validator.status_fields())
            # CVD podkladu (#829): bez téhle diagnostiky nejde poznat, proč je
            # řada nulová — jestli chybí registrace, printy, nebo agresor
            fields.update(futures_cvd.status_fields())
            fields.update(futures_bars.status_fields())
            if extended_plan:
                # Zdroj per expirace (#616, DoD 3): UI musí poznat tasty expirace
                fields["tasty_extended_expiries"] = {
                    symbol: list(planned) for symbol, planned in sorted(extended_plan.items())
                }
            return fields

        tasty_status_fields = _tasty_status
        # Zapisovatel porovnání je VOLITELNÝ odběratel monitoru (#763): bez něj
        # se řádky vůbec nestaví a `feed_comparison` přestane růst, ale tally
        # pro detektor i oba fallbacky běží dál.
        comparison_repository: FeedComparisonRepository | None = None
        if settings.tasty_comparison_write:
            comparison_repository = FeedComparisonRepository(db)
            await asyncio.to_thread(comparison_repository.ensure_schema)

        def shadow_contracts() -> dict[OptionContractSpec, CachedQuote]:
            """IBKR strana křížové kontroly: kotace všech pipeline + držené kontrakty
            bez jediné kotace jako MRTVÉ (#1153).

            Pipeline založená bez IBKR (degradovaný start) nemá v cache nic —
            do 14. 9. 2026 to křížová kontrola četla jako „sledováno 0 kontraktů,
            na výrok málo" a fallback řetězu se po restartu nikdy nezapnul
            (ES 18:34 UTC: 0 snapshotů, chain_source ibkr). Kontrakt, který
            pipeline drží a IBKR pro něj nic nedodal, je přesně případ „IBKR mlčí".
            """
            merged: dict[OptionContractSpec, CachedQuote] = {}
            for pipeline in pipelines.values():
                merged.update(pipeline.runtime.scheduler.quotes())
                if pipeline.next_runtime is not None:
                    merged.update(pipeline.next_runtime.scheduler.quotes())
            for spec in shadow_contract_specs():
                if spec not in merged:
                    merged[spec] = _DEAD_IBKR_QUOTE
            return merged

        def shadow_contract_specs() -> list[OptionContractSpec]:
            """Kontrakty, které pipeline DRŽÍ — vstup plánu tasty subskripcí (#1153).

            Do 14. 9. 2026 se plán odvozoval z `scheduler.quotes()`, tj. z toho,
            co IBKR už nakótovalo. Pipeline založená během výpadku IBKR měla
            cache prázdnou → 0 chain symbolů v tasty → fallback řetězu neměl
            z čeho brát a ES jel celé odpoledne s 0 snapshoty, ačkoli
            `chain_source` hlásil tasty. Množina kontraktů je vlastnost
            pipeline, ne stavu IBKR feedu.
            """
            specs: list[OptionContractSpec] = []
            for pipeline in pipelines.values():
                specs.extend(pipeline.runtime.contracts)
                if pipeline.next_runtime is not None:
                    specs.extend(pipeline.next_runtime.contracts)
            return specs

        def shadow_oi_snapshot() -> dict[tuple[str, str, float, str], float]:
            """Denní archiv IBKR pro OI porovnání (#664) — klíč (symbol, expiry, strike, right)."""
            today = dt.datetime.now(dt.UTC).date()
            merged_oi: dict[tuple[str, str, float, str], float] = {}
            for pipeline_symbol in list(pipelines):
                # Jen IBKR řádky (#1605): tasty řádky by srovnávaly tasty se sebou
                snapshot = oi_repository.snapshot(pipeline_symbol, today, ibkr_only=True)
                for (expiry, strike, right), oi_value in snapshot.items():
                    merged_oi[(pipeline_symbol, expiry, strike, right)] = oi_value
            return merged_oi

        # Křížová kontrola IBKR × tasty (#517 fáze A): tasty čerstvé při mrtvém
        # IBKR vylučuje „tichý trh" — jediná nejednoznačnost, kterou pasivní
        # vrstva sama neuměla rozhodnout. Nula requestů, nula linek.
        if settings.crosscheck_enabled:
            crosscheck = CrossCheckDetector(
                share_threshold=settings.crosscheck_share_threshold,
                minutes_threshold=settings.crosscheck_minutes,
                cooldown_minutes=settings.crosscheck_cooldown_minutes,
                change_threshold=settings.crosscheck_change_threshold,
                # Text mrtvé zálohy nese dopad na CumΔ jen pod tisky (v6, ADR-0057)
                cumdelta_prints=CUMDELTA_PRINTS,
            )
            probe_spawner = _setup_farm_probe(ib, manager, settings, publisher, pipelines)

            async def _publish_crosscheck(verdict: CrossCheckVerdict) -> None:
                # Mrtvá záloha (#764) má vlastní kanál: nejde o „data jsou
                # špatná" (feed_crosscheck), ale o „záloha není k dispozici"
                await publisher.publish(
                    "alerts",
                    {
                        "kind": "feed_backup_dead" if verdict.backup_dead else "feed_crosscheck",
                        "symbol": "*",
                        "message": verdict.message,
                        "ts": dt.datetime.now(dt.UTC).timestamp(),
                    },
                )
                # Aktivní sonda (#517 fáze B): `ibkr_suspect` říká, že problém
                # je na straně IBKR — sonda rozliší farmu od mrtvých subskripcí
                # a subskripce rovnou cíleně obnoví. Běží mimo tick monitoru,
                # aby snapshot (až 10 s) nezdržel minutové porovnání.
                if probe_spawner is not None and verdict.state == "ibkr_suspect":
                    probe_spawner(verdict.message)

            publish_crosscheck = _publish_crosscheck

        if settings.tasty_chain_fallback and crosscheck is not None:
            chain_fallback = ChainFallback(recover_minutes=settings.tasty_chain_recover_minutes)

            def _chain_quotes(
                specs: Sequence[OptionContractSpec],
            ) -> dict[OptionContractSpec, CachedQuote] | None:
                """Řetěz z tasty, nebo None = ať si runtime vezme IBKR sweep.

                Volá se na hranici snímku (ADR-0025 pravidlo 3); samotné
                rozhodnutí padlo minutu předtím ve `_chain_verdict`, tady se
                už jen skládají hodnoty.
                """
                if chain_fallback is None or chain_fallback.active_source != "tasty":
                    return None
                if not specs:
                    return None
                # Všechny specs jedné pipeline sdílejí symbol; mapa je per produkt
                chain = shadow_chain.get(specs[0].symbol)
                # Spot pipeline (i z tasty fallbacku) pro BS dopočet greeks tam,
                # kde dxFeed Greeks nechodí (deep OTM 0DTE — právě striky zdí)
                owner = pipelines.get(specs[0].symbol)
                spot_value = owner.spot if owner is not None and owner.spot > 0 else None
                return tasty_chain_quotes(
                    specs,
                    chain,
                    tasty_cache,
                    now_utc_ts=dt.datetime.now(dt.UTC).timestamp(),
                    now_monotonic=time.monotonic(),
                    max_age_ms=int(settings.tasty_chain_max_age_s * 1000),
                    # dxFeed je event-on-change: stáří měří živost univerza
                    # řetězu, ne poslední změnu kontraktu (jinak fallback
                    # ztrácel OTM striky) ani celý stream — tikající podklad
                    # by mlčícím opcím dal stáří ~0 s (#1604)
                    stream_alive_ts=universe_alive_ts(specs, chain, tasty_cache),
                    spot=spot_value,
                )

            chain_quotes_lookup = _chain_quotes

            async def _chain_verdict(verdict: CrossCheckVerdict) -> None:
                """Minutový verdikt křížové kontroly → zdroj řetězu pro další snímek."""
                if chain_fallback is None:
                    return
                decision = chain_fallback.observe(verdict)
                if not decision.switched:
                    return
                logger.warning("Fallback řetězu (#614): %s", decision.message)
                await publisher.publish(
                    "alerts",
                    {
                        "kind": "chain_fallback",
                        "symbol": "*",
                        # Dopad na CumΔ a net objem podle mechaniky (v6 tisky, ADR-0057)
                        "message": fallback_alert_message(
                            decision, cumdelta_prints=CUMDELTA_PRINTS
                        ),
                        "ts": dt.datetime.now(dt.UTC).timestamp(),
                    },
                )

            chain_verdict_hook = _chain_verdict
            logger.info(
                "Fallback řetězu z tasty ZAPNUT (#614 fáze 2b) — spouští ho verdikt "
                "křížové kontroly, návrat po %d čistých minutách",
                settings.tasty_chain_recover_minutes,
            )

        # Greeks validátor (#614 finále): měřené prahy, jen hlásí (22. 8.)
        greeks_validator = (
            GreeksValidator(
                share_threshold=settings.greeks_suspect_share,
                minutes_threshold=settings.greeks_suspect_minutes,
            )
            if settings.greeks_validator_enabled
            else None
        )

        async def _publish_greeks_alert(alert: GreeksAlert) -> None:
            await publisher.publish(
                "alerts",
                {
                    "kind": "greeks_suspect",
                    "symbol": alert.symbol,
                    "message": alert.message,
                    "ts": dt.datetime.now(dt.UTC).timestamp(),
                },
            )

        monitor = FeedMonitor(
            comparison_repository,
            tasty_cache,
            shadow_contracts,
            lambda: dict(shadow_chain),
            oi_source=shadow_oi_snapshot,
            detector=crosscheck,
            on_alert=publish_crosscheck,
            on_verdict=chain_verdict_hook,
            greeks_validator=greeks_validator,
            on_greeks_alert=_publish_greeks_alert,
        )

        def _tasty_spot(symbol: str) -> tuple[float | None, bool]:
            """(cena podkladu z tasty, je čerstvá?) — vstup fallbacku (#614).

            Cena je mid z bid/ask front futures. `last` se schválně nebere:
            u futures může být poslední obchod starý minuty, kdežto kotace
            se drží živá, a fallback má nahradit ŽIVÝ spot.
            """
            streamer = shadow_front_future.get(symbol)
            if streamer is None:
                return None, False
            state = tasty_cache.state(streamer)
            if state is None or state.quote.updated_at is None:
                return None, False
            bid, ask = state.quote.bid, state.quote.ask
            if bid is None or ask is None or bid <= 0 or ask <= 0:
                return None, False
            age_s = (dt.datetime.now(dt.UTC) - state.quote.updated_at).total_seconds()
            return (bid + ask) / 2.0, age_s <= settings.tasty_spot_max_age_s

        tasty_spot_lookup = _tasty_spot

        if settings.tasty_oi_fill:

            def _tasty_oi(spec: OptionContractSpec) -> float | None:
                chain = shadow_chain.get(spec.symbol)
                if chain is None:
                    return None
                streamer = chain.streamer_symbol(spec)
                if streamer is None:
                    return None
                state = tasty_cache.state(streamer)
                if state is None:
                    return None
                # Summary je denní agregát — stáří se nehlídá: event chodí při
                # subskripci a při změně, OI se přes den nemění (ADR-0027)
                return state.summary.open_interest

            tasty_oi_lookup = _tasty_oi
            logger.info(
                "tasty OI fill ZAPNUT — díry denního archivu doplní Summary (#664, kus #614)"
            )

        def shadow_target_symbols() -> list[str]:
            """Instrumenty, pro které se drží tasty subskripce.

            Nejen běžící pipelines (#756): bez připojeného IBKR neběží žádná,
            takže by se řetěz ani front future nikdy neodebraly a fallback by
            při startu bez TWS neměl z čeho stavět. Sada = konfigurace +
            watchlist + běžící pipelines (#1153: NQ z watchlistu bez pipeline
            neměl v tasty front future → „nedorazila cena podkladu" a
            degradovaný start nešel — kuře a vejce). Jen futures: symbol mimo
            futures z watchlistu obstará ad-hoc pohled (#2065), jinak by mu tato
            větev odebírala celý řetěz do extended a tisky podkladu.
            """
            targets = {*settings.symbol_list, *desired_symbols, *pipelines}
            return sorted(symbol for symbol in targets if is_futures(symbol))

        def ibkr_expiries_of(symbol: str) -> set[str]:
            """Expirace držené IBKR pipeline (aktivní + next) — vlastnická množina.

            Řetěz čekající na předání v rollu (#1460, varianta C) drží účel chain,
            extended ho proto neplánuje.
            """
            pipeline = pipelines.get(symbol)
            if pipeline is None:
                waiting = pending_handovers(pipelines, roll_handovers).get(symbol)
                return {waiting.expiry} if waiting is not None else set()
            held = {pipeline.runtime.expiry}
            if pipeline.next_runtime is not None:
                held.add(pipeline.next_runtime.expiry)
            return held

        # Rozpad subskripcí per účel (#863): 9 936 symbolů „nad plán" nešlo
        # rozklíčovat — bez rozpadu se nepozná, která složka přerostla
        symbol_breakdown: dict[str, int] = {}
        # Rozpočet položek DXLink (#982) — pro /status a log ořezu
        budget_state: dict[str, object] = {}

        async def shadow_symbols_loop() -> None:
            """Denní obnova chain mapy + průběžné dorovnání subskripce."""
            while not shadow_stop.is_set():
                try:
                    today = dt.datetime.now(dt.UTC).date()
                    # Jedna mapa per produkt; ES i NQ jsou v témže chain endpointu
                    # svých produktů — mapy se drží per symbol pipeline
                    symbols: set[str] = set()
                    purpose: dict[str, set[str]] = {
                        "chain": set(),
                        "extended": set(),
                        "wide": set(),
                        "underlying": set(),
                    }  # noqa: E501
                    for symbol in shadow_target_symbols():
                        chain = await symbol_map.chain(symbol, today)
                        shadow_chain[symbol] = chain
                        # Řetěz D+1 čekající po rollu na novou pipeline drží
                        # TimeAndSale dál (#1460, varianta C): bez toho by ho plán
                        # odhlásil a tisky do předaného trackeru by nechodily
                        waiting = pending_handovers(pipelines, roll_handovers)
                        chain_syms = tracked_symbols(
                            [
                                *shadow_contract_specs(),
                                *(spec for held in waiting.values() for spec in held.contracts),
                            ],
                            chain,
                        )
                        purpose["chain"] |= chain_syms
                        symbols |= chain_syms
                        # Extended expirace (#616 4a): šířka mimo IBKR množinu —
                        # disjunktnost hlídá validate_disjoint (překryv = chyba)
                        if settings.tasty_extended_enabled:
                            planned = plan_extended_expiries(
                                chain,
                                ibkr_expiries_of(symbol),
                                symbol=symbol,
                                # Čas až u volání: IBKR množina se čte teď, po
                                # awaitech chain mapy — hranice settle (#1759)
                                # se musí ptát téhož okamžiku jako roll
                                now=dt.datetime.now(dt.UTC),
                                horizon_days=settings.tasty_extended_horizon_days,
                            )
                            validate_disjoint(planned, ibkr_expiries_of(symbol))
                            extended_plan[symbol] = planned
                            # Pásmo kolem spotu — bez něj ES (49 expirací × plná
                            # šířka) přeteče kapacitu subskripce a server tiše
                            # nedodá NIC (nedělní noc 23. 8.: NQ psalo, ES mlčelo)
                            spot_price, spot_fresh = _tasty_spot(symbol)
                            # Nejbližší expirace širší (#828 A) — masa OTM
                            # putů leží tam, vzdálené se zúží kvůli stropu
                            near = frozenset(sorted(planned)[: settings.tasty_near_band_expiries])
                            extended_syms = extended_streamers(
                                chain,
                                planned,
                                center=spot_price if spot_fresh else None,
                                band_pct=settings.tasty_extended_band_pct,
                                near_band_pct=settings.tasty_near_band_pct,
                                near_expiries=near,
                            )
                            purpose["extended"] |= extended_syms
                            symbols |= extended_syms
                        # Aktivní expirace mimo IBKR obálku (#828): bez téhle
                        # subskripce se široký OI archiv nemá kde projevit —
                        # Summary chodí jen pro subskribované symboly a
                        # extended plán aktivní expiraci z definice nemá
                        pipe = pipelines.get(symbol)
                        if settings.tasty_wide_oi and pipe is not None and chain is not None:
                            spot_price, spot_fresh = _tasty_spot(symbol)
                            wide_syms = wide_streamers(
                                chain,
                                pipe.runtime.expiry,
                                pipe.runtime.contracts,
                                center=spot_price if spot_fresh else None,
                                band_pct=settings.tasty_near_band_pct,
                            )
                            purpose["wide"] |= wide_syms
                            symbols |= wide_syms
                        # Trasy trade větve (ADR-0057 bod 6) = aktivní
                        # i sekundární řetěz pipeline: streamer symbol → spec.
                        # Živé CumΔ je čte v `_tasty_event`; stín (#615 měření,
                        # vstup replaye — bod 7) jen aktivní část. Trasy se
                        # obnovují jen s neprázdnou aktivní částí, jako dřív.
                        if pipe is not None:
                            active_specs = list(pipe.runtime.contracts)
                            routes = build_routes(pipe, chain.streamer_symbol)
                            universe = routes.active
                            if universe:
                                trade_routes[symbol] = routes
                            if universe and settings.tasty_dx_cumdelta:
                                dx_shadow = dx_shadows.get(symbol)
                                if dx_shadow is None:
                                    dx_shadow = DxCumDeltaShadow(
                                        multiplier=float(active_specs[0].multiplier or 1.0)
                                    )
                                    dx_shadows[symbol] = dx_shadow
                                dx_shadow.set_universe(universe)
                                spot_price, spot_fresh = _tasty_spot(symbol)
                                dx_shadow.set_spot(spot_price if spot_fresh else None)
                        # Podklad (#614): bez něj by při výpadku IBKR zamrzl
                        # cenový graf, i kdyby řetěz z tasty tekl dál. Roll
                        # vyhodnotí tasty vlastním pravidlem v okamžiku rollu
                        # IBKR pipeline (#1991, směr c)
                        front = await symbol_map.front_future(
                            symbol,
                            epoch=front_epoch(pipe.generation if pipe is not None else None, today),
                        )
                        if front and pipe is not None:
                            _warn_front_mismatch(
                                symbol,
                                pipe.front_expiry,
                                symbol_map.front_expiry(symbol),
                                front_mismatches,
                            )
                        if front:
                            shadow_front_future[symbol] = front
                            if symbol not in candle_backfilled:
                                candle_backfilled.add(symbol)
                                asyncio.create_task(_candle_gap_backfill(symbol, front))
                            symbols.add(front)
                            purpose["underlying"].add(front)
                            # CVD podkladu (#829) — registrace zároveň ošetří
                            # roll kontraktu (starý streamer se odpojí)
                            futures_cvd.register(symbol, front)
                            futures_bars.register(symbol, front)
                    if trades_recorder is not None:
                        # Jen chain symboly — podklad záměrně ne (viz recorder):
                        # jeho printy jsou miliony/den a CumΔ podkladu nese IBKR
                        trades_recorder.set_mapping(
                            {
                                streamer: sym
                                for sym, chain in shadow_chain.items()
                                for streamer in chain.by_contract.values()
                            }
                        )
                    if symbols:
                        # Podklady první (#845): při rate limitu server část
                        # dávek odmítne a podklad nese cenu i CVD — o strike
                        # v křídle navíc nejde
                        tasty_stream.set_priority(frozenset(shadow_front_future.values()))
                        adhoc_syms = adhoc_viewer.streamers()
                        symbols |= adhoc_syms
                        purpose.setdefault("adhoc", set()).update(adhoc_syms)
                        # Snímek řetězu QQQ pro plán (#1740): mimo snímek prázdné
                        plan_syms = plan_chain_snapshotter.streamers()
                        symbols |= plan_syms
                        purpose.setdefault(PLAN_CHAIN_PURPOSE, set()).update(plan_syms)
                        # Kontrakty plánu a podklad QQQ do close (#1747): mimo okno prázdné
                        quote_syms = plan_quote_recorder.streamers()
                        symbols |= quote_syms
                        purpose.setdefault(PLAN_QUOTES_PURPOSE, set()).update(quote_syms)
                        symbol_breakdown.clear()
                        symbol_breakdown.update(
                            {name: len(values) for name, values in purpose.items()}
                        )
                        symbol_breakdown["total"] = len(symbols)
                        # Rozpočet položek (#982): strop serveru je 25 000
                        # symbol × event. Každý účel odebírá jen eventy, které
                        # čte, a případný ořez bere zezadu — wide a extended
                        # seřazené od nejbližší expirace a striku ke spotu,
                        # napříč produkty podle vzdálenosti v % ceny
                        ordered = {name: sorted(values) for name, values in purpose.items()}
                        for name in ("wide", "extended"):
                            if not purpose.get(name):
                                continue
                            groups: list[DistanceGroup] = []
                            claimed: set[str] = set()
                            for target_symbol in shadow_target_symbols():
                                target_chain = shadow_chain.get(target_symbol)
                                if target_chain is None:
                                    continue
                                own = purpose[name] & set(target_chain.by_contract.values())
                                claimed |= own
                                center, fresh = _tasty_spot(target_symbol)
                                groups.append((own, target_chain, center if fresh else None))
                            leftover = purpose[name] - claimed
                            if leftover:
                                groups.append((leftover, None, None))
                            ordered[name] = order_by_distance(groups)
                        plan = plan_subscriptions(
                            ordered,
                            max_entries=settings.tasty_max_entries,
                            adhoc_reserve=settings.tasty_adhoc_reserve_entries,
                        )
                        budget_state.clear()
                        budget_state.update(
                            {
                                "entries": plan.entries,
                                "max_entries": settings.tasty_max_entries,
                                "adhoc_reserve": settings.tasty_adhoc_reserve_entries,
                                "subscribed_symbols": len(plan.subscriptions),
                                "trimmed": dict(plan.trimmed),
                            }
                        )
                        if plan.trimmed:
                            logger.warning(
                                "DXLink rozpočet: %d/%d položek, ořez %s symbolů (#982)",
                                plan.entries,
                                settings.tasty_max_entries,
                                dict(plan.trimmed),
                            )
                        if plan.over_hard_cap:
                            logger.error(
                                "DXLink rozpočet: neořezatelné účely přesahují strop o %d "
                                "položek — server část odmítne (#982)",
                                plan.over_hard_cap,
                            )
                        await tasty_stream.set_subscriptions(plan.subscriptions)
                except Exception:
                    logger.exception("Shadow symbols refresh selhal — zkusí se za minutu")
                await wait_for_plan_tick(shadow_stop, plan_wakeup, SHADOW_REFRESH_S)

        async def orphan_spot_loop() -> None:
            """Cena z tasty pro instrumenty BEZ běžící pipeline (#756).

            Spot fallback z #614 žije uvnitř pipeline, takže dokud IBKR
            nepřipojí, nemá kdo cenu publikovat — a uživatel vidí prázdný graf,
            i když tasty data teče. Tahle smyčka díru zaplní a jakmile pipeline
            naskočí, sama pro daný symbol umlkne: dva zdroje na jeden kanál by
            v grafu vypadaly jako skákající cena.
            """
            while not shadow_stop.is_set():
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(shadow_stop.wait(), timeout=SPOT_FALLBACK_POLL_S)
                if shadow_stop.is_set():
                    return
                try:
                    for symbol in shadow_target_symbols():
                        if symbol in pipelines:
                            continue  # publikuje pipeline, sem nepatří
                        price, fresh = _tasty_spot(symbol)
                        if price is None or not fresh:
                            continue
                        await publisher.publish(
                            f"spot.{symbol}",
                            {
                                "ts": dt.datetime.now(dt.UTC).isoformat(),
                                "price": price,
                                "source": "tasty",
                            },
                        )
                except Exception:
                    logger.exception("Spot bez pipeline selhal — příští cyklus jede dál")

        def summary_oi(streamer: str) -> float | None:
            """OI ze Summary tasty cache; None = kontrakt v cache není."""
            state = tasty_cache.state(streamer)
            return state.summary.open_interest if state is not None else None

        async def wide_oi_once() -> int:
            """Široký OI z tasty Summary (#828) → počet zapsaných/obnovených řádků.

            Běží v kadenci extended smyčky; jádro je `wide_oi_pass` (#1605):
            pokryté jsou jen striky s IBKR řádkem dne (dotaz na archiv, takže
            se znalost obálky nemusí protahovat přes engine), tasty řádky se
            během dne obnovují (tasty nese publikaci CME ~01:45–02:30 UTC, #1626) a zapisuje se jen
            změněná hodnota. IBKR řádek tasty nepřepíše (stráž v SQL), kromě
            předpublikačního po první IBKR obnově po publikaci (#1610 a).
            """
            if not settings.tasty_wide_oi:
                return 0
            now = dt.datetime.now(dt.UTC)
            written = 0
            for symbol, chain in list(shadow_chain.items()):
                pipe = pipelines.get(symbol)
                if pipe is None or not pipe.runtime.contracts:
                    continue  # bez běžící pipeline není podle čeho poznat obálku
                count = await wide_oi_pass(
                    oi_repository,
                    chain,
                    symbol=symbol,
                    expiry=pipe.runtime.expiry,
                    sample=pipe.runtime.contracts[0],
                    oi_lookup=summary_oi,
                    now=now,
                    publication_utc=settings.oi_publication_utc,
                )
                written += count
                # Forward GEX po obnově křídel po finalitě (#1607); dřív až s rollem
                await pipe.refresh_forward_after_tasty(count, now)
            return written

        async def extended_snapshot_loop() -> None:
            """Minutová konsolidace extended expirací (#616 4a).

            Řádky vznikají jen z čerstvých tasty kotací — zavřený trh přirozeně
            nezapisuje nic. Spot bere z tasty front future (nezávislé na IBKR,
            takže extended šířka žije i při výpadku — duch ADR-0025 dodatku).

            Snímek vzniká na hranici minuty podle nástěnných hodin a štítkem je
            ta hranice (`plan_dx_flush`, #1734). Perioda 60 s po práci driftovala:
            co 5–54 min štítek minutu přeskočil a snímek té minuty už nevznikl.
            Probuzení o minutu a víc pozdě dá štítek minuty probuzení
            (`snapshot_minute`): kotace z N+X nesmí nést štítek N.
            """
            last_idle_log = 0.0
            last_minute: dt.datetime | None = None

            def log_skipped(first: dt.datetime, count: int) -> None:
                """Minuty bez snímku; v zavřeném trhu nic nechybí, jen INFO."""
                last = first + dt.timedelta(minutes=count - 1)
                closed = all(
                    is_market_closed(first + dt.timedelta(minutes=i)) for i in range(count)
                )
                logger.log(
                    logging.INFO if closed else logging.WARNING,
                    "Extended: %d min bez snímku (%s až %s) — smyčka nestihla hranici minuty",
                    count,
                    first.isoformat(),
                    last.isoformat(),
                )

            while not shadow_stop.is_set():
                plan = plan_dx_flush(dt.datetime.now(dt.UTC), last_minute)
                if plan.skipped:
                    log_skipped(plan.minute - dt.timedelta(minutes=plan.skipped), plan.skipped)
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(shadow_stop.wait(), timeout=plan.wait_s)
                if shadow_stop.is_set():
                    return
                try:
                    now_utc = dt.datetime.now(dt.UTC)
                    ts_min, late = snapshot_minute(plan.minute, now_utc)
                    if late:
                        log_skipped(plan.minute, late)
                    last_minute = ts_min
                    minute_of_day = ts_min.hour * 60 + ts_min.minute
                    written = 0
                    gates: dict[str, str] = {}
                    # Široký OI (#828) — nezávislé na extended plánu, drží
                    # se jen chain mapy; chyba tu nesmí vzít extended snímky
                    try:
                        wide_written = await wide_oi_once()
                        if wide_written:
                            logger.info(
                                "Široký OI z tasty (#828): %d řádků zapsáno/obnoveno "
                                "(jen změněné hodnoty, mimo IBKR řádky dne)",
                                wide_written,
                            )
                    except Exception:
                        logger.exception("Široký OI selhal — extended snímky jedou dál")
                    for symbol, planned in list(extended_plan.items()):
                        chain = shadow_chain.get(symbol)
                        if chain is None or not planned:
                            gates[symbol] = "bez plánu/chainu"
                            continue
                        spot, fresh = _tasty_spot(symbol)
                        if spot is None or not fresh:
                            gates[symbol] = f"spot={spot!r} fresh={fresh}"
                            continue
                        for expiry in planned:
                            if not cadence_due(
                                expiry,
                                today=ts_min.date(),
                                minute_of_day=minute_of_day,
                                near_days=settings.tasty_extended_near_days,
                                far_interval_min=settings.tasty_extended_far_interval_min,
                            ):
                                continue
                            rows, oi_missing = build_snapshot_rows(
                                chain,
                                expiry,
                                tasty_cache,
                                ts_min=ts_min,
                                spot=spot,
                                now_utc=now_utc,
                                max_age_s=float(MAX_AGE_MS) / 1000.0,
                            )
                            if not rows:
                                continue
                            day = ts_min.date()
                            await asyncio.to_thread(writer.write_minute, symbol, expiry, day, rows)
                            written += len(rows)
                            if oi_missing:
                                await asyncio.to_thread(
                                    writer.write_oi_missing, symbol, expiry, day, oi_missing
                                )
                    # Ticho ≠ úspěch (#616 4a smoke): první noc se nezapsalo nic
                    # a nebylo z čeho poznat proč — brány se proto hlásí. Zapsané
                    # minuty se nelogují (60×/h by byl spam), jen přechody a ticho.
                    if written == 0 and time.monotonic() - last_idle_log > 600:
                        last_idle_log = time.monotonic()
                        logger.info(
                            "Extended: tuto minutu 0 řádků — brány: %s (plán %s)",
                            gates or "prošly, ale build vrátil prázdno",
                            {s: len(p) for s, p in extended_plan.items()},
                        )
                    elif written and last_idle_log:
                        last_idle_log = 0.0
                        logger.info("Extended: zápis obnoven (%d řádků tuto minutu)", written)
                except Exception:
                    logger.exception("Extended snapshoty selhaly — příští minuta jede dál")

        async def trades_flush_loop() -> None:
            """Minutový flush recorderu (#795) do trades/{sym}/{den}.parquet.

            Poslední drain proběhne i po signálu stop — rozdělaná minuta by se
            jinak ztratila. Parquet zápis je blokující, proto to_thread.
            """
            assert trades_recorder is not None
            while True:
                stopped = shadow_stop.is_set()
                if not stopped:
                    with contextlib.suppress(TimeoutError):
                        await asyncio.wait_for(shadow_stop.wait(), timeout=60.0)
                        stopped = True
                try:
                    for (root, day), rows in trades_recorder.drain().items():
                        await asyncio.to_thread(writer.write_tasty_trades, root, day, rows)
                except Exception:
                    logger.exception("Flush opčních tradů selhal — příští minuta jede dál")
                if stopped:
                    return

        async def dx_cum_flush_loop() -> None:
            """Minutová uzávěrka stínového CumΔ (#615) do derived/cumdelta_dx.

            Spot se obnovuje každou minutu (zóny sledují ATM); roll seance
            resetuje kumulativy stejně jako živé CumΔ. Poslední uzávěrka
            proběhne i po stopu, ať se rozdělaná minuta neztratí.

            Pod tisky (v6, #1586) se uzavírá na hranici minuty podle nástěnných
            hodin a štítkem je cílová hranice (`plan_dx_flush`, „stav k N“).
            Pod v5 zůstává perioda 60 s po práci a štítek z času po čekání:
            stín je vstup replaye (ADR-0057 bod 7), konvence se mění až s bumpem.
            """
            aligned = LIVE_SOURCE == SOURCE_AGGRESSOR
            last_minute: dt.datetime | None = None
            while True:
                stopped = shadow_stop.is_set()
                plan = plan_dx_flush(dt.datetime.now(dt.UTC), last_minute) if aligned else None
                if plan is not None and plan.skipped:
                    logger.warning(
                        "Stín CumΔ: %d min bez řádku (%s až %s) — uzávěrka nestihla hranici"
                        " minuty; tok nesou sousední řádky",
                        plan.skipped,
                        (plan.minute - dt.timedelta(minutes=plan.skipped)).isoformat(),
                        (plan.minute - dt.timedelta(minutes=1)).isoformat(),
                    )
                if not stopped:
                    with contextlib.suppress(TimeoutError):
                        await asyncio.wait_for(
                            shadow_stop.wait(), timeout=60.0 if plan is None else plan.wait_s
                        )
                        stopped = True
                try:
                    now = dt.datetime.now(dt.UTC)
                    minute = now.replace(second=0, microsecond=0) if plan is None else plan.minute
                    last_minute = minute
                    # Hranice seance leží na celé minutě, takže pod v5 je to totéž
                    # jako seance `now`; pod v6 rozhoduje štítek, ne zpoždění probuzení
                    session = trading_session_date(minute)
                    for dx_symbol, dx_shadow in list(dx_shadows.items()):
                        spot_price, spot_fresh = _tasty_spot(dx_symbol)
                        dx_shadow.set_spot(spot_price if spot_fresh else None)
                        if dx_shadow.roll_session(session):
                            # Navázání po restartu uprostřed seance (#1070): partice
                            # stínu je per seance, takže její poslední řádek je
                            # přesně stav, ve kterém předchozí běh skončil
                            seed = await asyncio.to_thread(writer.dx_flow_seed, dx_symbol, session)
                            if seed is not None and (aligned or seed.ts_min < minute):
                                dx_shadow.seed(seed)
                                logger.info(
                                    "Stín CumΔ %s navázán z partice %s (cum_ring %.0f, %d tradů)"
                                    " — restart uprostřed seance",
                                    dx_symbol,
                                    seed.ts_min.isoformat(),
                                    seed.cum_ring,
                                    seed.trades,
                                )
                                if seed.ts_min >= minute:
                                    # Jen v6: restart v téže minutě, ve které stop zapsal
                                    # řádek N s obsahem [N−1, stop). Uzávěrka N by ho
                                    # upsertem přepsala jen novou částí minuty, proto
                                    # minuta pokračuje do příští hranice (#1586)
                                    continue
                        row = dx_shadow.close_minute(minute)
                        await asyncio.to_thread(writer.write_dx_flow, dx_symbol, session, [row])
                except Exception:
                    logger.exception("Uzávěrka stínového CumΔ selhala — příští minuta jede dál")
                if stopped:
                    return

        async def adhoc_loop() -> None:
            """Ad-hoc pohledy (#521 C): refresh à 30 s, spot vzorky à 5 s,
            minutová uzávěrka snapshotů + kotačních barů."""
            last_refresh = 0.0
            last_minute: dt.datetime | None = None
            while not shadow_stop.is_set():
                # Probuzení NOTIFY z API (#206): pohled vzniká do sekundy místo
                # až na dalším 30s pollu; bez notifikace tick à 5 s jako dřív
                woke = await adhoc_listener.wait(5.0)
                if shadow_stop.is_set():
                    return
                try:
                    now = dt.datetime.now(dt.UTC)
                    if woke or time.monotonic() - last_refresh > 30.0:
                        last_refresh = time.monotonic()
                        await adhoc_viewer.refresh(now)
                    adhoc_viewer.sample_spot()
                    # První snapshot hned po prvních kotacích (#206), ne až na minutě
                    await adhoc_viewer.write_first_snapshot(now)
                    minute = now.replace(second=0, microsecond=0)
                    if last_minute is not None and minute > last_minute and adhoc_viewer.active():
                        await adhoc_viewer.write_minute(last_minute, now)
                    last_minute = minute
                except Exception:
                    logger.exception("Ad-hoc smyčka selhala — další tik jede dál")

        async def plan_chain_loop() -> None:
            """Snímky řetězu QQQ 0DTE + 1DTE pro plán opce v 9:15 a 9:31 ET (ADR-0062 K4 C).

            9:15 ET pro vznik plánu se scénářem (#1768), 9:31 ET pro přecenění (#1740). Víkend
            a svátek NYSE snímky nemají. Neúplný snímek hlásí WARNING jen při otevřeném trhu
            (AGENTS.md). Plán z výsledků sestaví F2b #1742 a F2c #1769. Zmeškaný snímek se
            nedohání; mezeru dne nahlásí hned při startu.
            """
            started = dt.datetime.now(dt.UTC)
            missed = missed_slots(started)
            if missed is not None:
                missed_day, missed_list = missed
                logger.log(
                    missing_data_level(started),
                    "Snímek řetězu QQQ pro plán (#1768): seance %s v tomto běhu bez snímku %s ET"
                    " — engine startoval po hranici, snímek se nedohání",
                    missed_day,
                    " a ".join(slot.label for slot in missed_list),
                )
            while not shadow_stop.is_set():
                now = dt.datetime.now(dt.UTC)
                session, slot, start = next_snapshot(now)
                logger.info(
                    "Snímek řetězu QQQ pro plán (#1768): příští %s ET seance %s, náběh %s",
                    slot.label,
                    session,
                    start.isoformat(),
                )
                # Po krocích podle hodin na zdi, ne jedním časovačem přes víkend (#2015)
                await wait_until(shadow_stop, start)
                if shadow_stop.is_set():
                    return
                try:
                    snapshot = await plan_chain_snapshotter.run(session, slot)
                    if snapshot is not None:
                        level = (
                            logging.INFO
                            if snapshot.complete
                            else missing_data_level(dt.datetime.now(dt.UTC))
                        )
                        logger.log(level, "%s", snapshot.describe())
                        # 9:15 ET vznik plánu opce QQQ (#1742), 9:31 ET přecenění v úloze (#1769)
                        option_plan_maker.on_snapshot(snapshot)
                except Exception:
                    logger.exception(
                        "Snímek řetězu QQQ %s ET pro plán (#1768) selhal — příští snímek",
                        slot.label,
                    )
                # Hranice musí být za námi, ať výběr příštího snímku vezme další snímek
                await wait_until(
                    shadow_stop, snapshot_boundary(session, slot) + dt.timedelta(seconds=1)
                )

        shadow_tasks = [
            asyncio.create_task(tasty_stream.run(shadow_stop)),
            asyncio.create_task(adhoc_loop()),
            asyncio.create_task(plan_chain_loop()),
            # Kotace kontraktů plánu opce QQQ a bary podkladu do close (#1747)
            asyncio.create_task(plan_quote_recorder.run(shadow_stop)),
            asyncio.create_task(monitor.run(shadow_stop)),
            asyncio.create_task(shadow_symbols_loop()),
            asyncio.create_task(orphan_spot_loop()),
        ]
        if trades_recorder is not None:
            shadow_tasks.append(asyncio.create_task(trades_flush_loop()))
            logger.info("Záznam opčních TimeAndSale printů ZAPNUT (#795) → data/trades/")
        if settings.tasty_dx_cumdelta:
            shadow_tasks.append(asyncio.create_task(dx_cum_flush_loop()))
            logger.info(
                "Stínové CumΔ z TimeAndSale ZAPNUTO (#615 fáze 3, shadow) → "
                "derived/cumdelta_dx/ — samostatná řada, živé CumΔ jde ze zdroje %s",
                LIVE_SOURCE,
            )
        if settings.tasty_extended_enabled:
            shadow_tasks.append(asyncio.create_task(extended_snapshot_loop()))
            logger.info(
                "Extended expirace ZAPNUTY (#616 4a): horizont %d dnů, kadence 1 min/≤%d dnů "
                "jinak %d min — snapshoty s BS greeks z tasty kotací",
                settings.tasty_extended_horizon_days,
                settings.tasty_extended_near_days,
                settings.tasty_extended_far_interval_min,
            )
        # Reference na tasks se drží (RUF006) — GC by je jinak uklidil před doběhem
        logger.info(
            "tastytrade větev ZAPNUTA (%d úloh); porovnání do feed_comparison: %s (#763)",
            len(shadow_tasks),
            "zapisuje se" if comparison_repository is not None else "VYPNUTO",
        )
    elif settings.tasty_enabled:
        logger.warning(
            "tastytrade větev je zapnutá, ale chybí tajemství v env "
            "(GEXLENS_TASTY_CLIENT_SECRET, _REFRESH_TOKEN) — nespouští se, "
            "takže při výpadku IBKR nebude fallback (#614)"
        )
    # Symboly po selhaném setupu: cooldown v cyklech do dalšího pokusu
    setup_cooldown = SetupCooldown()
    # Hlídka paměti (#1105): RSS každých 10 min do logu, do /status vždy;
    # tracemalloc jen s GEXLENS_MEMORY_TRACE=1 (drahé, na dobu hledání viníka)
    memory_watch = MemoryWatch.from_env("engine", logger)
    # Alerty kalendáře expirací (#1189): roll, OPEX týden, SOQ — jednou za událost
    calendar_alerts = ExpiryCalendarAlerts()

    async def release_cooldown_after_reconnect() -> None:
        """Po reconnectu se setup zkusí hned (#455).

        Selhání ze staré, rozpadlé relace o novém spojení nic neříká; bez
        uvolnění by pipeline naskočila až po SETUP_RETRY_CYCLES minutách.
        """
        released = setup_cooldown.clear()
        if released:
            logger.info("Reconnect ruší cooldown setupu: %s", ", ".join(released))

    manager.on_resubscribe(release_cooldown_after_reconnect)

    # Po záměrném odpojení IBKR čekají pipeline na spojení, ne na cache (#1884)
    reconnect_grace = ReconnectGrace()
    # Probuzení smyčky při vypršení odkladu (jen jedno, ruší ho návrat spojení)
    grace_expiry: list[asyncio.TimerHandle] = []

    def reconnect_ibkr(reason: str) -> None:
        """Záměrné přepojení IBKR (#950, #446); s živým API pipeline počkají na spojení (#1884).

        `force_reconnect` přepne stav na RECONNECTING hned. Holé `ib.disconnect()`
        pozná supervisor až heartbeatem (≤ 30 s) a stráž startu by do té doby
        viděla CONNECTED. Bylo-li API dole už předtím (Gateway vyhozená mobilem),
        není na co čekat a platí degradovaný start (#1153).
        """
        if not manager.force_reconnect(reason):
            return
        reconnect_grace.disconnected(time.monotonic())
        for handle in grace_expiry:
            handle.cancel()
        # Vypršení smyčku probudí, jinak by degradovaný start čekal až na další minutu
        grace_expiry[:] = [
            asyncio.get_running_loop().call_later(RECONNECT_GRACE_S, watchlist_listener.trigger)
        ]
        logger.info(
            "Pipeline IBKR počkají na spojení nejvýš %.0f s, pak degradovaný start (#1884)",
            RECONNECT_GRACE_S,
        )

    def end_reconnect_grace(event: StatusEvent) -> None:
        """Spojení po záměrném odpojení je zpět: smyčku probudit, ať pipeline vzniknou hned.

        Bez probuzení by se založily až v další minutě, stav CONNECTED přichází
        až po obnově subskripcí (`ConnectionManager._try_connect`).
        """
        if event.state is not ConnectionState.CONNECTED:
            return
        if reconnect_grace.connected(time.monotonic()):
            for handle in grace_expiry:
                handle.cancel()
            grace_expiry.clear()
            logger.info("IBKR po záměrném odpojení zase připojeno — pipeline startují (#1884)")
            watchlist_listener.trigger()

    manager.on_status(end_reconnect_grace)
    desired = merge_symbols(settings.symbol_list, await read_watchlist(watchlist_reader))
    desired_symbols[:] = desired
    cycle = 0
    force_watchlist = False
    # Symboly mimo futures z watchlistu, které obstará tasty (#2065): změna se loguje
    tasty_watch: list[str] = []
    # Výchozí stav razítek přepojení (#950). Načíst PŘED smyčkou: jinak nejde
    # odlišit razítko z doby před restartem (vyřízené) od nového požadavku
    # a první požadavek po každém startu se ztratí.
    reconnect_seen: dict[str, object] = {}
    seed_reconnects(
        await asyncio.to_thread(
            watchlist_reader.settings_map,
            [f"reconnect_request_{target}" for target in RECONNECT_TARGETS],
        ),
        reconnect_seen,
    )
    last_full_minute: dt.datetime | None = None
    # Symboly, jejichž pipeline běžely v posledním plném běhu (minuta `last_full_minute`)
    full_run_symbols: set[str] = set()
    # Minuta, na jejíž start smyčka čeká (#1713); po startu a NOTIFY probuzení není
    planned_minute: dt.datetime | None = None

    # Symbol → remediační pokus BS fallbacku, o jehož čekání na konec RTH už
    # log ví (#1315) — WARNING jednou na pokus, ne každou minutu RTH
    bs_wait_logged: dict[str, int] = {}

    # Lag smyčky po celý běh (#1786): do logu jde nejhorší přesah od minulé plné
    # iterace, když dosáhne LOOP_LAG_LOG_S
    loop_lag = LoopLagProbe()
    loop_lag_task = asyncio.create_task(loop_lag.run(), name="loop-lag")

    async def flush_recorders() -> None:
        """Poslední drain recorderů s vlastní periodou (tisky tasty, stín CumΔ) při stopu."""
        loop_lag_task.cancel()
        shadow_stop.set()
        if shadow_tasks:
            await asyncio.gather(*shadow_tasks, return_exceptions=True)

    # SIGTERM (`docker stop`, nasazení, #1849) jen nastaví událost a probudí čekání na konci
    # iterace; zastaví se na začátku další minuty touž cestou jako přechod do prohlížení.
    # Do této chvíle (start, discovery) a v prohlížení platí výchozí SIGTERM: proces skončí
    # hned. Funguje jen díky `init: true` v compose, jinak by Python jako PID 1 výchozí
    # SIGTERM ignoroval a čekal na SIGKILL
    stop_requested = asyncio.Event()
    if not install_stop_signal(
        asyncio.get_running_loop(), stop_requested, watchlist_listener.trigger
    ):
        logger.warning("Smyčka událostí neobsluhuje SIGTERM (Windows): řádné zastavení chybí")

    while True:
        # SIGTERM a role na začátku minuty (#1847, #1849): předchozí minuta je tu už celá
        # zapsaná; při zastavení se proces ukončí nebo nahradí novým v prohlížení
        await stop_point(role_gate, stop_requested, flush=flush_recorders, disconnect=ib.disconnect)
        # Štítek z okna minuty podle nástěnných hodin (#1713), ne floor(start):
        # start klouzal o přetažení kol a přetečení hranice ztratilo minutu
        now = cycle_minute(dt.datetime.now(dt.UTC), planned_minute)

        # Watchlist se čte každý k-tý cyklus (uživatel přidal/odebral ticker v UI)
        # nebo hned po NOTIFY probuzení (#207)
        if should_poll_settings(
            cycle,
            force_watchlist,
            settings.watchlist_poll_cycles,
            manager.state is ConnectionState.CONNECTED,
        ):
            force_watchlist = False
            desired = merge_symbols(settings.symbol_list, await read_watchlist(watchlist_reader))
            desired_symbols[:] = desired
            # Nastavení laditelná za běhu ze Settings UI (#438) — jedním dotazem.
            # Do #438 se četl jen rozsah strikes; retence, disk limit, velikost
            # dávky a hot zóna se uložily, ale engine je nikdy nepřečetl.
            keys = (
                [spec.key for spec in RUNTIME_SETTINGS]
                + [spec.key for spec in CONNECTION_SETTINGS]
                + [
                    "subscription_alert_enabled",
                    "ibkr_host",
                    "reconnect_request_ibkr",
                    "reconnect_request_tasty",
                ]
            )
            stored = await asyncio.to_thread(watchlist_reader.settings_map, keys)
            # Adresa IBKR ze souboru stroje přebíjí PG (#1847); soubor se čte při každém
            # pollu, takže změnu z API (F16) engine převezme stejně jako změnu v Settings
            try:
                machine_settings = read_machine_settings(settings.data_dir)
            except InstanceError as exc:
                logger.error("Nastavení stroje nejde přečíst, platí poslední přečtené: %s", exc)
            stored = overlay_machine_settings(stored, machine_settings)
            subscription_alerts["enabled"] = stored.get("subscription_alert_enabled") is not False
            range_points = settings.strike_range_points
            restart_pipelines = apply_runtime_settings(settings, stored)
            if settings.strike_range_points != range_points:
                fresh_band_symbols |= set(pipelines)
            # Nová verze prahů šablon (#794 fáze 2): API po zápisu pošle NOTIFY
            # na týž kanál, takže se přepne do sekund; jinak v k-tém cyklu
            if setup_params_repository is not None:
                latest_version = await asyncio.to_thread(setup_params_repository.latest_version)
                current_version = setup_params_current[1] if setup_params_current else None
                if latest_version is not None and latest_version != current_version:
                    stored_params = await asyncio.to_thread(setup_params_repository.latest)
                    if stored_params is not None:
                        setup_params_current = (stored_params.params, stored_params.version)
                        _apply_setup_params(
                            list(pipelines.values()), stored_params.params, stored_params.version
                        )
                        logger.info(
                            "Parametry setupů přepnuty na verzi %d (%s: %s)",
                            stored_params.version,
                            stored_params.created_by,
                            stored_params.note,
                        )
            # Změna spojení (#446): odpojením se supervisor ConnectionManageru
            # sám připojí znovu — už s novým hostem/portem/clientId. Pipeline
            # se musí postavit znovu, subskripce patřily starému spojení.
            if apply_connection_settings(settings, stored):
                if cycle == 0:
                    # Hodnota uložená ze Settings UI vyhrává nad `.env` — záměr
                    # #446, ale uživatel, který právě přepsal `.env` a znovu
                    # vytvořil kontejner, to jinak nepozná (#992: engine se
                    # připojil na 4001 a o sekundu později skočil zpět na 7496)
                    logger.warning(
                        "Nastavení připojení ze Settings UI (DB) přebíjí .env — "
                        "engine jde na %s:%d (clientId %d); chceš-li hodnotu "
                        "z .env, změň ji i v Settings",
                        settings.ibkr_host,
                        settings.ibkr_port,
                        settings.ibkr_client_id,
                    )
                logger.info(
                    "Změna připojení k IBKR — přepojuji na %s:%d",
                    settings.ibkr_host,
                    settings.ibkr_port,
                )
                reconnect_ibkr("změna připojení ze Settings (#446)")
                restart_pipelines = True
                # Cooldown patřil starému spojení — na novém portu/hostu se
                # musí zkusit hned, jinak uživatel opraví Settings a graf
                # zůstane prázdný celý cooldown (#455)
                setup_cooldown.clear()
            # Ruční přepojení z UI (#950) — rozhodnutí je čistá funkce, ať jde
            # otestovat mimo tuhle smyčku
            for target in pending_reconnects(stored, reconnect_seen):
                logger.info("Ruční přepojení %s z UI (#950)", target.upper())
                if target == "ibkr":
                    # Odpojením se supervisor sám připojí znovu, stejně jako
                    # u změny hostu/portu výš; subskripce patřily starému spojení
                    reconnect_ibkr("ruční přepojení z UI (#950)")
                    restart_pipelines = True
                    setup_cooldown.clear()
                else:
                    await tasty_stream.force_reconnect("ruční požadavek z UI")

            if restart_pipelines:
                for symbol in list(pipelines):
                    pipelines.pop(symbol).stop()

        setup_cooldown.tick()
        eligible = [symbol for symbol in desired if not setup_cooldown.blocked(symbol)]

        plan = plan_instruments(pipelines.keys(), eligible, settings.max_instruments)
        if plan.tasty != tasty_watch:
            tasty_watch = plan.tasty
            # Pohled založí ad-hoc smyčka hned, ne až na svém třicetisekundovém pollu
            adhoc_listener.trigger()
            if tasty_watch and tasty_session is None:
                logger.warning(
                    "Symboly mimo futures %s ve watchlistu obstarává jen tasty, ta neběží"
                    " — zůstanou bez dat (#2065)",
                    ",".join(tasty_watch),
                )
            elif tasty_watch:
                logger.info(
                    "Symboly mimo futures %s ve watchlistu: tasty ad-hoc pohled,"
                    " IBKR pipeline se nezakládá (#2065)",
                    ",".join(tasty_watch),
                )
        for symbol in plan.stop:
            logger.info("Zastavuji pipeline %s (odebráno z watchlistu)", symbol)
            pipelines.pop(symbol).stop()
        for symbol in plan.start:
            # Bez spojení nemá zakládání smysl (#756): discovery i subskripce
            # jsou IBKR volání, takže by cyklus co minutu spálil pokus, spadl
            # na ConnectionError a zaplnil log. Existující pipeline se NEruší —
            # `plan.stop` se řídí watchlistem, ne stavem spojení, aby krátký
            # výpadek nezboural běžící instrumenty. Po záměrném odpojení
            # (ruční přepojení, změna spojení) se na spojení nejdřív čeká,
            # jinak by pipeline vznikla degradovaně z cache (#1884).
            if not reconnect_grace.allows_start(
                connected=manager.state is ConnectionState.CONNECTED,
                now_s=time.monotonic(),
                degraded_possible=partial(degraded_start_possible, symbol),
            ):
                continue
            try:
                pipelines[symbol] = await create_pipeline(
                    ib,
                    manager,
                    settings,
                    publisher,
                    writer,
                    oi_repository,
                    symbol,
                    setups_repository=setups_repository,
                    setup_params=setup_params_current,
                    tendency_repository=tendency_repository,
                    t6_repository=t6_repository,
                    gamma_cliff_repository=gamma_cliff_repository,
                    map_state_repository=map_state_repository,
                    scenarios_repository=scenarios_repository,
                    paper_repository=paper_repository,
                    scenario_api=scenario_api,
                    scenario_auto_minutes=settings.scenario_auto_minutes_before_open,
                    vol_regime_repository=vol_regime_repository,
                    em_respect_repository=em_respect_repository,
                    briefing_verdict_repository=briefing_verdict_repository,
                    iv_rank_repository=iv_rank_repository,
                    probe_repository=probe_repository,
                    tasty_metrics=tasty_session,
                    db=db,
                    pacing_guard=pacing_guard,
                    fa_repository=fa_repository,
                    alpha_repository=alpha_repository,
                    news_ticks=news_ticks,
                    provider=provider,
                    line_gauge=line_gauge,
                    oi_fallback=tasty_oi_lookup,
                    chain_fallback_source=chain_quotes_lookup,
                    spot_fallback_source=tasty_spot_lookup,
                    bar_gap_fill=bar_gap_fill,
                    tasty_bar=tasty_bar,
                    futures_cvd=futures_cvd,
                    discovery_cache=discovery_cache,
                    tasty_definitions=tasty_definitions_lookup,
                    handover=roll_handovers.get(symbol),
                    restore_band=symbol not in fresh_band_symbols,
                    # Plán opce QQQ vzniká jen ze scénáře NQ (ADR-0062 bod 2)
                    on_scenario_created=(
                        option_plan_maker.on_scenario if symbol == PLAN_CHAIN_REFERENCE else None
                    ),
                    on_minute_levels=(
                        option_plan_maker.on_levels if symbol == PLAN_CHAIN_REFERENCE else None
                    ),
                    option_plan_collector=(
                        option_plan_collector if symbol == PLAN_CHAIN_REFERENCE else None
                    ),
                )
                # Předání drží subskripci a trasy D+1 až do založení (#1460)
                roll_handovers.pop(symbol, None)
                fresh_band_symbols.discard(symbol)
                setup_cooldown.succeeded(symbol)
                # Trasy tisků nového řetězu hned (#1460): po rollu drží trasy
                # vypršelý řetěz a nový sekundár D+2 do jejich obnovy neměří.
                # Převzatý tracker D+1 je jejich i bez obnovy (varianta C)
                created_tracker = pipelines[symbol].runtime.cum_delta
                if (
                    on_pipeline_created is not None
                    and created_tracker is not None
                    and created_tracker.prints
                ):
                    on_pipeline_created()
            except ConnectionError as exc:
                # Spojení se rozpadlo uprostřed setupu (odhlášená TWS, restart
                # Gateway). O symbolu to nevypovídá nic — cooldown by jen držel
                # graf prázdný, i když se supervisor za pár vteřin přepojí (#455).
                logger.warning("Setup %s přerušen výpadkem spojení: %s", symbol, exc)
            except InstrumentSetupError as exc:
                delay = setup_cooldown.penalize(symbol)
                logger.warning("Setup %s selhal (další pokus za %d cyklů): %s", symbol, delay, exc)
                await _publish_outage_alert(publisher, "instrument_error", symbol, str(exc), now)
            except Exception:
                delay = setup_cooldown.penalize(symbol)
                logger.exception(
                    "Setup %s selhal neočekávaně — další pokus za %d cyklů", symbol, delay
                )
        # Předání v rollu platí jen v první iteraci po rollu: tracker, který
        # vynechal vzorek, by okno potvrdil bez doložení (#1460, varianta C).
        # Propadá i po chybě setupu nebo bez spojení; tisky symbolu bez
        # pipeline pak trasy nedoručují nikam
        for symbol, unclaimed in roll_handovers.items():
            logger.warning(
                "Roll %s: pipeline nevznikla hned po rollu — tracker sekundáru %s "
                "propadá, první minuta nového je mezera (#1460)",
                symbol,
                unclaimed.expiry,
            )
        roll_handovers.clear()
        if plan.skipped:
            logger.warning(
                "Nad strop max_instruments=%d: %s neběží",
                settings.max_instruments,
                ",".join(plan.skipped),
            )

        # Sekvenční minutové cykly všech instrumentů + agregovaný status.
        # NOTIFY probuzení uprostřed minuty (#207): plný cyklus téže minuty by
        # duplikoval zápisy (snapshoty se appendují) — běží jen nové pipeline,
        # status se pushuje jen z plného běhu (agregát přes všechny instrumenty).
        # Symbol, který minutu v plném běhu už zapsal a byl mezitím založen znovu
        # (přepojení IBKR, #1884), ji podruhé nezapisuje: 24. 11. tak vznikla
        # minuta 08:36 ve `flow` dvakrát
        full_run = now != last_full_minute
        if full_run:
            run_list = list(pipelines.values())
            full_run_symbols = set(pipelines)
            log_cycle_gap(now, last_full_minute)
            last_full_minute = now
            worst_lag = loop_lag.take_worst()
            if worst_lag >= LOOP_LAG_LOG_S:
                logger.info(
                    "Lag smyčky asyncio až %.1f s od minulé plné iterace (#1786)", worst_lag
                )
        else:
            run_list = [
                pipelines[symbol]
                for symbol in partial_run_symbols(plan.start, pipelines, full_run_symbols)
            ]
        # Rozklad objemu na tisky (#1007) smí pod midpointem říkat „struktura"
        # jen když trade větev pro instrument opravdu běžela — jinak NULL.
        for run_pipe in run_list:
            if run_pipe.runtime.cum_delta is not None:
                run_pipe.runtime.cum_delta.dx_active = dx_print_active(run_pipe.runtime.symbol)
        # Vzorek trade větve (ADR-0057 bod 3, #1460) pro trackery aktivního
        # i sekundárního řetězu všech pipeline, ne jen těch v cyklu: tracker
        # drží AND přes okno do svého `begin_cycle`, další vzorek ho jen zpřesní.
        # V témž okamžiku se řežou tisky (`seal`) — řádek minuty nese tisky mezi
        # dvěma vzorky, ne do uzávěrky po sweepu, kterou žádný vzorek nepokrývá
        try:
            trade_branch_states = trade_branch_sample(dt.datetime.now(dt.UTC), pipelines)
        except Exception:
            # Bez vzorku a řezu `begin_cycle` minutu nepotvrdí → zdroj tisků zapíše
            # mezeru a zahodí i tisky od posledního řezu
            logger.exception("Vzorek trade větve selhal — minuta bez vzorku je mezera (#1460)")
            trade_branch_states = {}
        results = await gather_metrics(run_list, now)
        role_gate.record_cycle(results, now)
        # Roll expirace v jejím settle (#1331, ADR-0039 bod 2): pipeline, jejíž
        # expirace v `now` vypršela, právě proběhla posledním cyklem — prvním po
        # settle. V něm moduly uzavřou, co k settle patří (timeout sond T9 a
        # setupů z živé dávky, paper ordery, agregát stavu mapy) a nové setupy
        # ani sondy nad vypršelým řetězem nevzniknou (`born_after_settle`).
        # Pak se zastaví a plán ji příští minutu založí znovu nad první
        # expirací se settle v budoucnu (discovery i cache vypršelé vynechají).
        # Mezera je 1–2 min místo 3–4 h nad mrtvým řetězem do půlnoci UTC.
        # Pod tisky si řetěz D+1 nechá tracker sekundáru (#1460, varianta C):
        # tisky do něj tečou dál přes trasy a nová pipeline ho převezme.
        for symbol in list(pipelines):
            expiring = pipelines[symbol].runtime
            if expiry_expired(expiring.expiry, now, expiring.trading_class, expiring.symbol):
                logger.info(
                    "Expirace %s pipeline %s vypršela v settle — roll na novou",
                    pipelines[symbol].runtime.expiry,
                    symbol,
                )
                rolled = pipelines.pop(symbol)
                handover = rolled.roll_handover()
                if handover is not None:
                    roll_handovers[symbol] = handover
                rolled.stop()
                # Resubskripce nové seance vyrobí nárazově error 354 (#772:
                # 18./19. 8. skok 5→23 přesně v tehdejším rollu o půlnoci
                # UTC) — očekávaný přechod, ne porucha; alertovací práh ho
                # nemá počítat
                subscription_errors.excuse(
                    settings.subscription_error_rollover_grace_s, now=time.monotonic()
                )
        # Remediace BS fallbacku (#877, varianta C): plný fallback ≥ 30 min →
        # 1. pokus resubscribe (bez díry), 2. pokus reconnect — VÝHRADNĚ mimo
        # US RTH (reconnect je díra ve sběru) a max jeden zásah per cyklus
        # (spojení je sdílené, druhý symbol by zasahoval do téhož).
        if settings.bs_fallback_reconnect:
            for pipeline in run_list:
                # Okno zásahu se kontroluje PŘED započtením pokusu (#1315):
                # pokus dozrálý v RTH počká na konec RTH, nepropadne
                pending = pipeline.runtime.bs_remediation_pending(time.monotonic())
                if pending is None:
                    continue
                if not outside_us_rth(now):
                    if bs_wait_logged.get(pipeline.symbol) != pending:
                        bs_wait_logged[pipeline.symbol] = pending
                        logger.warning(
                            "%s: plný BS fallback dozrál k remediaci (pokus %d/2), ale běží "
                            "US RTH — čekám na konec RTH",
                            pipeline.symbol,
                            pending,
                        )
                    break
                attempt = pipeline.runtime.bs_remediation_due(time.monotonic())
                if attempt is None:
                    continue
                if attempt == 1:
                    action = "vynucená obnova subskripcí"
                    ok = await manager.resubscribe_now()
                else:
                    action = "vynucený reconnect"
                    manager.force_reconnect(
                        f"BS fallback {pipeline.symbol} přežil resubscribe (#877)"
                    )
                    ok = True
                message = (
                    f"{pipeline.symbol}: remediace BS fallbacku (pokus {attempt}/2) — "
                    f"{action}{'' if ok else ' selhala, supervisor přepojuje'}."
                )
                logger.warning("%s", message)
                await publisher.publish(
                    "alerts",
                    {
                        "kind": "greeks_bs_fallback",
                        "symbol": pipeline.symbol,
                        "message": message,
                        "ts": dt.datetime.now(dt.UTC).timestamp(),
                    },
                )
                break
        # Mlčící tasty stream (#1228): nezávisle na IBKR, jednou za minutu
        if tasty_silence_tick is not None:
            try:
                await tasty_silence_tick(dt.datetime.now(dt.UTC))
            except Exception:
                logger.exception("Hlídač tasty streamu selhal — příští minuta jede dál")
        # Neplatný grant tastytrade (#2103): i při zavřeném trhu — výslovné odmítnutí
        # grantu, ne ticho (výjimka z brány trhu jako hlídka RSS #1451)
        if tasty_session is not None:
            grant_message = grant_watch.check(dt.datetime.now(dt.UTC), tasty_session.grant_error)
            if grant_message is not None:
                logger.error("Hlídač grantu tastytrade (#2103): %s", grant_message)
                await publisher.publish(
                    "alerts",
                    {
                        "kind": "tasty_grant_invalid",
                        "symbol": "*",
                        "message": grant_message,
                        "ts": dt.datetime.now(dt.UTC).timestamp(),
                    },
                )
        # Účty čte ib_async z připojení; po přepojení se mohou změnit (#446)
        account = classify_accounts(ib.managedAccounts())
        # Status se pushuje i BEZ pipelines (#756). Dřív ho podmiňoval neprázdný
        # `results`, takže při nepřipojeném IBKR neodešel vůbec a UI hlásilo
        # mrtvý engine — přestože engine běžel a tastytrade větev dodávala cenu.
        # „Engine běží" a „IBKR je připojen" jsou dva různé stavy a status je
        # nesmí splácnout dohromady.
        if full_run:
            # Dohled disku (#773): měření běží na pozadí v intervalu DiskWatch
            # (#1337 — přes bind mount až 121 s); cyklus jen vyzvedne doběhlý
            # snímek a vyhodnotí ho, na běžící měření nečeká
            disk_snapshot = disk_job.take_result()
            if disk_snapshot is not None:
                disk_watch.record(disk_snapshot)
                disk_alert = disk_watch.evaluate(disk_snapshot)
                if disk_alert is not None:
                    await publisher.publish(
                        "alerts",
                        {
                            "kind": "disk_space",
                            "symbol": "*",
                            "message": disk_alert.message,
                            "ts": now.timestamp(),
                        },
                    )
            measure_ts = utcnow_ts()
            if not disk_job.running and disk_watch.due(measure_ts):
                disk_job.start(disk_watch.measure, measure_ts)
            try:
                await calendar_alerts.on_minute(now, publisher)
            except Exception:
                logger.exception("Alert kalendáře expirací selhal — cyklus jede dál")
            memory_watch.sample()
            await publisher.status(
                engine="online",
                connection=manager.state.value,
                port=settings.ibkr_port,
                last_tick_ts=now.isoformat(),
                # Paměť procesu (#1105) — růst RSS byl 9. 9. neviditelný až do restartu PC
                memory_rss_mb=memory_watch.last_rss_mb,
                # Podíl Arrow poolu na RSS (#1105, 15. 9.) — kolik z paměti
                # enginu drží pyarrow (partice), ne Python
                memory_arrow_mb=memory_watch.last_arrow_mb,
                # Živé buffery partic (#1247): po evikci starých dnů nesmí
                # počet ani objem růst napříč dny běhu
                partition_buffers=writer.buffer_stats()["partitions"],
                partition_buffer_mb=round(writer.buffer_stats()["bytes"] / 1e6, 1),
                # Zdroj znaménka CumΔ a denní pokrytí tisky (ADR-0032, #615
                # krok 5) — UI ukazuje podíl objemu se stranou od burzy,
                # ne smyšlenou šířku zóny; zdroj určuje mechanika (ADR-0057).
                # Stav trade větve aktivního řetězu per symbol (ADR-0057 bod 10,
                # jen API): running | gap | closed | off
                cumdelta_source=LIVE_SOURCE,
                cumdelta_coverage={
                    pipe_symbol: {
                        **pipe.runtime.cum_delta.day_stats(),
                        "trade_branch": trade_branch_states.get(pipe_symbol),
                    }
                    for pipe_symbol, pipe in sorted(pipelines.items())
                    if pipe.runtime.cum_delta is not None
                },
                # Kolikrát TWS za běh odmítla market data (#417) — s platnými
                # subskripcemi má zůstat na nule, růst je signál k prověření.
                # Okno + záznamy (#772): kumulativ od startu nemá měřítko a bez
                # záznamů se „23" nedalo potvrdit ani vyvrátit
                subscription_errors=subscription_errors.total,
                subscription_errors_60m=subscription_errors.window_count(time.monotonic()),
                subscription_errors_excused=subscription_errors.excused,
                # Odpovědi na už zrušené requesty (#1088) — v diagnostice, mimo alert
                subscription_errors_after_cancel=subscription_errors.after_cancel,
                subscription_error_recent=[
                    {
                        "ts": dt.datetime.fromtimestamp(rec.ts, tz=dt.UTC).isoformat(),
                        "contract": rec.contract,
                        "symbol": rec.symbol,
                    }
                    for rec in subscription_errors.recent_records()
                ],
                # Připojený účet (#446): uživatel musí poznat paper od živého
                account=account.label,
                account_paper=account.paper,
                # Špička obsazených linek od minulého statusu (#630) — měřeno,
                # ne konfigurační odhad; strop účtu je tvrdých 100 (ADR-0001)
                lines_utilization=line_gauge.utilization(settings.market_data_lines),
                # Křížová kontrola feedů (#517 A) — chybí, když shadow neběží
                **_crosscheck_status(crosscheck),
                # Stav tastytrade větve (#706) — pole chybí, když větev neběží
                **(tasty_status_fields() if tasty_status_fields is not None else {}),
                # Délka výpadku IBKR spojení (#770) — chybí, když spojení drží
                **_connection_offline_status(manager),
                **_chain_source_status(chain_fallback),
                **_spot_source_status(run_list),
                # Podíl BS fallback greeks per symbol (#877, follow-up #862)
                **_bs_fallback_status(run_list),
                # Stav „tenká mapa" per symbol (#1245) — klíč chybí, když kolektor neběží
                **_map_state_status(run_list),
                # Stáří tasty křídel OI per symbol (#1611) — jen s širokým OI z tasty
                **_wide_oi_status(run_list),
                # Nese IBKR archiv dnešní publikaci OI per symbol (#1952), null = nevíme
                **_ibkr_oi_status(run_list),
                # Obsazení disku (#773) — plní i patičku UI, která do teď
                # ukazovala `disk — / —`; klíče chybí do prvního měření
                **disk_watch.status_fields(int(settings.disk_limit_gb * 1024**3)),
                **aggregate_status(results),
                # Role stroje, epocha a poslední zapsaná minuta po symbolech (#1847)
                **role_gate.status_fields(),
            )

        # Purge jednou denně v zavřeném trhu (denní pauza CME, #1337) na pozadí;
        # den se odškrtne už při startu — pád se zaloguje a neopakuje se každou minutu
        purge_now = dt.datetime.now(dt.UTC)
        purge_day = purge_day_due(purge_now, last_purge_date)
        if purge_day is not None and purge_job.start(retention.purge, purge_now.date()):
            last_purge_date = purge_day
        report = purge_job.take_result()
        if report is not None and report.disk_limit_exceeded:
            await publisher.publish(
                "alerts",
                {
                    "kind": "disk_limit",
                    "symbol": "*",
                    "message": "Disk limit překročen",
                    "ts": now.timestamp(),
                },
            )

        # Denní setupy (#2055, #2056): každý průchod smyčky, i bez IBKR a při zavřeném trhu.
        # Běh ve vlákně dostane jen snímky: běžící pipeline (stav startovního doplnění
        # a kontrakt) a historii kontraktů staženou do této chvíle. Tu čte úloha asyncio na
        # pozadí podle toho, o co běh požádal; cyklus na ni nečeká
        if (
            run_daily_setups is not None
            and roll_history is not None
            and not daily_setup_job.running
        ):
            daily_setup_job.start(
                run_daily_setups, pipeline_views(pipelines), roll_history.snapshot()
            )

        # OI archiv po dávkách ve zbytku minuty (#1646) — až po sweepech a statusu,
        # aby dávka nikdy neběžela souběžně se sweepem a nezdržela další cyklus.
        # Po plném i doplňkovém běhu je `now` poslední plná minuta; další iterace
        # startuje v okně minuty po ní (#1713), po přetaženém kole hned
        # Po SIGTERM se archiv přeskočí (#1849): dávky by běžely do konce minuty a ubraly
        # stop_grace_period. Rozpracovaný průchod se neukládá, další start čte archiv znovu
        # od začátku (jedno čtení navíc, commit je idempotentní)
        if not stop_requested.is_set():
            await advance_oi_archives(
                list(pipelines.values()),
                asyncio.get_running_loop().time() + next_cycle_wait(dt.datetime.now(dt.UTC), now),
            )

        cycle += 1
        # Místo sleep čekání na NOTIFY (#207) — změna watchlistu probudí smyčku hned
        if await watchlist_listener.wait(next_cycle_wait(dt.datetime.now(dt.UTC), now)):
            if stop_requested.is_set():
                continue  # probuzení SIGTERMem: zastavení na začátku iterace
            planned_minute = None
            force_watchlist = True
            logger.info("Watchlist NOTIFY — okamžité přeplánování instrumentů")
        else:
            planned_minute = now + dt.timedelta(minutes=1)


async def _guarded_main() -> None:
    """Zaručený konec procesu po fatální výjimce v main() (#779).

    19. 8. dvakrát po sobě: neošetřená výjimka → asyncio teardown čekal 300 s
    na join executor vláken, pak PID 1 dál běžel (12 vláken, mrtvý engine) —
    kontejner „Up", restart policy bez šance. `os._exit` PŘÍMO z běžící smyčky
    ten teardown přeskočí úplně: parquet zápisy jsou atomické (tmp+rename) a
    PG transakční, takže tvrdý konec nic nepoškodí a restart je okamžitý.
    """
    try:
        await main()
    except (KeyboardInterrupt, asyncio.CancelledError):
        raise
    except BaseException:
        logger.critical(
            "Fatální výjimka v main() — vynucený exit 1, ať zabere restart policy (#779)",
            exc_info=True,
        )
        logging.shutdown()
        os._exit(1)


if __name__ == "__main__":
    exit_code = 0
    try:
        asyncio.run(_guarded_main())
    except KeyboardInterrupt:
        exit_code = 130
    except BaseException:
        # Sem dojde jen výjimka z asyncio.run teardownu — main() kryje guard výš
        logger.critical("Fatální výjimka při ukončování smyčky (#779)", exc_info=True)
        exit_code = 1
    # Pojistka i pro čistý návrat: ne-daemon vlákna (ib_async, psycopg LISTEN)
    # uměla držet interpreter naživu i poté, co main() skončil
    logging.shutdown()
    os._exit(exit_code)
