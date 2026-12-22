"""Mapování našich kontraktů na dxFeed streamer symboly (#613).

Zdroj pravdy je chain endpoint `/futures-option-chains/{produkt}/nested` —
formát `./E2DQ26C7975:XCME` se NEskládá ručně (tradingClass kódy a měsíční
písmena se liší per série), ale čte z API a cachuje per (produkt, den).
Past z #612: futures symboly bez explicitního roku kolidují přes dekádu
(/ESU6 = 2016 i 2026) — mapa proto vždy pracuje s celým streamer symbolem
z API, nikdy s vlastní konstrukcí.
"""

import datetime as dt
import logging
from collections.abc import Callable, Hashable
from dataclasses import dataclass, field

from gexlens_engine.compute.expiry_calendar import front_contract_eligible
from gexlens_engine.compute.settle import settles_at_soq
from gexlens_engine.ibkr.discovery import OptionContractSpec
from gexlens_engine.tasty.session import TastySession
from gexlens_engine.ticker import is_futures, parse_ticker, symbol_root

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ChainSymbols:
    """Mapa (expirace YYYYMMDD, strike, strana) → streamer symbol.

    Futures mají na jedno datum i víc tříd: 18. 12. 2026 kvartální `ES`
    (vypořádání v SOQ, obchod končí 9:30 ET) a týdenní `EW3` (16:00 ET). Do
    #2062 vyhrála v mapě bez třídy ta, kterou API vrátilo později, a tisky
    CumΔ šly z jiného kontraktu, než sbírá IBKR. Kontrakt s trading class
    proto hledá `streamer_symbol` v `by_class`; `by_contract` zůstává pro
    pohledy nad celým řetězem s pořadím tříd podle `_class_order`.
    """

    product: str
    day: dt.date
    by_contract: dict[tuple[str, float, str], str]
    #: (expirace, trading class = `option-root-symbol`, strike, strana); jen futures
    by_class: dict[tuple[str, str, float, str], str] = field(default_factory=dict)

    def streamer_symbol(self, spec: OptionContractSpec) -> str | None:
        if self.by_class and spec.trading_class:
            # Třída, kterou tasty na to datum nemá, je mezera, ne jiný kontrakt
            return self.by_class.get((spec.expiry, spec.trading_class, spec.strike, spec.right))
        return self.by_contract.get((spec.expiry, spec.strike, spec.right))


@dataclass(frozen=True)
class TastyFuture:
    """Futures kontrakt z `/instruments/futures` — definice pro degradovaný start (#1986)."""

    #: tasty symbol (`/ESH7`); na něj odkazuje `underlying-symbol` opčních expirací
    symbol: str
    #: burzovní kód (`ESH7`) = IBKR `localSymbol`
    exchange_symbol: str
    last_trade_date: dt.date
    #: `notional-multiplier` (50.0 u ES, 20.0 u NQ) = IBKR `multiplier`
    multiplier: float
    #: burza produktu (`CME`) = IBKR `exchange` futures i opcí
    exchange: str
    #: kód produktu (`ES`) = IBKR `tradingClass` futures
    product_code: str


@dataclass(frozen=True)
class TastyExpiration:
    """Expirace opčního řetězu z nested endpointu — definice pro degradovaný start (#1986)."""

    #: `option-root-symbol` (`EW3`) = IBKR `tradingClass` opcí (ověřeno 14. 12. 2026, 49/49)
    trading_class: str
    #: tasty symbol podkladu (`/ESH7`)
    underlying: str
    expiry: str  # YYYYMMDD
    strikes: tuple[float, ...]


@dataclass(frozen=True)
class TastyDefinitions:
    """Poslední načtené definice produktu z tasty: futures kontrakty a opční expirace."""

    futures: tuple[TastyFuture, ...]
    expirations: tuple[TastyExpiration, ...]
    #: Kdy se načetl opční řetěz (denní obnova `SymbolMap.chain`)
    fetched_at: dt.datetime


def _parse_future(item: dict[str, object]) -> TastyFuture | None:
    """Futures kontrakt z položky `/instruments/futures`; neúplná položka → None."""
    product = item.get("future-product")
    product_info = product if isinstance(product, dict) else {}
    try:
        last = dt.date.fromisoformat(
            str(item.get("last-trade-date") or item["expiration-date"])[:10]
        )
        multiplier = float(str(item["notional-multiplier"]))
    except (KeyError, ValueError):
        return None
    symbol = str(item.get("symbol") or "")
    exchange_symbol = str(item.get("exchange-symbol") or "")
    exchange = str(product_info.get("exchange") or item.get("exchange") or "")
    code = str(product_info.get("code") or item.get("product-code") or "")
    if not (symbol and exchange_symbol and exchange and code):
        return None
    return TastyFuture(symbol, exchange_symbol, last, multiplier, exchange, code)


def _parse_expiration(expiration: dict[str, object]) -> TastyExpiration | None:
    """Expirace nested řetězu bez streamer symbolů; neúplná → None."""
    root = str(expiration.get("option-root-symbol") or "")
    underlying = str(expiration.get("underlying-symbol") or "")
    expiry = str(expiration.get("expiration-date") or "").replace("-", "")
    raw_strikes = expiration.get("strikes")
    if not (root and underlying and len(expiry) == 8 and isinstance(raw_strikes, list)):
        return None
    try:
        strikes = tuple(sorted(float(strike["strike-price"]) for strike in raw_strikes))
    except (KeyError, TypeError, ValueError):
        return None
    return TastyExpiration(root, underlying, expiry, strikes)


def front_epoch(pipeline_generation: int | None, today: dt.date) -> tuple[str, int | dt.date]:
    """Kdy tasty znovu vyhodnotí roll pravidlo front future (#1991, směr c).

    Při každém založení IBKR pipeline (roll v settle, restart pipeline), bez
    běžící pipeline při změně dne UTC. Od IBKR se nebere nic o kontraktu, jen
    okamžik: obě strany použijí totéž pravidlo (`front_contract_eligible`)
    s týmž dnem UTC, takže dojdou ke stejné expiraci, každá se svými tickery.
    Změna dne při běžící pipeline vyhodnocení nespouští: IBKR roluje až
    v settle, tasty by v roll date přešla o půlnoci UTC, asi 21 h před IBKR.
    """
    if pipeline_generation is not None:
        return ("pipeline", pipeline_generation)
    return ("den", today)


def _class_order(expiration: dict[str, object], product: str) -> tuple[bool, str]:
    """Pořadí zápisu expirace do `by_contract`: pozdější má při shodě data přednost (#2062).

    Třída vypořádaná v SOQ jde první, takže ji přepíše týdenní třída téhož
    data, kterou po rollu sbírá pipeline (ADR-0039 bod 1, #1366). Zbytek jde
    abecedně podle kořene, aby mapa nezávisela na pořadí v odpovědi API.
    """
    root = str(expiration.get("option-root-symbol") or "")
    day = _expiration_date(expiration)
    soq = day is not None and settles_at_soq(day, root, product)
    return (not soq, root)


def _expiration_date(item: dict[str, object]) -> dt.date | None:
    """`expiration-date` kontraktu z tasty API; nečitelné → None."""
    try:
        return dt.date.fromisoformat(str(item["expiration-date"])[:10])
    except (KeyError, ValueError):
        return None


@dataclass(frozen=True)
class _FrontFuture:
    symbol: str
    # Expirace kontraktu z tasty API; None = akcie/ETF/index bez expirace
    expiry: dt.date | None
    # Okamžik vyhodnocení (`front_epoch`); jiný při dotazu = vyhodnotit znovu
    epoch: Hashable


class SymbolMap:
    """Denní cache chain map per produkt; obnova při změně dne."""

    def __init__(
        self,
        session: TastySession,
        *,
        front_roll_days: int = 8,
        clock: Callable[[], dt.datetime] = lambda: dt.datetime.now(dt.UTC),
    ) -> None:
        self._session = session
        self._cache: dict[str, ChainSymbols] = {}
        # Front future platí pro epochu volajícího (#1991): do #1991 se plnil
        # jednou za běh procesu a roll v settle tasty minula až do restartu
        self._front_future: dict[str, _FrontFuture] = {}
        # Roll pravidlo (#1189): stejný kontrakt jako IBKR pipeline
        self._front_roll_days = front_roll_days
        # Den roll pravidla v UTC, stejně jako `_resolve_front_future` IBKR
        self._clock = clock
        # Definice pro degradovaný start bez IBKR (#1986) per kořen futures produktu
        self._futures: dict[str, tuple[TastyFuture, ...]] = {}
        self._expirations: dict[str, tuple[tuple[TastyExpiration, ...], dt.datetime]] = {}

    def definitions(self, product: str) -> TastyDefinitions | None:
        """Poslední načtené futures a opční expirace produktu (#1986); dokud nejsou obojí, None."""
        root = symbol_root(product)
        futures = self._futures.get(root)
        expirations = self._expirations.get(root)
        if not futures or expirations is None:
            return None
        return TastyDefinitions(futures, expirations[0], expirations[1])

    def front_expiry(self, product: str) -> dt.date | None:
        """Expirace naposledy vybraného front kontraktu; pojistka shody s IBKR (#1991)."""
        cached = self._front_future.get(product)
        return cached.expiry if cached is not None else None

    async def front_future(self, product: str, *, epoch: Hashable = None) -> str | None:
        """Streamer symbol front kontraktu podkladu — zdroj spotu při fallbacku (#614).

        Symbol se **nesestavuje**, čte se z API: past z #612 je, že futures kód
        bez explicitního roku koliduje přes dekádu (`/ESU6` = 2016 i 2026).
        API vrací `/ESU26:XCME`, kde je rok jednoznačný.

        Front kontrakt = nejbližší nepropadlá expirace mezi aktivními. Pole
        `active-month` se u některých produktů neplní, takže se na něj nedá
        spolehnout a rozhoduje datum.

        Výsledek platí, dokud volající předává tutéž `epoch` (`front_epoch`,
        #1991); bez ní platí do konce procesu (akcie a ETF podkladů plánu).
        """
        cached = self._front_future.get(product)
        if cached is not None and cached.epoch == epoch:
            return cached.symbol
        # `product` je ticker pipeline: kořen (ES) nebo pinovaný kontrakt (ESU6, #1191)
        ticker = parse_ticker(product)
        if not is_futures(ticker.root):
            # Akcie / ETF / index (#206): podklad je symbol sám — dxFeed kotuje
            # SPY, KO i SPX pod holým symbolem (ověřeno sondou 23. 8. 2026)
            self._front_future[product] = _FrontFuture(ticker.root, None, epoch)
            logger.info("tasty podklad %s: %s (akcie/ETF/index)", product, ticker.root)
            return ticker.root
        payload = await self._session.get_json(f"/instruments/futures?product-code={ticker.root}")
        items = [
            item
            for item in payload.get("data", {}).get("items", [])
            if item.get("streamer-symbol") and item.get("expiration-date")
        ]
        if not items:
            logger.warning("tasty: pro %s nevrátilo API žádný futures kontrakt", product)
            return None
        parsed = tuple(future for future in map(_parse_future, items) if future is not None)
        if parsed:
            self._futures[ticker.root] = parsed
        if ticker.pinned:
            # tasty `symbol` je "/ESU6" — přesně pinovaný kontrakt, bez roll pravidla
            pinned = [item for item in items if str(item.get("symbol")) == f"/{ticker.symbol}"]
            if not pinned:
                logger.warning("tasty: kontrakt %s v produktu %s není", product, ticker.root)
                return None
            symbol = str(pinned[0]["streamer-symbol"])
            self._front_future[product] = _FrontFuture(symbol, _expiration_date(pinned[0]), epoch)
            logger.info(
                "tasty pinovaný kontrakt %s: %s (expirace %s)",
                product,
                symbol,
                pinned[0].get("expiration-date"),
            )
            return symbol
        today = self._clock().date()
        eligible = []
        for item in items:
            last = _expiration_date(item)
            if last is not None and front_contract_eligible(last, today, self._front_roll_days):
                eligible.append(item)
        if not eligible:
            logger.warning("tasty: pro %s není kontrakt nad roll oknem — beru nejbližší", product)
            eligible = items
        nearest = min(eligible, key=lambda item: str(item["expiration-date"]))
        symbol = str(nearest["streamer-symbol"])
        self._front_future[product] = _FrontFuture(symbol, _expiration_date(nearest), epoch)
        logger.info(
            "tasty front future %s: %s (expirace %s)",
            product,
            symbol,
            nearest.get("expiration-date"),
        )
        return symbol

    async def chain(self, product: str, today: dt.date) -> ChainSymbols:
        # Řetěz je per produkt (kořen): pinovaný ticker (ESU6) sdílí cache s ES (#1191)
        product = symbol_root(product)
        cached = self._cache.get(product)
        if cached is not None and cached.day == today:
            return cached
        if is_futures(product):
            payload = await self._session.get_json(f"/futures-option-chains/{product}/nested")
            groups = payload["data"].get("option-chains", [])
        else:
            # Equity/index nested chain (#206): stejný tvar expirací a striků,
            # jen pod `data.items` (sonda 23. 8. 2026: SPY 32 expirací, SPX 60, KO 17)
            payload = await self._session.get_json(f"/option-chains/{product}/nested")
            groups = payload["data"].get("items", [])
        by_contract: dict[tuple[str, float, str], str] = {}
        by_class: dict[tuple[str, str, float, str], str] = {}
        expirations = [
            expiration for group in groups for expiration in group.get("expirations", [])
        ]
        definitions: list[TastyExpiration] = []
        if is_futures(product):
            definitions = [
                parsed
                for expiration in expirations
                if (parsed := _parse_expiration(expiration)) is not None
            ]
            expirations = sorted(
                expirations, key=lambda expiration: _class_order(expiration, product)
            )
        for expiration in expirations:
            expiry = str(expiration.get("expiration-date", "")).replace("-", "")
            root = str(expiration.get("option-root-symbol") or "") if is_futures(product) else ""
            for strike in expiration.get("strikes", []):
                price = float(strike["strike-price"])
                for right, key in (("C", "call-streamer-symbol"), ("P", "put-streamer-symbol")):
                    streamer = strike.get(key)
                    if not streamer:
                        continue
                    by_contract[(expiry, price, right)] = str(streamer)
                    if root:
                        by_class[(expiry, root, price, right)] = str(streamer)
        chain = ChainSymbols(product=product, day=today, by_contract=by_contract, by_class=by_class)
        self._cache[product] = chain
        if definitions:
            self._expirations[product] = (tuple(definitions), self._clock())
        logger.info(
            "tasty chain %s: %d kontraktů, %d expirací (%d dvojic třída × expirace)",
            product,
            len(by_contract),
            len({key[0] for key in by_contract}),
            len({key[:2] for key in by_class}),
        )
        return chain
