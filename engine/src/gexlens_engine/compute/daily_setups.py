"""Denní setup „Slabý závěr“ v1 — čisté funkce bez IO (#2039, #2054, ADR-0064).

Přepis definice `docs/research/2039-denni-setup-slaby-zaver.md` (verze definice 1) nad
minutovými bary aplikace: bar obchodního dne, ceny přes roll kontraktu, IBS a denní ATR(20),
rozhodnutí po skončení dne, plnění vstupu, stopu a výstupu po minutách, výsledek obchodu,
denní řada hodnoty 1 mikra, metriky výkonové karty a stav verdiktu v kontrolním bodě.

Vstupy jsou tři: uložené minuty (`ts` = začátek minuty v UTC), hranice rollů s mezerou
a minuty vyřazené při ověření rollu. Hranice a vyřazené minuty tento modul nezjišťuje (ADR-0064
bod 5), dostává je hotové.

- Všechno, co srovnává ceny z různých časů (bar, ATR, stop, výsledek), se počítá v upravených
  cenách `P′(t) = P(t) − G(t)`; `G(t)` je součet mezer hranic s časem ≤ t.
- Vyřazená minuta se bere, jako by uložená nebyla: nevstupuje do baru, neplní se na ní vstup
  ani výstup a netestuje se na ní stop.
- Vstup je jen na open první minuty dalšího baru podle rozvrhu (`first_scheduled_minute`),
  nikdy později, a jen když volající den signálu uzavřel před ní (#2094). Původ minuty pravidlo
  nečte: cena platí i z minuty doplněné zpětně.
- Výstup pravidlem a časem je na open první uložené minuty dalšího baru, stop na každé uložené
  minutě.
- Pořadí na jedné minutě: výstup pravidlem nebo časem na open → vstup na open → test stopu
  minimem minuty.
- Záznam dne vzniká jeho uzavřením (`evaluate_day`) z minut uložených v tu chvíli a ze stavu po
  uzavření předchozího dne. Do té doby jsou řádky dne náhled (`advance`).
- Obchodní den je jen `compute/settle.is_trading_session`.

Podle pravidla se neobchoduje: stop je mimo rozpočet ADR-0038, setup je jen měřený.
"""

import datetime as dt
import math
from collections.abc import Callable, Collection, Iterable, Sequence
from dataclasses import dataclass, replace
from itertools import pairwise
from typing import Literal, Protocol

from gexlens_engine.compute.marketclock import EARLY_CLOSE_CT, daily_close_utc, is_market_closed
from gexlens_engine.compute.paper import POINT_VALUES
from gexlens_engine.compute.settle import (
    CME_TZ,
    is_early_close,
    is_globex_closed_holiday,
    is_trading_session,
    is_us_market_holiday,
    next_trading_session,
    previous_trading_session,
    session_bounds,
    session_time_utc,
    settle_ts,
)
from gexlens_engine.compute.setup_summary import (
    MICRO_SYMBOLS,
    annualized_sharpe,
    round_trip_cost_usd,
)
from gexlens_engine.ticker import symbol_root

#: Signál: IBS(D) < 0,2
IBS_ENTRY = 0.2
#: Výstup pravidlem: IBS(D) > 0,5
IBS_EXIT = 0.5
#: Výstup časem: D je aspoň druhý den s barem od dne vstupu včetně
MAX_HOLD_BARS = 2
#: Denní ATR: prostý průměr TR posledních 20 barů (potřebuje 21 barů)
ATR_BARS = 20
#: Stop = závěr dne signálu − 2,5 × ATR
STOP_ATR = 2.5

#: Varianta a verze definice (`docs/research/2039-denni-setup-slaby-zaver.md`, oddíl Označení):
#: změna definice je nové číslo a nová řada od svého začátku (ADR-0064 bod 7)
VARIANT = "v1"
DEFINITION_VERSION = 1
#: Den se uzavírá nejdřív 15 minut po konci obchodování, aby byly poslední minuty zapsané
DECISION_DELAY = dt.timedelta(minutes=15)

#: První den s rozhodnutím; řada začíná bez pozice a bary před ním jsou jen historie ATR
MEASUREMENT_START = dt.date(2026, 11, 27)
#: Sharpe 1 mikra ve druhém období měření #2029 (2020 až 25. 11. 2026) podle instrumentu
MEASURED_SHARPE: dict[str, float] = {"ES": 0.92, "NQ": 0.82}
#: Jednostranný test na 95 % („doloženo“, „zamítnuto“) a mez kolapsu (jednostranně 97,5 %)
ONE_SIDED_95 = 1.645
COLLAPSE_T = -1.96
SESSIONS_PER_YEAR = 252

_MINUTE = dt.timedelta(minutes=1)
_DAY = dt.timedelta(days=1)

ExitReason = Literal["stop", "rule", "time"]
#: Proč signál nevstoupil: open vstupní minuty na stopu nebo pod ním · vstupní minuta při
#: uzavření dne vstupu chybí nebo je vyřazená · den signálu uzavřen ve vstupní minutě nebo po ní
UnfilledReason = Literal["stop", "missing", "late"]
VerdictState = Literal["collapse", "proven", "rejected", "open"]


@dataclass(frozen=True)
class Checkpoint:
    """Kontrolní bod řady: závazné je datum, počet seancí je podle kalendáře."""

    day: dt.date
    sessions: int
    #: False = hodnotí se jen kolaps; True = i „doloženo“ a „zamítnuto“
    verdict: bool


CHECKPOINTS: tuple[Checkpoint, ...] = (
    Checkpoint(dt.date(2027, 2, 24), 60, False),
    Checkpoint(dt.date(2027, 5, 28), 126, False),
    Checkpoint(dt.date(2027, 11, 29), 252, True),
    Checkpoint(dt.date(2028, 11, 28), 504, True),
    Checkpoint(dt.date(2029, 11, 29), 756, True),
)


# ── kalendář baru ────────────────────────────────────────────────────────────
def _require_trading_day(day: dt.date) -> None:
    if not is_trading_session(day):
        raise ValueError(f"{day} není obchodní den, bar nemá")


def _holidays_before(day: dt.date) -> list[dt.date]:
    """Sváteční dny těsně před obchodním dnem `day`, od nejbližšího.

    Řetěz sousedních svátků končí u obchodního dne nebo u víkendu, takže obsahuje jen svátky
    v pondělí až čtvrtek: před pondělím je neděle a svátek v pátek s pondělím nesousedí.
    """
    holidays = []
    previous = day - _DAY
    while is_us_market_holiday(previous):
        holidays.append(previous)
        previous -= _DAY
    return holidays


def bar_start(day: dt.date) -> dt.datetime:
    """Začátek baru obchodního dne `day` (UTC): 18:00 ET předchozího dne.

    Po svátku v pondělí až čtvrtek začíná bar už sváteční seancí. Sváteční seance před víkendem
    nepatří do žádného baru.
    """
    _require_trading_day(day)
    holidays = _holidays_before(day)
    return session_bounds(holidays[-1] if holidays else day)[0]


def bar_end(day: dt.date) -> dt.datetime:
    """Konec obchodování dne `day` na Globexu (UTC): 17:00 ET, zkrácená seance 13:15 ET."""
    _require_trading_day(day)
    if is_early_close(day):
        return session_time_utc(day, EARLY_CLOSE_CT.hour, EARLY_CLOSE_CT.minute, CME_TZ)
    return daily_close_utc(day)


def first_scheduled_minute(day: dt.date) -> dt.datetime:
    """První minuta baru obchodního dne `day` podle rozvrhu Globexu (UTC): vstupní minuta.

    Je to první minuta od `bar_start(day)`, ve které je trh podle `marketclock.is_market_closed`
    otevřený. Běžně je to začátek baru (18:00 ET předchozího dne, pro pondělí v neděli, po svátku
    v pondělí až čtvrtek otevření sváteční seance). Po svátku, kdy Globex neobchoduje (Vánoce,
    Nový rok), je to až 18:00 ET toho svátku.

    Rozvrh je odhad (mimořádné zavření burzy nezná): minuta, která podle něj být má a uložená
    není, je pro vstup chybějící minuta.
    """
    ts, end = bar_start(day), bar_end(day)
    while ts < end:
        if not is_market_closed(ts):
            return ts
        ts += _MINUTE
    raise ValueError(f"Bar dne {day} nemá podle rozvrhu žádnou minutu s otevřeným trhem")


def trading_day_of(ts: dt.datetime) -> dt.date:
    """Obchodní den, kterému minuta `ts` patří.

    Je to den, do jehož baru minuta spadá. Minuta mimo bary (denní pauza, sváteční seance před
    víkendem) patří nejbližšímu dalšímu obchodnímu dni.
    """
    local = ts.astimezone(CME_TZ).date()
    if is_trading_session(local) and ts < bar_end(local):
        return local
    return next_trading_session(local)


def day_segment(day: dt.date) -> tuple[dt.datetime, dt.datetime]:
    """Úsek minut obchodního dne `day` (UTC): od konce předchozího obchodního dne do jeho konce.

    Vedle baru dne obsahuje i minuty mimo bary před ním (denní pauza, sváteční seance před
    víkendem). Minuta patří dni `trading_day_of`, právě když leží v jeho úseku.
    """
    return bar_end(previous_trading_session(day)), bar_end(day)


def trading_days(first: dt.date, last: dt.date) -> list[dt.date]:
    """Obchodní dny podle kalendáře od `first` do `last` včetně."""
    days = []
    day = first
    while day <= last:
        if is_trading_session(day):
            days.append(day)
        day += _DAY
    return days


def decision_time(day: dt.date) -> dt.datetime:
    """Nejdřívější čas uzavření obchodního dne `day` (UTC): 17:15 ET, zkrácená seance 13:30 ET."""
    return bar_end(day) + DECISION_DELAY


def history_start() -> dt.date:
    """První den historie ATR: `ATR_BARS` obchodních dnů před `MEASUREMENT_START` (29. 10. 2026)."""
    day = MEASUREMENT_START
    for _ in range(ATR_BARS):
        day = previous_trading_session(day)
    return day


# ── minuty a ceny přes roll ──────────────────────────────────────────────────
class StoredMinute(Protocol):
    """Uložená minuta z `derived/{symbol}/bars`; `ts` = začátek minuty (UTC)."""

    @property
    def ts(self) -> dt.datetime: ...

    @property
    def open(self) -> float: ...

    @property
    def high(self) -> float: ...

    @property
    def low(self) -> float: ...

    @property
    def close(self) -> float: ...


@dataclass(frozen=True)
class RollBoundary:
    """Hranice rollu: první minuta nového kontraktu a mezera `close nového − close starého`."""

    ts: dt.datetime
    gap: float


@dataclass(frozen=True)
class Minute:
    """Minuta v upravených cenách; `gap_sum` = G(ts), skutečná cena = upravená + `gap_sum`."""

    ts: dt.datetime
    open: float
    high: float
    low: float
    close: float
    gap_sum: float


def adjusted_minutes(
    stored: Iterable[StoredMinute],
    boundaries: Sequence[RollBoundary] = (),
    excluded: Collection[dt.datetime] = (),
) -> list[Minute]:
    """Uložené minuty v upravených cenách, bez minut vyřazených při ověření rollu.

    Minuty i hranice musí být seřazené podle času a ceny konečné. Jinak je to chyba vstupu
    (ValueError): nic se tiše nepřeskládá ani nepřeskočí.
    """
    for earlier, later in pairwise(boundaries):
        if later.ts <= earlier.ts:
            raise ValueError(f"Hranice rollů nejsou seřazené: {later.ts} po {earlier.ts}")
    skip = frozenset(excluded)
    minutes: list[Minute] = []
    gap_sum = 0.0
    applied = 0
    last: dt.datetime | None = None
    for minute in stored:
        if last is not None and minute.ts <= last:
            raise ValueError(f"Minuty nejsou seřazené: {minute.ts} po {last}")
        last = minute.ts
        if minute.ts in skip:
            continue
        prices = (minute.open, minute.high, minute.low, minute.close)
        if not all(math.isfinite(price) for price in prices):
            raise ValueError(f"Minuta {minute.ts} nemá konečné ceny: {prices}")
        while applied < len(boundaries) and boundaries[applied].ts <= minute.ts:
            gap_sum += boundaries[applied].gap
            applied += 1
        minutes.append(
            Minute(
                minute.ts,
                minute.open - gap_sum,
                minute.high - gap_sum,
                minute.low - gap_sum,
                minute.close - gap_sum,
                gap_sum,
            )
        )
    return minutes


# ── bar obchodního dne ───────────────────────────────────────────────────────
@dataclass(frozen=True)
class DailyBar:
    """Bar obchodního dne v upravených cenách (definice v1, oddíl Data)."""

    day: dt.date
    open: float
    high: float
    low: float
    close: float
    #: G minuty závěru: skutečný závěr dne = `close + gap_sum`
    gap_sum: float
    #: Počet minut baru
    minutes: int
    #: Počet minut vyřazených při ověření rollu, včetně minut mimo bary před tímto dnem
    excluded: int
    #: První minuta baru a poslední minuta před settle (minuta závěru)
    first_ts: dt.datetime
    close_ts: dt.datetime
    #: Chybí první minuta vlastní seance, poslední minuta před settle nebo minuty sváteční
    #: seance, ve které Globex podle rozvrhu obchodoval, anebo se z baru vyřazovalo
    incomplete: bool


def _bar_from(
    day: dt.date, minutes: Sequence[Minute], excluded: Collection[dt.datetime]
) -> DailyBar | None:
    """Bar dne z upravených nevyřazených minut; minuty mimo `[bar_start, bar_end)` nečte."""
    start, end, settle = bar_start(day), bar_end(day), settle_ts(day)
    inside = [minute for minute in minutes if start <= minute.ts < end]
    before_settle = [minute for minute in inside if minute.ts < settle]
    if not before_settle:
        return None
    closing = before_settle[-1]
    segment_start = day_segment(day)[0]
    dropped = sum(1 for ts in excluded if segment_start <= ts < end)
    holiday_gap = False
    for holiday in _holidays_before(day):
        opened, closed = session_bounds(holiday)
        traded = any(opened <= minute.ts < closed for minute in inside)
        holiday_gap = holiday_gap or not (traded or is_globex_closed_holiday(holiday))
    incomplete = (
        dropped > 0
        or holiday_gap
        or closing.ts != settle - _MINUTE
        or all(minute.ts != session_bounds(day)[0] for minute in inside)
    )
    return DailyBar(
        day=day,
        open=inside[0].open,
        high=max(minute.high for minute in inside),
        low=min(minute.low for minute in inside),
        close=closing.close,
        gap_sum=closing.gap_sum,
        minutes=len(inside),
        excluded=dropped,
        first_ts=inside[0].ts,
        close_ts=closing.ts,
        incomplete=incomplete,
    )


def build_daily_bar(
    day: dt.date,
    stored: Iterable[StoredMinute],
    boundaries: Sequence[RollBoundary] = (),
    excluded: Collection[dt.datetime] = (),
) -> DailyBar | None:
    """Bar obchodního dne `day` z uložených minut; None = den bez minuty před settle (mezera dat).

    Bar tvoří minuty s `bar_start(day) ≤ ts < bar_end(day)`: open první z nich, maximum
    a minimum ze všech, závěr z poslední minuty před settle. Minuty od `bar_end(day)` dál se
    nečtou vůbec, takže bar složený naživo a dopočtený zpětně jsou stejné.
    """
    end = bar_end(day)
    current = (minute for minute in stored if minute.ts < end)
    return _bar_from(day, adjusted_minutes(current, boundaries, excluded), excluded)


# ── pravidlo ─────────────────────────────────────────────────────────────────
def ibs(bar: DailyBar) -> float | None:
    """IBS = (C′ − L′) / (H′ − L′); None pro bar bez rozpětí (H′ = L′)."""
    spread = bar.high - bar.low
    if spread <= 0.0:
        return None
    return (bar.close - bar.low) / spread


def atr(bars: Sequence[DailyBar]) -> float | None:
    """ATR(20) posledního baru řady: prostý průměr TR posledních 20 barů; None bez 21 barů.

    TR(D) = max(H′(D), C′(D−1)) − min(L′(D), C′(D−1)); D−1 je předchozí den s barem.
    """
    if len(bars) < ATR_BARS + 1:
        return None
    window = bars[-(ATR_BARS + 1) :]
    ranges = [
        max(bar.high, previous.close) - min(bar.low, previous.close)
        for previous, bar in pairwise(window)
    ]
    return math.fsum(ranges) / ATR_BARS


@dataclass(frozen=True)
class Signal:
    """Signál po dni `day` (IBS < 0,2); `stop` je v upravených cenách."""

    day: dt.date
    ibs: float
    atr: float
    stop: float
    #: Čas, kdy volající den signálu uzavřel (`evaluate_day`). None = zpětný dopočet před prvním
    #: během úlohy: včasnost ověřit nejde a signál se bere jako včasný.
    decided_at: dt.datetime | None = None


def signal_of(bars: Sequence[DailyBar]) -> Signal | None:
    """Signál posledního baru řady, jinak None (rozhodnutí o dni D, krok 3).

    Potřebuje IBS(D) < 0,2, 21 barů a ATR(D) > 0. Stop je `C′(D) − 2,5 × ATR(D)`. Signál
    nevznikne, kdyby skutečný závěr minus 2,5 × ATR nebyl kladný (jako v měření).
    """
    bar = bars[-1]
    value = ibs(bar)
    if value is None or not value < IBS_ENTRY:
        return None
    average_range = atr(bars)
    if average_range is None or average_range <= 0.0:
        return None
    distance = STOP_ATR * average_range
    if bar.close + bar.gap_sum - distance <= 0.0:
        return None
    return Signal(bar.day, value, average_range, bar.close - distance)


# ── obchod a stav řady ───────────────────────────────────────────────────────
@dataclass(frozen=True)
class Trade:
    """Obchod 1 mikra v upravených cenách; otevřený má `exit_ts` None."""

    signal: Signal
    entry_ts: dt.datetime
    entry: float
    #: Náklad obchodu v USD platný v čase vstupu; každý roll uvnitř obchodu ho platí znovu
    cost: float
    #: Hranice rollů uvnitř obchodu: po minutě vstupu, nejpozději na minutě výstupu
    rolls: tuple[RollBoundary, ...] = ()
    exit_ts: dt.datetime | None = None
    exit: float | None = None
    reason: ExitReason | None = None

    @property
    def entry_day(self) -> dt.date:
        return trading_day_of(self.entry_ts)

    @property
    def exit_day(self) -> dt.date | None:
        return None if self.exit_ts is None else trading_day_of(self.exit_ts)


@dataclass(frozen=True)
class UnfilledSignal:
    """Neprovedený signál s důvodem; později ani na jiné minutě se už nevstoupí.

    - `stop`: vstupní minuta otevřela na stopu nebo pod ním;
    - `missing`: vstupní minuta při uzavření dne vstupu mezi uloženými minutami není nebo je
      vyřazená (jiný kontrakt);
    - `late`: volající den signálu uzavřel až ve vstupní minutě nebo po ní.

    Není to obchod: do počtu, úspěšnosti, součtů ani do denní řady nevstupuje.
    """

    signal: Signal
    #: Vstupní minuta: první minuta dalšího baru podle rozvrhu
    ts: dt.datetime
    reason: UnfilledReason
    #: Open vstupní minuty v upravených cenách; jen u důvodu `stop`
    open: float | None = None


@dataclass(frozen=True)
class State:
    """Stav jedné řady (varianta × instrument): nejvýš jeden čekající signál nebo obchod."""

    #: Signál, který čeká na vstupní minutu
    signal: Signal | None = None
    #: Otevřený obchod
    trade: Trade | None = None
    #: Výstup rozhodnutý po skončení dne; plní se na open první uložené minuty dalšího baru
    exit_reason: Literal["rule", "time"] | None = None
    #: Čekající signál: vstupní minuta (`first_scheduled_minute` dalšího baru), vstoupí se jen
    #: na ní. Čekající výstup: začátek dalšího baru, plní se na první uložené minutě od něj.
    fill_from: dt.datetime | None = None
    #: Poslední vyhodnocená minuta; minuty do ní včetně se z tohoto stavu znovu nevyhodnocují
    evaluated_to: dt.datetime | None = None
    #: Poslední uzavřený obchodní den: jeho minuty jsou vyhodnocené a rozhodnutí hotové.
    #: Dny se uzavírají po řadě (`evaluate_day`), takže opakovaný běh nic nezdvojí.
    closed: dt.date | None = None


def _on_minute(
    state: State,
    minute: Minute,
    boundaries: Sequence[RollBoundary],
    cost_at: Callable[[dt.datetime], float],
    outcomes: list[Trade | UnfilledSignal],
) -> State:
    """Jedna minuta: výstup pravidlem nebo časem → vstup → stop.

    Výstup se plní na první minutě od `fill_from`, vstup jen přesně na ní: minuta po vstupní
    minutě signál nechá čekat a rozhodne až uzavření dne vstupu (`evaluate_day`).
    """
    signal, trade, exit_reason, fill_from = (
        state.signal,
        state.trade,
        state.exit_reason,
        state.fill_from,
    )
    due = fill_from is not None and minute.ts >= fill_from
    if trade is not None:
        entered = trade.entry_ts
        rolls = tuple(b for b in boundaries if entered < b.ts <= minute.ts)
        if rolls != trade.rolls:
            trade = replace(trade, rolls=rolls)
        if exit_reason is not None and due:
            outcomes.append(replace(trade, exit_ts=minute.ts, exit=minute.open, reason=exit_reason))
            trade, exit_reason, fill_from = None, None, None
    if signal is not None and minute.ts == fill_from:
        if minute.open <= signal.stop:
            outcomes.append(UnfilledSignal(signal, minute.ts, "stop", minute.open))
        else:
            trade = Trade(signal, minute.ts, minute.open, cost_at(minute.ts))
        signal, fill_from = None, None
    if trade is not None and minute.low <= trade.signal.stop:
        price = min(trade.signal.stop, minute.open)
        outcomes.append(replace(trade, exit_ts=minute.ts, exit=price, reason="stop"))
        trade, exit_reason, fill_from = None, None, None
    return replace(
        state,
        signal=signal,
        trade=trade,
        exit_reason=exit_reason,
        fill_from=fill_from,
        evaluated_to=minute.ts,
    )


def _advance(
    state: State,
    minutes: Iterable[Minute],
    boundaries: Sequence[RollBoundary],
    cost_at: Callable[[dt.datetime], float],
) -> tuple[State, list[Trade | UnfilledSignal]]:
    outcomes: list[Trade | UnfilledSignal] = []
    for minute in minutes:
        if state.evaluated_to is None or minute.ts > state.evaluated_to:
            state = _on_minute(state, minute, boundaries, cost_at, outcomes)
    return state, outcomes


def _require_open_day(state: State, day: dt.date) -> None:
    """Dny se uzavírají po řadě: vyhodnocovat jde jen první neuzavřený obchodní den."""
    _require_trading_day(day)
    if state.closed is not None and day != next_trading_session(state.closed):
        expected = next_trading_session(state.closed)
        raise ValueError(f"Po uzavřeném dni {state.closed} je na řadě {expected}, ne {day}")


def advance(
    state: State,
    day: dt.date,
    stored: Iterable[StoredMinute],
    *,
    cost_at: Callable[[dt.datetime], float],
    boundaries: Sequence[RollBoundary] = (),
    excluded: Collection[dt.datetime] = (),
) -> tuple[State, list[Trade | UnfilledSignal]]:
    """Náhled neuzavřeného dne `day`: vyhodnotí jeho minuty uložené po `state.evaluated_to`.

    V pořadí času plní čekající výstup na open první minuty od `state.fill_from`, čekající vstup
    jen na open vstupní minuty a testuje stop na každé minutě: má-li minimum ≤ stop, obchod končí
    za `min(stop, open)` té minuty. Platí i pro minuty mimo bary (hodina po settle, pauza,
    sváteční seance). Vrací nový stav a uzavřené obchody s neprovedenými signály; otevřený
    obchod zůstává ve stavu. Signál, jehož vstupní minuta uložená není, čeká dál: o chybějící
    minutě rozhodne až uzavření dne (`evaluate_day`).

    Čte jen minuty úseku dne (`day_segment`):

    - minuty od `bar_end(day)` dál počkají, až den uzavře `evaluate_day`. Rozhodnutí o dni se
      tak dělá ve stavu na jeho konci, naživo stejně jako při zpětném dopočtu;
    - minuty uzavřených dnů se nečtou nikdy, ani když se uložily až po jejich uzavření.

    Řádky neuzavřeného dne se počítají z minut uložených v tu chvíli: se stavem po uzavření
    předchozího dne (ten má `evaluated_to` před úsekem) vyhodnotí celý úsek, takže vstup, stop
    i výstup na minutě doplněné po výpadku se v náhledu objeví. Průběžný stav z dřívějšího
    volání minutu uloženou až po vyhodnocení pozdější minuty přeskočí; záznam dne z něj proto
    nevzniká (`evaluate_day` ho odmítne).

    `cost_at(ts)` je náklad obchodu v USD z parametrů platných v čase vstupu `ts`.
    """
    _require_open_day(state, day)
    start, end = day_segment(day)
    current = (minute for minute in stored if start <= minute.ts < end)
    minutes = adjusted_minutes(current, boundaries, excluded)
    return _advance(state, minutes, boundaries, cost_at)


def decide(state: State, bars: Sequence[DailyBar]) -> State:
    """Rozhodnutí o dni posledního baru `bars`, ve stavu po všech jeho minutách.

    1. Bar bez rozpětí: žádné rozhodnutí, ani výstup (do doby držení se počítá).
    2. Otevřený obchod: IBS > 0,5 → výstup pravidlem; jinak aspoň druhý den s barem od dne
       vstupu včetně → výstup časem. Plní se od začátku dalšího baru. Nový signál tu nevzniká,
       ani když se obchod zavírá.
    3. Bez obchodu a bez čekajícího signálu: `signal_of`; signál čeká na vstupní minutu
       (`first_scheduled_minute` dalšího baru).

    Je to krok `evaluate_day`, který hlídá, že se den rozhoduje jednou a ve stavu na svém
    konci, a signálu zapíše čas uzavření dne. Signál z tohoto kroku čas nemá a bere se jako
    včasný. Den bez baru rozhodnutí nemá.
    """
    bar = bars[-1]
    value = ibs(bar)
    if value is None:
        return state
    next_day = next_trading_session(bar.day)
    trade = state.trade
    if trade is not None:
        entry_day = trade.entry_day
        held = sum(1 for held_bar in bars if held_bar.day >= entry_day)
        if value > IBS_EXIT:
            return replace(state, exit_reason="rule", fill_from=bar_start(next_day))
        if held >= MAX_HOLD_BARS:
            return replace(state, exit_reason="time", fill_from=bar_start(next_day))
        return state
    if state.signal is not None:
        return state
    signal = signal_of(bars)
    if signal is None:
        return state
    return replace(state, signal=signal, fill_from=first_scheduled_minute(next_day))


@dataclass(frozen=True)
class DayResult:
    """Výsledek obchodního dne: stav po rozhodnutí, bar (None = mezera dat) a co skončilo."""

    state: State
    bar: DailyBar | None
    outcomes: list[Trade | UnfilledSignal]


def _stamp_signal(
    state: State,
    day: dt.date,
    closed_at: dt.datetime | None,
    outcomes: list[Trade | UnfilledSignal],
) -> State:
    """Novému signálu dne `day` zapíše čas uzavření dne a ověří, že přišel včas.

    Vstup platí jen s časem uzavření před vstupní minutou. Signál uzavřený ve vstupní minutě
    nebo po ní je neprovedený hned; signál bez času (zpětný dopočet) se bere jako včasný.
    """
    signal, entry_ts = state.signal, state.fill_from
    if signal is None or entry_ts is None or signal.day != day:
        return state
    signal = replace(signal, decided_at=closed_at)
    if closed_at is not None and closed_at >= entry_ts:
        outcomes.append(UnfilledSignal(signal, entry_ts, "late"))
        return replace(state, signal=None, fill_from=None)
    return replace(state, signal=signal)


def evaluate_day(
    state: State,
    history: Sequence[DailyBar],
    day: dt.date,
    stored: Iterable[StoredMinute],
    *,
    cost_at: Callable[[dt.datetime], float],
    boundaries: Sequence[RollBoundary] = (),
    excluded: Collection[dt.datetime] = (),
    closed_at: dt.datetime | None = None,
) -> DayResult:
    """Uzavře skončený obchodní den, naživo i při zpětném dopočtu: minuty → bar → rozhodnutí.

    `stored` jsou uložené minuty úseku dne (`day_segment`); `history` jsou bary předchozích dnů
    (aspoň 20 pro signál a všechny od vstupu otevřeného obchodu). Minuty mimo úsek se nečtou:
    rozhodnutí o dni nikdy nevidí minutu, na které se plní, a minuta uzavřeného dne záznam
    nezmění. Dny se uzavírají po řadě; už uzavřený nebo přeskočený den je chyba.

    `state` je stav po uzavření předchozího dne. Záznam dne tak vzniká ze všech minut úseku
    uložených ve chvíli uzavření, i těch doplněných po výpadku, a později se nemění. Průběžný
    stav z `advance` je chyba: minutu uloženou až po vyhodnocení pozdější minuty by přeskočil.

    `closed_at` je čas, kdy volající den uzavírá, a rozhoduje o vstupu:

    - nový signál ho nese (`Signal.decided_at`) a vstup platí jen s časem před vstupní minutou;
      při uzavření ve vstupní minutě nebo po ní je signál neprovedený s důvodem `late`;
    - None je zpětný dopočet před prvním během úlohy: signál se bere jako včasný.

    Signál z předchozího dne, který do uzavření tohoto dne nevstoupil, protože vstupní minuta
    mezi uloženými nevyřazenými minutami není, je neprovedený s důvodem `missing`.
    """
    _require_open_day(state, day)
    if history and history[-1].day >= day:
        raise ValueError(f"Historie barů sahá do {history[-1].day}, den {day} musí být novější")
    start, end = day_segment(day)
    if state.evaluated_to is not None and state.evaluated_to >= start:
        raise ValueError(
            f"Den {day} se uzavírá ze stavu po uzavření předchozího dne, ne z průběžného stavu"
            f" vyhodnoceného do {state.evaluated_to}"
        )
    if closed_at is not None and closed_at < end:
        raise ValueError(f"Den {day} končí v {end}, uzavřít ho v {closed_at} nejde")
    current = (minute for minute in stored if start <= minute.ts < end)
    minutes = adjusted_minutes(current, boundaries, excluded)
    state, outcomes = _advance(state, minutes, boundaries, cost_at)
    if state.signal is not None and state.fill_from is not None and state.fill_from < end:
        outcomes.append(UnfilledSignal(state.signal, state.fill_from, "missing"))
        state = replace(state, signal=None, fill_from=None)
    bar = _bar_from(day, minutes, excluded)
    if bar is not None:
        state = _stamp_signal(decide(state, [*history, bar]), day, closed_at, outcomes)
    return DayResult(replace(state, closed=day), bar, outcomes)


# ── výsledek obchodu ─────────────────────────────────────────────────────────
def micro_symbol(symbol: str) -> str:
    """Mikro kontrakt instrumentu (ES → MES, NQ → MNQ); neznámý instrument je chyba."""
    micro = MICRO_SYMBOLS.get(symbol_root(symbol))
    if micro is None or micro not in POINT_VALUES:
        raise ValueError(f"Instrument {symbol} nemá mikro kontrakt s hodnotou bodu")
    return micro


def point_value(symbol: str) -> float:
    """Hodnota bodu 1 mikra instrumentu v USD (MES 5 $, MNQ 2 $)."""
    return POINT_VALUES[micro_symbol(symbol)]


def trade_cost_usd(symbol: str, micro_fee_usd: float) -> float:
    """Náklad obchodu 1 mikra: poplatek mikra z parametrů a skluz 1 tick na stranu (ADR-0030)."""
    micro = micro_symbol(symbol)
    cost = round_trip_cost_usd(
        micro, POINT_VALUES[micro], per_side=True, micro_fee_usd=micro_fee_usd
    )
    if cost is None:
        raise ValueError(f"Náklad {micro} nejde spočítat: mikro nemá známý tick")
    return cost


def trade_usd(trade: Trade, point: float) -> float:
    """USD = (výstup′ − vstup′) × bod − náklad × (1 + počet rollů uvnitř obchodu)."""
    if trade.exit is None:
        raise ValueError("Otevřený obchod nemá výsledek")
    return (trade.exit - trade.entry) * point - trade.cost * (1 + len(trade.rolls))


def trade_r(trade: Trade, point: float) -> float:
    """R = USD po nákladech / riziko při vstupu, tedy (vstup′ − stop′) × bod."""
    return trade_usd(trade, point) / ((trade.entry - trade.signal.stop) * point)


# ── denní řada a výkonová karta ──────────────────────────────────────────────
def daily_values(
    days: Sequence[dt.date],
    bars: Iterable[DailyBar],
    trades: Iterable[Trade],
    point: float,
) -> list[float]:
    """Hodnota 1 mikra V(D) na konci každého dne z `days` (obchodní dny řady, vzestupně).

    V(D) = USD obchodů uzavřených do konce dne D + u otevřeného obchodu
    `(C′(D) − vstup′) × bod − náklad × (1 + rolly dosud)`. Náklad se strhává v den vstupu.
    Vstup, výstup i roll patří dni `trading_day_of` své minuty. Den bez baru oceňuje otevřený
    obchod posledním známým závěrem.
    """
    ordered = sorted(bars, key=lambda bar: bar.day)
    waiting = sorted(
        ((trade.entry_day, trade.exit_day, trade) for trade in trades),
        key=lambda item: (item[0], item[2].entry_ts),
    )
    values: list[float] = []
    running: list[tuple[dt.date | None, Trade]] = []
    realized = 0.0
    last_close: float | None = None
    next_bar = 0
    next_trade = 0
    for day in days:
        while next_bar < len(ordered) and ordered[next_bar].day <= day:
            last_close = ordered[next_bar].close
            next_bar += 1
        while next_trade < len(waiting) and waiting[next_trade][0] <= day:
            running.append(waiting[next_trade][1:])
            next_trade += 1
        still_open: list[tuple[dt.date | None, Trade]] = []
        marked = 0.0
        end = bar_end(day)
        for exit_day, trade in running:
            if exit_day is not None and exit_day <= day:
                realized += trade_usd(trade, point)
                continue
            if last_close is None:
                raise ValueError(f"Otevřený obchod dne {day} nemá závěr, kterým by se ocenil")
            rolls = sum(1 for boundary in trade.rolls if boundary.ts < end)
            marked += (last_close - trade.entry) * point - trade.cost * (1 + rolls)
            still_open.append((exit_day, trade))
        running = still_open
        values.append(realized + marked)
    return values


def daily_changes(values: Sequence[float]) -> list[float]:
    """Denní změna hodnoty x(D) = V(D) − V(předchozí den řady); před začátkem je V = 0."""
    return [value - previous for previous, value in pairwise([0.0, *values])]


def hold_values(
    days: Sequence[dt.date], bars: Iterable[DailyBar], point: float
) -> list[float] | None:
    """Měřítko držení: 1 mikro koupené na open baru prvního dne z `days`, bez nákladů.

    Hodnota na konci každého dne v upravených cenách; den bez baru má poslední známý závěr.
    None, když první den bar nemá. Je to popis, ne kritérium.
    """
    by_day = {bar.day: bar for bar in bars}
    first = by_day.get(days[0]) if days else None
    if first is None:
        return None
    values: list[float] = []
    close = first.close
    for day in days:
        bar = by_day.get(day)
        if bar is not None:
            close = bar.close
        values.append((close - first.open) * point)
    return values


@dataclass(frozen=True)
class SharpeStats:
    """Roční Sharpe denní řady, jeho směrodatná chyba (Lo 2002) a t."""

    sharpe: float
    error: float
    t: float


def sharpe_stats(changes: Sequence[float]) -> SharpeStats | None:
    """Sharpe = průměr / směrodatná odchylka (ddof=1) × √252; None bez rozptylu nebo pod 2 dny.

    chyba = √((1 + Sharpe² / 504) × 252 / n), t = Sharpe × √(n / 252), n = počet dnů řady.
    """
    sharpe = annualized_sharpe(changes).sharpe
    if sharpe is None:
        return None
    days = len(changes)
    error = math.sqrt((1 + sharpe * sharpe / (2 * SESSIONS_PER_YEAR)) * SESSIONS_PER_YEAR / days)
    return SharpeStats(sharpe, error, sharpe * math.sqrt(days / SESSIONS_PER_YEAR))


@dataclass(frozen=True)
class CardMetrics:
    """Metriky výkonové karty jedné řady (varianta × instrument)."""

    #: Uzavřené obchody; neprovedené signály se počítají zvlášť a nikam jinam nevstupují
    trades: int
    unfilled: int
    #: Podíl obchodů s USD > 0
    win_rate: float | None
    sum_r: float
    mean_r: float | None
    sum_usd: float
    #: Denní řada: počet dnů, největší propad (≤ 0, vrchol se počítá od nuly) a nejhorší den
    days: int
    max_drawdown: float
    worst_day: float | None
    sharpe: SharpeStats | None


def card_metrics(
    trades: Iterable[Trade], unfilled: int, values: Sequence[float], point: float
) -> CardMetrics:
    """Metriky karty z obchodů řady, počtu neprovedených signálů a denní řady `daily_values`."""
    closed = [trade for trade in trades if trade.exit is not None]
    usd = [trade_usd(trade, point) for trade in closed]
    r_multiples = [trade_r(trade, point) for trade in closed]
    changes = daily_changes(values)
    peak = 0.0
    drawdown = 0.0
    for value in values:
        peak = max(peak, value)
        drawdown = min(drawdown, value - peak)
    count = len(closed)
    return CardMetrics(
        trades=count,
        unfilled=unfilled,
        win_rate=sum(1 for result in usd if result > 0) / count if count else None,
        sum_r=math.fsum(r_multiples),
        mean_r=math.fsum(r_multiples) / count if count else None,
        sum_usd=math.fsum(usd),
        days=len(values),
        max_drawdown=drawdown,
        worst_day=min(changes) if changes else None,
        sharpe=sharpe_stats(changes),
    )


# ── verdikt ──────────────────────────────────────────────────────────────────
def checkpoint_state(
    values: Sequence[float], measured_sharpe: float, *, verdict: bool
) -> VerdictState:
    """Stav řady v kontrolním bodě z její denní řady (definice v1, Meze verdiktu).

    - kolaps: t < −1,96 (každý kontrolní bod);
    - kladná hrana doložena: Sharpe − 1,645 × chyba > 0 (jen body s `verdict`);
    - výkon z měření zamítnut: Sharpe + 1,645 × chyba < `measured_sharpe` (jen body s `verdict`);
    - jinak otevřené. Řada bez rozptylu (žádný obchod) nic nedokládá a zůstává otevřená.
    """
    stats = sharpe_stats(daily_changes(values))
    if stats is None:
        return "open"
    if stats.t < COLLAPSE_T:
        return "collapse"
    if not verdict:
        return "open"
    if stats.sharpe - ONE_SIDED_95 * stats.error > 0.0:
        return "proven"
    if stats.sharpe + ONE_SIDED_95 * stats.error < measured_sharpe:
        return "rejected"
    return "open"


@dataclass(frozen=True)
class CheckpointResult:
    """Kontrolní bod řady a její stav v něm."""

    checkpoint: Checkpoint
    #: None = bod ještě nenastal, nebo řada dostala konečný verdikt v dřívějším bodě
    state: VerdictState | None


def checkpoint_results(
    days: Sequence[dt.date], values: Sequence[float], measured_sharpe: float
) -> list[CheckpointResult]:
    """Stav řady v kontrolních bodech `CHECKPOINTS` po řadě (definice v1, Meze verdiktu).

    `days` jsou uzavřené obchodní dny řady vzestupně a `values` její denní řada
    (`daily_values`). Bod se hodnotí z dnů do svého data včetně, až když je jeho den uzavřený.
    Kolaps, „doloženo“ a „zamítnuto“ jsou konečné: další body se už nehodnotí.
    """
    if len(days) != len(values):
        raise ValueError(f"Denní řada má {len(values)} hodnot na {len(days)} dnů")
    results: list[CheckpointResult] = []
    final = False
    for checkpoint in CHECKPOINTS:
        if final or not days or days[-1] < checkpoint.day:
            results.append(CheckpointResult(checkpoint, None))
            continue
        count = sum(1 for day in days if day <= checkpoint.day)
        state = checkpoint_state(values[:count], measured_sharpe, verdict=checkpoint.verdict)
        final = state != "open"
        results.append(CheckpointResult(checkpoint, state))
    return results
