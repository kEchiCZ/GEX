"""Runtime enginu (SPEC kap. 2 + 8): slepení komponent do běžícího procesu.

Všechny závislosti jsou injektované (streamer kotací, OI fetcher, publisher do
API, writer) — runtime je tak testovatelný nad mocky (CLAUDE.md pravidlo 4)
a produkční adaptéry nad ib_async dodává `gexlens_engine.adapters`.

Jeden minutový cyklus: sweep řetězce → Parquet snapshot → GEX/levels →
CumΔ (verdikt minuty, bar větev objemu + tisky se stranou podle zdroje) →
flow (jen aktivní řetěz) → bary podkladu → push stavu a live kanálů do API.
"""

import asyncio
import datetime as dt
import functools
import logging
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace

from gexlens_engine.compute.bsfallback import BsFallbackWatcher
from gexlens_engine.compute.cumdelta import LIVE_SOURCE, CumDeltaTracker, stored_sources
from gexlens_engine.compute.flowoi import oi_estimate
from gexlens_engine.compute.futures_cvd import FuturesCvdTracker
from gexlens_engine.compute.gex import GexEngine, GexInput
from gexlens_engine.compute.gexfield import (
    GexProfile,
    ProfileContract,
    gamma_field,
    gamma_profile,
    greek_fields,
    greek_profiles,
)
from gexlens_engine.compute.levelalerts import (
    LevelProximityWatcher,
)
from gexlens_engine.compute.levelalerts import (
    strike_step as chain_strike_step,
)
from gexlens_engine.compute.levels import GexLevels, compute_ladder, compute_levels
from gexlens_engine.compute.marketclock import is_market_closed
from gexlens_engine.compute.oiwalls import OiWalls, compute_oi_walls
from gexlens_engine.compute.settle import expiry_settle, session_bounds, trading_session_date
from gexlens_engine.config import Settings
from gexlens_engine.ibkr.discovery import OptionContractSpec
from gexlens_engine.ibkr.scheduler import (
    GREEKS_SOURCE_COMPUTED,
    CachedQuote,
    SubscriptionScheduler,
    SweepMetrics,
)
from gexlens_engine.ibkr.underlying import Bar
from gexlens_engine.storage.oi_archive import ArchiveVersion, OIEodRepository
from gexlens_engine.storage.parquet_store import (
    BAR_SOURCE_TASTY_TRADES,
    CatchUpRow,
    FlowRowLike,
    GexFieldRow,
    GexProfileRow,
    GreeksSourceRow,
    LadderRow,
    Levels2Row,
    LevelsBandRow,
    LevelsRow,
    NetFlowRow,
    NetGapRow,
    OiEstRow,
    OiMissingRow,
    OiWallsRow,
    PrintVolRow,
    SnapshotRow,
    SnapshotWriter,
    WallDomRow,
    read_last_cum_delta,
    read_last_futures_cvd,
    read_netflow_latest,
)

logger = logging.getLogger(__name__)


def _levels_message(ts_min: dt.datetime, levels: GexLevels) -> dict[str, object]:
    """WS zpráva kanálu levels.* — nová pole jen aditivně, starší klienti je ignorují."""
    return {
        "ts_min": ts_min.isoformat(),
        "flip": levels.flip,
        "call_wall": levels.call_wall,
        "put_wall": levels.put_wall,
        "centroid": levels.centroid,
        "total_gex": levels.total_gex,
        # Sekundární zdi (ADR-0008)
        "call_wall_2": levels.call_wall_2,
        "put_wall_2": levels.put_wall_2,
        # Dominance zdí (ADR-0010, #223)
        "call_wall_dom": levels.call_wall_dom,
        "put_wall_dom": levels.put_wall_dom,
        "call_wall_2_dom": levels.call_wall_2_dom,
        "put_wall_2_dom": levels.put_wall_2_dom,
        # Obálka striků (#1940)
        "band_lo": levels.band_lo,
        "band_hi": levels.band_hi,
    }


class PublisherLike:
    """Push do API serveru (interní ingest): stav pipeline a live kanály."""

    async def status(self, **fields: object) -> None:
        raise NotImplementedError

    async def publish(self, channel: str, data: dict[str, object]) -> None:
        raise NotImplementedError


class NullPublisher(PublisherLike):
    """Bez API serveru (CLI režim) se stav jen loguje."""

    async def status(self, **fields: object) -> None:
        logger.info("status: %s", fields)

    async def publish(self, channel: str, data: dict[str, object]) -> None:
        logger.debug("publish %s: %s", channel, data)


@dataclass
class EngineRuntime:
    """Minutová smyčka nad již objevneným řetězcem kontraktů."""

    settings: Settings
    scheduler: SubscriptionScheduler
    writer: SnapshotWriter
    oi_repository: OIEodRepository
    publisher: PublisherLike
    symbol: str
    expiry: str
    multiplier: float
    contracts: Sequence[OptionContractSpec]
    gex_engine: GexEngine = field(default_factory=GexEngine)
    cum_delta: CumDeltaTracker | None = None
    # CVD podkladu (#829): sdílená instance napříč runtimes (drží tok per
    # instrument), plní ji fan-out tasty eventů. None = běh bez tasty větve.
    futures_cvd: FuturesCvdTracker | None = None
    # Multi-instrument orchestrátor pushuje agregovaný status sám (ADR-0003)
    push_status: bool = True
    # Sekundární řetěz (následující expirace): snapshots + levels + netflow
    # (#1182, vstup kalibrace α) — flow/CumΔ, printvol, FA vrstva a bary
    # podkladu patří výhradně aktivní expiraci (per-symbol soubory). Jeho
    # tracker dostává tisky taky; od v6 z nich jde net (ADR-0057 bod 6) a
    # minutu uzavírá kvůli mezeře, řádek flow zahodí.
    secondary: bool = False
    # Per-symbol α flow-adjusted odhadu (#232): None = default z konfigurace
    # (flow_oi_alpha); ranní kalibrace fáze 2 ho nastavuje za běhu
    flow_alpha: float | None = None
    # Fallback OI z tasty Summary (#664): lookup nastupuje JEN kde denní archiv
    # kontrakt nepokrývá (typicky 0DTE do publikace CME); None = fill neběží
    oi_fallback: Callable[[OptionContractSpec], float | None] | None = None
    # Fallback celého řetězu z tasty (#614 fáze 2b): vrací hotovou cache kotací,
    # když IBKR mlčí, jinak None. Rozhodnutí padá jednou za minutu v orchestrátoru
    # (ADR-0025 pravidlo 3 — přepnutí jen na hranici snímku), runtime se jen ptá.
    chain_fallback: (
        Callable[[Sequence[OptionContractSpec]], dict[OptionContractSpec, CachedQuote] | None]
        | None
    ) = None
    # Poslední spočtené hodnoty cyklu — čte je SetupEngine (ADR-0004)
    last_levels: LevelsRow | None = field(default=None, init=False)
    # Poslední pásmo tendence (#350) — vstup verdiktu dne pro automatický scénář (#1173 A)
    tendency_band: str | None = field(default=None, init=False)
    # Stav „tenká mapa" (#1245) — feature log a verdikt dne; None = nevyhodnoceno
    thin_map: bool | None = field(default=None, init=False)
    last_flow: FlowRowLike | None = field(default=None, init=False)
    # Kompletní levels vč. dominance zdí (ADR-0010, #223) — LevelsRow je nenese
    last_gex_levels: GexLevels | None = field(default=None, init=False)
    # Cenové alerty na úrovně (#675) — staví se líně z kroku striků řetězce
    _level_watcher: LevelProximityWatcher | None = field(default=None, init=False)
    # Hlídka objemu BS fallback greeks (#877) — epizody nad prahem do alerts
    _bs_watcher: BsFallbackWatcher | None = field(default=None, init=False)

    @property
    def trading_class(self) -> str | None:
        """Trading class řetězu (`EW3`, `ES`…) — rozhoduje settle kvartálního
        data (#1366); všechny kontrakty pásma nesou tutéž. None = prázdný řetěz."""
        return self.contracts[0].trading_class if self.contracts else None

    def settle(self) -> dt.datetime | None:
        """Settle expirace tohoto řetězu (`settle.expiry_settle` s jeho trading
        class, #1366) — táž hranice pro roll, setupy, sondy i Greeks."""
        return expiry_settle(self.expiry, self.trading_class, self.symbol)

    def bs_fallback_status(self) -> dict[str, object] | None:
        """Podíl BS greeks do /status (#877); None před prvním cyklem."""
        return self._bs_watcher.status_fields() if self._bs_watcher is not None else None

    def bs_remediation_due(self, now: float) -> int | None:
        """Číslo remediačního pokusu (#877 C), když epizoda plného fallbacku
        dozrála k zásahu; oprávnění (flag + mimo US RTH) hlídá orchestrátor."""
        return self._bs_watcher.remediation_due(now=now) if self._bs_watcher is not None else None

    def bs_remediation_pending(self, now: float) -> int | None:
        """Dozrálý remediační pokus BEZ započtení (#1315) — pro kontrolu okna zásahu."""
        return (
            self._bs_watcher.remediation_pending(now=now) if self._bs_watcher is not None else None
        )

    # Poslední Dyn GEX profil (ADR-0009) — tendency (#350) z něj čte gammu v místě ceny
    last_profile: GexProfile | None = field(default=None, init=False)
    # Charm/vanna profily (#204) — tendency v2 (#397) z nich čte toky v místě ceny
    last_charm_profile: GexProfile | None = field(default=None, init=False)
    last_vanna_profile: GexProfile | None = field(default=None, init=False)
    # Catch-up flag (#518, ADR-0024): první úspěšný sweep po startu procesu se
    # označí, pokud v běžícím dni chybí předchozí minuty — kumulativy v něm
    # dohánějí celou dobu výpadku, ne jednu minutu
    _catch_up_pending: bool = field(default=True, init=False)
    # Navázání kumulativního net objemu z partice netflow po restartu (#232)
    _netflow_seed_pending: bool = field(default=True, init=False)
    # Navázání CumΔ z flow partice po restartu uprostřed seance (#638)
    _flow_seed_pending: bool = field(default=True, init=False)
    # Throttle logu dopočtených Greeks (#547): loguje se jen změna počtu
    _computed_greeks_logged: int = field(default=0, init=False)
    # Throttle logu OI fillu (#664): loguje se jen změna počtu doplněných
    _oi_filled_logged: int = field(default=0, init=False)
    # OI zdi (#851): archiv se přes den dopisuje (IBKR doarchivace, obnova
    # tasty křídel #1605), takže cache nese verzi archivu expirace — klíč jen
    # na den by zamrzl jako Max Pain (#826)
    _oi_walls_cache: tuple[dt.date, ArchiveVersion, OiWalls | None] | None = field(
        default=None, init=False
    )

    def __post_init__(self) -> None:
        if self.cum_delta is None:
            self.cum_delta = CumDeltaTracker(multiplier=self.multiplier, source=LIVE_SOURCE)

    def take_over(self, secondary: "EngineRuntime") -> None:
        """Roll v settle (#1460, varianta C): převezme tracker sekundáru téže expirace.

        Sekundár D+1 se stává aktivním řetězem. Jeho tracker drží net v paměti,
        tisky, které ještě nejsou uzavřené v řádku, i vzorky okna, takže net
        navazuje bez mezery a první minuta je měřená, když vzorky pokryjí
        hranici (`CumDeltaTracker.promote`). Navázání netu z partice netflow
        přechází se sekundárem: proběhlo-li v jeho cyklu, podruhé by uložený
        základ přičetlo dvakrát; sekundár bez cyklu (pipeline založená těsně
        před settle) ho nechává na prvním cyklu aktivního runtime. CumΔ symbolu
        naváže tento runtime z flow partice jako po každém založení pipeline.
        Jen pod tisky: net sekundáru pod midpointem dává bar větev a navazuje
        se z partice jako dřív.
        """
        tracker = secondary.cum_delta
        if tracker is None or not tracker.prints:
            raise ValueError("take_over: předání trackeru v rollu jen pod zdrojem tisků")
        if (secondary.symbol, secondary.expiry) != (self.symbol, self.expiry):
            raise ValueError(
                f"take_over: sekundár {secondary.symbol} {secondary.expiry} "
                f"není řetěz {self.symbol} {self.expiry}"
            )
        tracker.promote()
        self.cum_delta = tracker
        self._netflow_seed_pending = secondary._netflow_seed_pending

    def fa_alpha(self) -> float:
        """Faktor FA odhadu: kalibrovaný (`flow_alpha`), jinak pod v5 konfigurace.

        Pod v5 je to α (násobí net), pod tisky ρ (násobí objem seance, ADR-0061).
        Pod tisky (ADR-0057 bod 6) bez nastaveného ρ platí 0 = FA vypnutá — po
        startu před prvním obnovením α, bez repozitáře i při chybě čtení DB.
        Výchozí α z konfigurace by FA pustila nekalibrovanou.
        """
        if self.flow_alpha is not None:
            return self.flow_alpha
        tracker = self.cum_delta
        assert tracker is not None  # nastaven v __post_init__
        return 0.0 if tracker.prints else self.settings.flow_oi_alpha

    async def _oi_walls(self, day: dt.date, spot: float) -> OiWalls | None:
        """OI zdi z denního archivu; None = archiv pro den nic nemá (#851).

        Čte se `values_for`, ne OI ze snapshotů: snapshoty pokrývají jen IBKR
        obálku, kdežto archiv díky #828 i křídla, kvůli kterým hladina vzniká.
        Cache drží verzi archivu expirace (`archive_version`: poslední IBKR
        i tasty zápis) — archiv se přes den dopisuje, jak dobíhá publikace CME
        a obnovují se tasty křídla (#1605), takže klíč jen na den (#826) nebo
        jen na `captured_ts` by zamrzl.
        """
        version = await asyncio.to_thread(
            self.oi_repository.archive_version, self.symbol, self.expiry, day
        )
        cached = self._oi_walls_cache
        if cached is not None and cached[0] == day and cached[1] == version:
            return cached[2]
        records = await asyncio.to_thread(
            self.oi_repository.values_for, self.symbol, self.expiry, day
        )
        if not records:
            self._oi_walls_cache = (day, version, None)
            return None
        walls = compute_oi_walls({(r.strike, r.right): r.oi for r in records}, spot)
        self._oi_walls_cache = (day, version, walls)
        return walls

    def _session_partition_days(self, session_day: dt.date) -> list[dt.date]:
        """UTC dny partic, přes které se rozkládá Globex seance `session_day` (#638)."""
        start, _ = session_bounds(session_day)
        days = {start.date(), session_day}
        return sorted(days)

    async def _seed_cum_delta(self, session_day: dt.date) -> None:
        """Jednorázově naváže CumΔ z flow partice po restartu uprostřed seance (#638).

        Kumulativ je kotvený na open seance — restart ho dřív nulovat směl,
        teď se základ přečte z posledního zapsaného řádku AKTUÁLNÍ seance
        (večer D−1 + D, okno session_bounds). Bez řádku v okně (start nové
        seance) se nenavazuje nic — nula je správný základ.
        Od #1460 jen poslední měřený řádek (ne NULL) zdroje běžícího trackeru:
        řádky jiného zdroje nesou jinou veličinu (ADR-0057 bod 8).
        """
        if not self._flow_seed_pending:
            return
        self._flow_seed_pending = False
        tracker = self.cum_delta
        assert tracker is not None  # nastaven v __post_init__
        start, end = session_bounds(session_day)
        paths = [
            self.settings.derived_dir / self.symbol / "flow" / f"{day.isoformat()}.parquet"
            for day in self._session_partition_days(session_day)
        ]
        base = await asyncio.to_thread(
            functools.partial(
                read_last_cum_delta,
                paths,
                start=start,
                end=end,
                sources=stored_sources(tracker.source),
            )
        )
        if base is None or base == 0.0:
            return
        tracker.restore_cum(base)
        logger.info(
            "%s %s: CumΔ navázán z flow partice (%.0f) — restart uprostřed seance %s",
            self.symbol,
            self.expiry,
            base,
            session_day.isoformat(),
        )

    async def _seed_futures_cvd(self, session_day: dt.date) -> None:
        """Naváže CVD podkladu z flow partice po restartu uprostřed seance (#1603).

        Nezávisle na CumΔ (`_seed_cum_delta` končí u nulového základu) a jednou
        za seanci pro sdílený tracker: pojistka je v trackeru (`has_level`,
        `restore_cum`), ne v příznaku runtime — pipeline založená znovu uprostřed
        seance (roll expirace v settle) má nový runtime, ale tentýž tracker.
        Platí i pro restart v pauze Globexu: řádky pauzy drží úroveň z konce
        obchodování, ne 0 (#1633). Bez řádku v okně (nová seance) je základ 0.
        """
        cvd = self.futures_cvd
        assert cvd is not None  # volá se jen s trackerem
        if cvd.has_level(self.symbol):
            return
        start, end = session_bounds(session_day)
        paths = [
            self.settings.derived_dir / self.symbol / "flow" / f"{day.isoformat()}.parquet"
            for day in self._session_partition_days(session_day)
        ]
        try:
            base = await asyncio.to_thread(
                functools.partial(read_last_futures_cvd, paths, start=start, end=end)
            )
        except Exception:
            # Nečitelná partice nesmí shodit cyklus každou minutu: CVD začne od
            # nuly (stav před #1603), viditelně v logu
            logger.exception(
                "CVD podkladu %s: navázání z flow partice selhalo — řada začíná od nuly",
                self.symbol,
            )
            base = None
        if cvd.restore_cum(self.symbol, base or 0.0) and base:
            logger.info(
                "CVD podkladu %s navázán z flow partice (%.0f) — restart uprostřed seance %s",
                self.symbol,
                base,
                session_day.isoformat(),
            )

    async def _seed_net_volume(self, session_day: dt.date) -> None:
        """Jednorázově naváže kumulativní net objem z partice netflow (#232).

        Restart enginu uprostřed dne dřív vynuloval FA odhad — tok naměřený
        dopoledne existoval jen v paměti. Partice netflow ho drží, takže se
        odhad po startu naváže tam, kde předchozí proces skončil. Uložený
        základ se přičítá k toku naměřenému po restartu (#1460).
        Od #638 jen řádky AKTUÁLNÍ seance — kumulativ předchozí seance ležící
        v téže UTC partici se přenést nesmí; od #1460 jen řádky zdroje
        běžícího trackeru (`stored_sources`).

        Obnovují se všechny uložené strany, i mimo dnešní pásmo (#1460): pásmo
        je grow-only, takže nový runtime začne užší než ten, kdo stranu přes den
        měřil — po rollu expirace v settle (sekundár; pod tisky net nese
        převzatý tracker, `take_over`) i po restartu uprostřed seance (reconnect
        IBKR, pád, restart kontejneru). Zahozený základ by po
        rozšíření pásma začal znovu od nuly a další řádek netflow by uložený
        kumulativ strany přepsal. Platí i pod v5: strany mimo pásmo dostávají
        konstantní řádky netflow a po rozšíření pásma pokračují net, FA vrstvy
        i `netflow_at_cutoff` od uloženého základu. Spec mimo pásmo vzniká
        z šablony řetězu (`OptionContractSpec` je čistě hodnotový, conId
        nenese) — rovná se tomu, co pásmo postaví při rozšíření.
        """
        if not self._netflow_seed_pending:
            return
        self._netflow_seed_pending = False
        tracker = self.cum_delta
        assert tracker is not None  # nastaven v __post_init__
        sources = stored_sources(tracker.source)
        start, end = session_bounds(session_day)
        stored: dict[tuple[float, str], float] = {}
        for day in self._session_partition_days(session_day):
            path = (
                self.settings.derived_dir
                / self.symbol
                / self.expiry
                / "netflow"
                / f"{day.isoformat()}.parquet"
            )
            partial = await asyncio.to_thread(
                functools.partial(read_netflow_latest, path, start=start, end=end, sources=sources)
            )
            # Pozdější partice (vyšší UTC den) přepíše starší stav téhož klíče
            stored.update(partial)
        if not stored or not self.contracts:
            return
        by_key = {(spec.strike, spec.right): spec for spec in self.contracts}
        template = self.contracts[0]
        restored = {
            by_key[key] if key in by_key else replace(template, strike=key[0], right=key[1]): net
            for key, net in stored.items()
        }
        tracker.restore_net_volume(restored)
        logger.info(
            "%s %s: kumulativní net objem obnoven z partice netflow (%d stran)",
            self.symbol,
            self.expiry,
            len(restored),
        )

    def current_quotes(self) -> dict[OptionContractSpec, CachedQuote]:
        """Kotace řetězu z aktivního zdroje — IBKR sweep, nebo fallback z tasty (#614).

        Jediné místo, kde se zdroj vybírá. Setupy i tendence čtou přes tuhle
        metodu ze stejného důvodu: kdyby sahaly rovnou na `scheduler.quotes()`,
        počítaly by za výpadku IBKR ze zmrzlé cache, zatímco graf vedle nich
        by ukazoval čerstvá tasty data — dva různé obrazy téže minuty.
        """
        if self.chain_fallback is not None:
            fallback = self.chain_fallback(self.contracts)
            if fallback is not None:
                return fallback
        return self.scheduler.quotes()

    async def run_cycle(
        self,
        ts_min: dt.datetime,
        spot: float,
        bars: Sequence[Bar],
        forming_bar: Bar | None = None,
        *,
        gaps: Sequence[dt.datetime] = (),
    ) -> SweepMetrics:
        """Jeden kompletní minutový cyklus (volaný smyčkou nebo testem); vrací metriky sweepu.

        `forming_bar` je rozdělaná agregace minuty `ts_min` (ADR-0005) — publikuje se
        i zapisuje jako provizorní, aby nejnovější sloupec mřížky měl svíčku hned.
        `gaps` = minuty bez baru pro konzumenty (neúplný bar IBKR a žádný z tasty,
        #1876): jejich provizorní bar se z partice smaže, minuta zůstane mezerou.
        """
        day = ts_min.date()
        metrics = await self.scheduler.sweep(self.contracts, spot)
        quotes = self.current_quotes()
        tracker = self.cum_delta
        assert tracker is not None  # nastaven v __post_init__
        # Hranice Globex seance (#638): reset kumulativů PŘED zpracováním
        # minuty nové seance — tentýž okamžik, kdy se překlápí osa dne (#512).
        # První cyklus po startu jen zafixuje seanci; navázání řeší seed níže.
        session_day = trading_session_date(ts_min)
        if self.futures_cvd is not None and not self.secondary:
            # Táž kotva jako CumΔ, ať jdou obě řady číst proti sobě (#829).
            # Sdílená instance napříč runtimes → roluje ji jen primární.
            self.futures_cvd.roll_session(session_day)
            await self._seed_futures_cvd(session_day)
        if tracker.roll_session(session_day):
            self._netflow_seed_pending = False  # nová seance nemá co navazovat
            self._flow_seed_pending = False
            logger.info(
                "%s %s: Globex seance %s — CumΔ i net objem začínají od nuly (#638)",
                self.symbol,
                self.expiry,
                session_day.isoformat(),
            )
        elif not self.secondary:
            # Restart uprostřed seance: navázat CumΔ z flow partice (flow
            # zapisuje jen aktivní řetěz, sekundární kumulativ nepoužívá)
            await self._seed_cum_delta(session_day)
        # Verdikt minuty (ADR-0057 bod 3, #1460) jednou za cyklus: rozklad barů,
        # netflow i uzávěrka minuty čtou týž, i když tisky chodí mezi awaity
        # (FA pod v6 ne, odhad tisky nečte — doplněk ADR-0061). Tisky řeže už
        # vzorek orchestrátoru (`seal`) — co přijde během cyklu, patří dalšímu
        # řádku. Zdroj midpoint mezeru nezná
        # (`minute_measured` vždy True).
        tracker.begin_cycle()
        now_mono = time.monotonic()
        max_age = self.settings.quote_max_age_s
        expired = 0

        # 1) Snapshot řádky (OI z ranního archivu — tick 588 intraday nechodí, ADR-0001)
        rows: list[SnapshotRow] = []
        gex_inputs: list[GexInput] = []
        gex_specs: list[OptionContractSpec] = []
        profile_contracts: list[ProfileContract] = []
        oi_missing: list[OiMissingRow] = []
        oi_filled_rows: list[OiMissingRow] = []
        oi_present_count = 0
        greeks_computed: list[GreeksSourceRow] = []
        # Nesl řetěz v cyklu objem IBKR (aspoň jeden kontrakt)? Brána FA pod v6
        volume_fed = False
        for spec in self.contracts:
            cached = quotes.get(spec)
            if cached is None:
                continue
            snapshot = cached.snapshot
            age = cached.age_s(now_mono)
            # Vlastní BS dopočet místo TWS modelu (#547) — do vlastní řady,
            # ať jde v grafu i zpětně poznat, které Greeks nejsou měřené
            if cached.source == GREEKS_SOURCE_COMPUTED:
                greeks_computed.append(
                    GreeksSourceRow(ts_min=ts_min, strike=spec.strike, right=spec.right)
                )
            archived_oi = self.oi_repository.get_oi(
                spec.symbol, day, spec.strike, spec.right, expiry=spec.expiry
            )
            # `None` = archiv strike nepokrývá (přibyl posunem pásma) nebo OI
            # nedodalo IBKR. Nejdřív se zkusí tasty Summary (#664) — měřená
            # hodnota z druhého feedu, ne odhad; jde do vlastní řady oifilled,
            # ať zpětně nesplyne s archivem IBKR. Bez obou zdrojů jde do
            # výpočtů 0.0 jako dřív a strike se zapíše do oimissing — jinak by
            # graf tvrdil změřenou nulu tam, kde nikdo nic nezměřil (#465)
            filled_oi: float | None = None
            if archived_oi is not None:
                oi_present_count += 1
            elif self.oi_fallback is not None:
                filled_oi = self.oi_fallback(spec)
            if filled_oi is not None:
                oi_filled_rows.append(
                    OiMissingRow(ts_min=ts_min, strike=spec.strike, right=spec.right)
                )
            elif archived_oi is None:
                oi_missing.append(OiMissingRow(ts_min=ts_min, strike=spec.strike, right=spec.right))
            oi = archived_oi if archived_oi is not None else (filled_oi or 0.0)
            rows.append(
                SnapshotRow(
                    ts_min=ts_min,
                    strike=spec.strike,
                    right=spec.right,
                    bid=snapshot.bid,
                    ask=snapshot.ask,
                    last=snapshot.last,
                    volume=snapshot.volume,
                    iv=snapshot.iv,
                    delta=snapshot.delta,
                    gamma=snapshot.gamma,
                    theta=snapshot.theta,
                    vega=snapshot.vega,
                    oi=oi,
                    # Skutečné stáří kotace (#306), ne sentinel — heatmapa i řetěz
                    # už stale odlišit umí, jen dosud dostávaly jen 0/999
                    stale_age=age,
                )
            )
            # Zmrzlá kotace do výpočtů nesmí (#306): GEX, zdi, flip, Max Pain
            # i Dyn GEX profil se z ní počítaly, aniž by to šlo poznat. Řádek
            # zůstává v snapshotu se svým stářím — chybějící díra je poctivější
            # než tiše zkažený výpočet.
            if age > max_age:
                expired += 1
                continue
            gex_inputs.append(
                GexInput(strike=spec.strike, right=spec.right, gamma=snapshot.gamma, oi=oi)
            )
            gex_specs.append(spec)
            # Dyn GEX profil (ADR-0009): BS gamma nad uloženou IV per kontrakt
            profile_contracts.append(
                ProfileContract(
                    strike=spec.strike,
                    right=spec.right,
                    iv=snapshot.iv or 0.0,
                    oi=oi,
                )
            )
            # CumΔ bar větev (tisky dxFeed jdou do trackeru zvlášť přes add_dx_trade).
            # Bez kumulativního objemu se tracker NEKRMÍ (#614 fáze 2b): tasty
            # ho v sémantice IBKR nedodá a dosadit nulu by znamenalo skokový
            # záporný přírůstek přes celý řetěz. Pod midpointem (v5) proto řady
            # CumΔ a net objem během fallbacku stojí — díra, kterou je vidět,
            # místo vymyšleného čísla; od v6 jdou z tisků dál a chybí jen
            # rozklad objemu (printvol, pokrytí).
            # Sekundární řetěz krmí tracker taky (#1182): jeho net objem je
            # jediný vstup kalibrace α, který má ΔOI do dalšího dne — aktivní
            # řetěz ES/NQ je každý den 0DTE (#1172). CumΔ/flow z něj se nepíší.
            # Pod zdrojem tisků (ADR-0057) bar znaménko nedává, `last` nepotřebuje.
            if snapshot.volume is not None and tracker.prints:
                tracker.add_volume(spec, cumulative_volume=snapshot.volume)
                volume_fed = True
            elif snapshot.volume is not None and snapshot.last is not None:
                tracker.add_bar(
                    spec,
                    cumulative_volume=snapshot.volume,
                    last=snapshot.last,
                    bid=snapshot.bid,
                    ask=snapshot.ask,
                    delta=snapshot.delta,
                )
        # OI pokrytí aktivního řetězu do metrik (#664) — status je agreguje
        # do stavové lišty (badge OI vedle Greeks)
        metrics = replace(
            metrics,
            oi_present=oi_present_count,
            oi_filled=len(oi_filled_rows),
            oi_missing=len(oi_missing),
        )
        # Catch-up flag (#518, ADR-0024): první minuta se snapshoty po startu
        # procesu, které v běžícím dni předchází neměřená minuta s otevřeným
        # trhem. Kumulativní denní volume v ní srovnal první sweep sám, takže
        # přírůstkové odvozeniny ji musí brát jako první měřenou minutu dne.
        # Start na začátku dne (předchozí minuta patří jinému dni) ani na
        # otevření seance (trh byl zavřený) flag nedostane — nic nechybí.
        catch_up = False
        if rows and self._catch_up_pending:
            self._catch_up_pending = False
            previous_minute = ts_min - dt.timedelta(minutes=1)
            catch_up = previous_minute.date() == day and not is_market_closed(previous_minute)
        if rows:
            await asyncio.to_thread(self.writer.write_minute, self.symbol, self.expiry, day, rows)
            if catch_up:
                await asyncio.to_thread(
                    self.writer.write_catch_up,
                    self.symbol,
                    self.expiry,
                    day,
                    [CatchUpRow(ts_min=ts_min)],
                )
                logger.warning(
                    "%s %s: první sweep po startu uprostřed dne — minuta označena catch_up",
                    self.symbol,
                    ts_min.isoformat(),
                )
            # Inkrementální řez minuty pro živý append heatmapy (#127) — jen pole nutná
            # pro frontend grid/profil; jede pro aktivní i sekundární řetěz
            computed_keys = {(row.strike, row.right) for row in greeks_computed}
            message_rows: list[dict[str, object]] = []
            for row in rows:
                message_row: dict[str, object] = {
                    "strike": row.strike,
                    "right": row.right,
                    "oi": row.oi,
                    "volume": row.volume,
                    "delta": row.delta,
                    # Vega pro VEX módy (#201) — aditivní pole
                    "vega": row.vega,
                    "stale_age": row.stale_age,
                    # Midpoint pro P/C v prémiích (#469) — aditivní; None = bez kotace
                    "mid": (
                        (row.bid + row.ask) / 2
                        if row.bid is not None
                        and row.ask is not None
                        and row.bid > 0
                        and row.ask > 0
                        else None
                    ),
                }
                # Aditivní klíč (#547): Greeks jsou vlastní BS dopočet, ne TWS
                # model — posílá se jen když platí, běžný řádek nenafukuje
                if (row.strike, row.right) in computed_keys:
                    message_row["greeks_computed"] = True
                message_rows.append(message_row)
            snapshot_message: dict[str, object] = {
                "ts_min": ts_min.isoformat(),
                "rows": message_rows,
            }
            # Aditivní klíč (#518) — starší klienti ho ignorují; posílá se jen
            # když platí, běžná minuta zprávu nenafukuje
            if catch_up:
                snapshot_message["catch_up"] = True
            await self.publisher.publish(f"snapshot.{self.symbol}.{self.expiry}", snapshot_message)

        # 2) GEX + levels
        # Minuta bez jediné použitelné kotace (#1784): prázdná cache po zamrznutí
        # procesu (spánek hostitele) nebo samé prošlé kotace. GEX, zdi a žebřík by
        # z prázdného vstupu vyšly jako změřená nula (total_gex 0, zdi None), proto
        # minuta zůstane mezerou jako ztracená (#1774) a spotřebitelé (setupy, mapa,
        # verdikt) vidí chybějící levels, ne nulové GEX. Řady z tisků a z archivu OI
        # (flow, netflow, oiwalls, bary) na kotacích nestojí a píšou se dál.
        quoted = bool(gex_inputs)
        if not quoted:
            logger.warning(
                "%s %s %s: žádná použitelná kotace (%d řádků snapshotu, %d prošlých) — "
                "levels, zdi, žebřík ani FA se nepíšou, minuta je mezerou (#1784)",
                self.symbol,
                self.expiry,
                ts_min.isoformat(),
                len(rows),
                expired,
            )
        gex = self.gex_engine.compute(gex_inputs, spot=spot, multiplier=self.multiplier)
        levels = compute_levels(gex.net_by_strike(), spot=spot)
        levels_row = LevelsRow(
            ts_min=ts_min,
            flip=levels.flip,
            call_wall=levels.call_wall,
            put_wall=levels.put_wall,
            centroid=levels.centroid,
            total_gex=levels.total_gex,
        )
        if quoted:
            await asyncio.to_thread(
                self.writer.write_levels, self.symbol, self.expiry, day, [levels_row]
            )
        # Striky bez OI (#465) — vlastní řada; v běžný den nevznikne vůbec
        if oi_missing:
            await asyncio.to_thread(
                self.writer.write_oi_missing, self.symbol, self.expiry, day, oi_missing
            )
            logger.warning(
                "%s %s: %d striků bez OI v archivu — v grafu se označí jako bez dat",
                self.symbol,
                ts_min.isoformat(),
                len(oi_missing),
            )
        # OI doplněné z tasty Summary (#664) — vlastní řada po vzoru oimissing;
        # bez fillu (plný archiv IBKR / shadow neběží) řada nevznikne vůbec
        if oi_filled_rows:
            await asyncio.to_thread(
                self.writer.write_oi_filled, self.symbol, self.expiry, day, oi_filled_rows
            )
        # Throttle (#664): hlásit jen změnu počtu, ne stejnou větu každou minutu
        if len(oi_filled_rows) != self._oi_filled_logged:
            self._oi_filled_logged = len(oi_filled_rows)
            logger.info(
                "%s %s: %d striků s OI z tasty Summary (archiv IBKR je nepokrývá)",
                self.symbol,
                ts_min.isoformat(),
                len(oi_filled_rows),
            )
        # Dopočtené Greeks (#547) — vlastní řada po vzoru oimissing; dokud TWS
        # model dodává, řada nevznikne vůbec
        if greeks_computed:
            await asyncio.to_thread(
                self.writer.write_greeks_source, self.symbol, self.expiry, day, greeks_computed
            )
        # Throttle (#547): hlásit jen změnu počtu, ne stejnou větu každou minutu
        if len(greeks_computed) != self._computed_greeks_logged:
            self._computed_greeks_logged = len(greeks_computed)
            if greeks_computed:
                logger.warning(
                    "%s %s: %d striků s vlastními BS greeks — TWS model je nedodává",
                    self.symbol,
                    ts_min.isoformat(),
                    len(greeks_computed),
                )
        # Hlídka epizod BS fallbacku (#877): bouře #862 běžela 29 h neviditelně —
        # podíl nad prahem po dobu epizody jde do zvonku, návrat taky. Při
        # zavřeném trhu (#1309) TWS model greeks nepočítá — hodiny epizody se
        # pozastaví bez alertu i remediace (brána „očekávají se data?",
        # AGENTS.md); pokusy remediace nuluje až skutečný návrat (#877 C)
        if self._bs_watcher is None:
            self._bs_watcher = BsFallbackWatcher(symbol=self.symbol)
        bs_message = self._bs_watcher.observe(
            bs_count=len(greeks_computed),
            total=len(rows),
            now=time.monotonic(),
            market_closed=is_market_closed(ts_min),
        )
        if bs_message is not None:
            logger.warning("%s", bs_message)
            await self.publisher.publish(
                "alerts",
                {
                    "kind": "greeks_bs_fallback",
                    "symbol": self.symbol,
                    "message": bs_message,
                    "ts": dt.datetime.now(dt.UTC).timestamp(),
                },
            )
        if quoted:
            # Sekundární zdi (ADR-0008) — vlastní řada, ať se nemění LEVELS_SCHEMA
            levels2_row = Levels2Row(
                ts_min=ts_min,
                call_wall_2=levels.call_wall_2,
                put_wall_2=levels.put_wall_2,
            )
            await asyncio.to_thread(
                self.writer.write_levels2, self.symbol, self.expiry, day, [levels2_row]
            )
            # Dominance zdí (ADR-0010, #223) — vlastní řada, stejný důvod
            walldom_row = WallDomRow(
                ts_min=ts_min,
                call_wall_dom=levels.call_wall_dom,
                put_wall_dom=levels.put_wall_dom,
                call_wall_2_dom=levels.call_wall_2_dom,
                put_wall_2_dom=levels.put_wall_2_dom,
            )
            await asyncio.to_thread(
                self.writer.write_walldom, self.symbol, self.expiry, day, [walldom_row]
            )
            # Obálka striků (#1940) — vlastní řada, stejný důvod
            band_row = LevelsBandRow(ts_min=ts_min, band_lo=levels.band_lo, band_hi=levels.band_hi)
            await asyncio.to_thread(
                self.writer.write_levelsband, self.symbol, self.expiry, day, [band_row]
            )
        # OI zdi (#851): jiná veličina než gamma zdi výš — maximum otevřeného
        # zájmu, ne maximum NetGEX. Počítá se z denního archivu, který díky
        # #828 pokrývá i křídla mimo IBKR obálku, kde gamma profil nesahá.
        # Nic se nedopočítává: bez OI hladina prostě není.
        oi_walls = await self._oi_walls(day, spot)
        if oi_walls is not None:
            await asyncio.to_thread(
                self.writer.write_oiwalls,
                self.symbol,
                self.expiry,
                day,
                [
                    OiWallsRow(
                        ts_min=ts_min,
                        oi_call_wall=oi_walls.call,
                        oi_put_wall=oi_walls.put,
                        oi_call_share=oi_walls.call_share,
                        oi_put_share=oi_walls.put_share,
                    )
                ],
            )

        self.last_levels = levels_row if quoted else None
        self.last_gex_levels = levels if quoted else None

        # Cenové alerty na úrovně (#675) — jen primární řetěz (sekundární má
        # tytéž zdi o expiraci dál, duplicitní zvonek by jen otravoval)
        if quoted and not self.secondary and self.settings.level_alert_near_steps > 0:
            if self._level_watcher is None:
                step = chain_strike_step([contract.strike for contract in self.contracts])
                self._level_watcher = LevelProximityWatcher(
                    near_points=step * self.settings.level_alert_near_steps,
                    cooldown_s=self.settings.level_alert_cooldown_s,
                )
            for proximity in self._level_watcher.observe(levels, spot=spot, now=time.monotonic()):
                await self.publisher.publish(
                    "alerts",
                    {
                        "kind": "level_proximity",
                        "symbol": self.symbol,
                        "message": (
                            f"{self.symbol}: cena {proximity.price:g} se blíží k úrovni "
                            f"{proximity.label} {proximity.level:g} "
                            f"(Δ {proximity.distance:g} b)"
                        ),
                        "ts": dt.datetime.now(dt.UTC).timestamp(),
                    },
                )

        # GEX žebřík (#244): top-N významných striků per strana — vlastní řada
        # (proměnný počet příček) + aditivní WS kanál
        if quoted:
            ladder = compute_ladder(
                gex.net_by_strike(),
                spot=spot,
                top_n=self.settings.ladder_top_n,
                min_share=self.settings.ladder_min_share,
            )
            ladder_row = LadderRow(
                ts_min=ts_min,
                call_strikes=[entry.strike for entry in ladder if entry.side == "call"],
                call_shares=[entry.share for entry in ladder if entry.side == "call"],
                put_strikes=[entry.strike for entry in ladder if entry.side == "put"],
                put_shares=[entry.share for entry in ladder if entry.side == "put"],
            )
            await asyncio.to_thread(
                self.writer.write_ladder, self.symbol, self.expiry, day, [ladder_row]
            )
            await self.publisher.publish(
                f"ladder.{self.symbol}.{self.expiry}",
                {
                    "ts_min": ts_min.isoformat(),
                    "call_strikes": ladder_row.call_strikes,
                    "call_shares": ladder_row.call_shares,
                    "put_strikes": ladder_row.put_strikes,
                    "put_shares": ladder_row.put_shares,
                },
            )

        # Flow-adjusted vrstva (ADR-0011, #222/#232): OI odhad = ranní OI +
        # α·čistý objem (buy − sell v kontraktech z midpoint testu barů, v5);
        # pod tisky (v6, ADR-0061) ranní OI + ρ·objem strany za seanci
        # (maximum kumulativu, #1602) bez znaménka toku. FA vrstva jen
        # aktivní řetěz, net měří i sekundár (vstup kalibrace α v5, #1182);
        # faktor 0 odhad vypíná. Jediný odhad (compute/flowoi.oi_estimate) sdílí
        # FA levels, FA Dyn GEX profil/pole i řadu oiest — TENTÝŽ model.
        alpha = self.fa_alpha()
        fa_oi: dict[OptionContractSpec, float] = {}
        # Po restartu uprostřed dne naváže kumulativ z partice netflow —
        # jinak by odhad začínal od nuly a zahodil celý dopolední tok
        await self._seed_net_volume(session_day)
        # Netflow a printvol jsou MĚŘENÁ data — píší se bez ohledu na α
        # (#1172): dřív visely pod `alpha > 0`, takže jakmile kalibrace
        # srazila α na 0, přestal se sbírat i její vlastní vstup a α už
        # nikdy nevyrostla. Na α závisí jen odhad (oiest, FA profily).
        # Persistence netflow (#232): kumulativ dne per strana — vstup ranní
        # kalibrace α a zpětné validace směru (znaménko net vs. ΔOI). Píše
        # i sekundární řetěz (#1182) — teprve jeho netflow má ΔOI do D+1.
        # Píše se každá sledovaná strana, i s netem 0 (#1582): explicitní 0 je
        # naměřená nula, chybějící řádek strana, která se nesleduje (restart,
        # jiný řetěz, posun pásma). Dřív strana s návratem na 0 z partice
        # zmizela a kalibrace α i navázání v rollu a po restartu vzaly její
        # poslední nenulovou hodnotu.
        # V minutě s mezerou trade větve (zdroj tisků, ADR-0057 bod 3) se
        # netflow nepíše: net ještě nese tisky částečné minuty (do řezu), které
        # vrátí až `close_minute`. Čtenáři vezmou poslední měřený řádek strany
        # a NULL číst nemusí.
        netflow_rows = [
            NetFlowRow(
                ts_min=ts_min,
                strike=spec.strike,
                right=spec.right,
                net_volume=net,
                source=tracker.source,
            )
            for spec, net in sorted(
                tracker.net_volumes().items(),
                key=lambda item: (item[0].strike, item[0].right),
            )
        ]
        if netflow_rows and tracker.minute_measured:
            await asyncio.to_thread(
                self.writer.write_netflow, self.symbol, self.expiry, day, netflow_rows
            )
        elif not tracker.minute_measured:
            # Mezera trade větve (jen zdroj tisků): netflow se nepíše, značka
            # minuty ano (ADR-0057 bod 6, #1460). Kalibrace ρ (v6, ADR-0061) ji
            # nečte, platný den pozná ze snímků; spotřebitele řeší #1667
            await asyncio.to_thread(
                self.writer.write_netgap,
                self.symbol,
                self.expiry,
                day,
                [NetGapRow(ts_min=ts_min)],
            )
        if not self.secondary:
            # Řada printvol (#1007): přírůstek objemu per kontrakt rozložený na
            # tisky a zbytek bez tisku; NULL = trade větev neběžela. Živý push
            # stejnou cestou jako oiest, ať profil nečeká na další balík.
            printvol_rows = [
                PrintVolRow(
                    ts_min=ts_min,
                    strike=spec.strike,
                    right=spec.right,
                    volume_delta=breakdown.volume_delta,
                    printed=breakdown.printed,
                    structured=breakdown.structured,
                )
                for spec, breakdown in sorted(
                    tracker.take_breakdowns().items(),
                    key=lambda item: (item[0].strike, item[0].right),
                )
            ]
            if printvol_rows:
                await asyncio.to_thread(
                    self.writer.write_printvol, self.symbol, self.expiry, day, printvol_rows
                )
                await self.publisher.publish(
                    f"printvol.{self.symbol}.{self.expiry}",
                    {
                        "ts_min": ts_min.isoformat(),
                        "rows": [
                            {
                                "strike": row.strike,
                                "right": row.right,
                                "volume_delta": row.volume_delta,
                                "printed": row.printed,
                                "structured": row.structured,
                            }
                            for row in printvol_rows
                        ],
                    },
                )
        # FA vrstva (oiest, levelsfa, gexprofilefa, gexfieldfa) se pod v6 píše
        # jen v minutě, kdy řetěz nesl objem IBKR (ADR-0057 bod 4, doplněk
        # ADR-0061): při fallbacku řetězu na tasty (volume NULL) by V zmrzlo
        # bez stáří → mezera. Mezera trade větve odhad nezastaví, V tisky
        # nenese. Pod v5 brána není (midpoint mezeru nezná, beze změny).
        fa_measured = volume_fed or not tracker.prints
        if not self.secondary and alpha > 0.0 and fa_measured and quoted:
            fa_flow = tracker.session_volume if tracker.prints else tracker.net_volume
            fa_oi = {
                spec: oi_estimate(inp.oi, fa_flow(spec), alpha)
                for inp, spec in zip(gex_inputs, gex_specs, strict=True)
            }
            # Řada oiest (#232): jen strany, kde se odhad liší od měřeného OI —
            # frontend při FA zdroji přepíše měřenou matici těmito buňkami
            oiest_rows = [
                OiEstRow(ts_min=ts_min, strike=spec.strike, right=spec.right, oi_est=fa_oi[spec])
                for inp, spec in zip(gex_inputs, gex_specs, strict=True)
                if fa_oi[spec] != inp.oi
            ]
            if oiest_rows:
                await asyncio.to_thread(
                    self.writer.write_oiest, self.symbol, self.expiry, day, oiest_rows
                )
                await self.publisher.publish(
                    f"oiest.{self.symbol}.{self.expiry}",
                    {
                        "ts_min": ts_min.isoformat(),
                        "rows": [
                            {"strike": row.strike, "right": row.right, "oi_est": row.oi_est}
                            for row in oiest_rows
                        ],
                    },
                )
            fa_inputs = [
                GexInput(strike=inp.strike, right=inp.right, gamma=inp.gamma, oi=fa_oi[spec])
                for inp, spec in zip(gex_inputs, gex_specs, strict=True)
            ]
            gex_fa = self.gex_engine.compute(fa_inputs, spot=spot, multiplier=self.multiplier)
            levels_fa = compute_levels(gex_fa.net_by_strike(), spot=spot)
            levelsfa_row = LevelsRow(
                ts_min=ts_min,
                flip=levels_fa.flip,
                call_wall=levels_fa.call_wall,
                put_wall=levels_fa.put_wall,
                centroid=levels_fa.centroid,
                total_gex=levels_fa.total_gex,
            )
            await asyncio.to_thread(
                self.writer.write_levelsfa, self.symbol, self.expiry, day, [levelsfa_row]
            )
            await self.publisher.publish(
                f"levelsfa.{self.symbol}.{self.expiry}",
                {
                    "ts_min": ts_min.isoformat(),
                    "flip": levels_fa.flip,
                    "call_wall": levels_fa.call_wall,
                    "put_wall": levels_fa.put_wall,
                    "centroid": levels_fa.centroid,
                    "total_gex": levels_fa.total_gex,
                },
            )

        # Dyn GEX profil (ADR-0009, #203): NetGEX přes cenovou mřížku obálky —
        # historie profilů je zároveň naměřený díl budoucího 2D pole
        strikes_sorted = sorted({spec.strike for spec in self.contracts})
        if len(strikes_sorted) >= 2 and profile_contracts:
            strike_step = min(
                b - a for a, b in zip(strikes_sorted, strikes_sorted[1:], strict=False) if b > a
            )
            # Settle expirace ze sdílené konvence (#511, ADR-0039 bod 2,
            # #1331, #1366) — 16:00 ET (20:00 UTC v létě, 21:00 UTC v zimě),
            # standardní kvartální třída SOQ 9:30 ET; táž hranice jako roll
            settle = self.settle()
            if settle is None:
                raise ValueError(f"nečitelná expirace {self.expiry!r}")
            # Gamma + charm + vanna jedním průchodem (#204) — sdílené d1/φ,
            # tři plochy nestojí trojnásobek. Gamma drží původní kanály/adresáře.
            profiles = greek_profiles(
                profile_contracts,
                ts_min=ts_min,
                settle=settle,
                grid_start=strikes_sorted[0],
                grid_stop=strikes_sorted[-1],
                grid_step=strike_step / 2.0,
                multiplier=self.multiplier,
            )
            self.last_profile = profiles["gamma"]
            self.last_charm_profile = profiles["charm"]
            self.last_vanna_profile = profiles["vanna"]
            for greek, profile in profiles.items():
                profile_row = GexProfileRow(
                    ts_min=ts_min,
                    grid_start=profile.grid_start,
                    grid_step=profile.grid_step,
                    values=[round(value, 1) for value in profile.values],
                )
                subdir = "gexprofile" if greek == "gamma" else f"{greek}profile"
                await asyncio.to_thread(
                    self.writer.write_gexprofile,
                    self.symbol,
                    self.expiry,
                    day,
                    [profile_row],
                    subdir=subdir,
                )
                await self.publisher.publish(
                    f"{subdir}.{self.symbol}.{self.expiry}",
                    {
                        "ts_min": ts_min.isoformat(),
                        "grid_start": profile_row.grid_start,
                        "grid_step": profile_row.grid_step,
                        "values": profile_row.values,
                    },
                )
            # Modelované pole budoucích sloupců (ADR-0009 fáze 2): drží se jen
            # poslední stav — minulé sloupce 2D módu skládá frontend z historie
            # profilů výše, budoucí z tohoto pole
            fields = greek_fields(
                profile_contracts,
                ts_min=ts_min,
                settle=settle,
                grid_start=strikes_sorted[0],
                grid_stop=strikes_sorted[-1],
                grid_step=strike_step / 2.0,
                multiplier=self.multiplier,
            )
            for greek, field in (fields or {}).items():
                flat = [round(value, 1) for column in field.values for value in column]
                field_row = GexFieldRow(
                    ts_min=ts_min,
                    grid_start=field.grid_start,
                    grid_step=field.grid_step,
                    col_start=field.col_start,
                    col_step_min=field.col_step_min,
                    col_count=len(field.values),
                    values=flat,
                )
                subdir = "gexfield" if greek == "gamma" else f"{greek}field"
                await asyncio.to_thread(
                    self.writer.write_gexfield,
                    self.symbol,
                    self.expiry,
                    day,
                    field_row,
                    subdir=subdir,
                )
                await self.publisher.publish(
                    f"{subdir}.{self.symbol}.{self.expiry}",
                    {
                        "ts_min": ts_min.isoformat(),
                        "grid_start": field_row.grid_start,
                        "grid_step": field_row.grid_step,
                        "col_start": field_row.col_start.isoformat(),
                        "col_step_min": field_row.col_step_min,
                        "col_count": field_row.col_count,
                        "values": field_row.values,
                    },
                )

            # FA Dyn GEX (#232): TENTÝŽ výpočet profilu/pole nad OI_est —
            # parametrizovaný vstup, žádná druhá implementace. Jen gamma
            # (charm/vanna FA nemá ve scope). Zapisuje se každou minutu i bez
            # rozdílu vůči měřené vrstvě, aby frontend měl souvislou FA řadu
            # od začátku dne (podklad forward-filluje poslední profil).
            if fa_oi:
                fa_contracts = [
                    replace(contract, oi=fa_oi[spec])
                    for contract, spec in zip(profile_contracts, gex_specs, strict=True)
                ]
                fa_profile = gamma_profile(
                    fa_contracts,
                    ts_min=ts_min,
                    settle=settle,
                    grid_start=strikes_sorted[0],
                    grid_stop=strikes_sorted[-1],
                    grid_step=strike_step / 2.0,
                    multiplier=self.multiplier,
                )
                fa_profile_row = GexProfileRow(
                    ts_min=ts_min,
                    grid_start=fa_profile.grid_start,
                    grid_step=fa_profile.grid_step,
                    values=[round(value, 1) for value in fa_profile.values],
                )
                await asyncio.to_thread(
                    self.writer.write_gexprofile,
                    self.symbol,
                    self.expiry,
                    day,
                    [fa_profile_row],
                    subdir="gexprofilefa",
                )
                await self.publisher.publish(
                    f"gexprofilefa.{self.symbol}.{self.expiry}",
                    {
                        "ts_min": ts_min.isoformat(),
                        "grid_start": fa_profile_row.grid_start,
                        "grid_step": fa_profile_row.grid_step,
                        "values": fa_profile_row.values,
                    },
                )
                fa_field = gamma_field(
                    fa_contracts,
                    ts_min=ts_min,
                    settle=settle,
                    grid_start=strikes_sorted[0],
                    grid_stop=strikes_sorted[-1],
                    grid_step=strike_step / 2.0,
                    multiplier=self.multiplier,
                )
                if fa_field is not None:
                    fa_flat = [round(value, 1) for column in fa_field.values for value in column]
                    fa_field_row = GexFieldRow(
                        ts_min=ts_min,
                        grid_start=fa_field.grid_start,
                        grid_step=fa_field.grid_step,
                        col_start=fa_field.col_start,
                        col_step_min=fa_field.col_step_min,
                        col_count=len(fa_field.values),
                        values=fa_flat,
                    )
                    await asyncio.to_thread(
                        self.writer.write_gexfield,
                        self.symbol,
                        self.expiry,
                        day,
                        fa_field_row,
                        subdir="gexfieldfa",
                    )
                    await self.publisher.publish(
                        f"gexfieldfa.{self.symbol}.{self.expiry}",
                        {
                            "ts_min": ts_min.isoformat(),
                            "grid_start": fa_field_row.grid_start,
                            "grid_step": fa_field_row.grid_step,
                            "col_start": fa_field_row.col_start.isoformat(),
                            "col_step_min": fa_field_row.col_step_min,
                            "col_count": fa_field_row.col_count,
                            "values": fa_field_row.values,
                        },
                    )

        # 3) FlowΔ/CumΔ minuta + 4) bary podkladu — jen aktivní expirace
        # (soubory jsou per symbol; sekundární řetěz by je duplikoval)
        if self.secondary:
            # Uzávěrka minuty i u sekundáru (#1460), řádek se zahodí: pod tisky
            # potvrdí tok a při mezeře vrátí net částečné minuty (vstup
            # kalibrace α); bez ní by tisky mezery v netu zůstaly
            tracker.close_minute(ts_min)
            if quoted:
                await self.publisher.publish(
                    f"levels.{self.symbol}.{self.expiry}", _levels_message(ts_min, levels)
                )
            logger.info(
                "Cyklus %s %s (sekundární): %d snapshotů, greeks %d/%d",
                self.symbol,
                self.expiry,
                len(rows),
                metrics.greeks_complete,
                metrics.total,
            )
            return metrics
        flow_row = tracker.close_minute(ts_min)
        if self.futures_cvd is not None and self.futures_cvd.is_tracking(self.symbol):
            # CVD podkladu do téže minuty (#829); bez registrovaného front
            # future zůstávají sloupce NULL a panel kreslí jen opční řadu.
            # Minuta s výpadkem streamu tasty je NULL i s trackerem (#2077)
            cvd_row = self.futures_cvd.close_minute(self.symbol, ts_min)
            flow_row = replace(
                flow_row,
                futures_cvd_delta=cvd_row.cvd_delta,
                futures_cvd=cvd_row.cvd,
            )
        self.last_flow = flow_row
        await asyncio.to_thread(self.writer.write_flow, self.symbol, day, [flow_row])

        # Podle dne baru, ne cyklu (#1002): bar 23:59 finalizuje cyklus 00:00
        # a pod `day` by skončil v partici D+1 vedle provizorní kopie v D
        measured = [bar for bar in bars if bar.source != BAR_SOURCE_TASTY_TRADES]
        from_tasty = [bar for bar in bars if bar.source == BAR_SOURCE_TASTY_TRADES]
        if measured:
            await asyncio.to_thread(self.writer.write_bars_by_day, self.symbol, measured)
        if from_tasty:
            # Bar z tasty dostali konzumenti (#1772); v partici leží jen provizorní
            # bar IBKR téže minuty, který by podle původu vyhrál (#1877)
            await asyncio.to_thread(
                self.writer.write_bars_by_day, self.symbol, from_tasty, overwrite=True
            )
        if gaps:
            await asyncio.to_thread(self.writer.drop_live_bars, self.symbol, gaps)
        # Provizorní bar rozdělané minuty (ADR-0005) — zapisuje se až po finálních,
        # aby ho jejich upsert nepřepsal; patří-li jiné minutě, ignoruje se.
        provisional = forming_bar if forming_bar is not None and forming_bar.ts == ts_min else None
        if provisional is not None:
            await asyncio.to_thread(self.writer.write_bars_by_day, self.symbol, [provisional])

        # 5) Push do API: stav pipeline + live kanály
        if self.push_status:
            await self.publisher.status(
                engine="online",
                connection="connected",
                port=self.settings.ibkr_port,
                greeks_complete=metrics.greeks_complete,
                greeks_total=metrics.total,
                repair_count=metrics.stale_count,
                last_tick_ts=ts_min.isoformat(),
            )
        if quoted:
            await self.publisher.publish(
                f"levels.{self.symbol}.{self.expiry}", _levels_message(ts_min, levels)
            )
        await self.publisher.publish(
            f"flow.{self.symbol}",
            {
                "ts_min": ts_min.isoformat(),
                "flow_delta": flow_row.flow_delta,
                "cum_delta": flow_row.cum_delta,
                # CVD podkladu (#829) — aditivní pole, starší klienti ignorují
                "futures_cvd_delta": flow_row.futures_cvd_delta,
                "futures_cvd": flow_row.futures_cvd,
                # Zdroj znaménka (ADR-0057 bod 8) — aditivní pole, zlom nesou řádky
                "source": flow_row.source,
            },
        )

        # Plná OHLC minuty (#127) — frontend vykreslí svíčku, ne jen linku.
        # `last` ponecháno kvůli zpětné kompatibilitě starších konzumentů.
        async def publish_bar(bar: Bar, *, final: bool) -> None:
            await self.publisher.publish(
                f"price.{self.symbol}",
                {
                    "ts": bar.ts.isoformat(),
                    "open": bar.open,
                    "high": bar.high,
                    "low": bar.low,
                    "close": bar.close,
                    "volume": bar.volume,
                    "last": bar.close,
                    # ADR-0005: rozdělaná minuta vs. uzavřený bar
                    "final": final,
                },
            )

        if bars:
            await publish_bar(bars[-1], final=True)
        if provisional is not None:
            await publish_bar(provisional, final=False)
        logger.info(
            "Cyklus %s %s: %d snapshotů, greeks %d/%d, sweep %.1fs",
            self.symbol,
            ts_min.isoformat(),
            len(rows),
            metrics.greeks_complete,
            metrics.total,
            metrics.sweep_duration_s,
        )
        return metrics
