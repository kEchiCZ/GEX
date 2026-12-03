"""Podkladová data (SPEC 3.6): 5s real-time bary → 1min agregace + historical backfill.

Backfill 1min barů pro aktuální den a `bars_backfill_days` dní zpět běží přes
PacingGuard — aktuální den má nejvyšší prioritu, identické požadavky se
deduplikují. Okno je záměrně nezávislé na retenci (ADR-0022): backfill
nepřeskakuje dny, které už na disku jsou, takže by širší retence znamenala
desítky zbytečných historických dotazů při každém startu.
"""

import asyncio
import datetime as dt
import logging
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Protocol

from ib_async import Contract, RealTimeBarList, Ticker

from gexlens_engine.config import Settings
from gexlens_engine.ibkr.pacing import PacingGuard
from gexlens_engine.storage.parquet_store import BAR_SOURCE_HISTORICAL, BarLike

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Bar:
    """OHLCV bar; ts = začátek intervalu (UTC)."""

    ts: dt.datetime
    open: float
    high: float
    low: float
    close: float
    volume: float
    #: Původ minuty (#1055): None = živá cesta (writer zapíše `ibkr`),
    #: `ibkr_hist` = doplněno z IBKR historical — platná cena, ale v tu dobu
    #: engine neměřil. Živá agregace pole nevyplňuje.
    source: str | None = None


class HistoricalClientLike(Protocol):
    """Zdroj historických 1min barů pro jeden den (mock: MockHistoricalClient)."""

    async def fetch_day_bars(self, symbol: str, day: dt.date) -> Sequence[Bar]: ...


MinuteBarCallback = Callable[[Bar], None]

#: 5s bary jedné minuty (:00, :05 … :55) — minuta je úplná, jen když přišly všechny (#1876)
SLOTS_PER_MINUTE = 12
SLOT_SECONDS = 5


@dataclass(frozen=True)
class IncompleteMinute:
    """Minuta, kterou 5s bary IBKR nepokryly celou (#1876).

    Vzniká po reconnectu nebo `restart_bars` (stream začne uprostřed minuty),
    před výpadkem (useknutý konec) i dírou uvnitř minuty. Takový bar nese jen
    část objemu a open/high/low ze zbytku minuty, proto ho konzumenti nedostanou.
    `missing` = sekundy začátků chybějících 5s barů.
    """

    bar: Bar
    missing: tuple[int, ...]

    def describe(self) -> str:
        """Např. „5s bary 6/12, chybí :00–:25“ — do logu, ať jde poznat start, konec i díru."""
        present = SLOTS_PER_MINUTE - len(self.missing)
        ranges: list[tuple[int, int]] = []
        for second in self.missing:
            if ranges and second == ranges[-1][1] + SLOT_SECONDS:
                ranges[-1] = (ranges[-1][0], second)
            else:
                ranges.append((second, second))
        text = ", ".join(
            f":{first:02d}" if first == last else f":{first:02d}–:{last:02d}"
            for first, last in ranges
        )
        return f"5s bary {present}/{SLOTS_PER_MINUTE}, chybí {text}"


IncompleteMinuteCallback = Callable[[IncompleteMinute], None]


class RealTimeBarAggregator:
    """Agreguje 5s bary z reqRealTimeBars do 1min barů (SPEC 3.6).

    Uzavřená minuta jde do `on_minute_bar`, jen když ji 5s bary pokryly celou
    (:00 až :55 bez díry, #1876). Jinak jde do `on_incomplete_minute`: bar
    první minuty po reconnectu (24. 11. 05:27 UTC ES objem 17) by jinak
    přebil úplný bar z tasty a v partici zůstal jako změřený.
    """

    def __init__(
        self, on_minute_bar: MinuteBarCallback, on_incomplete_minute: IncompleteMinuteCallback
    ) -> None:
        self._on_minute_bar = on_minute_bar
        self._on_incomplete_minute = on_incomplete_minute
        self._current: Bar | None = None
        self._slots: set[int] = set()

    @property
    def current(self) -> Bar | None:
        """Rozdělaná (dosud neuzavřená) minuta — zdroj provizorního baru, ADR-0005."""
        return self._current

    def add_5s_bar(self, bar: Bar) -> None:
        minute_start = bar.ts.replace(second=0, microsecond=0)
        slot = bar.ts.second // SLOT_SECONDS
        current = self._current
        if current is None or minute_start != current.ts:
            if current is not None:
                self._close(current)
            self._current = Bar(
                ts=minute_start,
                open=bar.open,
                high=bar.high,
                low=bar.low,
                close=bar.close,
                volume=bar.volume,
            )
            self._slots = {slot}
            return
        self._slots.add(slot)
        self._current = Bar(
            ts=current.ts,
            open=current.open,
            high=max(current.high, bar.high),
            low=min(current.low, bar.low),
            close=bar.close,
            volume=current.volume + bar.volume,
        )

    def _close(self, bar: Bar) -> None:
        missing = tuple(
            slot * SLOT_SECONDS for slot in range(SLOTS_PER_MINUTE) if slot not in self._slots
        )
        if missing:
            self._on_incomplete_minute(IncompleteMinute(bar=bar, missing=missing))
        else:
            self._on_minute_bar(bar)

    def flush(self) -> Bar | None:
        """Uzavře rozpracovanou minutu (konec seance / odpojení) a vrátí ji.

        Úplná jde do `on_minute_bar`, neúplná do `on_incomplete_minute`.
        """
        current = self._current
        self._current = None
        if current is not None:
            self._close(current)
        self._slots = set()
        return current


class BarsStallDetector:
    """Detekce tiché ztráty 5s barů (#221).

    Po nočním výpadku TWS farem přestanou real-time bary chodit, zatímco spot
    ticky jedou dál — svíčky se nekreslí a výpadek je pro uživatele neviditelný.
    Detektor počítá po sobě jdoucí minutové cykly otevřeného trhu bez jediného
    baru; po prahu ohlásí `"stalled"`, po návratu barů `"recovered"`. Při
    zavřeném trhu (`market_open=False`) se čítač nezvyšuje — chybějící bary
    tam nejsou závada. Pohyb spotu podmínkou není (#1347): 3. 9. 14:17–15:29
    UTC stál stream i spot (O=H=L=C 72 min) a výpadek zůstal bez alertu,
    re-backfillu i doplnění — zamrzlý spot při otevřeném trhu je výpadek sám.

    Po `"stalled"` pipeline stream sama obnoví (#1082: Error 1100/1102 zabije
    `reqRealTimeBars`, aniž by spadlo API spojení, takže reconnect hook neběží).
    Když bary nechodí ani po obnově, po každém dalším prahu se vrací
    `"still_stalled"` — další pokus o obnovu, bez opakování alertu.
    """

    def __init__(self, stall_minutes: int) -> None:
        self._stall_minutes = stall_minutes
        self._quiet_cycles = 0
        self._stalled = False

    @property
    def stalled(self) -> bool:
        return self._stalled

    def observe(self, *, bar_activity: bool, market_open: bool) -> str | None:
        """Jeden minutový cyklus; vrací "stalled"/"recovered" právě jednou, jinak None."""
        if bar_activity:
            self._quiet_cycles = 0
            if self._stalled:
                self._stalled = False
                return "recovered"
            return None
        if not market_open:
            return None
        self._quiet_cycles += 1
        if self._quiet_cycles < self._stall_minutes:
            return None
        # Práh dosažen: čítač jede od nuly, ať se každý další pokus o obnovu
        # streamu odehraje po stejné době ticha jako ten první
        self._quiet_cycles = 0
        if self._stalled:
            return "still_stalled"
        self._stalled = True
        return "stalled"


class StreamClientLike(Protocol):
    """Část ib_async.IB, kterou drží trvalé subskripce podkladu (`UnderlyingSubscriptions`)."""

    def reqMktData(
        self,
        contract: Contract,
        genericTickList: str = "",
        snapshot: bool = False,
        regulatorySnapshot: bool = False,
    ) -> Ticker: ...

    def cancelMktData(self, contract: Contract) -> bool | None: ...

    def reqRealTimeBars(
        self, contract: Contract, barSize: int, whatToShow: str, useRTH: bool
    ) -> RealTimeBarList: ...

    def cancelRealTimeBars(self, bars: RealTimeBarList) -> None: ...

    def realtimeBars(self) -> Sequence[object]: ...


class UnderlyingSubscriptions:
    """Jediný vlastník trvalých subskripcí podkladu: spot ticker a stream 5s barů (#1919).

    Obnovují je čtyři cesty: start pipeline, `resubscribe` po reconnectu, vynucená obnova
    bez reconnectu (`ConnectionManager.resubscribe_now`, #517) a hlídač stall
    (`restart_bars`, #1082). Každá obnova nejdřív uvolní předchozí stream a handler, takže
    pipeline má vždy nejvýš jeden stream barů a jeden handler spotu. Dřív to dělal jen
    hlídač stall: 30. 11. 05:08 UTC obnovil stream po návratu IB Gateway a 9 s nato
    `resubscribe` založil druhý, takže každý 5s bar ES se do minuty započetl dvakrát
    (objem ES na PC dvojnásobný do rollu ve 21:00 UTC).
    """

    def __init__(
        self,
        ib: StreamClientLike,
        contract: Contract,
        *,
        on_bar: Callable[[RealTimeBarList, bool], None],
        on_tick: Callable[[Ticker], None],
    ) -> None:
        self._ib = ib
        self._contract = contract
        self._on_bar = on_bar
        self._on_tick = on_tick
        self._bars: RealTimeBarList | None = None
        self._ticker: Ticker | None = None

    def subscribe(self) -> Ticker:
        """Spot ticker a stream barů — při startu, po reconnectu i při vynucené obnově."""
        ticker = self._ib.reqMktData(self._contract, "", False, False)
        # Bez reconnectu vrací ib_async na týž kontrakt týž Ticker: handler by se
        # přidal podruhé a každý tick spotu by se zpracoval dvakrát
        if self._ticker is not None:
            self._ticker.updateEvent -= self._on_tick
        ticker.updateEvent += self._on_tick
        self._ticker = ticker
        self.restart_bars()
        return ticker

    def restart_bars(self) -> None:
        """Nový stream barů místo předchozího (obnova po stall nebo součást `subscribe`)."""
        self._release_bars()
        bars = self._ib.reqRealTimeBars(self._contract, 5, "TRADES", False)
        bars.updateEvent += self._on_bar
        self._bars = bars

    def stop(self) -> None:
        """Zastavení pipeline: zruší spot i stream barů a odpojí handlery."""
        if self._ticker is not None:
            self._ticker.updateEvent -= self._on_tick
            self._ticker = None
        self._ib.cancelMktData(self._contract)
        self._release_bars()

    def _release_bars(self) -> None:
        previous = self._bars
        if previous is None:
            return
        self._bars = None
        previous.updateEvent -= self._on_bar
        # Na serveru se ruší jen stream živý na tomto spojení. Po výpadku socketu ho
        # ib_async zapomněl (`Wrapper.reset`) a IBKR ho zahodil se spojením; zrušení
        # cizího reqId na novém spojení by jen vyrobilo chybu TWS
        if any(live is previous for live in self._ib.realtimeBars()):
            self._ib.cancelRealTimeBars(previous)


#: Relativní odchylka doplněných barů od měřených, nad kterou jde o jiný
#: kontrakt (#1232): U6 × Z6 v roll týdnu září 2026 = 1,5 % u NQ, 0,9 % u ES;
#: pohyb trhu mezi sousedními minutami je řádově 0,05 %
BACKFILL_CONTRACT_TOLERANCE = 0.003
#: Jak daleko (min) se hledá měřený soused doplněného baru
BACKFILL_NEIGHBOUR_MINUTES = 3
#: Minimální počet párů pro výrok — pod ním se nekontroluje (nic měřeného)
BACKFILL_MIN_PAIRS = 5


def contract_mismatch(
    measured: Mapping[dt.datetime, float],
    incoming: Sequence[BarLike],
    *,
    neighbour_minutes: int = BACKFILL_NEIGHBOUR_MINUTES,
    min_pairs: int = BACKFILL_MIN_PAIRS,
) -> float | None:
    """Medián relativní odchylky close doplněných barů od nejbližší měřené minuty.

    Roll týden září 2026 (#1232): engine sledoval dobíhající NQU6, backfill děr
    z IBKR historical přinesl NQZ6 (+430 b) a partice 8.–18. 9. měly svíčky
    skákající o ±400 b každých pár minut. Kalendářní pravidlo nestačí (kdo byl
    front, se změnilo s #1189) — porovnává se s tím, co pipeline opravdu
    měřila. None = málo párů (prázdná partice, jiné hodiny), nelze rozhodnout.
    """
    if not measured or not incoming:
        return None
    keys = sorted(measured)
    deviations: list[float] = []
    for bar in incoming:
        best: float | None = None
        for offset in range(neighbour_minutes + 1):
            for sign in (1, -1) if offset else (1,):
                ts = bar.ts + dt.timedelta(minutes=offset * sign)
                close = measured.get(ts)
                if close and close > 0:
                    best = abs(bar.close - close) / close
                    break
            if best is not None:
                break
        if best is not None:
            deviations.append(best)
    del keys
    if len(deviations) < min_pairs:
        return None
    deviations.sort()
    mid = len(deviations) // 2
    if len(deviations) % 2:
        return deviations[mid]
    return (deviations[mid - 1] + deviations[mid]) / 2


class UnderlyingBackfiller:
    """Historical backfill 1min barů pro den + retention okno pod PacingGuardem."""

    def __init__(
        self, client: HistoricalClientLike, guard: PacingGuard, settings: Settings
    ) -> None:
        self._client = client
        self._guard = guard
        self._settings = settings

    async def backfill(self, symbol: str, end_day: dt.date) -> dict[dt.date, list[Bar]]:
        """Stáhne 1min bary pro end_day a `bars_backfill_days` dní zpět.

        Aktuální den jde s prioritou 0 (UI ho potřebuje první), historie s 1.
        Dny bez dat (víkend/svátek) vrací prázdný seznam — není to chyba.
        """
        days = [
            end_day - dt.timedelta(days=offset)
            for offset in range(self._settings.bars_backfill_days + 1)
        ]

        async def fetch(day: dt.date) -> list[Bar]:
            # Selhání jednoho dne (mrtvá HMDS farma, timeout) nesmí zahodit
            # zbytek okna — den se přeskočí a doplní až příští backfill (#221)
            try:
                return await self._guard.run(
                    key=(symbol, day),
                    func=lambda: self._fetch_day(symbol, day),
                    priority=0 if day == end_day else 1,
                )
            except Exception:
                logger.warning("Backfill %s %s selhal — den se přeskakuje", symbol, day)
                return []

        results = await asyncio.gather(*(fetch(day) for day in days))
        return dict(zip(days, results, strict=True))

    async def backfill_day(self, symbol: str, day: dt.date) -> list[Bar]:
        """Jediný den s nejvyšší prioritou — doplnění díry po výpadku streamu (#221)."""
        return await self._guard.run(
            key=(symbol, day),
            func=lambda: self._fetch_day(symbol, day),
            priority=0,
        )

    async def _fetch_day(self, symbol: str, day: dt.date) -> list[Bar]:
        # Původ se razí tady, ne v klientovi (#1055): každý bar z historical
        # cesty je doplněný, ať ho dodal živý IBKR klient nebo mock
        bars = [
            replace(bar, source=BAR_SOURCE_HISTORICAL)
            for bar in await self._client.fetch_day_bars(symbol, day)
        ]
        logger.debug("Backfill %s %s: %d barů", symbol, day, len(bars))
        return bars
