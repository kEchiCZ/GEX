"""Denní setup „Slabý závěr“ — úloha nad uloženými minutami (#2055, #2056, ADR-0064 body 5, 7 a 9).

Hlavní smyčka enginu úlohu pouští při každém průchodu přes `background.BackgroundJob`: běží
ve vlákně, minutový cyklus na ni nečeká a IBKR nevolá. Čte partice barů a záznam v PG, počítá
čistými funkcemi `compute/daily_setups` a `compute/daily_setup_rolls` a zapisuje přes
`storage/daily_setups_store`.

- **Uzavření dne:** skončený obchodní den uzavře nejdřív 15 minut po konci obchodování
  (`evaluate_day`), vždy ze stavu po uzavření předchozího dne a z minut uložených v tu chvíli.
  Čas uzavření čte z hodin až po načtení minut. Dny, které skončily před prvním během úlohy,
  uzavírá bez času (zpětný dopočet); první běh se ukládá s prvním řádkem stavu symbolu.
- **Neuzavřený den:** s čekajícím signálem nebo otevřeným obchodem počítá náhled (`advance`)
  nejvýš jednou za 5 minut, pokaždé znovu od stavu po uzavření předchozího dne. Náhled žije
  jen ve stavu symbolu, do řádků obchodů nesahá.
- **Přepnutí kontraktu:** při každém běhu porovná kontraktní měsíc pipeline symbolu s posledním
  řádkem tabulky přepnutí. Novější měsíc zapíše řádek, starší záznam symbolu zastaví s důvodem,
  stejný nezapíše nic.
- **Ověření přepnutí:** od zjištění do konce ověřování se každý skončený den před uzavřením
  ověří proti minutové historii obou kontraktů (`verify_day`): prozatímní hranice, mezera
  a vyřazené minuty jdou do řádku přepnutí jednou transakcí. Historii běh dostává jako vstup
  (čte ji `ibkr/contract_history` ve smyčce asyncio) a vrací, kterou potřebuje příště.
- **Kdy symbol nevyhodnocuje:** pipeline symbolu neběží nebo nezná kontrakt; ověření přepnutí
  čeká na historii z IBKR nebo záznam stojí; po startu enginu běží startovní doplnění barů.
  Na doplnění čeká s uzavřením dne, dokud neskončí; i bez něj uzavře skončené dny v posledním
  průchodu smyčky před vstupní minutou.
- **Pravidla v2 (#2126):** den, kterým vznikl signál v1, dostane při uzavření stav tří podmínek
  positioningu (`compute/daily_setup_positioning`) a zapíše ho se signálem jednou transakcí.
  Řádky `levels` čte podle štítku minuty, takže na čase uzavření nezáleží. Max pain čte u dne
  s časem uzavření z archivu OI v PG ještě před časem uzavření (čtení je součást rozhodnutí),
  u dne bez času uzavření (zpětný dopočet) z logu `features`.
- Úloha není hlídač dat: nic neposílá, jen loguje a píše stav symbolu pro blok.
"""

import asyncio
import datetime as dt
import logging
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Protocol

from gexlens_engine.compute import daily_setup_positioning as dp
from gexlens_engine.compute import daily_setup_rolls as dr
from gexlens_engine.compute import daily_setups as ds
from gexlens_engine.compute.settle import next_trading_session
from gexlens_engine.compute.setups import SetupParams
from gexlens_engine.ibkr.contract_history import (
    ContractHistoryReader,
    HistoryNeed,
    HistorySnapshot,
)
from gexlens_engine.storage.daily_setups_store import (
    DailySetupRepository,
    KnownRoll,
    RollRow,
    RollVerification,
    SeriesStatus,
    TradeRow,
    rows_after,
)
from gexlens_engine.storage.oi_archive import OIEodRepository
from gexlens_engine.storage.parquet_store import (
    read_bars,
    read_features_max_pain,
    read_levels_partition,
)
from gexlens_engine.storage.setup_params_store import SetupParamsRepository

logger = logging.getLogger(__name__)

#: Instrumenty definice v1 (ES → 1 MES, NQ → 1 MNQ)
SYMBOLS: tuple[str, ...] = tuple(ds.MEASURED_SHARPE)
#: Náhled neuzavřeného dne s čekajícím signálem nebo otevřeným obchodem nejvýš jednou za 5 minut
PREVIEW_INTERVAL = dt.timedelta(minutes=5)
_MINUTE = dt.timedelta(minutes=1)
_DAY = dt.timedelta(days=1)

#: Prosincové přepnutí 2026 z logu enginu (#1901 issuecomment-7679313659): úloha tehdy ještě
#: neexistovala, řádky se doplní jednou při zavedení schématu. Hranici a mezeru změří ověření
DECEMBER_2026_ROLLS: tuple[KnownRoll, ...] = (
    KnownRoll("ES", "202612", "202703", dt.datetime(2026, 12, 10, 21, 1, 10, tzinfo=dt.UTC)),
    KnownRoll("NQ", "202612", "202703", dt.datetime(2026, 12, 10, 21, 1, 17, tzinfo=dt.UTC)),
)

#: Proč symbol čeká nebo stojí (`daily_setup_state.reason`)
WAIT_NO_PIPELINE = "no_pipeline"
WAIT_NO_CONTRACT = "no_contract"
WAIT_ROLL = "roll_verification"
WAIT_BACKFILL = "startup_backfill"
HALT_ROLL = "roll"
HALT_ERROR = "error"

#: (symbol, začátek, konec) → uložené minuty se `začátek ≤ ts < konec`, vzestupně
MinuteReader = Callable[[str, dt.datetime, dt.datetime], Sequence[ds.StoredMinute]]

_NO_HISTORY = HistorySnapshot()


def partition_reader(derived_dir: Path) -> MinuteReader:
    """Čtenář minut z partic `derived/{symbol}/bars` (UTC dny, do kterých okno sahá)."""

    def read(symbol: str, start: dt.datetime, end: dt.datetime) -> Sequence[ds.StoredMinute]:
        # `read_bars` vrací `since < ts ≤ until`; minuty mají štítek začátku celé minuty
        return read_bars(derived_dir, symbol, start - _MINUTE, end - _MINUTE)

    return read


def _chain(expiry: dt.date) -> str:
    """Složka a klíč opčního řetězu s expirací `expiry` (`RRRRMMDD`)."""
    return expiry.strftime("%Y%m%d")


class PositioningInputs(Protocol):
    """Vstupy tří podmínek pravidel v2, jak je úloha čte (definice v2, #2126)."""

    def levels(
        self, symbol: str, expiry: dt.date, utc_day: dt.date
    ) -> Sequence[dp.LevelsReading] | dp.MissingSource:
        """Řádky `levels` řetězu `expiry` z partice dne `utc_day` v pořadí zápisu."""

    def max_pain_log(
        self, symbol: str, expiry: dt.date, utc_day: dt.date
    ) -> Sequence[dp.MaxPainReading] | dp.MissingSource:
        """Řádky logu `features` řetězu `expiry` z partice dne `utc_day` v pořadí zápisu."""

    def oi(self, symbol: str, expiry: dt.date, day: dt.date) -> Mapping[tuple[float, str], float]:
        """Archiv OI řetězu `expiry` pod klíčem dne `day`: (strike, strana) → OI přes série."""


@dataclass(frozen=True)
class StoredPositioning:
    """Vstupy pravidel v2 z partic `derived/` a z archivu OI v PG. Blokující čtení."""

    derived_dir: Path
    oi_repository: OIEodRepository

    def levels(
        self, symbol: str, expiry: dt.date, utc_day: dt.date
    ) -> Sequence[dp.LevelsReading] | dp.MissingSource:
        if not (self.derived_dir / symbol / _chain(expiry)).is_dir():
            return "no_chain"
        rows = read_levels_partition(self.derived_dir, symbol, _chain(expiry), utc_day)
        if rows is None:
            return "no_partition"
        return [dp.LevelsReading(row.ts_min, row.flip, row.put_wall, row.total_gex) for row in rows]

    def max_pain_log(
        self, symbol: str, expiry: dt.date, utc_day: dt.date
    ) -> Sequence[dp.MaxPainReading] | dp.MissingSource:
        rows = read_features_max_pain(self.derived_dir, symbol, _chain(expiry), utc_day)
        if rows is None:
            return "no_partition"
        return [dp.MaxPainReading(ts, max_pain) for ts, max_pain in rows]

    def oi(self, symbol: str, expiry: dt.date, day: dt.date) -> Mapping[tuple[float, str], float]:
        # Stejné čtení jako intradenní max pain (`setups._refresh_max_pain`): klíč dne,
        # součet přes série, bez podmínky stáří nebo úplnosti
        records = self.oi_repository.values_for(symbol, _chain(expiry), day)
        return {(record.strike, record.right): record.oi for record in records}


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


class _PipelineLike(Protocol):
    @property
    def startup_backfill_done(self) -> Callable[[], bool]: ...

    @property
    def front_expiry(self) -> dt.date | None: ...


@dataclass(frozen=True)
class PipelineView:
    """Co běh úlohy ví o běžící pipeline symbolu."""

    #: Skončilo její startovní doplnění barů? I tehdy, když selhalo nebo ho zastavení zrušilo
    backfill_done: bool
    #: Kontraktní měsíc front kontraktu, který pipeline sleduje (`YYYYMM`); None = nezná ho
    contract: str | None


def pipeline_views(pipelines: Mapping[str, _PipelineLike]) -> dict[str, PipelineView]:
    """Snímek běžících pipeline pro běh úlohy; symbol bez pipeline ve snímku chybí.

    Čte jen paměť, takže ho hlavní smyčka skládá při každém průchodu. Kontrakt se pozná podle
    měsíce expirace, ať ho pipeline vzala z IBKR, z cache discovery nebo z definic tastytrade.
    """
    return {
        symbol: PipelineView(
            backfill_done=pipeline.startup_backfill_done(),
            contract=(
                dr.contract_month(pipeline.front_expiry)
                if pipeline.front_expiry is not None
                else None
            ),
        )
        for symbol, pipeline in pipelines.items()
    }


#: Jeden průchod úlohy pro `BackgroundJob`: snímek pipeline a snímek stažené historie
DailySetupPass = Callable[[Mapping[str, PipelineView], HistorySnapshot], None]


def daily_setup_pass(
    job: "DailySetupJob", history: ContractHistoryReader, loop: asyncio.AbstractEventLoop
) -> DailySetupPass:
    """Průchod úlohy ve vlákně, který smyčce asyncio hned předá požadavek na další historii.

    Oba snímky bere hlavní smyčka při spuštění průchodu, takže vlákno čtečku nečte. Co běh
    potřebuje příště, předá smyčce po doběhu: čtení začne ve stejné minutě a další průchod už
    historii má. Minutový cyklus nečeká na nic z toho.
    """

    def one_pass(pipelines: Mapping[str, PipelineView], histories: HistorySnapshot) -> None:
        needs = job.run(pipelines, histories)
        loop.call_soon_threadsafe(history.request, needs)

    return one_pass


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
    #: Přepnutí, jehož ověřování běží: první řádek bez konce ověřování
    active: RollRow | None = None


def roll_inputs(rows: Sequence[RollRow]) -> RollInputs:
    """Hranice rollů, vyřazené minuty a meze vyhodnocení z řádků přepnutí (ADR-0064 bod 5).

    - První řádek bez starého kontraktu je výchozí stav: dny před jeho zjištěním se
      nedopočítávají (neví se, který kontrakt se tehdy měřil). Nese-li první řádek starý
      kontrakt, smí řada začít historií ATR.
    - Ověřuje se vždy jen první řádek přepnutí bez konce ověřování; uzavřít jde jen dny, které
      prošly. Dokud žádný neprošel, platí poslední den dřívějšího ověřování: jeho minuty patří
      dřívějšímu přepnutí a znovu se neověřují. Pozdější řádky čekají, až na ně přijde řada.
    - Hranice a mezera se zapisují spolu; jedna bez druhé je vada záznamu (ValueError).
    """
    if not rows:
        return RollInputs()
    boundaries: list[ds.RollBoundary] = []
    excluded: set[dt.datetime] = set()
    active: RollRow | None = None
    verified_through: dt.date | None = None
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
        if active is not None:
            continue
        if row.verified_through is not None:
            verified_through = row.verified_through
        if row.verified_at is None:
            active = row
    first = rows[0]
    start = ds.history_start()
    if first.old_contract is None:
        start = max(start, ds.trading_day_of(first.detected_at))
    return RollInputs(
        boundaries=tuple(sorted(boundaries, key=lambda boundary: boundary.ts)),
        excluded=frozenset(excluded),
        start=start,
        verifying=active is not None,
        verified_through=verified_through if active is not None else None,
        halt=next((row.halt_reason for row in rows if row.halt_reason), None),
        active=active,
    )


def another_pass_before(entry: dt.datetime, now: dt.datetime) -> bool:
    """Přijde po průchodu hlavní smyčky v čase `now` ještě další před vstupní minutou `entry`?

    Smyčka běží jednou za minutu, takže další průchod přijde nejdřív s další celou minutou.
    Známé omezení: zpozdí-li se průchod přes celou minutu, poslední průchod před vstupní
    minutou nenastane a den se uzavře až po ní.
    """
    return now.replace(second=0, microsecond=0) + _MINUTE < entry


def _midnight_after(day: dt.date) -> dt.datetime:
    return dt.datetime.combine(day + _DAY, dt.time(0, 0), tzinfo=dt.UTC)


def _histories(
    histories: HistorySnapshot,
    wanted: Sequence[HistoryNeed],
    contracts: tuple[str, str],
) -> tuple[dict[dt.datetime, dr.HistoryMinute], dict[dt.datetime, dr.HistoryMinute]] | None:
    """Historie starého a nového kontraktu složená z požadovaných dnů; None = některý chybí.

    Den stažený dřív, než kam má historie sahat, se bere jako chybějící: při stažení ještě
    běžel.
    """
    merged: dict[str, dict[dt.datetime, dr.HistoryMinute]] = {contracts[0]: {}, contracts[1]: {}}
    for need in wanted:
        history = histories.loaded.get(need.key)
        if history is None or history.fetched_at < need.until:
            return None
        merged[need.contract].update(history.bars)
    return merged[contracts[0]], merged[contracts[1]]


@dataclass(frozen=True)
class _Waiting:
    """Proč symbol čeká; `detail` je text pro blok (u ověření rollu poslední chyba čtení)."""

    reason: str
    detail: str | None = None


def _missing_detail(histories: HistorySnapshot, wanted: Sequence[HistoryNeed]) -> str | None:
    """Proč se první chybějící den historie nepovedlo stáhnout; None = jen se ještě nečetl."""
    for need in sorted(wanted, key=lambda need: need.key):
        message = histories.failed.get(need.key)
        if message is not None:
            return f"historie {need.contract} za {need.day}: {message}"[:500]
    return None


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
        positioning: PositioningInputs,
        fee_at: Callable[[dt.datetime], float],
        clock: Callable[[], dt.datetime] = lambda: dt.datetime.now(dt.UTC),
        symbols: Sequence[str] = SYMBOLS,
    ) -> None:
        self._repository = repository
        self._read = read_minutes
        self._positioning = positioning
        self._fee_at = fee_at
        self._clock = clock
        self._symbols = tuple(symbols)
        self._series: dict[str, _Series] = {}
        self._first_run: dt.datetime | None = None
        self._errors: dict[str, str] = {}
        #: Symboly, které v minulém běhu neměly pipeline
        self._absent: set[str] = set()

    def run(
        self,
        pipelines: Mapping[str, PipelineView],
        histories: HistorySnapshot = _NO_HISTORY,
    ) -> list[HistoryNeed]:
        """Jeden běh: zjistí přepnutí kontraktu, uzavře skončené dny a spočítá náhled.

        `pipelines` je snímek z hlavní smyčky (`pipeline_views`), `histories` minutová historie
        kontraktů stažená do této chvíle. Vrací, kterou historii ověření přepnutí potřebuje
        příště; co ve výčtu není, smí čtečka zahodit. Chyba jednoho symbolu druhý nezastaví.
        """
        needs: dict[tuple[str, str, dt.date], HistoryNeed] = {}
        for symbol in self._symbols:
            try:
                for need in self._run_symbol(symbol, pipelines.get(symbol), histories):
                    known = needs.get(need.key)
                    if known is None or need.until > known.until:
                        needs[need.key] = need
                self._errors.pop(symbol, None)
            except Exception as exc:
                self._on_error(symbol, exc)
        return [needs[key] for key in sorted(needs)]

    # ── jeden symbol ─────────────────────────────────────────────────────────
    def _run_symbol(
        self,
        symbol: str,
        pipeline: PipelineView | None,
        histories: HistorySnapshot,
    ) -> list[HistoryNeed]:
        first_run = self._first_run_at()
        series = self._series.get(symbol)
        if series is None:
            series = self._series[symbol] = self._load(symbol)
        if pipeline is None:
            # Bez pipeline se neví, který kontrakt se měří (ADR-0064 bod 5). Stav se zapíše až
            # při druhém běhu po sobě: roll expirace opcí v settle pipeline na minutu zastaví
            if symbol in self._absent:
                self._save_status(symbol, series, "waiting", WAIT_NO_PIPELINE)
            self._absent.add(symbol)
            return []
        self._absent.discard(symbol)
        if pipeline.contract is None:
            self._save_status(symbol, series, "waiting", WAIT_NO_CONTRACT)
            return []
        rows = self._detect(symbol, pipeline.contract)
        rolls = roll_inputs(rows)
        needs: list[HistoryNeed] = []
        waiting: _Waiting | None = None
        if rolls.halt is None:
            waiting, rolls = self._close_days(
                symbol, series, rows, pipeline.backfill_done, first_run, histories, needs
            )
        if rolls.halt is not None:
            self._save_status(symbol, series, "halted", HALT_ROLL, rolls.halt)
            return []
        shown: tuple[dt.datetime | None, TradeRow | None] | None = None
        now = self._clock()
        if self._preview_due(series, now):
            if rolls.verifying:
                # Od zjištění přepnutí do konce ověřování se den vyhodnotí až po svém skončení:
                # náhled se nepočítá a starý se nedrží
                last = series.status
                shown = (last.evaluated_to if last is not None else None, None)
                waiting = waiting or _Waiting(WAIT_ROLL)
            else:
                preview, evaluated_to = self._preview(symbol, series, rolls)
                shown = (evaluated_to, preview)
                series.previewed_at = now
        if waiting is None:
            self._save_status(symbol, series, "running", shown=shown)
        else:
            self._save_status(
                symbol, series, "waiting", waiting.reason, waiting.detail, shown=shown
            )
        return needs

    def _detect(self, symbol: str, contract: str) -> list[RollRow]:
        """Porovná kontrakt pipeline s posledním řádkem přepnutí; vrací řádky po zjištění.

        Novější měsíc je přepnutí a zapíše řádek, první řádek symbolu je výchozí stav bez
        starého kontraktu. Stejný měsíc nezapíše nic (restart na tomtéž kontraktu). Starší
        měsíc než poslední zapsaný záznam symbolu zastaví s důvodem: kontrakt se mění jen
        dopředu.
        """
        rows = self._repository.rolls(symbol)
        last = rows[-1].new_contract if rows else None
        if last == contract:
            return rows
        if last is not None and contract < last:
            if rows[-1].halt_reason is None:
                reason = f"pipeline sleduje kontrakt {contract}, starší než poslední zapsaný {last}"
                self._repository.halt_roll(symbol, last, reason)
                logger.warning("Denní setup %s: %s, záznam stojí", symbol, reason)
                return self._repository.rolls(symbol)
            return rows
        self._repository.record_contract(
            symbol, contract, old_contract=last, detected_at=self._clock()
        )
        if last is None:
            logger.info("Denní setup %s: výchozí kontrakt %s, řada začíná dnes", symbol, contract)
        else:
            logger.info(
                "Denní setup %s: přepnutí kontraktu %s → %s, hranici a mezeru změří ověření",
                symbol,
                last,
                contract,
            )
        return self._repository.rolls(symbol)

    def _close_days(
        self,
        symbol: str,
        series: _Series,
        rows: Sequence[RollRow],
        backfill_done: bool,
        first_run: dt.datetime,
        histories: HistorySnapshot,
        needs: list[HistoryNeed],
    ) -> tuple[_Waiting | None, RollInputs]:
        """Uzavře po řadě skončené dny; vrací, proč některý čeká, a co platí z řádků přepnutí
        po případném ověření."""
        rolls = roll_inputs(rows)
        if rolls.start is None:
            raise ValueError(f"Tabulka přepnutí {symbol} nemá po zjištění kontraktu žádný řádek")
        closed = series.state.closed
        day = rolls.start if closed is None else next_trading_session(closed)
        now = self._clock()
        # Obchodní den, který právě běží; dny před ním skončily. Signál posledního z nich má
        # vstupní minutu na první minutě jeho baru podle rozvrhu
        current = ds.trading_day_of(now)
        if day >= current or now < ds.decision_time(day):
            return None, rolls
        entry = ds.first_scheduled_minute(current)
        if not backfill_done and not (now < entry and not another_pass_before(entry, now)):
            # Rozhodnutí vlastníka z 26. 12. 2026 (B, potom 2 A): po založení pipeline počkat
            # na doplněné minuty. Bez nich se uzavírá jen v posledním průchodu smyčky před
            # vstupní minutou; po ní se čeká dál a strop dá až další vstupní minuta
            return _Waiting(WAIT_BACKFILL), rolls
        cost_at = self._cost_at(symbol)
        while day < current:
            minutes = self._read(symbol, *ds.day_segment(day))
            # Den, který skončil před prvním během úlohy, čas uzavření nemá (zpětný dopočet)
            timed = ds.bar_end(day) >= first_run
            # Archiv OI pro pravidlo max pain se čte před časem uzavření: čtení je součást
            # rozhodnutí (definice v2). Den bez času uzavření čte log `features`
            archive: Mapping[tuple[float, str], float] | None = None
            if timed and day >= ds.MEASUREMENT_START:
                archive = self._positioning.oi(symbol, next_trading_session(day), day)
            # Čas uzavření až po načtení minut a archivu, těsně před výpočtem
            now = self._clock()
            if now < ds.decision_time(day):
                return None, rolls
            active = rolls.active
            verification: RollVerification | None = None
            if active is not None and (
                rolls.verified_through is None or day > rolls.verified_through
            ):
                # Od zjištění přepnutí do konce ověřování se den před použitím minut ověří.
                # Výsledek se zapíše až s uzavřením dne, jednou transakcí
                wanted: list[HistoryNeed] = []
                verification = self._verify(symbol, active, day, minutes, histories, wanted, now)
                if verification is None:
                    needs.extend(wanted)
                    waiting = _Waiting(WAIT_ROLL, _missing_detail(histories, wanted))
                    return waiting, roll_inputs(self._repository.rolls(symbol))
                rows = [
                    verification.applied(day) if row.new_contract == active.new_contract else row
                    for row in rows
                ]
                rolls = roll_inputs(rows)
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
                    closed_at=now if timed else None,
                )
            context: dp.Positioning | None = None
            if dp.signal_of_day(result, day) is not None:
                context = self._conditions(symbol, day, result.bar, rows, rolls, archive, now)
            self._repository.close_day(
                symbol,
                day,
                before=before,
                result=result,
                computed_at=now,
                started_at=first_run,
                verification=verification,
                positioning=context,
            )
            self._remember(series, result)
            if verification is not None:
                self._log_verification(symbol, day, verification)
            self._log_day(symbol, day, result)
            day = next_trading_session(day)
        return None, rolls

    # ── podmínky positioningu pravidel v2 ────────────────────────────────────
    def _conditions(
        self,
        symbol: str,
        day: dt.date,
        bar: ds.DailyBar | None,
        rows: Sequence[RollRow],
        rolls: RollInputs,
        archive: Mapping[tuple[float, str], float] | None,
        read_at: dt.datetime,
    ) -> dp.Positioning:
        """Stav tří podmínek u signálu dne `day` (definice v2).

        `archive` je archiv OI řetězu dalšího dne přečtený před časem uzavření `read_at`;
        None = den čas uzavření nemá a max pain se čte z logu `features`. Řádky `levels`
        a logu se čtou podle štítku minuty z partice UTC dne času čtení.
        """
        if bar is None:
            raise ValueError(f"Signál {symbol} {day} bez baru dne")
        close, close_ts = dp.real_close(bar), bar.close_ts
        plan = dp.read_plan(day)
        next_day, end, us_open = plan.next_day, plan.end, plan.us_open
        boundaries = rolls.boundaries
        inputs = self._positioning
        gamma = dp.gamma_condition(
            close,
            close_ts,
            inputs.levels(symbol, next_day, dp.partition_day(end)),
            end,
            boundaries,
        )
        put_wall = dp.put_wall_condition(
            close,
            close_ts,
            inputs.levels(symbol, day, dp.partition_day(us_open)),
            us_open,
            boundaries,
        )
        if archive is None:
            max_pain = dp.max_pain_log_condition(
                close,
                close_ts,
                inputs.max_pain_log(symbol, next_day, dp.partition_day(end)),
                end,
                boundaries,
            )
        else:
            switches = [
                dp.ContractSwitch(row.old_contract, row.new_contract, row.boundary_ts)
                for row in rows
            ]
            max_pain = dp.max_pain_archive_condition(
                close,
                archive,
                read_at,
                same_contract=dp.chain_contract(next_day) == dp.contract_at(switches, close_ts),
            )
        return dp.Positioning(
            close, {dp.GAMMA: gamma, dp.PUT_WALL: put_wall, dp.MAX_PAIN: max_pain}
        )

    # ── ověření přepnutí kontraktu ───────────────────────────────────────────
    def _verify(
        self,
        symbol: str,
        row: RollRow,
        day: dt.date,
        minutes: Sequence[ds.StoredMinute],
        histories: HistorySnapshot,
        wanted: list[HistoryNeed],
        now: dt.datetime,
    ) -> RollVerification | None:
        """Ověří den `day` pod přepnutím `row`; None = den zatím ověřit nejde.

        Nic nezapisuje: výsledek jde do záznamu s uzavřením dne. Do `wanted` dává historii,
        kterou ověření potřebuje. Den nejde ověřit, dokud některá chybí (další běh to zkusí
        znovu), nebo když mezeru nejde změřit; potom zapíše důvod a záznam symbolu stojí.
        """
        if row.old_contract is None:
            raise ValueError(f"Výchozí stav {symbol} {row.new_contract} se neověřuje")
        contracts = (row.old_contract, row.new_contract)
        start, end = ds.day_segment(day)
        stored = [minute for minute in minutes if start <= minute.ts < end]
        wanted.extend(
            HistoryNeed(symbol, contract, utc_day, min(end, _midnight_after(utc_day)))
            for utc_day in sorted({minute.ts.date() for minute in stored})
            for contract in contracts
        )
        loaded = _histories(histories, wanted, contracts)
        if loaded is None:
            return None
        result = dr.verify_day(row.assigned, stored, *loaded)
        boundary, gap = result.boundary, None
        if boundary is not None and boundary == row.boundary_ts and row.gap is not None:
            gap = row.gap
        elif boundary is not None:
            # Mezera: od dne hranice zpět, den UTC po dni, dokud se nenajde 60 společných
            # minut nebo neskončí okno 96 hodin
            differences: list[float] = []
            old: dict[dt.datetime, dr.HistoryMinute] = {}
            new: dict[dt.datetime, dr.HistoryMinute] = {}
            for utc_day in dr.gap_days(boundary):
                until = min(boundary, _midnight_after(utc_day))
                span = [HistoryNeed(symbol, contract, utc_day, until) for contract in contracts]
                wanted.extend(span)
                found = _histories(histories, span, contracts)
                if found is None:
                    return None
                old.update(found[0])
                new.update(found[1])
                differences = dr.common_differences(boundary, old, new)
                if len(differences) == dr.GAP_MINUTES:
                    break
            gap = dr.roll_gap(differences)
            if gap is None:
                reason = (
                    f"mezeru rollu {row.old_contract} → {row.new_contract} nejde změřit:"
                    f" {len(differences)} společných minut za 96 hodin před hranicí"
                    f" {boundary:%Y-%m-%dT%H:%M} UTC"
                )
                self._repository.halt_roll(symbol, row.new_contract, reason)
                logger.warning("Denní setup %s: %s, záznam stojí", symbol, reason)
                wanted.clear()
                return None
        # Ověřování končí prvním dnem, který skončil po zjištění a ve kterém nebo před kterým
        # leží hranice
        done = boundary is not None and ds.bar_end(day) > row.detected_at
        return RollVerification(
            row=row,
            assigned=result.runs,
            excluded=result.excluded,
            boundary_ts=boundary,
            gap=gap,
            verified_at=now if done else None,
        )

    def _log_verification(self, symbol: str, day: dt.date, verification: RollVerification) -> None:
        """Co ověření dne zapsalo: vyřazené minuty jako WARNING, konec ověřování jako INFO."""
        row = verification.row
        if verification.excluded:
            logger.warning(
                "Denní setup %s %s: %d minut jiného kontraktu se nepoužije (%s až %s UTC,"
                " přepnutí %s → %s); bar ponese příznak neúplný",
                symbol,
                day,
                len(verification.excluded),
                f"{verification.excluded[0]:%Y-%m-%dT%H:%M}",
                f"{verification.excluded[-1]:%Y-%m-%dT%H:%M}",
                row.old_contract,
                row.new_contract,
            )
        if (
            verification.verified_at is not None
            and verification.boundary_ts is not None
            and verification.gap is not None
        ):
            logger.info(
                "Denní setup %s: přepnutí %s → %s ověřeno dnem %s, hranice %s UTC, mezera %+.2f b",
                symbol,
                row.old_contract,
                row.new_contract,
                day,
                f"{verification.boundary_ts:%Y-%m-%dT%H:%M}",
                verification.gap,
            )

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
