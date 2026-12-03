"""ChainDiscovery (SPEC 3.2): enumerace opčních řetězců, expirací a pásma strikes.

Discovery je čistě popisná vrstva — vrací specifikace kontraktů; kvalifikaci
(conId) a subskripce řeší SubscriptionScheduler (issue #7). Politika
auto-rozšíření pásma je zdůvodněna v docs/adr/0002-strike-band-expansion.md.
"""

import logging
from collections.abc import Awaitable, Collection, Sequence
from dataclasses import dataclass
from typing import Protocol

from gexlens_engine.config import Settings
from gexlens_engine.ticker import symbol_root

logger = logging.getLogger(__name__)

# Mapování secType podkladu → secType opce (SPEC 3.2: ES futures → FOP, akcie/indexy → OPT)
_OPTION_SEC_TYPE = {"FUT": "FOP", "STK": "OPT", "IND": "OPT"}


@dataclass(frozen=True)
class Underlying:
    """Podkladový instrument, nad kterým se hledají opční řetězce."""

    symbol: str
    sec_type: str  # FUT | STK | IND
    exchange: str  # CME pro ES futures, SMART pro akcie/indexy
    con_id: int


@dataclass(frozen=True)
class ExpiryInfo:
    """Jedna kombinace tradingClass × expirace (položka selektoru expirace v UI)."""

    trading_class: str
    expiry: str  # YYYYMMDD
    exchange: str
    multiplier: str
    strikes: tuple[float, ...]


@dataclass(frozen=True)
class StrikeBand:
    """Pásmo strikes jako denní obálka [low, high] (SPEC 3.2, ADR-0002).

    Obálka se během dne nikdy nezužuje ani neposouvá — jen roste; reset na
    spot ± strike_range_points dělá volající na začátku obchodního dne.
    """

    strikes: tuple[float, ...]
    low: float
    high: float

    @property
    def width(self) -> float:
        return self.high - self.low


@dataclass(frozen=True)
class BandExpansion:
    """Výsledek auto-rozšíření: nová obálka + co se stalo (pro UI/alerty)."""

    band: StrikeBand
    expanded: bool
    # Strop šířky dosažen — obálka se posouvá za spotem a vzdálený okraj se
    # obětuje; jediný moment, kdy se křídlo ztrácí (alert do UI)
    capped: bool


@dataclass(frozen=True)
class OptionContractSpec:
    """Specifikace jednoho opčního kontraktu pásma (vstup pro kvalifikaci a subskripce)."""

    symbol: str
    sec_type: str  # FOP | OPT
    expiry: str
    strike: float
    right: str  # C | P
    exchange: str
    trading_class: str
    multiplier: str


class OptionChainLike(Protocol):
    """Strukturální podoba ib_async.OptionChain (atributy záměrně v camelCase).

    Členy jsou read-only properties, aby protokol splnily i dataclassy
    s konkrétnějšími typy kolekcí (list vs. Collection).
    """

    @property
    def exchange(self) -> str: ...

    @property
    def tradingClass(self) -> str: ...

    @property
    def multiplier(self) -> str: ...

    @property
    def expirations(self) -> Collection[str]: ...

    @property
    def strikes(self) -> Collection[float]: ...


class ChainClientLike(Protocol):
    """Minimální rozhraní klienta pro discovery (mock: gexlens_engine.ibkr.mock.MockIB)."""

    def reqSecDefOptParamsAsync(
        self,
        underlyingSymbol: str,
        futFopExchange: str,
        underlyingSecType: str,
        underlyingConId: int,
    ) -> Awaitable[Sequence[OptionChainLike]]: ...


def option_sec_type(underlying_sec_type: str) -> str:
    try:
        return _OPTION_SEC_TYPE[underlying_sec_type]
    except KeyError as exc:
        raise ValueError(
            f"Nepodporovaný secType podkladu: {underlying_sec_type!r} (očekávám FUT/STK/IND)"
        ) from exc


def band_between(strikes: Collection[float], low: float, high: float) -> StrikeBand:
    """Obálka [low, high] se strikes, které do ní padají."""
    chosen = tuple(k for k in sorted(strikes) if low <= k <= high)
    return StrikeBand(strikes=chosen, low=low, high=high)


def select_band(strikes: Collection[float], spot: float, range_points: float) -> StrikeBand:
    """Výchozí denní obálka: spot ± range_points (reset na začátku obchodního dne)."""
    return band_between(strikes, spot - range_points, spot + range_points)


def band_covering(
    strikes: Collection[float], band: StrikeBand, held: Collection[float]
) -> StrikeBand:
    """Obálka rozšířená o striky, které řetěz už drží (grow-only, ADR-0002).

    Roll v settle (#1460, varianta C): nový aktivní runtime řetězu D+1 začíná
    v `initial_band` kolem spotu, sekundár D+1 ale přes den rostl za cenou.
    Pásmo řetězu proto přes roll jen roste — strany, které sekundár měřil,
    dostávají tisky i kotace dál až do řezu dne. Prázdné `held` obálku nemění.
    """
    if not held:
        return band
    low, high = min(band.low, min(held)), max(band.high, max(held))
    if (low, high) == (band.low, band.high):
        return band
    return band_between(strikes, low, high)


def restored_band(
    strikes: Collection[float], held: Collection[float], max_width: float
) -> StrikeBand | None:
    """Denní obálka navázaná ze striků, které pipeline téže seance naposled držela (#1849).

    Start uprostřed seance (#1940) dřív postavil obálku znovu kolem spotu: 3. 12. 2026
    ES z 7215–7615 na 7125–7525 a levels skočily bez tržní příčiny (total_gex 0DTE
    +61 → −340, put wall 7250 → 7175). Obálka se navazuje přesně, ne sjednocením
    s pásmem kolem spotu, protože sjednocení by přidalo tytéž striky a skok zopakovalo.
    Ke spotu ji dál roztahuje `maybe_expand`. None = není z čeho navázat, nebo by
    obálka byla širší než strop `strike_range_max_points` (cizí řádky v minutě,
    třeba extended větev tasty při předání): sweep nad ní by přetáhl minutu (#1337).
    """
    if not held:
        return None
    low, high = min(held), max(held)
    if high - low > max_width:
        return None
    return band_between(strikes, low, high)


def should_expand(band: StrikeBand, spot: float, threshold: float) -> bool:
    """True, pokud se spot přiblížil k okraji obálky na méně než threshold × šířka."""
    return (spot - band.low) < threshold * band.width or (band.high - spot) < threshold * band.width


def build_contracts(
    underlying: Underlying, info: ExpiryInfo, band: StrikeBand
) -> list[OptionContractSpec]:
    """Kompletní seznam kontraktů pásma: každý strike × C/P."""
    sec_type = option_sec_type(underlying.sec_type)
    return [
        OptionContractSpec(
            symbol=underlying.symbol,
            sec_type=sec_type,
            expiry=info.expiry,
            strike=strike,
            right=right,
            exchange=info.exchange,
            trading_class=info.trading_class,
            multiplier=info.multiplier,
        )
        for strike in band.strikes
        for right in ("C", "P")
    ]


class ChainDiscovery:
    """Enumerace řetězců přes reqSecDefOptParams + správa pásma strikes."""

    def __init__(self, client: ChainClientLike, settings: Settings) -> None:
        self._client = client
        self._settings = settings

    async def discover(self, underlying: Underlying) -> list[ExpiryInfo]:
        """Vrátí všechny dvojice tradingClass × expirace, seřazené podle expirace.

        FOP se filtruje na burzu podkladu (CME), OPT na agregát SMART (SPEC 3.2).
        """
        fut_fop_exchange = underlying.exchange if underlying.sec_type == "FUT" else ""
        # Ticker může být pinovaný kontrakt (ESU6, #1191) — IBKR chce kořen produktu;
        # řetěz konkrétního kontraktu určuje `con_id` podkladu
        chains = await self._client.reqSecDefOptParamsAsync(
            symbol_root(underlying.symbol),
            fut_fop_exchange,
            underlying.sec_type,
            underlying.con_id,
        )
        wanted_exchange = underlying.exchange if underlying.sec_type == "FUT" else "SMART"
        infos: list[ExpiryInfo] = []
        for chain in chains:
            if chain.exchange != wanted_exchange:
                continue
            strikes = tuple(sorted(chain.strikes))
            for expiry in sorted(chain.expirations):
                infos.append(
                    ExpiryInfo(
                        trading_class=chain.tradingClass,
                        expiry=expiry,
                        exchange=chain.exchange,
                        multiplier=chain.multiplier,
                        strikes=strikes,
                    )
                )
        infos.sort(key=lambda info: (info.expiry, info.trading_class))
        return infos

    def initial_band(self, info: ExpiryInfo, spot: float) -> StrikeBand:
        return select_band(info.strikes, spot, self._settings.strike_range_points)

    def maybe_expand(self, info: ExpiryInfo, band: StrikeBand, spot: float) -> BandExpansion:
        """Auto-rozšíření obálky (SPEC 3.2, ADR-0002: grow-only).

        Když se spot přiblíží k okraji na < threshold šířky, prodlouží se JEN
        ten okraj, ke kterému se blíží (na spot ± strike_range_points) — druhá
        strana zůstává a křídla se neztrácejí. Šířku omezuje
        strike_range_max_points: při dosažení stropu se obálka posouvá za
        spotem a vzdálený okraj se obětuje (capped=True → alert do UI).
        """
        if not should_expand(band, spot, self._settings.strike_range_expand_threshold):
            return BandExpansion(band=band, expanded=False, capped=False)

        reach = self._settings.strike_range_points
        low = min(band.low, spot - reach)
        high = max(band.high, spot + reach)

        capped = False
        max_width = self._settings.strike_range_max_points
        if high - low > max_width:
            capped = True
            # Posouvá se jen aktivní okraj — druhý se dotáhne na strop šířky
            if spot + reach > band.high:
                low = high - max_width
            else:
                high = low + max_width
            logger.warning(
                "Obálka strikes dosáhla stropu %g b — posouvám a obětuji vzdálený okraj "
                "(nová obálka %g–%g)",
                max_width,
                low,
                high,
            )

        new_band = band_between(info.strikes, low, high)
        return BandExpansion(band=new_band, expanded=True, capped=capped)
