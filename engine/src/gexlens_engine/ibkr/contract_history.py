"""Minutová historie kontraktů pro ověření rollu denního setupu (#2056, ADR-0064 bod 5).

Úloha denního setupu běží ve vlákně a IBKR volat nesmí. Historii starého a nového kontraktu
proto čte tato úloha asyncio pod sdíleným `PacingGuard`, s nižší prioritou než doplnění barů,
a běh úlohy ji dostane jako vstup:

1. běh úlohy vrátí, které dny UTC kterého kontraktu k ověření potřebuje (`HistoryNeed`);
2. hlavní smyčka požadavky předá (`ContractHistoryReader.request`) a čtení běží na pozadí;
3. další běh úlohy dostane snímek toho, co je stažené (`snapshot`).

Minutový cyklus na čtení nečeká. Drží se jen to, o co poslední běh požádal: po konci ověřování
se paměť uvolní. Dotaz, který selže (odpojení, výpadek farmy, timeout), se zkusí znovu s dalším
požadavkem; čtečka není hlídač dat, nic neposílá a jen loguje.
"""

import asyncio
import datetime as dt
import logging
from collections.abc import Awaitable, Callable, Collection, Mapping, Sequence
from dataclasses import dataclass
from functools import partial
from types import MappingProxyType
from typing import Protocol

from gexlens_engine.compute.daily_setup_rolls import History, HistoryMinute
from gexlens_engine.ibkr.pacing import PacingGuard

logger = logging.getLogger(__name__)

#: Priorita pod `PacingGuard`: doplnění barů má 0 (dnešek) a 1 (historie), ověření rollu až po něm
ROLL_HISTORY_PRIORITY = 2

#: (symbol, kontraktní měsíc YYYYMM, den UTC)
HistoryKey = tuple[str, str, dt.date]


@dataclass(frozen=True)
class HistoryNeed:
    """Minutová historie kontraktu za den UTC, kterou ověření potřebuje."""

    symbol: str
    contract: str
    day: dt.date
    #: Do kdy musí historie sahat (nejvýš půlnoc po dni); dřívější stažení nestačí
    until: dt.datetime

    @property
    def key(self) -> HistoryKey:
        return (self.symbol, self.contract, self.day)


@dataclass(frozen=True)
class DayHistory:
    """Stažená historie kontraktu za den UTC; prázdná = kontrakt ten den žádný bar nemá."""

    bars: History
    fetched_at: dt.datetime


@dataclass(frozen=True)
class HistorySnapshot:
    """Neměnný snímek čtečky pro běh úlohy ve vlákně."""

    loaded: Mapping[HistoryKey, DayHistory] = MappingProxyType({})
    #: Proč se požadovaný den zatím stáhnout nepovedlo; čtečka to zkouší znovu
    failed: Mapping[HistoryKey, str] = MappingProxyType({})


#: Proč čtečka den nečte, když spojení s IBKR není
OFFLINE = "spojení s IBKR není"


class HistoryBar(Protocol):
    """Bar historie, jak ho vrací klient (`ibkr.underlying.Bar`)."""

    @property
    def ts(self) -> dt.datetime: ...

    @property
    def close(self) -> float: ...

    @property
    def volume(self) -> float: ...


#: (symbol, kontraktní měsíc, den UTC) → 1min bary kontraktu toho dne. Dotaz, na který IBKR
#: neodpověděl nebo odpověděl chybou, musí skončit výjimkou: prázdný výsledek znamená, že
#: kontrakt ten den žádný bar nemá
FetchContractDay = Callable[[str, str, dt.date], Awaitable[Sequence[HistoryBar]]]


class ContractHistoryReader:
    """Čte na pozadí historii, o kterou běh úlohy požádal, a drží ji do dalšího požadavku.

    Všechny metody se volají ze smyčky asyncio; vlákno úlohy dostává jen snímek.
    """

    def __init__(
        self,
        fetch: FetchContractDay,
        guard: PacingGuard,
        *,
        connected: Callable[[], bool],
        clock: Callable[[], dt.datetime] = lambda: dt.datetime.now(dt.UTC),
    ) -> None:
        self._fetch = fetch
        self._guard = guard
        self._connected = connected
        self._clock = clock
        self._wanted: dict[HistoryKey, dt.datetime] = {}
        self._loaded: dict[HistoryKey, DayHistory] = {}
        self._task: asyncio.Task[None] | None = None
        #: Proč se den naposledy stáhnout nepovedlo; loguje se jen změna, stav symbolu to
        #: ukazuje jako důvod čekání
        self._failed: dict[HistoryKey, str] = {}
        self._offline = False

    def request(self, needs: Collection[HistoryNeed]) -> None:
        """Nastaví, co má být stažené; ostatní zahodí a chybějící začne číst na pozadí.

        Stažení starší než `until` požadavku se zahodí a čte se znovu (den, který při stažení
        ještě běžel). Požadavek bez položek uvolní všechno.
        """
        wanted: dict[HistoryKey, dt.datetime] = {}
        for need in needs:
            wanted[need.key] = max(need.until, wanted.get(need.key, need.until))
        self._wanted = wanted
        self._loaded = {
            key: history
            for key, history in self._loaded.items()
            if key in wanted and history.fetched_at >= wanted[key]
        }
        self._failed = {key: text for key, text in self._failed.items() if key in wanted}
        if self._missing() and (self._task is None or self._task.done()):
            self._task = asyncio.create_task(self._read(), name="Historie kontraktů (#2056)")

    def snapshot(self) -> HistorySnapshot:
        """Neměnný snímek stažené historie a nepovedených dotazů pro běh úlohy ve vlákně."""
        return HistorySnapshot(
            MappingProxyType(dict(self._loaded)), MappingProxyType(dict(self._failed))
        )

    async def drain(self) -> None:
        """Počká, až doběhne rozpracované čtení (testy; produkce na čtení nečeká)."""
        if self._task is not None and not self._task.done():
            await asyncio.wait([self._task])

    def _missing(self) -> list[HistoryKey]:
        return sorted(key for key in self._wanted if key not in self._loaded)

    async def _read(self) -> None:
        """Jeden průchod chybějícími dny; co selže, zkusí až průchod po dalším požadavku."""
        for key in self._missing():
            if key not in self._wanted:
                continue  # požadavek se mezitím změnil
            if not self._connected():
                if not self._offline:
                    self._offline = True
                    logger.info("Historie kontraktů pro ověření rollu čeká na spojení s IBKR")
                for waiting in self._missing():
                    self._failed[waiting] = OFFLINE
                return
            self._offline = False
            symbol, contract, day = key
            # Historie sahá jistě do chvíle před dotazem; čekání ve frontě ji jen prodlouží
            asked_at = self._clock()
            try:
                bars = await self._guard.run(
                    ("roll-history", *key),
                    partial(self._fetch, symbol, contract, day),
                    priority=ROLL_HISTORY_PRIORITY,
                )
            except Exception as exc:
                message = f"{type(exc).__name__}: {exc}"
                if self._failed.get(key) != message:
                    self._failed[key] = message
                    logger.info(
                        "Historie kontraktu %s %s za %s není k dispozici (%s), zkusí se znovu",
                        symbol,
                        contract,
                        day,
                        message,
                    )
                continue
            self._failed.pop(key, None)
            if key in self._wanted:
                self._loaded[key] = DayHistory(
                    bars=MappingProxyType(
                        {bar.ts: HistoryMinute(bar.close, bar.volume) for bar in bars}
                    ),
                    fetched_at=asked_at,
                )
