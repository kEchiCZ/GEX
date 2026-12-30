"""Popisný běh tří pravidel v2 denního setupu „Slabý závěr“ na historii (#2059, #2039). Jen čte.

Nad uloženými minutami složí obchody v1 a u každého signálu v1 vyhodnotí stav tří podmínek
positioningu. U každého pravidla (`v2_gamma`, `v2_put_wall`, `v2_max_pain`) vypíše obchody v1,
které vzalo, vynechalo a u kterých data chyběla, s počtem, ΣR, průměrem R a USD na 1 mikro.

**Běh je popis, ne kritérium.** Pravidla se podle něj nemění; úprava je nová verze definice
s vlastní řadou (`docs/research/2039-denni-setup-slaby-zaver-v2.md`, oddíl Co se nesmí).

    uv run python scripts/describe_v2_rules_2059.py --derived-dir data/derived

Ve worktree bez vlastních dat se pouští interpretem hlavního checkoutu s `PYTHONPATH` na
zdrojáky worktree a s `--derived-dir` na `data/derived` hlavního checkoutu; příkaz běhu je
v dokumentu.

- **Stejné funkce jako engine.** Obchody v1 počítá `compute/daily_setups` (`build_daily_bar`,
  `evaluate_day`) z minut čtených čtečkou úlohy (`daily_setups.partition_reader`). Stav podmínek
  počítá `compute/daily_setup_positioning` z řádků `read_levels_partition`
  a `read_features_max_pain`. Vzorce se tu neopakují. Které řádky se čtou (`levels_rows`,
  `max_pain_rows`, `positioning_of`), je tu zapsané podruhé podle `StoredPositioning` a větve
  logu v `DailySetupJob._conditions`; shodu s úlohou hlídá test.
- **Dny se uzavírají bez času uzavření**, jako zpětný dopočet: signál se bere jako včasný
  a max pain se čte z logu `features` (definice v2, oddíl `v2_max_pain`). Archiv OI skript
  nečte.
- **Řada začíná prvním dnem běhu bez pozice**, stejně jako dopředná řada 27. 11. 2026. Dvacet
  obchodních dnů před ním je jen historie ATR.
- **Hranice dat:** poslední den je nejvýš 25. 11. 2026 a minuty od jeho konce dál se nečtou.
  Obchod otevřený na konci a signál čekající na vstup výsledek nemají a do skupin se nepočítají.
- **Zářijový roll 2026.** Bary nenesou kontrakt. Hranice je první minuta seance 17. 9. 2026
  (16. 9. ve 22:00 UTC) a mezera se měří ze sousedních uložených minut přes denní pauzu
  (`open` hraniční minuty − `close` poslední minuty před ní), ne z historie obou kontraktů
  jako v úloze enginu. Skok mimo pásmo 0,6 až 1,6 % ceny běh zastaví.
- **Vyřazené minuty skript nezjišťuje.** Ověření uložených minut proti historii obou kontraktů
  (definice v1, oddíl Ceny přes roll) dělá jen úloha enginu. Tady se každá uložená minuta
  bere jako minuta kontraktu své strany hranice.
- **Náklad obchodu** je z výchozích parametrů (`SetupParams`), verze parametrů v PG se nečtou.
- Ceny ve výpisu jsou skutečné ceny minuty (upravená cena + součet mezer rollů v tu minutu);
  R a USD se počítají v upravených cenách.
- Skript odmítne běh bez souboru definice v2 a s posledním dnem po 25. 11. 2026.

Test: `engine/tests/test_describe_v2_rules_2059.py`. Výstup běhu a výhrady:
`docs/research/2059-slaby-zaver-v2-popisny-beh.md`.
"""

from __future__ import annotations

import argparse
import datetime as dt
import sys
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from gexlens_engine.compute import daily_setup_positioning as dp
from gexlens_engine.compute import daily_setups as ds
from gexlens_engine.compute.settle import previous_trading_session
from gexlens_engine.compute.setups import SetupParams
from gexlens_engine.daily_setups import MinuteReader, partition_reader
from gexlens_engine.storage.parquet_store import read_features_max_pain, read_levels_partition

#: Zápis tří pravidel v2; bez něj v checkoutu se nic nepočítá
DEFINITION_V2 = (
    Path(__file__).resolve().parents[1] / "docs/research/2039-denni-setup-slaby-zaver-v2.md"
)
#: První den s daty positioningu
FIRST_DAY = dt.date(2026, 7, 20)
#: Konec změřených dat #2029: z pozdějších dnů se před prvním výpočtem (fáze 5, #2060) nepočítá
#: žádný stav ani výsledek pravidla
MEASURED_END = dt.date(2026, 11, 25)
SYMBOLS: tuple[str, ...] = tuple(ds.MEASURED_SHARPE)
#: První minuta nového kontraktu v barech: seance 17. 9. 2026 otevírá na prosincovém kontraktu
SEPTEMBER_2026_ROLL = dt.datetime(2026, 9, 16, 22, 0, tzinfo=dt.UTC)
#: Pásmo mezery rollu proti ceně; známé rolly 0,83 až 1,38 % (zmrazený skript #1901)
ROLL_MIN, ROLL_MAX = 0.006, 0.016
#: Jak daleko před hranicí se hledá poslední minuta starého kontraktu (víkend se svátkem)
ROLL_LOOKBACK = dt.timedelta(days=4)
MINUTE = dt.timedelta(minutes=1)

STATES: dict[str, str] = {"holds": "platí", "fails": "neplatí", "no_data": "bez dat"}
#: Skupiny srovnání podle stavu podmínky (definice v2, rozhodnutý detail 1)
GROUPS: tuple[tuple[str, str], ...] = (
    ("holds", "vzalo"),
    ("fails", "vynechalo"),
    ("no_data", "bez dat"),
)
#: Důvody stavu „bez dat“ slovy tabulky definice v2
REASONS: dict[str, str] = {
    "no_chain": "řetěz se nesleduje",
    "no_partition": "bez partice dne",
    "no_row": "žádný řádek před časem čtení",
    "stale": "řádek starší než 15 minut",
    "empty_profile": "prázdný profil",
    "no_level": "řádek bez úrovně",
    "no_archive": "archiv OI řetěz nenese",
    "roll": "hranice rollu mezi řádkem a závěrem",
}
EXITS: dict[str, str] = {"stop": "stop", "rule": "pravidlo", "time": "čas"}
UNFILLED: dict[str, str] = {
    "stop": "open na stopu nebo pod ním",
    "missing": "vstupní minuta chybí",
    "late": "pozdní rozhodnutí",
}


def require_definition(path: Path) -> None:
    """Bez zápisu pravidel v2 v checkoutu se nic nepočítá."""
    if not path.is_file():
        raise SystemExit(
            f"Definice pravidel v2 ({path}) v checkoutu není; běh se pouští až nad `main`,"
            " kde jsou pravidla zapsaná předem"
        )


def _chain(expiry: dt.date) -> str:
    return expiry.strftime("%Y%m%d")


def levels_rows(
    derived: Path, symbol: str, expiry: dt.date, utc_day: dt.date
) -> list[dp.LevelsReading] | dp.MissingSource:
    """Řádky `levels` řetězu `expiry` z partice dne `utc_day`, nebo proč partice není."""
    if not (derived / symbol / _chain(expiry)).is_dir():
        return "no_chain"
    rows = read_levels_partition(derived, symbol, _chain(expiry), utc_day)
    if rows is None:
        return "no_partition"
    return [dp.LevelsReading(row.ts_min, row.flip, row.put_wall, row.total_gex) for row in rows]


def max_pain_rows(
    derived: Path, symbol: str, expiry: dt.date, utc_day: dt.date
) -> list[dp.MaxPainReading] | dp.MissingSource:
    """Řádky logu `features` řetězu `expiry` z partice dne `utc_day`, nebo že partice není."""
    rows = read_features_max_pain(derived, symbol, _chain(expiry), utc_day)
    if rows is None:
        return "no_partition"
    return [dp.MaxPainReading(ts, max_pain) for ts, max_pain in rows]


def positioning_of(
    derived: Path,
    symbol: str,
    day: dt.date,
    bar: ds.DailyBar,
    boundaries: Sequence[ds.RollBoundary],
) -> dp.Positioning:
    """Stav tří podmínek u signálu dne `day`, jak ho čte den bez času uzavření (definice v2).

    Řádky se čtou podle štítku minuty z partice UTC dne času čtení: `levels` řetězu dalšího dne
    a log `features` ke konci obchodování, `levels` řetězu dne před US openem.
    """
    close, close_ts = dp.real_close(bar), bar.close_ts
    plan = dp.read_plan(day)
    end_day = dp.partition_day(plan.end)
    gamma = dp.gamma_condition(
        close,
        close_ts,
        levels_rows(derived, symbol, plan.next_day, end_day),
        plan.end,
        boundaries,
    )
    put_wall = dp.put_wall_condition(
        close,
        close_ts,
        levels_rows(derived, symbol, day, dp.partition_day(plan.us_open)),
        plan.us_open,
        boundaries,
    )
    max_pain = dp.max_pain_log_condition(
        close,
        close_ts,
        max_pain_rows(derived, symbol, plan.next_day, end_day),
        plan.end,
        boundaries,
    )
    return dp.Positioning(close, {dp.GAMMA: gamma, dp.PUT_WALL: put_wall, dp.MAX_PAIN: max_pain})


@dataclass(frozen=True)
class MeasuredRoll:
    """Hranice rollu a minuty, ze kterých je její mezera změřená."""

    boundary: ds.RollBoundary
    #: Poslední uložená minuta před hranicí a její close
    last_ts: dt.datetime
    last_close: float
    #: Open hraniční minuty
    first_open: float


def measure_roll(read: MinuteReader, symbol: str, boundary: dt.datetime) -> MeasuredRoll:
    """Hranice rollu s mezerou ze sousedních uložených minut.

    Mezera je `open` hraniční minuty − `close` poslední uložené minuty před ní. Obsahuje tedy
    i pohyb trhu mezi oběma minutami. Hraniční minuta musí být uložená a skok musí ležet
    v pásmu známých rollů, jinak hranice s daty nesedí a běh končí chybou.
    """
    before = read(symbol, boundary - ROLL_LOOKBACK, boundary)
    first = read(symbol, boundary, boundary + MINUTE)
    if not before or not first:
        raise SystemExit(
            f"{symbol}: u hranice rollu {boundary:%Y-%m-%d %H:%M} UTC chybí uložená minuta"
            " (hraniční, nebo poslední před ní)"
        )
    last_old = before[-1]
    gap = first[0].open - last_old.close
    ratio = gap / last_old.close
    if not ROLL_MIN < ratio < ROLL_MAX:
        raise SystemExit(
            f"{symbol}: na hranici rollu {boundary:%Y-%m-%d %H:%M} UTC je skok {ratio:+.2%},"
            f" čekáno +{ROLL_MIN:.1%} až +{ROLL_MAX:.1%}; hranice nesedí s daty"
        )
    return MeasuredRoll(ds.RollBoundary(boundary, gap), last_old.ts, last_old.close, first[0].open)


@dataclass(frozen=True)
class SymbolRun:
    """Výsledek běhu jednoho instrumentu."""

    symbol: str
    #: Obchodní dny s rozhodnutím a první den historie ATR
    days: tuple[dt.date, ...]
    history_from: dt.date
    #: Hranice rollů v čteném období s podklady měření mezery
    rolls: tuple[MeasuredRoll, ...]
    #: Náklad obchodu 1 mikra v USD
    cost: float
    #: Bary všech dnů včetně historie ATR; den bez baru je v `no_bar`
    bars: tuple[ds.DailyBar, ...]
    no_bar: tuple[dt.date, ...]
    #: Den signálu v1 → kontext positioningu (obchod i neprovedený signál)
    signals: dict[dt.date, dp.Positioning]
    #: Uzavřené obchody a neprovedené signály v pořadí času
    outcomes: tuple[ds.Trade | ds.UnfilledSignal, ...]
    #: Stav po posledním dni: obchod otevřený na hranici dat nebo signál čekající na vstup
    final: ds.State

    @property
    def boundaries(self) -> tuple[ds.RollBoundary, ...]:
        return tuple(roll.boundary for roll in self.rolls)

    @property
    def trades(self) -> list[ds.Trade]:
        return [outcome for outcome in self.outcomes if isinstance(outcome, ds.Trade)]

    @property
    def unfilled(self) -> list[ds.UnfilledSignal]:
        return [outcome for outcome in self.outcomes if isinstance(outcome, ds.UnfilledSignal)]


def run_symbol(
    derived: Path,
    symbol: str,
    first: dt.date,
    last: dt.date,
    rolls: Sequence[dt.datetime],
    micro_fee_usd: float,
) -> SymbolRun:
    """Obchody v1 a stav tří podmínek u jejich signálů za obchodní dny `first` až `last`.

    Dny se uzavírají po řadě z minut svého úseku (`day_segment`), bez času uzavření. Minuty od
    konce obchodování dne `last` dál se nečtou. `rolls` jsou první minuty nového kontraktu;
    použijí se ty, které leží v čteném období.
    """
    if last > MEASURED_END:
        raise SystemExit(
            f"Poslední den {last} leží po {MEASURED_END}: z těch dat se před prvním výpočtem"
            " ve fázi 5 (#2060) nepočítá žádný stav ani výsledek pravidla"
        )
    days = ds.trading_days(first, last)
    if not days:
        raise SystemExit(f"Mezi {first} a {last} není žádný obchodní den")
    if not (derived / symbol / "bars").is_dir():
        raise SystemExit(f"{symbol}: složka barů {derived / symbol / 'bars'} neexistuje")
    history_from = days[0]
    for _ in range(ds.ATR_BARS):
        history_from = previous_trading_session(history_from)
    read = partition_reader(derived)
    start, end = ds.day_segment(history_from)[0], ds.bar_end(days[-1])
    measured = tuple(
        measure_roll(read, symbol, boundary) for boundary in sorted(rolls) if start < boundary < end
    )
    boundaries = tuple(roll.boundary for roll in measured)
    cost = ds.trade_cost_usd(symbol, micro_fee_usd)

    def cost_at(_ts: dt.datetime) -> float:
        return cost

    bars: list[ds.DailyBar] = []
    no_bar: list[dt.date] = []
    for day in ds.trading_days(history_from, previous_trading_session(days[0])):
        # Jen historie ATR: bar bez rozhodnutí, řada začíná bez pozice
        bar = ds.build_daily_bar(day, read(symbol, *ds.day_segment(day)), boundaries)
        if bar is None:
            no_bar.append(day)
        else:
            bars.append(bar)
    state = ds.State()
    signals: dict[dt.date, dp.Positioning] = {}
    outcomes: list[ds.Trade | ds.UnfilledSignal] = []
    for day in days:
        result = ds.evaluate_day(
            state,
            bars,
            day,
            read(symbol, *ds.day_segment(day)),
            cost_at=cost_at,
            boundaries=boundaries,
        )
        if dp.signal_of_day(result, day) is not None:
            if result.bar is None:
                raise ValueError(f"Signál {symbol} {day} bez baru dne")
            signals[day] = positioning_of(derived, symbol, day, result.bar, boundaries)
        outcomes.extend(result.outcomes)
        state = result.state
        if result.bar is None:
            no_bar.append(day)
        else:
            bars.append(result.bar)
    return SymbolRun(
        symbol=symbol,
        days=tuple(days),
        history_from=history_from,
        rolls=measured,
        cost=cost,
        bars=tuple(bars),
        no_bar=tuple(no_bar),
        signals=signals,
        outcomes=tuple(outcomes),
        final=state,
    )


def groups_of(run: SymbolRun, rule: str) -> dict[str, list[ds.Trade]]:
    """Uzavřené obchody v1 podle stavu podmínky pravidla `rule` u jejich signálu.

    Klíče jsou stavy podmínky v pořadí `GROUPS`: platí = pravidlo obchod vzalo, neplatí =
    vynechalo, bez dat = třetí skupina.
    """
    groups: dict[str, list[ds.Trade]] = {state: [] for state, _label in GROUPS}
    for trade in run.trades:
        groups[run.signals[trade.signal.day].conditions[rule].state].append(trade)
    if sum(len(trades) for trades in groups.values()) != len(run.trades):
        raise ValueError(f"{run.symbol} {rule}: skupiny nedávají dohromady počet obchodů v1")
    return groups


# ── výpis ────────────────────────────────────────────────────────────────────
def _gap_at(ts: dt.datetime, boundaries: Sequence[ds.RollBoundary]) -> float:
    """Součet mezer rollů v minutě `ts`: skutečná cena = upravená + tento součet."""
    return sum(boundary.gap for boundary in boundaries if boundary.ts <= ts)


def _stamp(ts: dt.datetime) -> str:
    return f"{ts.astimezone(dt.UTC):%Y-%m-%d %H:%M}"


def _value(value: float | None) -> str:
    return "—" if value is None else f"{value:.2f}"


def describe_condition(rule: str, condition: dp.Condition) -> str:
    """Stav podmínky s přečtenými hodnotami a štítkem řádku (UTC), u „bez dat“ s důvodem."""
    values = condition.values or {}
    if rule == dp.GAMMA:
        gex = values.get("total_gex")
        read = f"flip {_value(values.get('flip'))}, total GEX " + (
            "—" if gex is None else f"{gex:+.3g}"
        )
    elif rule == dp.PUT_WALL:
        read = f"put wall {_value(values.get('put_wall'))}"
    else:
        read = f"max pain {_value(values.get('max_pain'))}"
    parts = [read] if condition.values is not None else []
    if condition.row_ts is not None:
        parts.append(f"řádek {_stamp(condition.row_ts)}")
    detail = f" ({'; '.join(parts)})" if parts else ""
    if condition.state == "no_data":
        return f"bez dat: {REASONS[condition.reason or '']}{detail}"
    return f"{STATES[condition.state]}{detail}"


def first_day_with_atr(run: SymbolRun) -> dt.date | None:
    """První den s rozhodnutím, kdy má řada 21 barů; dřív signál vzniknout nemůže.

    Den bez baru se do ATR nepočítá, takže mezera v historii první možný signál odsune.
    """
    with_bar = {bar.day for bar in run.bars}
    count = sum(1 for bar in run.bars if bar.day < run.days[0])
    for day in run.days:
        count += day in with_bar
        if day in with_bar and count > ds.ATR_BARS:
            return day
    return None


def _signal_lines(run: SymbolRun, signal: ds.Signal) -> list[str]:
    """Řádky se závěrem dne signálu a stavem tří podmínek."""
    context = run.signals[signal.day]
    incomplete = any(bar.day == signal.day and bar.incomplete for bar in run.bars)
    lines = [
        f"      závěr dne {context.close:.2f}, IBS {signal.ibs:.3f}, ATR {signal.atr:.2f}"
        + (", bar dne neúplný" if incomplete else "")
    ]
    lines += [
        f"      {rule}: {describe_condition(rule, context.conditions[rule])}" for rule in dp.RULES
    ]
    return lines


def _entry_text(run: SymbolRun, trade: ds.Trade) -> str:
    gap = _gap_at(trade.entry_ts, run.boundaries)
    on_boundary = any(boundary.ts == trade.entry_ts for boundary in run.boundaries)
    return (
        f"vstup {_stamp(trade.entry_ts)} za {trade.entry + gap:.2f}"
        + (" (hraniční minuta rollu)" if on_boundary else "")
        + f", stop {trade.signal.stop + gap:.2f}"
    )


def _sums(trades: Sequence[ds.Trade], point: float) -> str:
    """Počet, ziskové, ΣR, průměr R a USD skupiny obchodů; součty počítá `card_metrics`."""
    card = ds.card_metrics(trades, 0, [], point)
    if card.mean_r is None or card.win_rate is None:
        return "počet 0"
    wins = round(card.win_rate * card.trades)
    return (
        f"počet {card.trades}, ziskových {wins}, ΣR {card.sum_r:+.2f},"
        f" průměr R {card.mean_r:+.2f}, {card.sum_usd:+.2f} $"
    )


def report(run: SymbolRun) -> list[str]:
    """Výpis běhu instrumentu: data, obchody v1 se stavem podmínek a srovnání tří pravidel."""
    point = ds.point_value(run.symbol)
    lines = [
        f"== {run.symbol}: obchodní dny {run.days[0]} až {run.days[-1]} ({len(run.days)} dnů),"
        f" historie ATR od {run.history_from}, 1 {ds.micro_symbol(run.symbol)},"
        f" náklad obchodu {run.cost:.2f} $"
    ]
    for roll in run.rolls:
        gap = roll.boundary.gap
        lines.append(
            f"  roll: hranice {_stamp(roll.boundary.ts)} UTC, mezera {gap:+.2f} b"
            f" ({gap / roll.last_close:+.2%} ceny) = open hraniční minuty {roll.first_open:.2f}"
            f" − close poslední minuty před ní {roll.last_close:.2f} ({_stamp(roll.last_ts)} UTC);"
            " obsahuje i pohyb trhu mezi oběma minutami"
        )
    if not run.rolls:
        lines.append("  roll: v čteném období žádná hranice")
    incomplete = [bar.day for bar in run.bars if bar.incomplete]
    lines.append(f"  dny bez baru: {', '.join(map(str, run.no_bar)) or 'žádný'}")
    lines.append(f"  neúplné bary: {', '.join(map(str, incomplete)) or 'žádný'}")
    lines.append(
        f"  první den s {ds.ATR_BARS + 1} bary (dřív signál vzniknout nemůže):"
        f" {first_day_with_atr(run) or 'žádný'}"
    )
    lines.append(
        f"  signály v1: {len(run.signals)}, uzavřené obchody: {len(run.trades)},"
        f" neprovedené signály: {len(run.unfilled)}"
    )
    lines.append(f"  v1 celkem: {_sums(run.trades, point)}")
    lines.append("  Obchody v1 (den signálu; časy UTC, ceny skutečné):")
    for trade in run.trades:
        if trade.exit_ts is None or trade.exit is None or trade.reason is None:
            raise ValueError(f"{run.symbol}: mezi uzavřenými obchody je otevřený")
        exit_price = trade.exit + _gap_at(trade.exit_ts, run.boundaries)
        lines.append(
            f"    {trade.signal.day}: {_entry_text(run, trade)},"
            f" výstup {_stamp(trade.exit_ts)} za {exit_price:.2f} ({EXITS[trade.reason]}),"
            f" rollů uvnitř {len(trade.rolls)}, R {ds.trade_r(trade, point):+.2f},"
            f" {ds.trade_usd(trade, point):+.2f} $"
        )
        lines += _signal_lines(run, trade.signal)
    if not run.trades:
        lines.append("    žádný")
    if run.unfilled:
        lines.append("  Neprovedené signály (nejsou obchod žádného pravidla):")
        for unfilled in run.unfilled:
            gap = _gap_at(unfilled.ts, run.boundaries)
            opened = "" if unfilled.open is None else f", open {unfilled.open + gap:.2f}"
            lines.append(
                f"    {unfilled.signal.day}: {UNFILLED[unfilled.reason]},"
                f" vstupní minuta {_stamp(unfilled.ts)}{opened},"
                f" stop {unfilled.signal.stop + gap:.2f}"
            )
            lines += _signal_lines(run, unfilled.signal)
    open_trade, waiting = run.final.trade, run.final.signal
    if open_trade is not None or waiting is not None:
        lines.append("  Na hranici dat (bez výsledku, do skupin se nepočítá):")
    if open_trade is not None:
        decided = run.final.exit_reason
        lines.append(
            f"    {open_trade.signal.day}: otevřený obchod, {_entry_text(run, open_trade)}"
            + (
                f"; výstup ({EXITS[decided]}) je rozhodnutý a plnil by se po konci dat"
                if decided
                else ""
            )
        )
        lines += _signal_lines(run, open_trade.signal)
    if waiting is not None:
        lines.append(f"    {waiting.day}: signál čeká na vstupní minutu po konci dat")
        lines += _signal_lines(run, waiting)
    lines.append("  Srovnání pravidel (uzavřené obchody v1 podle stavu podmínky u signálu):")
    for rule in dp.RULES:
        lines.append(f"    {rule} (verze definice {dp.DEFINITIONS[rule]}):")
        groups = groups_of(run, rule)
        for state, label in GROUPS:
            trades = groups[state]
            days = ", ".join(str(trade.signal.day) for trade in trades)
            lines.append(f"      {label}: {_sums(trades, point)}" + (f" ({days})" if days else ""))
            if state == "no_data" and trades:
                reasons = Counter(
                    REASONS[run.signals[trade.signal.day].conditions[rule].reason or ""]
                    for trade in trades
                )
                listed = ", ".join(
                    f"{reason} {count}×" for reason, count in sorted(reasons.items())
                )
                lines.append(f"        důvody: {listed}")
    return lines


def main() -> None:
    p = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    p.add_argument("--derived-dir", type=Path, default=Path("data/derived"))
    p.add_argument("--from", dest="start", type=dt.date.fromisoformat, default=FIRST_DAY)
    p.add_argument("--to", type=dt.date.fromisoformat, default=MEASURED_END, help="poslední den")
    p.add_argument("--symbols", nargs="+", default=list(SYMBOLS))
    a = p.parse_args()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")  # přesměrovaný výstup na Windows neumí „Σ“
    require_definition(DEFINITION_V2)
    fee = SetupParams().fee_per_micro_contract_usd
    # Nejdřív výpočet všech instrumentů, potom tisk: chyba u druhého nenechá poloviční výstup
    runs = [
        run_symbol(a.derived_dir, symbol, a.start, a.to, [SEPTEMBER_2026_ROLL], fee)
        for symbol in a.symbols
    ]
    print(
        f"Popisný běh pravidel v2 denního setupu „Slabý závěr“, obchodní dny {a.start} až {a.to};"
        f" definice v1 verze {ds.DEFINITION_VERSION}, pravidla v2: "
        + ", ".join(f"{rule} verze {version}" for rule, version in dp.DEFINITIONS.items())
    )
    print("Popis, ne kritérium: pravidla se podle tohoto běhu nemění.")
    for run in runs:
        print()
        print("\n".join(report(run)))


if __name__ == "__main__":
    main()
