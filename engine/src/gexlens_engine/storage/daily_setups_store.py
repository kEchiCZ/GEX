"""Záznam denního setupu „Slabý závěr“ v PG (#2055, #2056, ADR-0064 bod 7).

Čtyři tabulky bez delete API:

- `daily_setup_bars`: řádek za každý uzavřený obchodní den a symbol. Ceny jsou upravené
  (`compute/daily_setups`); den bez baru (mezera dat) má ceny NULL.
- `daily_setup_trades`: řádek za signál (varianta × verze definice × symbol × den signálu),
  obchod i neprovedený signál. Nese i kontext positioningu signálu (#2126): závěr dne a stav
  tří podmínek pravidel v2. Zapisuje se s řádkem při uzavření dne signálu a potom se nemění.
- `daily_setup_rolls`: přepnutí kontraktu s hranicí, mezerou a vyřazenými minutami. Řádek
  zapisuje zjištění přepnutí (`record_contract`); výsledek ověření dne se zapisuje s uzavřením
  téhož dne jednou transakcí (`close_day`). Po konci ověřování se hranice a mezera nemění.
- `daily_setup_state`: stav řady symbolu. Kontrolní stav po posledním uzavřeném dni, ze kterého
  úloha po restartu pokračuje, a k němu stav pro blok (běží, čeká, stojí s důvodem), čas poslední
  vyhodnocené minuty a náhled neuzavřeného dne.

Co uzavření dne zapsalo, se nemění: bar a neprovedený nebo uzavřený obchod vůbec, čekající
signál a otevřený obchod jen dopředu. Den se zapisuje jednou transakcí (`close_day`) a jen
tehdy, když v záznamu navazuje na poslední uzavřený den; jinak je to chyba a nezapíše se nic.
Náhled neuzavřeného dne do řádků obchodů nesahá, žije jen ve stavu řady (`save_status`).
"""

import datetime as dt
from collections.abc import Sequence
from dataclasses import dataclass, replace
from typing import Any, Literal, cast

from sqlalchemy import (
    JSON,
    Boolean,
    Column,
    Date,
    DateTime,
    Float,
    Integer,
    MetaData,
    String,
    Table,
    Text,
    func,
    insert,
    select,
    update,
)
from sqlalchemy.engine import Connection, Engine

from gexlens_engine.compute.daily_setup_positioning import (
    DEFINITION_VERSION as POSITIONING_DEFINITION,
)
from gexlens_engine.compute.daily_setup_positioning import (
    RULES,
    Condition,
    Positioning,
)
from gexlens_engine.compute.daily_setup_rolls import Run
from gexlens_engine.compute.daily_setups import (
    DEFINITION_VERSION,
    VARIANT,
    DailyBar,
    DayResult,
    ExitReason,
    RollBoundary,
    Signal,
    State,
    Trade,
    UnfilledReason,
    UnfilledSignal,
)

#: Stav řádku signálu: čeká na vstupní minutu · obchod běží · obchod skončil · signál nevstoupil
TradeStatus = Literal["pending", "open", "closed", "unfilled"]
#: Stav symbolu pro blok: běží · čeká (zkusí to znovu) · stojí
SeriesStatus = Literal["running", "waiting", "halted"]

daily_setups_metadata = MetaData()

daily_setup_bars = Table(
    "daily_setup_bars",
    daily_setups_metadata,
    Column("symbol", String(16), primary_key=True),
    Column("day", Date, primary_key=True),
    # Upravené ceny P′ = P − G; NULL ve všech polích baru = den bez baru (mezera dat)
    Column("open", Float, nullable=True),
    Column("high", Float, nullable=True),
    Column("low", Float, nullable=True),
    Column("close", Float, nullable=True),
    # G minuty závěru: skutečný závěr = close + gap_sum
    Column("gap_sum", Float, nullable=True),
    Column("minutes", Integer, nullable=True),
    # Minuty vyřazené při ověření rollu, včetně minut mimo bary před tímto dnem
    Column("excluded", Integer, nullable=True),
    Column("first_ts", DateTime(timezone=True), nullable=True),
    Column("close_ts", DateTime(timezone=True), nullable=True),
    Column("incomplete", Boolean, nullable=True),
    Column("computed_at", DateTime(timezone=True), nullable=False),
)

daily_setup_trades = Table(
    "daily_setup_trades",
    daily_setups_metadata,
    Column("variant", String(16), primary_key=True),
    Column("definition", Integer, primary_key=True),
    Column("symbol", String(16), primary_key=True),
    Column("signal_day", Date, primary_key=True),
    # Čas uzavření dne signálu; NULL = zpětný dopočet před prvním během úlohy
    Column("decided_at", DateTime(timezone=True), nullable=True),
    Column("ibs", Float, nullable=False),
    Column("atr", Float, nullable=False),
    # Stop, vstup i výstup jsou v upravených cenách
    Column("stop", Float, nullable=False),
    Column("status", String(16), nullable=False),
    # U neprovedeného signálu vstupní minuta a její open (open jen u důvodu `stop`)
    Column("entry_ts", DateTime(timezone=True), nullable=True),
    Column("entry", Float, nullable=True),
    # Náklad obchodu v USD z parametrů platných v čase vstupu; každý roll ho platí znovu
    Column("cost", Float, nullable=True),
    Column("exit_ts", DateTime(timezone=True), nullable=True),
    Column("exit", Float, nullable=True),
    # Obchod: stop | rule | time. Neprovedený signál: late | missing | stop
    Column("reason", String(16), nullable=True),
    # Hranice rollů uvnitř obchodu: [[čas ISO, mezera], …]
    Column("rolls", JSON, nullable=False),
    # Kontext positioningu signálu (pravidla v2, #2126): závěr dne ve skutečné ceně a pro každé
    # pravidlo verze definice, stav, důvod, přečtené hodnoty a štítek řádku nebo čas přečtení
    # archivu OI. Zapisuje se jen s novým řádkem
    Column("positioning", JSON, nullable=False),
    Column("computed_at", DateTime(timezone=True), nullable=False),
)

daily_setup_rolls = Table(
    "daily_setup_rolls",
    daily_setups_metadata,
    Column("symbol", String(16), primary_key=True),
    # Kontrakt se pozná podle kontraktního měsíce (YYYYMM)
    Column("new_contract", String(6), primary_key=True),
    # NULL = první řádek symbolu: výchozí stav, ne přepnutí
    Column("old_contract", String(6), nullable=True),
    Column("detected_at", DateTime(timezone=True), nullable=False),
    # První minuta nového kontraktu a mezera; do `verified_at` prozatímní
    Column("boundary_ts", DateTime(timezone=True), nullable=True),
    Column("gap", Float, nullable=True),
    # Minuty vyřazené při ověření: [čas ISO, …]
    Column("excluded", JSON, nullable=False),
    # Úseky přiřazených minut ověřených dnů: [[old | new, počet, první minuta ISO], …]; hledá
    # se mezi nimi dělení s nejméně minutami na špatné straně
    Column("assigned", JSON, nullable=False),
    # Poslední obchodní den, který ověřování prošlo; dny po něm na ověření čekají
    Column("verified_through", Date, nullable=True),
    # Konec ověřování: hranice a mezera se už nemění
    Column("verified_at", DateTime(timezone=True), nullable=True),
    # Proč záznam symbolu stojí (mezeru nejde změřit, pipeline sleduje starší kontrakt)
    Column("halt_reason", Text, nullable=True),
)

daily_setup_state = Table(
    "daily_setup_state",
    daily_setups_metadata,
    Column("symbol", String(16), primary_key=True),
    # První běh úlohy nad tímto záznamem; zapisuje se s řádkem a pak se nemění
    Column("started_at", DateTime(timezone=True), nullable=False),
    # Poslední uzavřený obchodní den a stav řady po něm (`State` jako JSON)
    Column("closed_day", Date, nullable=True),
    Column("checkpoint", JSON(none_as_null=True), nullable=True),
    Column("status", String(16), nullable=False),
    Column("reason", String(32), nullable=True),
    Column("detail", Text, nullable=True),
    # Poslední vyhodnocená minuta (uzavřením dne nebo náhledem)
    Column("evaluated_to", DateTime(timezone=True), nullable=True),
    # Náhled neuzavřeného dne: prozatímní řádek čekajícího signálu nebo běžícího obchodu
    Column("preview", JSON(none_as_null=True), nullable=True),
    Column("updated_at", DateTime(timezone=True), nullable=False),
)


class DailySetupConflict(RuntimeError):
    """Zápis nenavazuje na záznam: den už někdo uzavřel, nebo řádek není ve stavu, ze kterého
    se smí měnit. Nezapíše se nic."""


@dataclass(frozen=True)
class TradeRow:
    """Řádek signálu: čekající signál, obchod nebo neprovedený signál."""

    symbol: str
    signal_day: dt.date
    decided_at: dt.datetime | None
    ibs: float
    atr: float
    stop: float
    status: TradeStatus
    entry_ts: dt.datetime | None = None
    entry: float | None = None
    cost: float | None = None
    exit_ts: dt.datetime | None = None
    exit: float | None = None
    reason: ExitReason | UnfilledReason | None = None
    rolls: tuple[RollBoundary, ...] = ()
    variant: str = VARIANT
    definition: int = DEFINITION_VERSION


@dataclass(frozen=True)
class RollRow:
    """Řádek přepnutí kontraktu, jak ho zapsalo zjištění a ověření (#2056)."""

    symbol: str
    new_contract: str
    old_contract: str | None
    detected_at: dt.datetime
    boundary_ts: dt.datetime | None
    gap: float | None
    excluded: tuple[dt.datetime, ...]
    verified_through: dt.date | None
    verified_at: dt.datetime | None
    halt_reason: str | None
    #: Úseky přiřazených minut dnů, které ověřování prošlo
    assigned: tuple[Run, ...] = ()


@dataclass(frozen=True)
class RollVerification:
    """Výsledek ověření jednoho dne pod přepnutím `row`; zapisuje se s uzavřením toho dne."""

    #: Řádek, ze kterého ověření vyšlo
    row: RollRow
    assigned: tuple[Run, ...]
    #: Minuty vyřazené tímto dnem; připojí se k dřívějším, které se nemění
    excluded: tuple[dt.datetime, ...]
    #: Prozatímní hranice a mezera; zapisují se spolu
    boundary_ts: dt.datetime | None
    gap: float | None
    #: Konec ověřování: hranice a mezera se potom nemění
    verified_at: dt.datetime | None

    def __post_init__(self) -> None:
        if (self.boundary_ts is None) != (self.gap is None):
            raise ValueError(
                f"Hranice a mezera se zapisují spolu (hranice {self.boundary_ts},"
                f" mezera {self.gap})"
            )
        if self.verified_at is not None and self.boundary_ts is None:
            raise ValueError("Ověřování nejde ukončit bez hranice")

    def applied(self, day: dt.date) -> RollRow:
        """Řádek přepnutí, jak vypadá po zápisu ověření dne `day`."""
        return replace(
            self.row,
            verified_through=day,
            assigned=self.assigned,
            excluded=tuple(sorted({*self.row.excluded, *self.excluded})),
            boundary_ts=self.boundary_ts,
            gap=self.gap,
            verified_at=self.verified_at,
        )


@dataclass(frozen=True)
class KnownRoll:
    """Přepnutí kontraktu z doby před prvním během úlohy: úloha ho nezjistila, zapisuje se
    jednou při zavedení schématu (`seed_rolls`). Hranici a mezeru k němu změří ověření."""

    symbol: str
    old_contract: str
    new_contract: str
    detected_at: dt.datetime


@dataclass(frozen=True)
class SeriesStatusRow:
    """Stav symbolu pro blok „Denní setupy“."""

    symbol: str
    status: SeriesStatus
    reason: str | None
    detail: str | None
    evaluated_to: dt.datetime | None
    preview: TradeRow | None
    updated_at: dt.datetime


def _utc(value: dt.datetime | None) -> dt.datetime | None:
    """Čas z DB v UTC; sqlite vrací naivní hodnotu, která UTC je."""
    if value is None:
        return None
    return value.replace(tzinfo=dt.UTC) if value.tzinfo is None else value.astimezone(dt.UTC)


def _iso(value: dt.datetime | None) -> str | None:
    return None if value is None else value.astimezone(dt.UTC).isoformat()


def _parse(value: object) -> dt.datetime | None:
    return None if value is None else _utc(dt.datetime.fromisoformat(str(value)))


def _require(value: dt.datetime | None) -> dt.datetime:
    if value is None:
        raise ValueError("V záznamu chybí povinný čas")
    return value


def _rolls_to_json(rolls: Sequence[RollBoundary]) -> list[list[object]]:
    return [[_iso(boundary.ts), boundary.gap] for boundary in rolls]


def _rolls_from_json(data: object) -> tuple[RollBoundary, ...]:
    return tuple(
        RollBoundary(_require(_parse(ts)), float(gap))
        for ts, gap in cast(Sequence[Sequence[Any]], data or ())
    )


def _runs_to_json(runs: Sequence[Run]) -> list[list[object]]:
    return [[run.side, run.count, _iso(run.first_ts)] for run in runs]


def _runs_from_json(data: object) -> tuple[Run, ...]:
    return tuple(
        Run(side, int(count), _require(_parse(first_ts)))
        for side, count, first_ts in cast(Sequence[Sequence[Any]], data or ())
    )


def _signal_to_json(signal: Signal) -> dict[str, object]:
    return {
        "day": signal.day.isoformat(),
        "ibs": signal.ibs,
        "atr": signal.atr,
        "stop": signal.stop,
        "decided_at": _iso(signal.decided_at),
    }


def _signal_from_json(data: dict[str, Any]) -> Signal:
    return Signal(
        day=dt.date.fromisoformat(data["day"]),
        ibs=float(data["ibs"]),
        atr=float(data["atr"]),
        stop=float(data["stop"]),
        decided_at=_parse(data["decided_at"]),
    )


def positioning_to_json(positioning: Positioning) -> dict[str, object]:
    """Kontext positioningu signálu jako JSON; každé pravidlo nese verzi své definice."""
    return {
        "close": positioning.close,
        "rules": {
            rule: {
                "definition": POSITIONING_DEFINITION,
                "state": condition.state,
                "reason": condition.reason,
                "values": None if condition.values is None else dict(condition.values),
                "row_ts": _iso(condition.row_ts),
                "read_at": _iso(condition.read_at),
            }
            for rule, condition in positioning.conditions.items()
        },
    }


def positioning_from_json(data: dict[str, Any]) -> Positioning:
    """Opak `positioning_to_json`; jiná verze definice pravidla je vada záznamu."""
    conditions: dict[str, Condition] = {}
    for rule in RULES:
        stored = data["rules"][rule]
        if stored["definition"] != POSITIONING_DEFINITION:
            raise ValueError(
                f"Pravidlo {rule} je v záznamu ve verzi {stored['definition']},"
                f" kód čte verzi {POSITIONING_DEFINITION}"
            )
        conditions[rule] = Condition(
            state=stored["state"],
            reason=stored["reason"],
            values=stored["values"],
            row_ts=_parse(stored["row_ts"]),
            read_at=_parse(stored["read_at"]),
        )
    return Positioning(close=float(data["close"]), conditions=conditions)


def state_to_json(state: State) -> dict[str, object]:
    """Stav řady po uzavření dne jako JSON; čísla projdou beze ztráty (`repr` floatu)."""
    trade = state.trade
    return {
        "signal": None if state.signal is None else _signal_to_json(state.signal),
        "trade": None
        if trade is None
        else {
            "signal": _signal_to_json(trade.signal),
            "entry_ts": _iso(trade.entry_ts),
            "entry": trade.entry,
            "cost": trade.cost,
            "rolls": _rolls_to_json(trade.rolls),
        },
        "exit_reason": state.exit_reason,
        "fill_from": _iso(state.fill_from),
        "evaluated_to": _iso(state.evaluated_to),
        "closed": None if state.closed is None else state.closed.isoformat(),
    }


def state_from_json(data: dict[str, Any]) -> State:
    """Opak `state_to_json`. Otevřený obchod v kontrolním stavu výstup nemá."""
    trade = data["trade"]
    return State(
        signal=None if data["signal"] is None else _signal_from_json(data["signal"]),
        trade=None
        if trade is None
        else Trade(
            signal=_signal_from_json(trade["signal"]),
            entry_ts=_require(_parse(trade["entry_ts"])),
            entry=float(trade["entry"]),
            cost=float(trade["cost"]),
            rolls=_rolls_from_json(trade["rolls"]),
        ),
        exit_reason=data["exit_reason"],
        fill_from=_parse(data["fill_from"]),
        evaluated_to=_parse(data["evaluated_to"]),
        closed=None if data["closed"] is None else dt.date.fromisoformat(data["closed"]),
    )


def _row_of_signal(symbol: str, signal: Signal, status: TradeStatus) -> TradeRow:
    return TradeRow(
        symbol=symbol,
        signal_day=signal.day,
        decided_at=signal.decided_at,
        ibs=signal.ibs,
        atr=signal.atr,
        stop=signal.stop,
        status=status,
    )


def _row_of_trade(symbol: str, trade: Trade) -> TradeRow:
    return replace(
        _row_of_signal(symbol, trade.signal, "open" if trade.exit_ts is None else "closed"),
        entry_ts=trade.entry_ts,
        entry=trade.entry,
        cost=trade.cost,
        exit_ts=trade.exit_ts,
        exit=trade.exit,
        reason=trade.reason,
        rolls=trade.rolls,
    )


def _row_of_unfilled(symbol: str, unfilled: UnfilledSignal) -> TradeRow:
    return replace(
        _row_of_signal(symbol, unfilled.signal, "unfilled"),
        entry_ts=unfilled.ts,
        entry=unfilled.open,
        reason=unfilled.reason,
    )


def rows_after(
    symbol: str, state: State, outcomes: Sequence[Trade | UnfilledSignal]
) -> list[TradeRow]:
    """Řádky signálů, jak vypadají po vyhodnocení: co skončilo a co ve stavu zůstává.

    Každý signál má nejvýš jeden řádek: řada drží nejvýš jeden čekající signál nebo obchod.
    """
    rows = [
        _row_of_trade(symbol, outcome)
        if isinstance(outcome, Trade)
        else _row_of_unfilled(symbol, outcome)
        for outcome in outcomes
    ]
    if state.trade is not None:
        rows.append(_row_of_trade(symbol, state.trade))
    if state.signal is not None:
        rows.append(_row_of_signal(symbol, state.signal, "pending"))
    return rows


def day_rows(symbol: str, before: State, result: DayResult) -> tuple[list[TradeRow], set[dt.date]]:
    """Řádky, které uzavření dne zapíše, a dny signálů, jejichž řádek už v záznamu je.

    `before` je stav po uzavření předchozího dne. Řádek, který se uzavřením dne nezměnil
    (otevřený obchod bez nového rollu), se nezapisuje.
    """
    known = {row.signal_day: row for row in rows_after(symbol, before, ())}
    rows = [
        row
        for row in rows_after(symbol, result.state, result.outcomes)
        if known.get(row.signal_day) != row
    ]
    return rows, set(known)


def trade_row_to_json(row: TradeRow) -> dict[str, object]:
    """Řádek signálu jako JSON pro náhled neuzavřeného dne."""
    return {
        "variant": row.variant,
        "definition": row.definition,
        "symbol": row.symbol,
        "signal_day": row.signal_day.isoformat(),
        "decided_at": _iso(row.decided_at),
        "ibs": row.ibs,
        "atr": row.atr,
        "stop": row.stop,
        "status": row.status,
        "entry_ts": _iso(row.entry_ts),
        "entry": row.entry,
        "cost": row.cost,
        "exit_ts": _iso(row.exit_ts),
        "exit": row.exit,
        "reason": row.reason,
        "rolls": _rolls_to_json(row.rolls),
    }


def trade_row_from_json(data: dict[str, Any]) -> TradeRow:
    return TradeRow(
        variant=data["variant"],
        definition=int(data["definition"]),
        symbol=data["symbol"],
        signal_day=dt.date.fromisoformat(data["signal_day"]),
        decided_at=_parse(data["decided_at"]),
        ibs=float(data["ibs"]),
        atr=float(data["atr"]),
        stop=float(data["stop"]),
        status=data["status"],
        entry_ts=_parse(data["entry_ts"]),
        entry=data["entry"],
        cost=data["cost"],
        exit_ts=_parse(data["exit_ts"]),
        exit=data["exit"],
        reason=data["reason"],
        rolls=_rolls_from_json(data["rolls"]),
    )


def _trade_values(row: TradeRow, computed_at: dt.datetime) -> dict[str, object]:
    return {
        "decided_at": row.decided_at,
        "ibs": row.ibs,
        "atr": row.atr,
        "stop": row.stop,
        "status": row.status,
        "entry_ts": row.entry_ts,
        "entry": row.entry,
        "cost": row.cost,
        "exit_ts": row.exit_ts,
        "exit": row.exit,
        "reason": row.reason,
        "rolls": _rolls_to_json(row.rolls),
        "computed_at": computed_at,
    }


def _trade_from_db(row: Any) -> TradeRow:
    return TradeRow(
        variant=str(row.variant),
        definition=int(row.definition),
        symbol=str(row.symbol),
        signal_day=row.signal_day,
        decided_at=_utc(row.decided_at),
        ibs=float(row.ibs),
        atr=float(row.atr),
        stop=float(row.stop),
        status=row.status,
        entry_ts=_utc(row.entry_ts),
        entry=row.entry,
        cost=row.cost,
        exit_ts=_utc(row.exit_ts),
        exit=row.exit,
        reason=row.reason,
        rolls=_rolls_from_json(row.rolls),
    )


def _bar_from_db(row: Any) -> DailyBar:
    return DailyBar(
        day=row.day,
        open=float(row.open),
        high=float(row.high),
        low=float(row.low),
        close=float(row.close),
        gap_sum=float(row.gap_sum),
        minutes=int(row.minutes),
        excluded=int(row.excluded),
        first_ts=_require(_utc(row.first_ts)),
        close_ts=_require(_utc(row.close_ts)),
        incomplete=bool(row.incomplete),
    )


class DailySetupRepository:
    """Čtení a zápis záznamu denního setupu; jediný zapisovatel je úloha enginu."""

    def __init__(self, engine: Engine) -> None:
        self._engine = engine

    def ensure_schema(self) -> None:
        daily_setups_metadata.create_all(self._engine)

    # ── čtení ────────────────────────────────────────────────────────────────
    def first_run_at(self) -> dt.datetime | None:
        """První běh úlohy nad tímto záznamem (nejstarší `started_at`); None = ještě neběžela."""
        with self._engine.connect() as conn:
            value = conn.execute(select(func.min(daily_setup_state.c.started_at))).scalar()
        return _utc(value)

    def checkpoint(self, symbol: str) -> State | None:
        """Stav řady po posledním uzavřeném dni; None = symbol ještě žádný den uzavřený nemá."""
        stmt = select(daily_setup_state.c.closed_day, daily_setup_state.c.checkpoint).where(
            daily_setup_state.c.symbol == symbol
        )
        with self._engine.connect() as conn:
            row = conn.execute(stmt).first()
        if row is None or row.closed_day is None:
            return None
        state = state_from_json(dict(row.checkpoint))
        if state.closed != row.closed_day:
            raise ValueError(
                f"Stav řady {symbol} je po dni {state.closed}, záznam říká {row.closed_day}"
            )
        return state

    def recent_bars(
        self, symbol: str, *, count: int, since: dt.date | None = None
    ) -> list[DailyBar]:
        """Posledních `count` barů symbolu a k nim všechny bary ode dne `since`, vzestupně.

        Dny bez baru (mezera dat) se vynechávají, stejně jako v pravidle.
        """
        priced = (daily_setup_bars.c.symbol == symbol) & daily_setup_bars.c.close.is_not(None)
        latest = (
            select(daily_setup_bars).where(priced).order_by(daily_setup_bars.c.day.desc())
        ).limit(count)
        with self._engine.connect() as conn:
            rows = list(conn.execute(latest))
            if since is not None and rows and since < rows[-1].day:
                older = (
                    select(daily_setup_bars)
                    .where(priced)
                    .where(daily_setup_bars.c.day >= since)
                    .where(daily_setup_bars.c.day < rows[-1].day)
                    .order_by(daily_setup_bars.c.day.desc())
                )
                rows.extend(conn.execute(older))
        return [_bar_from_db(row) for row in reversed(rows)]

    def list_bars(self, symbol: str) -> list[dict[str, Any]]:
        """Všechny řádky barů symbolu vzestupně, i dny bez baru."""
        stmt = (
            select(daily_setup_bars)
            .where(daily_setup_bars.c.symbol == symbol)
            .order_by(daily_setup_bars.c.day)
        )
        with self._engine.connect() as conn:
            rows = [dict(row._mapping) for row in conn.execute(stmt)]
        for row in rows:
            for key in ("first_ts", "close_ts", "computed_at"):
                row[key] = _utc(row[key])
        return rows

    def list_trades(self, symbol: str) -> list[TradeRow]:
        """Řádky signálů symbolu vzestupně podle dne signálu."""
        stmt = (
            select(daily_setup_trades)
            .where(daily_setup_trades.c.symbol == symbol)
            .order_by(daily_setup_trades.c.signal_day, daily_setup_trades.c.variant)
        )
        with self._engine.connect() as conn:
            return [_trade_from_db(row) for row in conn.execute(stmt)]

    def positioning(self, symbol: str) -> dict[dt.date, Positioning]:
        """Kontext positioningu signálů v1 symbolu: den signálu → závěr a stav tří podmínek."""
        table = daily_setup_trades
        stmt = (
            select(table.c.signal_day, table.c.positioning)
            .where(table.c.symbol == symbol)
            .where(table.c.variant == VARIANT)
            .where(table.c.definition == DEFINITION_VERSION)
        )
        with self._engine.connect() as conn:
            return {
                row.signal_day: positioning_from_json(dict(row.positioning))
                for row in conn.execute(stmt)
            }

    def rolls(self, symbol: str) -> list[RollRow]:
        """Přepnutí kontraktu symbolu vzestupně podle času zjištění."""
        stmt = (
            select(daily_setup_rolls)
            .where(daily_setup_rolls.c.symbol == symbol)
            .order_by(daily_setup_rolls.c.detected_at)
        )
        with self._engine.connect() as conn:
            rows = list(conn.execute(stmt))
        return [
            RollRow(
                symbol=str(row.symbol),
                new_contract=str(row.new_contract),
                old_contract=row.old_contract,
                detected_at=_require(_utc(row.detected_at)),
                boundary_ts=_utc(row.boundary_ts),
                gap=row.gap,
                excluded=tuple(_require(_parse(ts)) for ts in row.excluded or ()),
                verified_through=row.verified_through,
                verified_at=_utc(row.verified_at),
                halt_reason=row.halt_reason,
                assigned=_runs_from_json(row.assigned),
            )
            for row in rows
        ]

    def status(self, symbol: str) -> SeriesStatusRow | None:
        """Stav symbolu pro blok; None = úloha o symbolu ještě nic nezapsala."""
        stmt = select(daily_setup_state).where(daily_setup_state.c.symbol == symbol)
        with self._engine.connect() as conn:
            row = conn.execute(stmt).first()
        if row is None:
            return None
        return SeriesStatusRow(
            symbol=str(row.symbol),
            status=row.status,
            reason=row.reason,
            detail=row.detail,
            evaluated_to=_utc(row.evaluated_to),
            preview=None if row.preview is None else trade_row_from_json(dict(row.preview)),
            updated_at=_require(_utc(row.updated_at)),
        )

    # ── zápis přepnutí kontraktu ─────────────────────────────────────────────
    def record_contract(
        self,
        symbol: str,
        new_contract: str,
        *,
        old_contract: str | None,
        detected_at: dt.datetime,
    ) -> None:
        """Zapíše řádek zjištěného kontraktu; `old_contract` None = výchozí stav symbolu.

        Řádek vzniká jednou (klíč symbol × nový kontrakt); druhý zápis téhož klíče je chyba.
        """
        with self._engine.begin() as conn:
            conn.execute(
                insert(daily_setup_rolls).values(
                    symbol=symbol,
                    new_contract=new_contract,
                    old_contract=old_contract,
                    detected_at=detected_at,
                    excluded=[],
                    assigned=[],
                )
            )

    def seed_rolls(self, known: Sequence[KnownRoll]) -> list[KnownRoll]:
        """Jednorázově doplní přepnutí z doby před prvním během úlohy; vrací, co zapsal.

        Zapisuje jen symbolu, který v tabulce ještě žádný řádek nemá, takže opakované volání
        nic nezdvojí a pozdější start enginu nic nepřepíše.
        """
        written: list[KnownRoll] = []
        with self._engine.begin() as conn:
            present = set(conn.execute(select(daily_setup_rolls.c.symbol).distinct()).scalars())
            for roll in known:
                if roll.symbol in present:
                    continue
                conn.execute(
                    insert(daily_setup_rolls).values(
                        symbol=roll.symbol,
                        new_contract=roll.new_contract,
                        old_contract=roll.old_contract,
                        detected_at=roll.detected_at,
                        excluded=[],
                        assigned=[],
                    )
                )
                written.append(roll)
        return written

    def _save_roll_verification(
        self, conn: Connection, verification: RollVerification, day: dt.date
    ) -> None:
        """Zapíše výsledek ověření dne `day` do řádku přepnutí.

        Projde, jen když ověřování v záznamu ještě běží a stojí na témže dni jako řádek, ze
        kterého ověření vyšlo; jinak `DailySetupConflict`.
        """
        row = verification.row
        after = verification.applied(day)
        table = daily_setup_rolls
        stands_on = (
            table.c.verified_through.is_(None)
            if row.verified_through is None
            else table.c.verified_through == row.verified_through
        )
        changed = conn.execute(
            update(table)
            .where(table.c.symbol == row.symbol)
            .where(table.c.new_contract == row.new_contract)
            .where(table.c.verified_at.is_(None))
            .where(table.c.halt_reason.is_(None))
            .where(stands_on)
            .values(
                verified_through=day,
                assigned=_runs_to_json(after.assigned),
                excluded=[_iso(ts) for ts in after.excluded],
                boundary_ts=after.boundary_ts,
                gap=after.gap,
                verified_at=after.verified_at,
            )
        ).rowcount
        if changed != 1:
            raise DailySetupConflict(
                f"{row.symbol}: ověřování přepnutí na {row.new_contract} v záznamu neběží"
                f" nebo nestojí na dni {row.verified_through}"
            )

    def halt_roll(self, symbol: str, new_contract: str, reason: str) -> None:
        """Zapíše, proč záznam symbolu stojí; dřívější důvod nepřepisuje."""
        table = daily_setup_rolls
        with self._engine.begin() as conn:
            conn.execute(
                update(table)
                .where(table.c.symbol == symbol)
                .where(table.c.new_contract == new_contract)
                .where(table.c.halt_reason.is_(None))
                .values(halt_reason=reason)
            )

    # ── zápis ────────────────────────────────────────────────────────────────
    def close_day(
        self,
        symbol: str,
        day: dt.date,
        *,
        before: State,
        result: DayResult,
        computed_at: dt.datetime,
        started_at: dt.datetime,
        verification: RollVerification | None = None,
        positioning: Positioning | None = None,
    ) -> None:
        """Zapíše uzavření dne jednou transakcí: bar, řádky signálů a stav řady po něm.

        `before` je stav po uzavření předchozího dne, ze kterého se den počítal. Zápis projde,
        jen když je to i poslední uzavřený den v záznamu; nové řádky se vkládají a stávající
        se mění jen ze stavu `pending` nebo `open`. Jinak `DailySetupConflict` a nezapíše se nic.
        `started_at` (první běh úlohy) se zapíše jen s novým řádkem stavu symbolu.

        `verification` je výsledek ověření přepnutí kontraktu pro tento den. Zapisuje se v téže
        transakci: den, který ověření prošel, je vždy i uzavřený, takže po chybě nebo pádu se
        ověří znovu z minut uložených v tu chvíli a nikdy se neuzavře bez ověření.

        `positioning` je kontext positioningu signálu, který tímto dnem vznikl (obchod
        i neprovedený signál). Zapíše se s jeho novým řádkem a posun řádku dopředu (vstup,
        výstup) ho nemění. Signál dne bez kontextu a kontext bez signálu dne jsou chyba.
        """
        if result.state.closed != day:
            raise ValueError(f"Výsledek je po dni {result.state.closed}, zapisuje se den {day}")
        rows, known = day_rows(symbol, before, result)
        signalled = any(row.signal_day == day for row in rows)
        if signalled != (positioning is not None):
            raise ValueError(
                f"{symbol} {day}: signál dne {'je' if signalled else 'není'},"
                f" kontext positioningu {'chybí' if positioning is None else 'přišel'}"
            )
        if any(row.signal_day not in known and row.signal_day != day for row in rows):
            raise ValueError(f"{symbol} {day}: nový řádek signálu z jiného dne, než se uzavírá")
        with self._engine.begin() as conn:
            if verification is not None:
                self._save_roll_verification(conn, verification, day)
            stored = conn.execute(
                select(daily_setup_state.c.closed_day)
                .where(daily_setup_state.c.symbol == symbol)
                .with_for_update()
            ).first()
            recorded = None if stored is None else stored.closed_day
            if recorded != before.closed:
                raise DailySetupConflict(
                    f"{symbol} {day}: záznam je uzavřený do {recorded},"
                    f" výpočet vyšel z {before.closed}"
                )
            self._insert_bar(conn, symbol, day, result.bar, computed_at)
            for row in rows:
                if row.signal_day in known:
                    self._advance_trade(conn, row, computed_at)
                else:
                    conn.execute(
                        insert(daily_setup_trades).values(
                            variant=row.variant,
                            definition=row.definition,
                            symbol=row.symbol,
                            signal_day=row.signal_day,
                            positioning=positioning_to_json(cast(Positioning, positioning)),
                            **_trade_values(row, computed_at),
                        )
                    )
            checkpoint = {
                "closed_day": day,
                "checkpoint": state_to_json(result.state),
                "status": "running",
                "reason": None,
                "detail": None,
                "evaluated_to": result.state.evaluated_to,
                "preview": None,
                "updated_at": computed_at,
            }
            if stored is None:
                conn.execute(
                    insert(daily_setup_state).values(
                        symbol=symbol, started_at=started_at, **checkpoint
                    )
                )
            else:
                conn.execute(
                    update(daily_setup_state)
                    .where(daily_setup_state.c.symbol == symbol)
                    .values(**checkpoint)
                )

    def _insert_bar(
        self,
        conn: Connection,
        symbol: str,
        day: dt.date,
        bar: DailyBar | None,
        computed_at: dt.datetime,
    ) -> None:
        values: dict[str, object] = {"symbol": symbol, "day": day, "computed_at": computed_at}
        if bar is not None:
            values.update(
                open=bar.open,
                high=bar.high,
                low=bar.low,
                close=bar.close,
                gap_sum=bar.gap_sum,
                minutes=bar.minutes,
                excluded=bar.excluded,
                first_ts=bar.first_ts,
                close_ts=bar.close_ts,
                incomplete=bar.incomplete,
            )
        conn.execute(insert(daily_setup_bars).values(**values))

    def _advance_trade(self, conn: Connection, row: TradeRow, computed_at: dt.datetime) -> None:
        """Posune řádek signálu dopředu; skončený nebo neprovedený řádek změnit nejde."""
        table = daily_setup_trades
        changed = conn.execute(
            update(table)
            .where(table.c.variant == row.variant)
            .where(table.c.definition == row.definition)
            .where(table.c.symbol == row.symbol)
            .where(table.c.signal_day == row.signal_day)
            .where(table.c.status.in_(("pending", "open")))
            .values(**_trade_values(row, computed_at))
        ).rowcount
        if changed != 1:
            raise DailySetupConflict(
                f"{row.symbol}: řádek signálu z {row.signal_day} není čekající ani otevřený"
            )

    def save_status(
        self,
        symbol: str,
        *,
        status: SeriesStatus,
        reason: str | None,
        detail: str | None,
        shown: tuple[dt.datetime | None, TradeRow | None] | None,
        updated_at: dt.datetime,
        started_at: dt.datetime,
    ) -> None:
        """Přepíše stav symbolu pro blok; na uzavřené dny ani na stav řady po nich nesahá.

        `shown` je čas poslední vyhodnocené minuty a náhled neuzavřeného dne; None = oba
        sloupce zůstávají, jak jsou. `started_at` (první běh úlohy) se zapíše jen s novým řádkem.
        """
        values: dict[str, object] = {
            "status": status,
            "reason": reason,
            "detail": detail,
            "updated_at": updated_at,
        }
        if shown is not None:
            evaluated_to, preview = shown
            values["evaluated_to"] = evaluated_to
            values["preview"] = None if preview is None else trade_row_to_json(preview)
        with self._engine.begin() as conn:
            changed = conn.execute(
                update(daily_setup_state)
                .where(daily_setup_state.c.symbol == symbol)
                .values(**values)
            ).rowcount
            if changed == 0:
                conn.execute(
                    insert(daily_setup_state).values(symbol=symbol, started_at=started_at, **values)
                )
