"""Blok „Denní setupy“ (#2057, ADR-0064 bod 1): čtecí endpoint záznamu denního setupu.

Čte jen PG (`DailySetupRepository`), partice při požadavku ne. Záznam zapisuje úloha enginu;
API ho nemění a žádný zápisový endpoint nemá. USD a R obchodu, výkonovou kartu, měřítko držení
a stav řady v kontrolních bodech počítají při čtení čisté funkce z `compute/daily_setups.py`
z uložených polí (výjimka z pravidla „API nepočítá“, ADR-0064 bod 1): řádek obchodu USD ani
R nenese a uložené součty by se přepisovaly při každém vyhodnocení.

Tabulky zakládá engine až se zapnutou úlohou (`GEXLENS_DAILY_SETUPS_ENABLED`). Dokud
neexistují, vrací endpoint `recorded: false` a prázdné řady; nedostupná DB je 503. Vadný
záznam symbolu (řádek bez povinného pole, nekonečná hodnota, řada bez kalendáře) nevezme
druhý symbol ani stav: symbol dostane `error` s textem a prázdné řady.

Pravidla v2 (#2127) jsou výběry z obchodů v1: řádek knihovny nese stav tří podmínek
positioningu, jak ho úloha uložila k signálu, a symbol kartu každého pravidla a srovnání tří
skupin obchodů v1 (vzalo, vynechalo, bez dat). Skupiny dělí `trades_by_state`
z `compute/daily_setup_positioning.py` a součty počítají tytéž funkce jako u karty v1;
pravidla verdikt ani kontrolní body nemají.

Pět čtení symbolu není jeden snímek: uzavře-li úloha den mezi nimi, může jedna odpověď
nést stav o den napřed proti řádkům; další požadavek to srovná.
"""

import datetime as dt
import logging
import math
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict
from typing import Any

from fastapi import APIRouter, HTTPException
from sqlalchemy import inspect
from sqlalchemy.engine import Engine
from sqlalchemy.exc import SQLAlchemyError

from gexlens_engine.compute import daily_setup_positioning as dp
from gexlens_engine.compute import daily_setups as ds
from gexlens_engine.storage.daily_setups_store import (
    DailySetupRepository,
    RollRow,
    SeriesStatusRow,
    TradeRow,
    daily_setups_metadata,
)

logger = logging.getLogger(__name__)

#: Instrumenty bloku: ty, pro které má definice v1 Sharpe z měření (ES a NQ)
SYMBOLS: tuple[str, ...] = tuple(ds.MEASURED_SHARPE)


def _iso(value: dt.datetime | None) -> str | None:
    return None if value is None else value.isoformat()


def _checked(row: TradeRow) -> TradeRow:
    """Řádek s konečnými čísly; NaN nebo nekonečno je vada záznamu, ne hodnota k zobrazení."""
    numbers = (row.ibs, row.atr, row.stop, row.entry, row.cost, row.exit)
    gaps = [boundary.gap for boundary in row.rolls]
    if not all(math.isfinite(value) for value in (*numbers, *gaps) if value is not None):
        raise ValueError(f"Řádek {row.symbol} {row.signal_day} nemá konečná čísla")
    return row


def _trade_of(row: TradeRow) -> ds.Trade:
    """Obchod z řádku záznamu; řádek bez vstupu (čekající, neprovedený) obchod není."""
    if (row.status == "closed") != (row.exit_ts is not None and row.exit is not None):
        raise ValueError(f"Řádek {row.symbol} {row.signal_day} ({row.status}) a výstup nesedí")
    if row.entry_ts is None or row.entry is None or row.cost is None:
        raise ValueError(f"Řádek {row.symbol} {row.signal_day} ({row.status}) nemá vstup")
    if row.reason not in (None, "stop", "rule", "time"):
        raise ValueError(f"Obchod {row.symbol} {row.signal_day} má důvod {row.reason!r}")
    return ds.Trade(
        signal=ds.Signal(row.signal_day, row.ibs, row.atr, row.stop, row.decided_at),
        entry_ts=row.entry_ts,
        entry=row.entry,
        cost=row.cost,
        rolls=row.rolls,
        exit_ts=row.exit_ts,
        exit=row.exit,
        reason=row.reason,
    )


def _is_trade(row: TradeRow) -> bool:
    return row.status in ("open", "closed")


def _positioning_payload(
    row: TradeRow, signals: Mapping[dt.date, dp.Positioning]
) -> dict[str, Any]:
    """Kontext positioningu signálu: závěr dne ve skutečné ceně a stav tří podmínek v2.

    Kontext zapisuje úloha s řádkem signálu (obchod i neprovedený signál); řádek bez něj je
    vada záznamu. Úrovně a závěr jsou ve skutečných cenách kontraktu, ne v upravených cenách
    řádku obchodu.
    """
    context = signals.get(row.signal_day)
    if context is None:
        raise ValueError(f"Řádek {row.symbol} {row.signal_day} nemá kontext positioningu")
    numbers = [context.close]
    for condition in context.conditions.values():
        numbers += [value for value in (condition.values or {}).values() if value is not None]
    if not all(math.isfinite(value) for value in numbers):
        raise ValueError(f"Kontext positioningu {row.symbol} {row.signal_day} nemá konečná čísla")
    return {
        "close": context.close,
        "rules": [
            {
                "variant": rule,
                "definition": dp.DEFINITIONS[rule],
                "state": condition.state,
                # Jen u stavu „bez dat“
                "reason": condition.reason,
                "values": None if condition.values is None else dict(condition.values),
                # Štítek přečteného řádku; u max pain z archivu OI místo něj čas přečtení
                "row_ts": _iso(condition.row_ts),
                "read_at": _iso(condition.read_at),
            }
            for rule, condition in context.conditions.items()
        ],
    }


def _trade_payload(
    row: TradeRow,
    point: float,
    signals: Mapping[dt.date, dp.Positioning],
    *,
    provisional: bool,
) -> dict[str, Any]:
    """Řádek knihovny: uložená pole, USD a R uzavřeného obchodu a stav positioningu signálu."""
    usd: float | None = None
    r_multiple: float | None = None
    _checked(row)
    if row.status == "closed":
        trade = _trade_of(row)
        usd, r_multiple = ds.trade_usd(trade, point), ds.trade_r(trade, point)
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
        "rolls": [{"ts": _iso(boundary.ts), "gap": boundary.gap} for boundary in row.rolls],
        "usd": usd,
        "r": r_multiple,
        # Náhled neuzavřeného dne: řádek se do uzavření dne může změnit a do karty nevstupuje
        "provisional": provisional,
        # Zapsaný při uzavření dne signálu; náhled ho nemění
        "positioning": _positioning_payload(row, signals),
    }


def _series_payload(
    symbol: str,
    key: tuple[str, int],
    rows: Sequence[TradeRow],
    days: Sequence[dt.date],
    bars: Sequence[ds.DailyBar],
) -> dict[str, Any]:
    """Karta jedné řady (varianta × verze definice × instrument) ze záznamu uzavřených dnů."""
    if key != (ds.VARIANT, ds.DEFINITION_VERSION):
        # Jiná varianta nebo verze definice je nová řada od svého začátku (ADR-0064 bod 7):
        # kalendář, kontrolní body ani Sharpe z měření v1 pro ni neplatí
        raise ValueError(f"Řada {key[0]} verze {key[1]} nemá v bloku kalendář ani meze verdiktu")
    point = ds.point_value(symbol)
    trades = [_trade_of(row) for row in rows if _is_trade(row)]
    unfilled = sum(1 for row in rows if row.status == "unfilled")
    values = ds.daily_values(days, bars, trades, point)
    card = ds.card_metrics(trades, unfilled, values, point)
    hold = ds.hold_values(days, bars, point)
    measured = ds.MEASURED_SHARPE[symbol]
    return {
        "variant": key[0],
        "definition": key[1],
        "card": asdict(card),
        "open_trades": sum(1 for row in rows if row.status == "open"),
        "pending_signals": sum(1 for row in rows if row.status == "pending"),
        # Hodnota řady na konci posledního uzavřeného dne, i s otevřeným obchodem oceněným závěrem
        "value_usd": values[-1] if values else None,
        "hold_usd": hold[-1] if hold else None,
        "measured_sharpe": measured,
        "checkpoints": [
            {
                "day": result.checkpoint.day.isoformat(),
                "sessions": result.checkpoint.sessions,
                "verdict": result.checkpoint.verdict,
                "state": result.state,
            }
            for result in ds.checkpoint_results(days, values, measured)
        ],
    }


def _group_payload(trades: Sequence[ds.Trade], point: float) -> dict[str, Any]:
    """Skupina srovnání: počet, ΣR a průměr R jejích uzavřených obchodů, součty z karty v1."""
    sums = ds.card_metrics(trades, 0, [], point)
    return {"trades": sums.trades, "sum_r": sums.sum_r, "mean_r": sums.mean_r}


def _rules_payload(
    symbol: str,
    rows: Sequence[TradeRow],
    signals: Mapping[dt.date, dp.Positioning],
    days: Sequence[dt.date],
    bars: Sequence[ds.DailyBar],
) -> list[dict[str, Any]]:
    """Karty tří pravidel v2 a srovnání skupin, z řádků řady v1 uzavřených dnů.

    Pravidlo je výběr z obchodů v1 (ADR-0064 bod 2): jeho karta jsou metriky karty v1 nad
    obchody, které vzalo, a jeho denní řada nese jen jejich hodnotu, ostatní dny 0 $.
    Srovnání dělí uzavřené obchody v1 podle stavu podmínky u signálu; otevřený obchod výsledek
    nemá a do skupiny přibude po uzavření. Neprovedený a čekající signál obchod není: není
    v kartě ani ve skupině. Karta je popis bez verdiktu a kontrolních bodů; měřítko držení má
    stejné jako karta v1 (stejné období a bary).
    """
    point = ds.point_value(symbol)
    trades = [_trade_of(row) for row in rows if _is_trade(row)]
    hold = ds.hold_values(days, bars, point)
    payload: list[dict[str, Any]] = []
    for rule in dp.RULES:
        groups = dp.trades_by_state(trades, signals, rule)
        taken = groups["holds"]
        values = ds.daily_values(days, bars, taken, point)
        card = asdict(ds.card_metrics(taken, 0, values, point))
        # Neprovedený signál není obchod žádného pravidla: jeho počet nese jen karta v1
        del card["unfilled"]
        payload.append(
            {
                "variant": rule,
                "definition": dp.DEFINITIONS[rule],
                "card": card,
                "open_trades": sum(1 for trade in taken if trade.exit is None),
                # Hodnota řady pravidla na konci posledního uzavřeného dne
                "value_usd": values[-1] if values else None,
                "hold_usd": hold[-1] if hold else None,
                # Stav podmínky → skupina: holds = vzalo, fails = vynechalo, no_data = bez dat
                "comparison": {
                    state: _group_payload(group, point) for state, group in groups.items()
                },
            }
        )
    return payload


def _roll_payload(row: RollRow) -> dict[str, Any]:
    return {
        "old_contract": row.old_contract,
        "new_contract": row.new_contract,
        "detected_at": _iso(row.detected_at),
        "boundary_ts": _iso(row.boundary_ts),
        "gap": row.gap,
        "excluded_minutes": len(row.excluded),
        "verified_through": None
        if row.verified_through is None
        else row.verified_through.isoformat(),
        # None u přepnutí = ověřování běží, hranice a mezera jsou prozatímní
        "verified_at": _iso(row.verified_at),
        "halt_reason": row.halt_reason,
    }


def _status_payload(status: SeriesStatusRow | None) -> dict[str, Any] | None:
    if status is None:
        return None
    return {
        "status": status.status,
        "reason": status.reason,
        "detail": status.detail,
        "evaluated_to": _iso(status.evaluated_to),
        "updated_at": _iso(status.updated_at),
    }


def _empty_symbol(symbol: str) -> dict[str, Any]:
    return {
        "symbol": symbol,
        "micro": ds.micro_symbol(symbol),
        "point_usd": ds.point_value(symbol),
        "error": None,
        "status": None,
        "closed_day": None,
        "days": 0,
        "incomplete_days": [],
        "missing_days": [],
        "rolls": [],
        "series": [],
        "rules": [],
        "trades": [],
    }


def symbol_block(repository: DailySetupRepository, symbol: str) -> dict[str, Any]:
    """Blok instrumentu: stav symbolu, výhrady k datům, karta v1, karty pravidel a knihovna."""
    block = _empty_symbol(symbol)
    try:
        status = repository.status(symbol)
    except (ValueError, KeyError, TypeError) as error:
        # Vadný náhled ve stavu symbolu: bez něj není co ukázat
        logger.exception("Denní setupy %s: stav symbolu nejde přečíst", symbol)
        return {**block, "error": f"{type(error).__name__}: {error}"}
    block["status"] = _status_payload(status)
    try:
        return {**block, **_record_block(repository, symbol, status)}
    except (ValueError, ArithmeticError, KeyError, TypeError) as error:
        logger.exception("Denní setupy %s: záznam nejde vyhodnotit", symbol)
        return {**block, "error": f"{type(error).__name__}: {error}"}


def _record_block(
    repository: DailySetupRepository, symbol: str, status: SeriesStatusRow | None
) -> dict[str, Any]:
    """Výhrady k datům, přepnutí kontraktu, karty řad a pravidel a knihovna ze záznamu."""
    bar_rows = repository.list_bars(symbol)
    rows = repository.list_trades(symbol)
    signals = repository.positioning(symbol)
    rolls = repository.rolls(symbol)
    point = ds.point_value(symbol)

    # Řádek baru má každý uzavřený den, i den bez baru (ceny NULL)
    closed_day: dt.date | None = bar_rows[-1]["day"] if bar_rows else None
    days = (
        ds.trading_days(ds.MEASUREMENT_START, closed_day)
        if closed_day is not None and closed_day >= ds.MEASUREMENT_START
        else []
    )
    bars = [
        ds.DailyBar(
            day=row["day"],
            open=float(row["open"]),
            high=float(row["high"]),
            low=float(row["low"]),
            close=float(row["close"]),
            gap_sum=float(row["gap_sum"]),
            minutes=int(row["minutes"]),
            excluded=int(row["excluded"]),
            first_ts=row["first_ts"],
            close_ts=row["close_ts"],
            incomplete=bool(row["incomplete"]),
        )
        for row in bar_rows
        if row["close"] is not None
    ]

    v1 = (ds.VARIANT, ds.DEFINITION_VERSION)
    by_series: dict[tuple[str, int], list[TradeRow]] = {v1: []}
    for row in rows:
        by_series.setdefault((row.variant, row.definition), []).append(row)
    # Řady napřed: řádek jiné varianty nebo verze definice je vada, kterou má říct řada
    series = [
        _series_payload(symbol, key, series_rows, days, bars)
        for key, series_rows in sorted(by_series.items())
    ]
    rules = _rules_payload(symbol, by_series[v1], signals, days, bars)

    preview = status.preview if status is not None else None
    preview_key = (
        None if preview is None else (preview.variant, preview.definition, preview.signal_day)
    )
    library = [
        _trade_payload(row, point, signals, provisional=False)
        for row in rows
        if (row.variant, row.definition, row.signal_day) != preview_key
    ]
    if preview is not None:
        library.append(_trade_payload(preview, point, signals, provisional=True))
    library.sort(key=lambda item: (item["signal_day"], item["variant"]), reverse=True)

    return {
        "closed_day": None if closed_day is None else closed_day.isoformat(),
        # Počet dnů denní řady (od začátku měření do posledního uzavřeného dne)
        "days": len(days),
        # Výhrady k datům: bar s příznakem a den bez baru, včetně historie ATR před začátkem
        "incomplete_days": [
            {"day": bar.day.isoformat(), "minutes": bar.minutes, "excluded": bar.excluded}
            for bar in bars
            if bar.incomplete
        ],
        "missing_days": [row["day"].isoformat() for row in bar_rows if row["close"] is None],
        "rolls": [_roll_payload(row) for row in rolls],
        "series": series,
        # Tři pravidla v2 (výběry z obchodů v1): karta bez verdiktu a srovnání skupin
        "rules": rules,
        "trades": library,
    }


def build_daily_setup_router(engine: Callable[[], Engine]) -> APIRouter:
    """`engine` vrací sdílený DB engine API (lazy)."""
    router = APIRouter()

    @router.get("/daily-setups")
    def daily_setups() -> dict[str, Any]:
        """Denní setup „Slabý závěr“: obchody, karty a stav symbolu pro ES a NQ (ADR-0064).

        `recorded: false` = tabulky záznamu na tomto stroji nejsou (úloha enginu ještě
        neběžela); řady jsou pak prázdné. Součty jsou za 1 mikro po nákladech a do
        `GET /setups/summary` nevstupují. `series` je řada v1, `rules` karty tří pravidel v2
        se srovnáním vzalo × vynechalo × bez dat; součty v2 se do řady v1 nepočítají.
        """
        try:
            db = engine()
            present = set(inspect(db).get_table_names())
            recorded = all(table in present for table in daily_setups_metadata.tables)
            if recorded:
                repository = DailySetupRepository(db)
                symbols = [symbol_block(repository, symbol) for symbol in SYMBOLS]
            else:
                symbols = [_empty_symbol(symbol) for symbol in SYMBOLS]
        except SQLAlchemyError as error:
            logger.warning("Denní setupy: DB nedostupná (%s)", error)
            raise HTTPException(503, "Databáze denních setupů je nedostupná") from error
        return {
            "recorded": recorded,
            "measurement_start": ds.MEASUREMENT_START.isoformat(),
            "symbols": symbols,
        }

    return router
