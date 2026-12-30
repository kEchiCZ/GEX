"""Denní setup „Slabý závěr“ v2 — stav tří podmínek positioningu, čisté funkce (#2126, ADR-0064).

Přepis definice `docs/research/2039-denni-setup-slaby-zaver-v2.md` (verze definice 1). Každé
ze tří pravidel je výběr z obchodů v1: u signálu v1 se vyhodnotí jeho podmínka a výsledek se
uloží k signálu. Stav je „platí“, „neplatí“, nebo „bez dat“ s důvodem.

- Vstupy tento modul nečte, dostává je hotové: řádky partice (nebo důvod, proč partice není),
  mapu OI archivu a hranice rollů.
- **Řádek k času čtení** (`row_at`): poslední řádek se štítkem nejpozději minutu před časem
  čtení, platný nejvýš 15 minut. Řádek se štítkem času čtení se nečte nikdy.
- **Závěr dne** (`real_close`) je ve skutečné ceně minuty závěru, ne v upravené ceně v1: úrovně
  řetězu jsou v cenách kontraktu, na kterém řetěz stojí.
- **Závěr a vstup z různých kontraktů** dají „bez dat“; cena se přes mezeru nepřepočítává.
  U řádku rozhoduje hranice rollu mezi jeho štítkem a závěrečnou minutou, u archivu OI hranice
  mezi začátkem UTC dne jeho klíče a závěrečnou minutou (`archive_crosses_roll`).
- Režim gammy dává `compute/setups.gex_regime` a max pain `compute/setups.max_pain_strike`;
  vzorec se tu neopakuje.
- **Výběr obchodů** (`trades_by_state`, #2127): pravidlo vezme obchod v1, jen když jeho podmínka
  u signálu platí. Karta pravidla a srovnání skupin se počítají funkcemi karty v1
  (`daily_values`, `card_metrics`) nad obchody skupiny; vlastní vzorec součtů tu není.
"""

import datetime as dt
import math
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Literal, Protocol

from gexlens_engine.compute.daily_setups import (
    DailyBar,
    DayResult,
    RollBoundary,
    Signal,
    Trade,
    UnfilledSignal,
    bar_end,
)
from gexlens_engine.compute.settle import next_trading_session, us_open_ts
from gexlens_engine.compute.setups import gex_regime, max_pain_strike

#: Varianty pravidel v2 a verze definice každé z nich; změna definice varianty je nové číslo
#: a nová řada od svého začátku (ADR-0064 bod 7)
GAMMA = "v2_gamma"
PUT_WALL = "v2_put_wall"
MAX_PAIN = "v2_max_pain"
DEFINITIONS: dict[str, int] = {GAMMA: 1, PUT_WALL: 1, MAX_PAIN: 1}
RULES: tuple[str, ...] = tuple(DEFINITIONS)

#: Řádek platí nejvýš 15 minut po konci své minuty
MAX_ROW_AGE = dt.timedelta(minutes=15)
_MINUTE = dt.timedelta(minutes=1)

ConditionState = Literal["holds", "fails", "no_data"]
#: Stavy v pořadí skupin srovnání (definice v2, oddíl Stav podmínky a výběr obchodů): platí =
#: pravidlo obchod vzalo · neplatí = vynechalo · bez dat = třetí skupina
STATES: tuple[ConditionState, ...] = ("holds", "fails", "no_data")
#: Proč partice řádky nedala: složka expirace řetězu neexistuje · partice UTC dne není
MissingSource = Literal["no_chain", "no_partition"]
#: Důvod stavu „bez dat“ (definice v2, oddíl Stav podmínky): řetěz se nesleduje · bez partice
#: dne · žádný řádek před časem čtení · řádek starší než 15 minut · prázdný profil · řádek bez
#: úrovně · archiv OI řetěz nenese · hranice rollu mezi řádkem (řetězem archivu) a závěrem
NoDataReason = Literal[
    "no_chain",
    "no_partition",
    "no_row",
    "stale",
    "empty_profile",
    "no_level",
    "no_archive",
    "roll",
]


class Labeled(Protocol):
    """Řádek partice se štítkem minuty (`ts` = začátek minuty v UTC)."""

    @property
    def ts(self) -> dt.datetime: ...


@dataclass(frozen=True)
class LevelsReading:
    """Řádek `levels` řetězu: co z něj podmínky čtou. None = hodnota v řádku chybí."""

    ts: dt.datetime
    flip: float | None
    put_wall: float | None
    total_gex: float | None


@dataclass(frozen=True)
class MaxPainReading:
    """Řádek logu `features` řetězu: max pain aktivního řetězu pipeline v té minutě."""

    ts: dt.datetime
    max_pain: float | None


@dataclass(frozen=True)
class Condition:
    """Stav jedné podmínky u signálu a z čeho vznikl."""

    state: ConditionState
    #: Jen u stavu „bez dat“
    reason: NoDataReason | None = None
    #: Přečtené hodnoty (flip a total GEX · put wall · max pain); None = hodnota chybí
    values: Mapping[str, float | None] | None = None
    #: Štítek přečteného řádku; None u archivu OI a tam, kde žádný řádek nebyl
    row_ts: dt.datetime | None = None
    #: Čas přečtení archivu OI; jen u max pain dne s časem uzavření
    read_at: dt.datetime | None = None


@dataclass(frozen=True)
class Positioning:
    """Kontext positioningu signálu v1: závěr dne ve skutečné ceně a stav tří podmínek."""

    close: float
    #: Varianta pravidla (`RULES`) → stav podmínky
    conditions: Mapping[str, Condition]

    def __post_init__(self) -> None:
        if tuple(self.conditions) != RULES:
            raise ValueError(f"Kontext nese podmínky {tuple(self.conditions)}, čekám {RULES}")


def _number(value: float | None) -> float | None:
    """Konečné číslo, jinak None: NaN a nekonečno v partici jsou chybějící hodnota."""
    return value if value is not None and math.isfinite(value) else None


def row_at[Row: Labeled](
    rows: Sequence[Row] | MissingSource, read_at: dt.datetime
) -> Row | NoDataReason:
    """Řádek k času čtení `read_at`, nebo důvod, proč žádný platný není.

    Čte se poslední řádek se štítkem ≤ `read_at` − 1 min; při stejném štítku platí později
    zapsaný (pozdější v `rows`). Platí, když je nejvýš 15 minut starý: stáří se měří od konce
    jeho minuty.
    """
    if isinstance(rows, str):
        return rows
    limit = read_at - _MINUTE
    found: Row | None = None
    for row in rows:
        if row.ts <= limit and (found is None or row.ts >= found.ts):
            found = row
    if found is None:
        return "no_row"
    if read_at - (found.ts + _MINUTE) > MAX_ROW_AGE:
        return "stale"
    return found


@dataclass(frozen=True)
class ReadPlan:
    """Kde a k jakému času se vstupy podmínek dne signálu čtou."""

    #: Další obchodní den: expirace „řetězu dalšího dne“
    next_day: dt.date
    #: Konec obchodování dne signálu (17:00 ET, zkrácená seance 13:15 ET): čas čtení řádku
    #: `levels` řetězu dalšího dne a řádku logu `features`
    end: dt.datetime
    #: US open dne signálu (9:30 ET, i ve zkrácené seanci): čas čtení put wall řetězu dne
    us_open: dt.datetime


def read_plan(day: dt.date) -> ReadPlan:
    """Časy čtení a řetěz dalšího dne pro den signálu `day`; obchodní den podle kalendáře."""
    return ReadPlan(next_trading_session(day), bar_end(day), us_open_ts(day))


def partition_day(read_at: dt.datetime) -> dt.date:
    """Partice, ze které se řádek k času `read_at` čte: UTC den času čtení."""
    return read_at.astimezone(dt.UTC).date()


def real_close(bar: DailyBar) -> float:
    """Závěr dne ve skutečné ceně: `C(D) = C′(D) + G(ts závěrečné minuty)`."""
    return bar.close + bar.gap_sum


def crosses_roll(
    first: dt.datetime, second: dt.datetime, boundaries: Sequence[RollBoundary]
) -> bool:
    """Leží mezi dvěma minutami hranice rollu, tedy jsou z různých kontraktů?

    Hranice je první minuta nového kontraktu: minuta před ní je ze starého, minuta od ní dál
    z nového.
    """
    earlier, later = sorted((first, second))
    return any(earlier < boundary.ts <= later for boundary in boundaries)


def archive_crosses_roll(
    day: dt.date, close_ts: dt.datetime, boundaries: Sequence[RollBoundary]
) -> bool:
    """Mohl archiv OI pod klíčem dne `day` zapsat jiný kontrakt, než ze kterého je závěr?

    Archiv štítek minuty nemá: pod klíčem dne drží, co pipeline zapsala od začátku UTC dne.
    Pipeline sleduje jen řetězy svého kontraktu, takže řetěz a závěrečná minuta jsou z různých
    kontraktů, právě když hranice rollu leží po začátku UTC dne `day` a nejpozději na
    závěrečné minutě. Roll po závěrečné minutě (běžný roll v settle) i roll z dřívějšího dne
    nechávají řetěz i závěr na témže kontraktu.
    """
    key_start = dt.datetime.combine(day, dt.time(0, 0), tzinfo=dt.UTC)
    return crosses_roll(key_start, close_ts, boundaries)


def _no_data(
    reason: NoDataReason,
    values: Mapping[str, float | None] | None = None,
    row_ts: dt.datetime | None = None,
    read_at: dt.datetime | None = None,
) -> Condition:
    return Condition("no_data", reason, values, row_ts, read_at)


def _state(holds: bool) -> ConditionState:
    return "holds" if holds else "fails"


# Pořadí důvodů stavu „bez dat“ u řádku je pořadí tabulky definice v2: zdroj chybí → žádný
# řádek → starý řádek → prázdný profil → řádek bez úrovně → hranice rollu. Stav je stejný,
# liší se jen uložený důvod.
def _levels_row(
    rows: Sequence[LevelsReading] | MissingSource, read_at: dt.datetime
) -> LevelsReading | Condition:
    """Platný řádek `levels` k času čtení, nebo hotový stav „bez dat“."""
    row = row_at(rows, read_at)
    if isinstance(row, str):
        return _no_data(row)
    return row


def gamma_condition(
    close: float,
    close_ts: dt.datetime,
    rows: Sequence[LevelsReading] | MissingSource,
    read_at: dt.datetime,
    boundaries: Sequence[RollBoundary] = (),
) -> Condition:
    """`v2_gamma`: kladný gamma režim řetězu dalšího dne ke konci obchodování dne signálu.

    `rows` jsou řádky `levels` řetězu dalšího dne z partice UTC dne času čtení, `read_at` konec
    obchodování. Platí, když `gex_regime(závěr, flip, total GEX)` je kladný. Chybějící flip
    nejsou chybějící data: rozhodne znaménko total GEX.
    """
    row = _levels_row(rows, read_at)
    if isinstance(row, Condition):
        return row
    flip, total_gex = _number(row.flip), _number(row.total_gex)
    values = {"flip": flip, "total_gex": total_gex}
    if total_gex is None or total_gex == 0.0:
        return _no_data("empty_profile", values, row.ts)
    if crosses_roll(row.ts, close_ts, boundaries):
        return _no_data("roll", values, row.ts)
    return Condition(
        _state(gex_regime(close, flip, total_gex) == "positive"), values=values, row_ts=row.ts
    )


def put_wall_condition(
    close: float,
    close_ts: dt.datetime,
    rows: Sequence[LevelsReading] | MissingSource,
    read_at: dt.datetime,
    boundaries: Sequence[RollBoundary] = (),
) -> Condition:
    """`v2_put_wall`: závěr dne nad put wall řetězu dne před US openem dne signálu.

    `rows` jsou řádky `levels` řetězu dne z partice UTC dne času čtení, `read_at` US open.
    Nerovnost je ostrá: závěr přesně na zdi není „nad zdí“.
    """
    row = _levels_row(rows, read_at)
    if isinstance(row, Condition):
        return row
    put_wall, total_gex = _number(row.put_wall), _number(row.total_gex)
    values = {"put_wall": put_wall}
    if total_gex is None or total_gex == 0.0:
        return _no_data("empty_profile", values, row.ts)
    if put_wall is None:
        return _no_data("no_level", values, row.ts)
    if crosses_roll(row.ts, close_ts, boundaries):
        return _no_data("roll", values, row.ts)
    return Condition(_state(close > put_wall), values=values, row_ts=row.ts)


def max_pain_log_condition(
    close: float,
    close_ts: dt.datetime,
    rows: Sequence[MaxPainReading] | MissingSource,
    read_at: dt.datetime,
    boundaries: Sequence[RollBoundary] = (),
) -> Condition:
    """`v2_max_pain` u dne bez času uzavření: max pain z logu `features` ke konci obchodování.

    `rows` jsou řádky logu s expirací dalšího dne z partice UTC dne času čtení. Platí, když
    max pain leží ostře nad závěrem.
    """
    row = row_at(rows, read_at)
    if isinstance(row, str):
        return _no_data(row)
    max_pain = _number(row.max_pain)
    values = {"max_pain": max_pain}
    if max_pain is None:
        return _no_data("no_level", values, row.ts)
    if crosses_roll(row.ts, close_ts, boundaries):
        return _no_data("roll", values, row.ts)
    return Condition(_state(max_pain > close), values=values, row_ts=row.ts)


def max_pain_archive_condition(
    close: float,
    oi: Mapping[tuple[float, str], float],
    read_at: dt.datetime,
    *,
    same_contract: bool,
) -> Condition:
    """`v2_max_pain` u dne s časem uzavření: max pain z archivu OI přečteného při uzavření dne.

    `oi` je archiv řetězu dalšího dne pod klíčem dne signálu, (strike, strana) → OI sečtené
    přes série, a `read_at` čas jeho přečtení. Jinou podmínku platnosti (stáří, úplnost) čtení
    nemá. `same_contract` říká, jestli řetěz stojí na kontraktu závěrečné minuty
    (`archive_crosses_roll`). Pořadí důvodů: nejdřív archiv bez řetězu, potom roll.
    """
    max_pain = max_pain_strike(oi)
    values = {"max_pain": max_pain}
    if max_pain is None:
        return _no_data("no_archive", read_at=read_at)
    if not same_contract:
        return _no_data("roll", values, read_at=read_at)
    return Condition(_state(max_pain > close), values=values, read_at=read_at)


def signal_of_day(result: DayResult, day: dt.date) -> Signal | None:
    """Signál v1, který vznikl uzavřením dne `day`: čekající, nebo hned neprovedený (pozdní).

    Ke každému takovému signálu se ukládá kontext positioningu, i když obchodem nebude.
    """
    waiting = result.state.signal
    if waiting is not None and waiting.day == day:
        return waiting
    for outcome in result.outcomes:
        if isinstance(outcome, UnfilledSignal) and outcome.signal.day == day:
            return outcome.signal
    return None


def trades_by_state(
    trades: Iterable[Trade], signals: Mapping[dt.date, Positioning], rule: str
) -> dict[ConditionState, list[Trade]]:
    """Obchody v1 podle stavu podmínky pravidla `rule` u jejich signálu, v pořadí `STATES`.

    Pravidlo v2 je výběr z obchodů v1: skupina `holds` jsou obchody, které vzalo, `fails`
    které vynechalo, a `no_data` třetí skupina „bez dat“. Každý obchod je právě v jedné
    skupině, takže počty skupin dávají dohromady počet obchodů na vstupu.

    `signals` je kontext positioningu podle dne signálu. Obchod bez kontextu je vada záznamu
    (ValueError): do žádné skupiny se tiše nezařadí. Neprovedený signál obchod není a na vstup
    nepatří.
    """
    if rule not in DEFINITIONS:
        raise ValueError(f"Pravidlo {rule!r} neznám, čekám jedno z {RULES}")
    groups: dict[ConditionState, list[Trade]] = {state: [] for state in STATES}
    for trade in trades:
        context = signals.get(trade.signal.day)
        if context is None:
            raise ValueError(f"Obchod se signálem z {trade.signal.day} nemá kontext positioningu")
        groups[context.conditions[rule].state].append(trade)
    return groups
