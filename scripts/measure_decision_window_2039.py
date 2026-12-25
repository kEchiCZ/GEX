"""Běžel engine mezi časem rozhodnutí o dni a vstupní minutou dalšího baru? (#2039, #2094)

Podklad k ADR-0064 bodu 6: vstup denního setupu platí, když úloha den signálu uzavřela před
vstupní minutou. Skript měří, jak často by ta podmínka selhala a jak často engine vstupní minutu
nezměřil živě. Čte jen:

- časové značky řádků uložených logů enginu (`data/logs/engine-*.log`),
- sloupce `ts_min` a `source` vstupní minuty v `data/derived/{symbol}/bars`.

Ceny, signály ani stav pravidla nečte.

Okno dne D je `[bar_end(předchozí obchodní den) + 15 min, first_scheduled_minute(D))`: od času
rozhodnutí o předchozím dni do vstupní minuty baru dne D. Minuta okna má jeden ze tří stavů:

- `log`: engine v ní zapsal aspoň jeden řádek logu;
- `ticho`: leží v rozsahu některého uloženého souboru, řádek v ní ale není;
- `bez logu`: neleží v rozsahu žádného uloženého souboru (běh enginu z ní doložit nejde).

    PYTHONPATH=engine/src python scripts/measure_decision_window_2039.py data/logs data/derived \\
        --first 2026-11-11 --last 2026-12-23
"""

import argparse
import datetime as dt
import re
from dataclasses import dataclass
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq

from gexlens_engine.compute.daily_setups import bar_end, first_scheduled_minute, trading_days
from gexlens_engine.compute.settle import previous_trading_session
from gexlens_engine.storage.parquet_store import BARS_SCHEMA

STAMP = re.compile(rb"^(\d{4}-\d{2}-\d{2})[ T](\d{2}:\d{2})")
MINUTE = dt.timedelta(minutes=1)
#: Rezerva mezi koncem obchodování a rozhodnutím (definice v1, oddíl Data)
DECISION_DELAY = 15 * MINUTE
#: Původ minuty změřené živě; `ibkr_hist` a `tasty_candle` jsou doplněné zpětně (#1055)
LIVE = {None, "ibkr", "tasty_trades"}
#: Z partice barů se čtou jen tyto dva sloupce; partice bez `source` ho dostane prázdný
SOURCE_SCHEMA = pa.schema([BARS_SCHEMA.field("ts_min"), BARS_SCHEMA.field("source")])


@dataclass(frozen=True)
class Window:
    day: dt.date
    decision: dt.datetime
    entry: dt.datetime
    #: Minuty okna podle stavu
    logged: int
    silent: int
    unknown: int
    #: První minuta okna s řádkem logu
    first_logged: dt.datetime | None
    #: Leží celé okno v rozsahu jednoho uloženého souboru?
    one_file: bool
    #: Původ vstupní minuty po symbolech; "CHYBI" = minuta uložená není
    sources: dict[str, str | None]

    @property
    def total(self) -> int:
        return self.logged + self.silent + self.unknown


def _key(ts: dt.datetime) -> str:
    return ts.astimezone(dt.UTC).strftime("%Y-%m-%d %H:%M")


def read_logs(logs: Path) -> tuple[set[str], list[tuple[str, str, str]]]:
    """Minuty s řádkem logu a rozsah (první, poslední minuta, jméno) každého souboru."""
    minutes: set[str] = set()
    spans: list[tuple[str, str, str]] = []
    for path in sorted(logs.glob("engine-*.log")):
        first = last = None
        with path.open("rb") as handle:
            for line in handle:
                hit = STAMP.match(line)
                if hit is None:
                    continue
                key = (hit.group(1) + b" " + hit.group(2)).decode()
                minutes.add(key)
                first = first or key
                last = key
        if first and last:
            spans.append((first, last, path.name))
    return minutes, sorted(spans)


def minute_source(derived: Path, symbol: str, ts: dt.datetime) -> str | None:
    """Sloupec `source` minuty `ts` z partice jejího UTC dne; "CHYBI", když uložená není."""
    path = derived / symbol / "bars" / f"{ts.astimezone(dt.UTC).date().isoformat()}.parquet"
    if not path.exists():
        return "CHYBI"
    table = pq.read_table(path, schema=SOURCE_SCHEMA)
    for stored, source in zip(
        table.column("ts_min").to_pylist(), table.column("source").to_pylist(), strict=True
    ):
        if stored is None:
            continue
        aware = stored.replace(tzinfo=dt.UTC) if stored.tzinfo is None else stored
        if aware == ts:
            return source
    return "CHYBI"


def measure(
    days: list[dt.date],
    minutes: set[str],
    spans: list[tuple[str, str, str]],
    derived: Path,
    symbols: list[str],
) -> list[Window]:
    windows = []
    for day in days:
        entry = first_scheduled_minute(day)
        decision = bar_end(previous_trading_session(day)) + DECISION_DELAY
        logged = silent = unknown = 0
        first_logged = None
        ts = decision
        while ts < entry:
            key = _key(ts)
            if key in minutes:
                logged += 1
                first_logged = first_logged or ts
            elif any(first <= key <= last for first, last, _ in spans):
                silent += 1
            else:
                unknown += 1
            ts += MINUTE
        one_file = any(first <= _key(decision) and _key(entry) <= last for first, last, _ in spans)
        sources = {symbol: minute_source(derived, symbol, entry) for symbol in symbols}
        windows.append(
            Window(day, decision, entry, logged, silent, unknown, first_logged, one_file, sources)
        )
    return windows


def report(windows: list[Window], symbols: list[str]) -> None:
    whole = [w for w in windows if w.one_file]
    alive = [w for w in whole if w.logged > 0]
    print(f"obchodních dnů v období: {len(windows)}")
    print(f"okno celé v rozsahu jednoho uloženého souboru logu: {len(whole)}")
    print(f"  z toho engine v okně zapsal aspoň jeden řádek: {len(alive)}")
    print(f"  z toho engine v okně nezapsal nic: {len(whole) - len(alive)}")
    for symbol in symbols:
        live = [w for w in alive if w.sources[symbol] in LIVE]
        print(f"  {symbol}: vstupní minuta změřená živě {len(live)} z {len(alive)}")
    print("okna s běžícím enginem, kde vstupní minuta živě změřená nebyla nebo řádky chybějí:")
    for w in alive:
        if any(w.sources[symbol] not in LIVE for symbol in symbols) or w.logged < w.total:
            print(
                f"  {w.day} rozhodnutí {_key(w.decision)} vstup {_key(w.entry)}"
                f" | minut s logem {w.logged} z {w.total} | vstupní minuta {w.sources}"
            )
    rest = [w for w in windows if not w.one_file]
    print(f"okna, která v rozsahu jednoho souboru neleží: {len(rest)}")
    for w in rest:
        first = _key(w.first_logged) if w.first_logged else "—"
        print(
            f"  {w.day} rozhodnutí {_key(w.decision)} vstup {_key(w.entry)}"
            f" | log {w.logged}, ticho {w.silent}, bez logu {w.unknown} z {w.total}"
            f" | první řádek v okně {first} | vstupní minuta {w.sources}"
        )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("logs", type=Path, help="složka s uloženými logy enginu")
    parser.add_argument("derived", type=Path, help="složka `derived` s particemi barů")
    parser.add_argument("--first", type=dt.date.fromisoformat, required=True)
    parser.add_argument("--last", type=dt.date.fromisoformat, required=True)
    parser.add_argument("--symbols", nargs="+", default=["ES", "NQ"])
    parser.add_argument("--spans", action="store_true", help="vypsat rozsah každého souboru logu")
    args = parser.parse_args()

    minutes, spans = read_logs(args.logs)
    if args.spans:
        print("rozsah uložených logů (UTC):")
        for first, last, name in spans:
            print(f"  {first} -> {last} {name}")
    days = trading_days(args.first, args.last)
    report(measure(days, minutes, spans, args.derived, args.symbols), args.symbols)


if __name__ == "__main__":
    main()
