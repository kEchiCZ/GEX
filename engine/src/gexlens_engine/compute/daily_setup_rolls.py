"""Denní setup „Slabý závěr“ — ověření přepnutí kontraktu, čisté funkce (#2056, ADR-0064 bod 5).

Přepis oddílu „Ceny přes roll“ definice `docs/research/2039-denni-setup-slaby-zaver.md`
(kroky 2 až 5) pro jedno přepnutí ze starého kontraktu na nový. Bary nenesou kontrakt, proto
se každá uložená minuta ověřovaného dne porovná s minutovou historií obou kontraktů z IBKR
(1 min, `TRADES`); historii tento modul nečte, dostává ji hotovou.

- **Přiřazení minuty** (`assign`): close uložené minuty do `BACKFILL_CONTRACT_TOLERANCE`
  close téže minuty v historii kontraktu. Porovnává se táž minuta, takže se do rozdílu
  nedostane pohyb trhu.
- **Hranice rollu** (`verify_day`): dělení v čase s nejméně minutami na špatné straně (minuty
  nového kontraktu před ním a starého od něj dál), při shodě nejdřívější. Hledá se po skončení
  každého ověřovaného dne mezi přiřazenými minutami všech dosud ověřených dnů; ty z dřívějších
  dnů nese zhuštěný zápis úseků (`Run`), takže se jejich minuty ani historie znovu nečtou.
- **Vyřazené minuty:** minuta na špatné straně dělení a minuta, která nesedí na žádný kontrakt,
  ačkoli obě historie pro ni bar mají.
- **Mezera** (`roll_gap`): medián `close nového − close starého` přes posledních 60 minut před
  hranicí, ve kterých se obchodovaly oba kontrakty. Obě ceny jsou z historie, ne z uložených
  minut.
"""

import datetime as dt
import math
import statistics
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Literal

from gexlens_engine.compute.daily_setups import StoredMinute
from gexlens_engine.ibkr.underlying import BACKFILL_CONTRACT_TOLERANCE

#: Mezera se měří přes posledních 60 společných obchodovaných minut před hranicí
GAP_MINUTES = 60
#: Méně než 5 společných minut: mezeru změřit nejde a záznam symbolu stojí
GAP_MIN_MINUTES = 5
#: Společné minuty se hledají nejvýš 96 hodin před hranicí
GAP_LOOKBACK = dt.timedelta(hours=96)

_DAY = dt.timedelta(days=1)

#: Kontrakt přepnutí, kterému minuta patří
Side = Literal["old", "new"]
#: Přiřazení minuty: kontrakt · `foreign` = nesedí na žádný, ačkoli oba v té minutě bar mají
#: (vyřadí se) · None = nepřiřazená (používá se dál a v ověření nehraje roli)
Assignment = Literal["old", "new", "foreign"] | None


def contract_month(expiry: dt.date) -> str:
    """Kontraktní měsíc `YYYYMM` z expirace kontraktu.

    Kontrakt se pozná podle měsíce: den expirace z IBKR a z definic tastytrade se shodovat
    nemusí. Měsíce jdou porovnat jako text (starší < novější).
    """
    return f"{expiry.year:04d}{expiry.month:02d}"


@dataclass(frozen=True)
class HistoryMinute:
    """Bar minutové historie kontraktu z IBKR; počítá se i bar bez obchodu (nulový objem)."""

    close: float
    volume: float


#: Historie kontraktu: začátek minuty (UTC) → bar
History = Mapping[dt.datetime, HistoryMinute]


def _distance(close: float, bar: HistoryMinute | None, tolerance: float) -> float | None:
    """Vzdálenost close uložené minuty od close historie, když minuta na kontrakt sedí."""
    if bar is None or not bar.close > 0.0:
        return None
    distance = abs(close - bar.close)
    return distance if distance / bar.close <= tolerance else None


def assign(
    close: float,
    old: HistoryMinute | None,
    new: HistoryMinute | None,
    tolerance: float = BACKFILL_CONTRACT_TOLERANCE,
) -> Assignment:
    """Kterému kontraktu patří uložená minuta s daným close (definice v1, krok 2).

    `old` a `new` jsou bary téže minuty v historii starého a nového kontraktu (None = historie
    pro ni bar nemá). Sedí-li minuta na oba, patří tomu s bližším close; při stejné vzdálenosti
    se nepřiřazuje. Nesedí-li na žádný, je cizí jen tehdy, když bar mají obě historie.
    """
    to_old = _distance(close, old, tolerance)
    to_new = _distance(close, new, tolerance)
    if to_old is not None and to_new is not None:
        if to_old == to_new:
            return None
        return "old" if to_old < to_new else "new"
    if to_old is not None:
        return "old"
    if to_new is not None:
        return "new"
    return "foreign" if old is not None and new is not None else None


@dataclass(frozen=True)
class Run:
    """Souvislý úsek minut přiřazených témuž kontraktu, v pořadí času."""

    side: Side
    count: int
    #: První minuta úseku; u úseku nového kontraktu je to hranice, leží-li dělení před ním
    first_ts: dt.datetime


@dataclass(frozen=True)
class DayVerification:
    """Výsledek ověření jednoho dne: úseky po něm, prozatímní hranice a vyřazené minuty dne."""

    runs: tuple[Run, ...]
    #: První přiřazená minuta za dělením, vždy na novém kontraktu; None = hranice ještě nenastala
    boundary: dt.datetime | None
    #: Minuty tohoto dne na špatné straně dělení a cizí minuty, vzestupně
    excluded: tuple[dt.datetime, ...]
    #: Minuty dne podle přiřazení
    old: int
    new: int
    foreign: int
    unassigned: int


def _split(elements: Sequence[tuple[Side, int]]) -> int:
    """Index prvku, před kterým leží dělení s nejméně minutami na špatné straně.

    Špatná strana jsou minuty nového kontraktu před dělením a starého od něj dál; při shodě
    platí nejdřívější dělení. `len(elements)` = dělení za koncem (hranice ještě nenastala).
    Uvnitř úseku nejlepší dělení neleží nikdy: posun doprava uvnitř úseku starého kontraktu
    počet jen snižuje a uvnitř úseku nového jen zvyšuje.
    """
    old_after = sum(count for side, count in elements if side == "old")
    best, best_cost = 0, old_after
    new_before = 0
    for index, (side, count) in enumerate(elements):
        if side == "new":
            new_before += count
        else:
            old_after -= count
        cost = new_before + old_after
        if cost < best_cost:
            best, best_cost = index + 1, cost
    return best


def verify_day(
    runs: Sequence[Run],
    minutes: Sequence[StoredMinute],
    old: History,
    new: History,
    *,
    tolerance: float = BACKFILL_CONTRACT_TOLERANCE,
) -> DayVerification:
    """Ověří uložené minuty jednoho dne proti historii obou kontraktů (kroky 2 až 4).

    `runs` jsou úseky přiřazených minut dnů, které toto ověřování už prošlo; `minutes` uložené
    minuty úseku ověřovaného dne (`day_segment`), vzestupně a pozdější než všechny dřívější.
    Vrací úseky doplněné o tento den, prozatímní hranici a minuty dne, které se nepoužijí.
    Dřívější dny se nemění: co se z nich vyřadilo při jejich uzavření, zůstává.
    """
    elements: list[tuple[Side, int]] = [(run.side, run.count) for run in runs]
    firsts: list[dt.datetime] = [run.first_ts for run in runs]
    foreign: list[dt.datetime] = []
    counts = {"old": 0, "new": 0}
    unassigned = 0
    last = runs[-1].first_ts if runs else None
    for minute in minutes:
        if last is not None and minute.ts <= last:
            raise ValueError(f"Minuty k ověření nejsou seřazené: {minute.ts} po {last}")
        last = minute.ts
        if not math.isfinite(minute.close):
            raise ValueError(f"Minuta {minute.ts} nemá konečný close: {minute.close}")
        side = assign(minute.close, old.get(minute.ts), new.get(minute.ts), tolerance)
        if side is None:
            unassigned += 1
        elif side == "foreign":
            foreign.append(minute.ts)
        else:
            counts[side] += 1
            elements.append((side, 1))
            firsts.append(minute.ts)
    split = _split(elements)
    wrong = [
        firsts[index]
        for index in range(len(runs), len(elements))
        if (elements[index][0] == "new") == (index < split)
    ]
    merged: list[Run] = []
    for (side, count), first_ts in zip(elements, firsts, strict=True):
        if merged and merged[-1].side == side:
            merged[-1] = Run(side, merged[-1].count + count, merged[-1].first_ts)
        else:
            merged.append(Run(side, count, first_ts))
    return DayVerification(
        runs=tuple(merged),
        boundary=firsts[split] if split < len(elements) else None,
        excluded=tuple(sorted([*wrong, *foreign])),
        old=counts["old"],
        new=counts["new"],
        foreign=len(foreign),
        unassigned=unassigned,
    )


def gap_days(boundary: dt.datetime) -> list[dt.date]:
    """Dny UTC, do kterých sahá okno mezery `[hranice − 96 h, hranice)`, od nejnovějšího."""
    first = (boundary - GAP_LOOKBACK).date()
    day = (boundary - dt.timedelta(microseconds=1)).date()
    days = []
    while day >= first:
        days.append(day)
        day -= _DAY
    return days


def common_differences(boundary: dt.datetime, old: History, new: History) -> list[float]:
    """Rozdíly `close nového − close starého` ve společných minutách před hranicí, od nejnovější.

    Společná je minuta, ve které mají oba kontrakty bar s nenulovým objemem. Bere se nejvýš
    `GAP_MINUTES` posledních z okna `[hranice − 96 h, hranice)`.
    """
    start = boundary - GAP_LOOKBACK
    shared = sorted(
        (ts for ts in old.keys() & new.keys() if start <= ts < boundary),
        reverse=True,
    )
    differences: list[float] = []
    for ts in shared:
        old_bar, new_bar = old[ts], new[ts]
        if old_bar.volume > 0.0 and new_bar.volume > 0.0:
            differences.append(new_bar.close - old_bar.close)
            if len(differences) == GAP_MINUTES:
                break
    return differences


def roll_gap(differences: Sequence[float]) -> float | None:
    """Mezera rollu: medián rozdílů ze společných minut; None = méně než 5, změřit nejde.

    Nezaokrouhluje se.
    """
    if len(differences) < GAP_MIN_MINUTES:
        return None
    return statistics.median(differences)
