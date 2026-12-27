"""Produkční adaptéry nad ib_async pro runtime (mimo CI — CLAUDE.md pravidlo 4).

Implementují protokoly z scheduleru/OI archivu/hot zóny nad skutečným TWS/Gateway
spojením a HTTP publisher do API serveru.
"""

import asyncio
import datetime as dt
import logging
import math
import time
from typing import Any, cast

import httpx
from ib_async import IB, Contract, Future, FuturesOption, Option, RealTimeBarList

from gexlens_engine.ibkr.discovery import OptionContractSpec
from gexlens_engine.ibkr.lines import LineGauge
from gexlens_engine.ibkr.scheduler import PartialQuote, QuoteSnapshot
from gexlens_engine.ibkr.subscription import ReqIdTombstones, contract_label
from gexlens_engine.ibkr.underlying import Bar
from gexlens_engine.runtime import PublisherLike
from gexlens_engine.storage.oi_archive import ContractSnapshot, OIMiss
from gexlens_engine.ticker import symbol_root

logger = logging.getLogger(__name__)

#: Strop kvalifikace kontraktu (sec-def) — jinak při mrtvé farmě visí navždy
QUALIFY_TIMEOUT_S = 20.0
#: Po timeoutu se sec-def považuje za mrtvou a další kvalifikace selhávají
#: hned: OI archiv kvalifikuje po dávkách 80 kontraktů a 5 dávek × 20 s by
#: degradovaný start (#1153) natáhlo o 100 s per symbol
QUALIFY_DEAD_FOR_S = 60.0


def spec_to_contract(spec: OptionContractSpec) -> Contract:
    # Ticker pipeline může být pinovaný kontrakt (ESU6, #1191) — IBKR chce kořen
    if spec.sec_type == "FOP":
        return FuturesOption(
            symbol_root(spec.symbol),
            spec.expiry,
            spec.strike,
            spec.right,
            spec.exchange,
            tradingClass=spec.trading_class,
        )
    return Option(symbol_root(spec.symbol), spec.expiry, spec.strike, spec.right, spec.exchange)


def _valid(value: float | None) -> bool:
    return value is not None and not math.isnan(value)


def count_ib_lines(ib: IB) -> int:
    """Aktivní market data lines dle registru ib_async (#630).

    reqMktData tickery + realtime bars streamy — obojí u IBKR čerpá linku.
    Broad tape NEWS pásky (BRFG, DJNL) jdou mimo registr (raw client) a nepočítají
    se. Zda linku berou, není změřeno: 9. 10. 2026 dostalo 250 FOP tick i v 30s okně
    s 2 páskami i bez nich, strop nebyl dosažen (#1477, `scripts/lines_probe.py --news`).
    Do rozhodnutí #1479 platí rozpočet `market_data_lines`; pokud pásky linku berou,
    je obsazenost podhodnocená o 2. Tick-by-tick má vlastní limit (ADR-0001), nepočítá se.
    """
    mkt_data = len(ib.wrapper.ticker2ReqId.get("mktData", {}))
    bars = sum(
        1 for sub in ib.wrapper.reqId2Subscriber.values() if isinstance(sub, RealTimeBarList)
    )
    return mkt_data + bars


class IbQuoteStreamer:
    """QuoteStreamerLike nad reqMktData: subskribce → kompletní sada → odsubskribce.

    Čerstvost (#1088): ib_async drží `Ticker` per conId napříč subskripcemi
    (`Wrapper.startTicker` vrací existující objekt i s hodnotami z minula,
    `cancelMktData` je nemaže). Bez kontroly by kontrakt, pro který TWS nic
    nepošle (např. 354 „not subscribed" doručené až po odhlášení), prošel jako
    kompletní se starými čísly. Proto se hodnoty přijímají jen tehdy, když po
    requestu dorazil aspoň jeden tick (`ticker.time` se posune — nastavuje ho
    wrapper po každé dávce ticků). TWS po subskripci posílá aktuální snapshot
    bid/ask/last/greeks i bez změny ceny, takže živý kontrakt tím neutrpí.
    """

    def __init__(
        self,
        ib: IB,
        line_gauge: LineGauge | None = None,
        tombstones: ReqIdTombstones | None = None,
    ) -> None:
        self._ib = ib
        self._line_gauge = line_gauge
        self._tombstones = tombstones
        self._qualified: dict[OptionContractSpec, Contract] = {}
        # monotonic čas posledního timeoutu kvalifikace; None = farma odpovídá
        self._qualify_dead_since: float | None = None

    def remember(self, ticker: Any, contract: Contract) -> None:
        """Náhrobek reqId → kontrakt hned při requestu (#1088, viz ReqIdTombstones.put)."""
        if self._tombstones is None:
            return
        registry = getattr(getattr(self._ib, "wrapper", None), "ticker2ReqId", {})
        req_id = registry.get("mktData", {}).get(ticker)
        if req_id is None:
            return
        self._tombstones.put(
            int(req_id),
            contract_label(contract),
            str(getattr(contract, "symbol", "") or ""),
            now=time.monotonic(),
        )

    async def _contract(self, spec: OptionContractSpec) -> Contract | None:
        result = await self._qualify(spec)
        return None if isinstance(result, OIMiss) else result

    async def _qualify(self, spec: OptionContractSpec) -> Contract | OIMiss:
        """Kvalifikovaný kontrakt, nebo proč není (#2014).

        `OIMiss.UNKNOWN`: IBKR odpověděl a kontrakt nezná (bez `conId`, Error 200
        „No security definition“) — striky třídy se sjednocují přes expirace
        (`reqSecDefOptParams`), takže univerzum nese i neexistující kontrakty.
        `OIMiss.UNQUALIFIED`: odpověď nepřišla (sec-def farma mlčí, socket dolů);
        o existenci kontraktu nic neříká.
        """
        cached = self._qualified.get(spec)
        if cached is not None:
            return cached
        dead_since = self._qualify_dead_since
        if dead_since is not None and time.monotonic() - dead_since < QUALIFY_DEAD_FOR_S:
            return OIMiss.UNQUALIFIED  # farma před chvílí mlčela — nečekat znovu 20 s
        try:
            # Kvalifikace jde přes sec-def farmu; při Error 1100 (souběh
            # s mobilem) neodpoví nikdy a bez stropu visí celý OI archiv
            # i setup pipeline (#1153: engine 14. 9. stál 10 min bez cyklů)
            results = cast(
                "list[Contract | None]",
                await asyncio.wait_for(
                    self._ib.qualifyContractsAsync(spec_to_contract(spec)),
                    timeout=QUALIFY_TIMEOUT_S,
                ),
            )
        except (TimeoutError, ConnectionError):
            # ConnectionError = API socket dolů (Gateway vyhozená souběhem
            # s mobilem): totéž co mrtvá farma, jen bez čekání — bez odchycení
            # by OI archiv zalogoval traceback per kontrakt
            if (
                self._qualify_dead_since is None
                or time.monotonic() - self._qualify_dead_since >= QUALIFY_DEAD_FOR_S
            ):
                logger.warning(
                    "Kvalifikace %s timeout (%.0f s) — sec-def farma mlčí, dalších %.0f s "
                    "se kontrakty nekvalifikují",
                    spec,
                    QUALIFY_TIMEOUT_S,
                    QUALIFY_DEAD_FOR_S,
                )
            self._qualify_dead_since = time.monotonic()
            return OIMiss.UNQUALIFIED
        self._qualify_dead_since = None
        first = results[0] if results else None
        if first is None or not first.conId:
            return OIMiss.UNKNOWN
        self._qualified[spec] = first
        return first

    async def fetch_quote(
        self, spec: OptionContractSpec, timeout_s: float
    ) -> QuoteSnapshot | PartialQuote | None:
        contract = await self._contract(spec)
        if contract is None:
            return None
        ticker = self._ib.reqMktData(contract, "", False, False)
        self.remember(ticker, contract)
        if self._line_gauge is not None:
            self._line_gauge.sample()
        # Čas posledního ticku PŘED touto subskripcí (#1088): dokud se neposune,
        # jsou hodnoty v tickeru z minulé subskripce, ne z téhle
        stale_time = ticker.time
        try:
            deadline = asyncio.get_running_loop().time() + timeout_s
            while asyncio.get_running_loop().time() < deadline:
                await asyncio.sleep(0.25)
                if ticker.time == stale_time:
                    continue
                greeks = ticker.modelGreeks
                if greeks is None:
                    continue
                delta = greeks.delta
                gamma = greeks.gamma
                quotes_ok = _valid(ticker.bid) and _valid(ticker.ask)
                if not (quotes_ok and _valid(delta) and _valid(gamma)):
                    continue
                assert delta is not None and gamma is not None  # _valid výše
                iv = greeks.impliedVol
                theta = greeks.theta
                vega = greeks.vega
                return QuoteSnapshot(
                    bid=ticker.bid,
                    ask=ticker.ask,
                    last=ticker.last if _valid(ticker.last) else (ticker.bid + ticker.ask) / 2,
                    # Objem bez ticku = neměřeno, ne nula (#1835): čerstvý ticker po
                    # startu procesu nese NaN, dokud tick objemu nedorazí; 0,0 se
                    # pak stalo referencí a návrat kumulativu duchovým přírůstkem
                    volume=ticker.volume if _valid(ticker.volume) else None,
                    iv=iv if iv is not None and _valid(iv) else 0.0,
                    delta=delta,
                    gamma=gamma,
                    theta=theta if theta is not None and _valid(theta) else 0.0,
                    vega=vega if vega is not None and _valid(vega) else 0.0,
                )
            # Timeout bez modelGreeks (#547): kotace můžou žít i tak — TWS
            # opční model umí pro část striků trvale mlčet (7. 8.: ATM pásmo
            # NQ QN1). Částečná kotace umožní scheduleru dopočítat vlastní
            # BS greeks místo věčně nekompletního striku. Ale jen čerstvá (#1088).
            if ticker.time != stale_time and _valid(ticker.bid) and _valid(ticker.ask):
                return PartialQuote(
                    bid=ticker.bid,
                    ask=ticker.ask,
                    last=ticker.last if _valid(ticker.last) else (ticker.bid + ticker.ask) / 2,
                    volume=ticker.volume if _valid(ticker.volume) else None,
                )
            return None
        finally:
            self._ib.cancelMktData(contract)


# Po přečtení OI se na model greeks čeká už jen krátce (#519) — u nelikvidních
# striků model nemusí tikat vůbec a natahovat kvůli němu ranní průchod nechceme
SNAPSHOT_GREEKS_GRACE_S = 2.0


class IbOIFetcher:
    """OIFetcherLike: generic tick 101 (call/put OI) — funguje pro OPT i FOP.

    Tick 588 (futures OI) na FOP kontraktech nedodává nic (změřeno živě,
    issue #65/ADR-0001); tick 101 vrací callOpenInterest/putOpenInterest.
    Hodnota se čte podle strany kontraktu — druhá strana bývá validní 0.0
    a nesmí se zaměnit.

    Od #519 se z téže subskripce opportunisticky čte i IV, model greeks
    a závěrečná prémie — kontrakt je stejně přihlášený, hodnoty jsou zdarma.
    Ranní bid/ask se záměrně nečte (předotevírací spready lžou o likviditě).
    """

    def __init__(self, ib: IB, streamer: IbQuoteStreamer) -> None:
        self._ib = ib
        self._streamer = streamer

    async def fetch_snapshot(
        self, spec: OptionContractSpec, timeout_s: float
    ) -> ContractSnapshot | OIMiss:
        contract = await self._streamer._qualify(spec)  # sdílená kvalifikační cache
        if isinstance(contract, OIMiss):
            return contract
        ticker = self._ib.reqMktData(contract, "101", False, False)
        self._streamer.remember(ticker, contract)
        if self._streamer._line_gauge is not None:
            self._streamer._line_gauge.sample()
        stale_time = ticker.time  # čerstvost jako u kotací (#1088)
        try:
            loop = asyncio.get_running_loop()
            deadline = loop.time() + timeout_s
            oi: float | None = None
            while loop.time() < deadline:
                await asyncio.sleep(0.25)
                if ticker.time == stale_time:
                    continue
                value = (
                    getattr(ticker, "callOpenInterest", None)
                    if spec.right == "C"
                    else getattr(ticker, "putOpenInterest", None)
                )
                if _valid(value):
                    oi = float(value)  # type: ignore[arg-type]
                    break
            if oi is None:
                # Důvod do řádku dávky (#1650): ticky bez OI = IBKR posílá 101
                # pozdě nebo vůbec; žádný tick = request neodešel nebo smyčka stála
                return OIMiss.NO_TICK if ticker.time == stale_time else OIMiss.NO_OI
            # Grace na greeks (#519): OI často dorazí dřív než model — krátké
            # dočkání, ale nikdy přes původní deadline
            grace_end = min(deadline, loop.time() + SNAPSHOT_GREEKS_GRACE_S)
            while ticker.modelGreeks is None and loop.time() < grace_end:
                await asyncio.sleep(0.25)
            greeks = ticker.modelGreeks
            close = float(ticker.close) if _valid(ticker.close) else None

            def clean(value: float | None) -> float | None:
                return float(value) if value is not None and _valid(value) else None

            if greeks is None:
                return ContractSnapshot(oi=oi, close_prem=close)
            return ContractSnapshot(
                oi=oi,
                iv=clean(greeks.impliedVol),
                delta=clean(greeks.delta),
                gamma=clean(greeks.gamma),
                theta=clean(greeks.theta),
                vega=clean(greeks.vega),
                close_prem=close,
                und_price=clean(greeks.undPrice),
            )
        finally:
            self._ib.cancelMktData(contract)


class IbHistoricalClient:
    """HistoricalClientLike nad reqHistoricalData: 1min bary jednoho dne (SPEC 3.6).

    Kontrakt podkladu (front future) dodává konstrukce — instance per pipeline;
    rate limit requestů drží PacingGuard nad tímto klientem, ne klient sám.
    """

    _REQUEST_TIMEOUT_S = 60.0

    def __init__(self, ib: IB, contract: Contract) -> None:
        self._ib = ib
        self._contract = contract

    async def fetch_day_bars(self, symbol: str, day: dt.date) -> list[Bar]:
        # endDateTime = půlnoc UTC následujícího dne; duration v SEKUNDÁCH
        # (#400): "1 D" je u IBKR obchodní den (ES 22:00→21:00 UTC), takže od
        # půlnoci zpět nedosáhl na závěr předchozí seance a díry 20:xx–21:00
        # přežívaly backfill. 86400 S = celý kalendářní den; přetečení do
        # sousedních dní drží filtr níže. Timeout chrání před visícím awaitem
        # na mrtvé HMDS farmě (#221) — přesně ten stav, kvůli kterému se
        # backfill spouští.
        midnight_after = dt.datetime.combine(
            day + dt.timedelta(days=1), dt.time(0, 0), tzinfo=dt.UTC
        )
        # HMDS odmítá endDateTime v budoucnosti ("query returned no data",
        # změřeno živě) — pro dnešek se žádá do teď (prázdný string)
        end: dt.datetime | str = "" if midnight_after >= dt.datetime.now(dt.UTC) else midnight_after
        raw = await asyncio.wait_for(
            self._ib.reqHistoricalDataAsync(
                self._contract,
                endDateTime=end,
                durationStr="86400 S",
                barSizeSetting="1 min",
                whatToShow="TRADES",
                useRTH=False,
                formatDate=2,
            ),
            timeout=self._REQUEST_TIMEOUT_S,
        )
        bars: list[Bar] = []
        for item in raw:
            ts = item.date
            if not isinstance(ts, dt.datetime):
                continue  # denní bar (date) sem nepatří
            if ts.tzinfo is None:
                ts = ts.replace(tzinfo=dt.UTC)
            if ts.astimezone(dt.UTC).date() != day:
                continue
            bars.append(
                Bar(
                    ts=ts.astimezone(dt.UTC),
                    open=item.open,
                    high=item.high,
                    low=item.low,
                    close=item.close,
                    volume=float(item.volume),
                )
            )
        return bars


class ContractHistoryError(RuntimeError):
    """IBKR historii kontraktu nevydal: dotaz skončil chybou nebo kontrakt nezná."""


class IbContractHistoryClient:
    """Minutová historie kontraktu podle kontraktního měsíce, i po expiraci (#2056).

    Zdroj pro ověření přepnutí kontraktu denního setupu (ADR-0064 bod 5): 1min `TRADES` bary
    starého i nového kontraktu za den UTC. Kontrakt po expiraci se hledá s `includeExpired`
    jako v `scripts/backfill_bars.py`. Dotazy linky nečerpají a rate limit drží `PacingGuard`
    nad klientem (`ibkr/contract_history.ContractHistoryReader`).

    Prázdný výsledek znamená, že kontrakt ten den žádný bar nemá. ib_async ale dotaz ukončený
    chybou IBKR vrací také jako prázdný seznam, a ověření by z něj minuty přiřadilo špatně.
    Chybu k vlastnímu `reqId` proto klient čte z `errorEvent` a mění ji ve výjimku. Den bez
    barů IBKR chybou nehlásí: startovní doplnění barů se při každém startu ptá i na soboty
    a v logu enginu 9. 11. až 25. 12. 2026 není chyba 162 ani jednou (ADR-0064 bod 5). Na den
    po posledním obchodním dni kontraktu se klient neptá vůbec.
    """

    _REQUEST_TIMEOUT_S = 60.0
    #: Kódy, které ib_async bere jako varování a dotaz jimi nekončí (`Wrapper.error`): zprávy
    #: HMDS k dotazu (165), validace (321) a stav datových farem (2100 až 2199)
    _WARNING_CODES = frozenset({165, 321})
    #: Burza kvartálních futures ES a NQ; jiné instrumenty denní setup nemá
    _EXCHANGE = "CME"

    def __init__(self, ib: IB) -> None:
        self._ib = ib
        self._contracts: dict[tuple[str, str], Contract] = {}

    async def _contract(self, symbol: str, contract_month: str) -> Contract:
        key = (symbol_root(symbol), contract_month)
        known = self._contracts.get(key)
        if known is not None:
            return known
        template = Future(
            key[0], lastTradeDateOrContractMonth=contract_month, exchange=self._EXCHANGE
        )
        template.includeExpired = True
        details = await asyncio.wait_for(
            self._ib.reqContractDetailsAsync(template), timeout=QUALIFY_TIMEOUT_S
        )
        contract = details[0].contract if details else None
        if contract is None:
            raise ContractHistoryError(f"Kontrakt {key[0]} {contract_month} IBKR nezná")
        # Historii kontraktu po expiraci vydá IBKR jen s tímto příznakem
        contract.includeExpired = True
        self._contracts[key] = contract
        return contract

    async def fetch_day_bars(self, symbol: str, contract_month: str, day: dt.date) -> list[Bar]:
        """1min bary kontraktu za den UTC; chyba nebo timeout dotazu je výjimka."""
        contract = await self._contract(symbol, contract_month)
        try:
            last_day = dt.datetime.strptime(
                str(contract.lastTradeDateOrContractMonth)[:8], "%Y%m%d"
            ).date()
        except ValueError:
            last_day = None
        if last_day is not None and day > last_day:
            # Po posledním obchodním dni kontrakt bar mít nemůže: IBKR se na něj neptá, takže
            # na jeho odpovědi pro expirovaný kontrakt (prázdno, nebo chyba) nic nestojí
            return []
        midnight_after = dt.datetime.combine(
            day + dt.timedelta(days=1), dt.time(0, 0), tzinfo=dt.UTC
        )
        # Jako `IbHistoricalClient`: okno v sekundách (#400) a dnešek do teď (HMDS odmítá
        # `endDateTime` v budoucnosti)
        end: dt.datetime | str = "" if midnight_after >= dt.datetime.now(dt.UTC) else midnight_after
        errors: list[tuple[int, int, str]] = []

        def on_error(req_id: int, code: int, message: str, _contract: object) -> None:
            errors.append((req_id, code, message))

        self._ib.errorEvent += on_error
        try:
            # Vlastní timeout knihovny je vypnutý: po něm by vrátila prázdný seznam
            raw = await asyncio.wait_for(
                self._ib.reqHistoricalDataAsync(
                    contract,
                    endDateTime=end,
                    durationStr="86400 S",
                    barSizeSetting="1 min",
                    whatToShow="TRADES",
                    useRTH=False,
                    formatDate=2,
                    timeout=0,
                ),
                timeout=self._REQUEST_TIMEOUT_S,
            )
        finally:
            self._ib.errorEvent -= on_error
        failed = [
            (code, message)
            for req_id, code, message in errors
            if req_id == raw.reqId and code not in self._WARNING_CODES and not 2100 <= code < 2200
        ]
        if failed:
            code, message = failed[0]
            raise ContractHistoryError(
                f"Historie {contract.localSymbol} za {day}: IBKR chyba {code} ({message})"
            )
        bars: list[Bar] = []
        for item in raw:
            ts = item.date
            if not isinstance(ts, dt.datetime):
                continue  # denní bar (date) sem nepatří
            if ts.tzinfo is None:
                ts = ts.replace(tzinfo=dt.UTC)
            ts = ts.astimezone(dt.UTC)
            if ts.date() != day:
                continue
            bars.append(
                Bar(
                    ts=ts,
                    open=item.open,
                    high=item.high,
                    low=item.low,
                    close=item.close,
                    volume=float(item.volume),
                )
            )
        return bars


class IbkrProvider:
    """MarketDataProviderLike nad ib_async (#613) — čistá extrakce dnešní cesty.

    Žádná nová logika: drží JEDNU sdílenou instanci streameru (kvalifikační
    cache kontraktů je společná pro sweep i OI snímek, jako dosud) a továrně
    vydává historického klienta vázaného na front future.
    """

    name = "ibkr"

    def __init__(
        self,
        ib: IB,
        line_gauge: LineGauge | None = None,
        tombstones: ReqIdTombstones | None = None,
    ) -> None:
        self._ib = ib
        self._streamer = IbQuoteStreamer(ib, line_gauge, tombstones)
        self._oi_fetcher = IbOIFetcher(ib, self._streamer)

    def quote_streamer(self) -> IbQuoteStreamer:
        return self._streamer

    def oi_fetcher(self) -> IbOIFetcher:
        return self._oi_fetcher

    def historical(self, front: object) -> IbHistoricalClient:
        return IbHistoricalClient(self._ib, cast(Contract, front))


class HttpPublisher(PublisherLike):
    """Push stavu a kanálů do API serveru přes interní ingest endpoints."""

    def __init__(self, api_base: str, api_token: str = "") -> None:
        # Interní ingest je za sdíleným tajemstvím (#542 C5); bez tokenu API
        # odpoví 401 a stav ani kanály se nepublikují
        headers = {"X-GEXLens-Token": api_token} if api_token else {}
        self._client = httpx.AsyncClient(base_url=api_base, timeout=5.0, headers=headers)

    async def status(self, **fields: Any) -> None:
        try:
            await self._client.post("/internal/status", json=fields)
        except httpx.HTTPError as exc:
            logger.warning("Push stavu do API selhal: %s", exc)

    async def publish(self, channel: str, data: dict[str, Any]) -> None:
        try:
            await self._client.post("/internal/publish", json={"channel": channel, "data": data})
        except httpx.HTTPError as exc:
            logger.warning("Publish %s do API selhal: %s", channel, exc)

    async def close(self) -> None:
        await self._client.aclose()
