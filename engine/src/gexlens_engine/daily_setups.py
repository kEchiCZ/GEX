"""Denní setup „Slabý závěr“ — úloha nad uloženými minutami (#2055, ADR-0064 body 5, 7 a 9).

Hlavní smyčka enginu úlohu pouští při každém průchodu přes `background.BackgroundJob`: běží
ve vlákně, minutový cyklus na ni nečeká a IBKR nevolá. Čte partice barů a záznam v PG, počítá
čistými funkcemi `compute/daily_setups` a zapisuje přes `storage/daily_setups_store`.

- **Uzavření dne:** skončený obchodní den uzavře nejdřív 15 minut po konci obchodování
  (`evaluate_day`), vždy ze stavu po uzavření předchozího dne a z minut uložených v tu chvíli.
  Čas uzavření čte z hodin až po načtení minut. Dny, které skončily před prvním během úlohy,
  uzavírá bez času (zpětný dopočet); první běh se ukládá s prvním řádkem stavu symbolu.
- **Neuzavřený den:** s čekajícím signálem nebo otevřeným obchodem počítá náhled (`advance`)
  nejvýš jednou za 5 minut, pokaždé znovu od stavu po uzavření předchozího dne. Náhled žije
  jen ve stavu symbolu, do řádků obchodů nesahá.
- **Kdy symbol nevyhodnocuje:** pipeline symbolu neběží; tabulka přepnutí kontraktu nemá řádek,
  čeká na ověření nebo stojí (plní ji #2056); po startu enginu běží startovní doplnění barů.
  Na doplnění čeká s uzavřením dne nejdéle do posledního průchodu smyčky před vstupní minutou;
  po ní už nečeká.
- Úloha není hlídač dat: nic neposílá, jen loguje a píše stav symbolu pro blok.
"""

import datetime as dt
import logging
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Protocol

from gexlens_engine.compute import daily_setups as ds
from gexlens_engine.compute.settle import next_trading_session
from gexlens_engine.compute.setups import SetupParams
from gexlens_engine.storage.daily_setups_store import (
    DailySetupRepository,
    RollRow,
    SeriesStatus,
    TradeRow,
    rows_after,
)
from gexlens_engine.storage.parquet_store import read_bars
from gexlens_engine.storage.setup_params_store import SetupParamsRepository

logger = logging.getLogger(__name__)

#: Instrumenty definice v1 (ES → 1 MES, NQ → 1 MNQ)
SYMBOLS: tuple[str, ...] = tuple(ds.MEASURED_SHARPE)
#: Náhled neuzavřeného dne s čekajícím signálem nebo otevřeným obchodem nejvýš jednou za 5 minut
PREVIEW_INTERVAL = dt.timedelta(minutes=5)
_MINUTE = dt.timedelta(minutes=1)

#: Proč symbol čeká nebo stojí (`daily_setup_state.reason`)
WAIT_NO_PIPELINE = "no_pipeline"
WAIT_NO_CONTRACT = "no_contract"
WAIT_ROLL = "roll_verification"
WAIT_BACKFILL = "startup_backfill"
HALT_ROLL = "roll"
HALT_ERROR = "error"

#: (symbol, začátek, konec) → uložené minuty se `začátek ≤ ts < konec`, vzestupně
MinuteReader = Callable[[str, dt.datetime, dt.datetime], Sequence[ds.StoredMinute]]


def partition_reader(derived_dir: Path) -> MinuteReader:
    """Čtenář minut z partic `derived/{symbol}/bars` (UTC dny, do kterých okno sahá)."""

    def read(symbol: str, start: dt.datetime, end: dt.datetime) -> Sequence[ds.StoredMinute]:
        # `read_bars` vrací `since < ts ≤ until`; minuty mají štítek začátku celé minuty
        return read_bars(derived_dir, symbol, start - _MINUTE, end - _MINUTE)

    return read


def micro_fee_at(
    repository: SetupParamsRepository | None, fallback: SetupParams
) -> Callable[[dt.datetime], float]:
    """Poplatek mikra z verze parametrů platné v daném čase (ADR-0033).

    Bez úložiště parametrů nebo s prázdnou tabulkou platí `fallback` (parametry, se kterými
    engine nastartoval).
    """

    def fee(ts: dt.datetime) -> float:
        stored = repository.valid_at(ts) if repository is not None else None
        params = stored.params if stored is not None else fallback
        return params.fee_per_micro_contract_usd

    return fee


class _HasStartupBackfill(Protocol):
    @property
    def startup_backfill_done(self) -> Callable[[], bool]: ...


def startup_backfills(pipelines: Mapping[str, _HasStartupBackfill]) -> dict[str, bool]:
    """Snímek pro běh úlohy: symbol s běžící pipeline → skončilo její startovní doplnění barů?

    Symbol bez pipeline ve snímku chybí. Doplnění skončilo i tehdy, když selhalo nebo ho
    zastavení pipeline zrušilo.
    """
    return {symbol: pipeline.startup_backfill_done() for symbol, pipeline in pipelines.items()}


@dataclass(frozen=True)
class RollInputs:
    """Co úloha přečetla z tabulky přepnutí kontraktu symbolu."""

    boundaries: tuple[ds.RollBoundary, ...] = ()
    excluded: frozenset[dt.datetime] = frozenset()
    #: První den řady; None = tabulka řádek symbolu nemá a symbol se nevyhodnocuje
    start: dt.date | None = None
    #: Ověřování přepnutí běží: den se vyhodnotí až po svém skončení, náhled se nepočítá
    verifying: bool = False
    #: Poslední den, který ověřování prošlo; platí jen s `verifying` (None = žádný)
    verified_through: dt.date | None = None
    #: Proč záznam symbolu stojí
    halt: str | None = None


def roll_inputs(rows: Sequence[RollRow]) -> RollInputs:
    """Hranice rollů, vyřazené minuty a meze vyhodnocení z řádků přepnutí (ADR-0064 bod 5).

    - První řádek bez starého kontraktu je výchozí stav: dny před jeho zjištěním se
      nedopočítávají (neví se, který kontrakt se tehdy měřil). Nese-li první řádek starý
      kontrakt, smí řada začít historií ATR.
    - Řádek přepnutí bez konce ověřování pouští jen dny do `verified_through`.
    - Hranice a mezera se zapisují spolu; jedna bez druhé je vada záznamu (ValueError).
    """
    if not rows:
        return RollInputs()
    boundaries: list[ds.RollBoundary] = []
    excluded: set[dt.datetime] = set()
    verifying = False
    verified_through: dt.date | None = dt.date.max
    for row in rows:
        excluded.update(row.excluded)
        if row.old_contract is None:
            continue
        if (row.boundary_ts is None) != (row.gap is None):
            raise ValueError(
                f"Přepnutí {row.symbol} na {row.new_contract}: hranice a mezera musí být obě,"
                f" nebo žádná (hranice {row.boundary_ts}, mezera {row.gap})"
            )
        if row.boundary_ts is not None and row.gap is not None:
            boundaries.append(ds.RollBoundary(row.boundary_ts, row.gap))
        if row.verified_at is None:
            verifying = True
            if verified_through is not None and row.verified_through is not None:
                verified_through = min(verified_through, row.verified_through)
            else:
                verified_through = None
    first = rows[0]
    start = ds.history_start()
    if first.old_contract is None:
        start = max(start, ds.trading_day_of(first.detected_at))
    return RollInputs(
        boundaries=tuple(sorted(boundaries, key=lambda boundary: boundary.ts)),
        excluded=frozenset(excluded),
        start=start,
        verifying=verifying,
        verified_through=verified_through if verifying else None,
        halt=next((row.halt_reason for row in rows if row.halt_reason), None),
    )


def another_pass_before(entry: dt.datetime, now: dt.datetime) -> bool:
    """Přijde po průchodu hlavní smyčky v čase `now` ještě další před vstupní minutou `entry`?

    Smyčka běží jednou za minutu, takže další průchod přijde nejdřív s další celou minutou.
    Známé omezení: zpozdí-li se průchod přes celou minutu, poslední průchod před vstupní
    minutou nenastane a den se uzavře až po ní.
    """
    return now.replace(second=0, microsecond=0) + _MINUTE < entry


@dataclass(frozen=True)
class _Status:
    """Stav symbolu pro blok, jak ho úloha naposledy zapsala."""

    status: SeriesStatus
    reason: str | None = None
    detail: str | None = None
    evaluated_to: dt.datetime | None = None
    preview: TradeRow | None = None


@dataclass
class _Series:
    """Co si úloha o symbolu drží mezi běhy; záznam v PG zapisuje jen ona."""

    #: Stav po posledním uzavřeném dni
    state: ds.State
    #: Poslední bary: `ATR_BARS` a všechny ode dne vstupu otevřeného obchodu
    bars: list[ds.DailyBar]
    previewed_at: dt.datetime | None = None
    #: Naposledy zapsaný stav symbolu; stejný se znovu nezapisuje
    status: _Status | None = None


class DailySetupJob:
    """Úloha denního setupu: jeden běh projde všechny symboly; volá se ve vlákně."""

    def __init__(
        self,
        repository: DailySetupRepository,
        *,
        read_minutes: MinuteReader,
        fee_at: Callable[[dt.datetime], float],
        clock: Callable[[], dt.datetime] = lambda: dt.datetime.now(dt.UTC),
        symbols: Sequence[str] = SYMBOLS,
    ) -> None:
        self._repository = repository
        self._read = read_minutes
        self._fee_at = fee_at
        self._clock = clock
        self._symbols = tuple(symbols)
        self._series: dict[str, _Series] = {}
        self._first_run: dt.datetime | None = None
        self._errors: dict[str, str] = {}
        #: Symboly, které v minulém běhu neměly pipeline
        self._absent: set[str] = set()

    def run(self, backfills: Mapping[str, bool]) -> None:
        """Jeden běh: uzavře skončené dny a spočítá náhled neuzavřeného dne každého symbolu.

        `backfills` je snímek z hlavní smyčky (`startup_backfills`): symbol s běžící pipeline
        → skončilo její startovní doplnění barů. Chyba jednoho symbolu druhý nezastaví.
        """
        for symbol in self._symbols:
            try:
                self._run_symbol(symbol, backfills.get(symbol))
                self._errors.pop(symbol, None)
            except Exception as exc:
                self._on_error(symbol, exc)

    # ── jeden symbol ─────────────────────────────────────────────────────────
    def _run_symbol(self, symbol: str, backfill_done: bool | None) -> None:
        first_run = self._first_run_at()
        series = self._series.get(symbol)
        if series is None:
            series = self._series[symbol] = self._load(symbol)
        if backfill_done is None:
            # Bez pipeline se neví, který kontrakt se měří (ADR-0064 bod 5). Stav se zapíše až
            # při druhém běhu po sobě: roll expirace opcí v settle pipeline na minutu zastaví
            if symbol in self._absent:
                self._save_status(symbol, series, "waiting", WAIT_NO_PIPELINE)
            self._absent.add(symbol)
            return
        self._absent.discard(symbol)
        rolls = roll_inputs(self._repository.rolls(symbol))
        if rolls.start is None:
            self._save_status(symbol, series, "waiting", WAIT_NO_CONTRACT)
            return
        if rolls.halt is not None:
            self._save_status(symbol, series, "halted", HALT_ROLL, rolls.halt)
            return
        waiting = self._close_days(symbol, series, rolls, rolls.start, backfill_done, first_run)
        shown: tuple[dt.datetime | None, TradeRow | None] | None = None
        now = self._clock()
        if self._preview_due(series, now):
            if rolls.verifying:
                # Od zjištění přepnutí do konce ověřování se den vyhodnotí až po svém skončení:
                # náhled se nepočítá a starý se nedrží
                last = series.status
                shown = (last.evaluated_to if last is not None else None, None)
                waiting = waiting or WAIT_ROLL
            else:
                preview, evaluated_to = self._preview(symbol, series, rolls)
                shown = (evaluated_to, preview)
                series.previewed_at = now
        self._save_status(
            symbol, series, "running" if waiting is None else "waiting", waiting, shown=shown
        )

    def _close_days(
        self,
        symbol: str,
        series: _Series,
        rolls: RollInputs,
        start: dt.date,
        backfill_done: bool,
        first_run: dt.datetime,
    ) -> str | None:
        """Uzavře po řadě skončené dny; vrací důvod, proč některý čeká, jinak None."""
        closed = series.state.closed
        day = start if closed is None else next_trading_session(closed)
        now = self._clock()
        # Obchodní den, který právě běží; dny před ním skončily. Signál posledního z nich má
        # vstupní minutu na první minutě jeho baru podle rozvrhu
        current = ds.trading_day_of(now)
        if day >= current or now < ds.decision_time(day):
            return None
        if not backfill_done and another_pass_before(ds.first_scheduled_minute(current), now):
            # Rozhodnutí vlastníka z 26. 12. 2026 (B): po startu počkat na doplněné minuty,
            # nejdéle do posledního průchodu smyčky před vstupní minutou
            return WAIT_BACKFILL
        cost_at = self._cost_at(symbol)
        while day < current:
            if rolls.verifying and (rolls.verified_through is None or day > rolls.verified_through):
                return WAIT_ROLL
            minutes = self._read(symbol, *ds.day_segment(day))
            # Čas uzavření až po načtení minut, těsně před výpočtem
            now = self._clock()
            if now < ds.decision_time(day):
                return None
            before = series.state
            if day < ds.MEASUREMENT_START:
                # Jen historie ATR: bar bez rozhodnutí, řada začíná bez pozice
                bar = ds.build_daily_bar(day, minutes, rolls.boundaries, rolls.excluded)
                start, end = ds.day_segment(day)
                read_to = max(
                    (m.ts for m in minutes if start <= m.ts < end and m.ts not in rolls.excluded),
                    default=before.evaluated_to,
                )
                result = ds.DayResult(replace(before, closed=day, evaluated_to=read_to), bar, [])
            else:
                result = ds.evaluate_day(
                    before,
                    series.bars,
                    day,
                    minutes,
                    cost_at=cost_at,
                    boundaries=rolls.boundaries,
                    excluded=rolls.excluded,
                    closed_at=None if ds.bar_end(day) < first_run else now,
                )
            self._repository.close_day(
                symbol, day, before=before, result=result, computed_at=now, started_at=first_run
            )
            self._remember(series, result)
            self._log_day(symbol, day, result)
            day = next_trading_session(day)
        return None

    def _preview(
        self, symbol: str, series: _Series, rolls: RollInputs
    ) -> tuple[TradeRow | None, dt.datetime | None]:
        """Náhled neuzavřeného dne: prozatímní řádek (liší-li se od záznamu) a poslední minuta.

        Počítá se pokaždé znovu od stavu po uzavření předchozího dne, takže vstup, stop
        i výstup na minutě doplněné po výpadku se v náhledu objeví.
        """
        state = series.state
        if state.closed is None:
            raise ValueError("Náhled bez uzavřeného dne nemá z čeho vyjít")
        day = next_trading_session(state.closed)
        after, outcomes = ds.advance(
            state,
            day,
            self._read(symbol, *ds.day_segment(day)),
            cost_at=self._cost_at(symbol),
            boundaries=rolls.boundaries,
            excluded=rolls.excluded,
        )
        recorded = rows_after(symbol, state, ())
        provisional = [row for row in rows_after(symbol, after, outcomes) if row not in recorded]
        return (provisional[0] if provisional else None), after.evaluated_to

    # ── pomocné ──────────────────────────────────────────────────────────────
    def _preview_due(self, series: _Series, now: dt.datetime) -> bool:
        state = series.state
        if state.closed is None or (state.trade is None and state.signal is None):
            return False
        return series.previewed_at is None or now - series.previewed_at >= PREVIEW_INTERVAL

    def _load(self, symbol: str) -> _Series:
        state = self._repository.checkpoint(symbol) or ds.State()
        since = state.trade.entry_day if state.trade is not None else None
        bars = self._repository.recent_bars(symbol, count=ds.ATR_BARS, since=since)
        # Poslední zapsaný stav symbolu: po restartu se čas poslední minuty ani náhled neztratí
        stored = self._repository.status(symbol)
        status = None
        if stored is not None:
            status = _Status(
                stored.status, stored.reason, stored.detail, stored.evaluated_to, stored.preview
            )
        return _Series(state=state, bars=bars, status=status)

    def _remember(self, series: _Series, result: ds.DayResult) -> None:
        series.state = result.state
        if result.bar is not None:
            series.bars.append(result.bar)
        keep = ds.ATR_BARS
        trade = result.state.trade
        if trade is not None:
            keep = max(keep, sum(1 for bar in series.bars if bar.day >= trade.entry_day))
        del series.bars[:-keep]
        series.previewed_at = None
        # `close_day` zapsal i stav symbolu: běží, bez náhledu
        series.status = _Status("running", evaluated_to=result.state.evaluated_to)

    def _first_run_at(self) -> dt.datetime:
        """První běh úlohy nad tímto záznamem; dny, které skončily před ním, čas uzavření nemají.

        Ukládá se s prvním řádkem stavu symbolu, takže ho pozná i běh po restartu.
        """
        if self._first_run is None:
            self._first_run = self._repository.first_run_at() or self._clock()
        return self._first_run

    def _cost_at(self, symbol: str) -> Callable[[dt.datetime], float]:
        return lambda ts: ds.trade_cost_usd(symbol, self._fee_at(ts))

    def _save_status(
        self,
        symbol: str,
        series: _Series,
        status: SeriesStatus,
        reason: str | None = None,
        detail: str | None = None,
        *,
        shown: tuple[dt.datetime | None, TradeRow | None] | None = None,
    ) -> None:
        """Zapíše stav symbolu, když se změnil.

        `shown` je čas poslední vyhodnocené minuty a náhled; None = obojí zůstává, jak je.
        """
        previous = series.status
        if shown is not None:
            evaluated_to, preview = shown
        elif previous is not None:
            evaluated_to, preview = previous.evaluated_to, previous.preview
        else:
            evaluated_to, preview = None, None
        new = _Status(status, reason, detail, evaluated_to, preview)
        if new == previous:
            return
        self._repository.save_status(
            symbol,
            status=status,
            reason=reason,
            detail=detail,
            shown=shown,
            updated_at=self._clock(),
            started_at=self._first_run_at(),
        )
        if previous is None or (previous.status, previous.reason) != (status, reason):
            logger.info("Denní setup %s: %s%s", symbol, status, f" ({reason})" if reason else "")
        series.status = new

    def _on_error(self, symbol: str, exc: Exception) -> None:
        """Chyba symbolu: příští běh čte záznam znovu; loguje se jen nová chyba, symbol stojí."""
        self._series.pop(symbol, None)
        message = f"{type(exc).__name__}: {exc}"
        if self._errors.get(symbol) == message:
            return
        self._errors[symbol] = message
        logger.error("Denní setup %s selhal, příští běh to zkusí znovu", symbol, exc_info=exc)
        try:
            self._repository.save_status(
                symbol,
                status="halted",
                reason=HALT_ERROR,
                detail=message[:500],
                shown=None,
                updated_at=self._clock(),
                started_at=self._first_run_at(),
            )
        except Exception:
            logger.exception("Denní setup %s: stav symbolu po chybě nejde zapsat", symbol)

    def _log_day(self, symbol: str, day: dt.date, result: ds.DayResult) -> None:
        bar = result.bar
        if bar is None:
            described = "mezera dat (bez baru)"
        else:
            described = f"bar z {bar.minutes} minut{', neúplný' if bar.incomplete else ''}"
        logger.info(
            "Denní setup %s %s uzavřen: %s, výsledků %d, čekající signál %s, otevřený obchod %s",
            symbol,
            day,
            described,
            len(result.outcomes),
            "ano" if result.state.signal is not None else "ne",
            "ano" if result.state.trade is not None else "ne",
        )
