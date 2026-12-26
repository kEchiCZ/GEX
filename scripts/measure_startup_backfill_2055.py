"""Jak dlouho po startu enginu trvá startovní doplnění barů? (#2055, ADR-0064 bod 9)

Podklad k rozhodnutí z 26. 12. 2026: úloha denního setupu po startu enginu počká s uzavřením
dne, až startovní doplnění barů symbolu skončí. Skript čte jen časové značky a čtyři druhy
řádků uložených logů enginu (`data/logs/engine-*.log`); ceny ani bary nečte.

- **Start procesu** je řádek, který `install_stack_dump` loguje jednou po startu (`USR1`).
  První řádek souboru startem být nemusí: uložený výpis Dockeru může začínat uprostřed běhu
  a jeden soubor nese i víc startů téhož kontejneru.
- **Konec doplnění** je první řádek „Backfill ES: N dní…“ (a totéž pro NQ) po startu.
- Řádky se hledají v bajtech a jen podle částí bez diakritiky: uložené logy nemají jedno
  kódování.

    python scripts/measure_startup_backfill_2055.py data/logs
"""

import argparse
import datetime as dt
import re
from dataclasses import dataclass, field
from pathlib import Path
from zoneinfo import ZoneInfo

CME_TZ = ZoneInfo("America/Chicago")
STAMP = re.compile(rb"^(\d{4}-\d{2}-\d{2})[ T](\d{2}:\d{2}:\d{2})")
START = re.compile(rb"diagnostics .*USR1")
DONE = re.compile(rb"Backfill (ES|NQ): \d+ dn")
FAILED = re.compile(rb"Backfill bar\S* (ES|NQ) selhal")
WITHOUT_IBKR = re.compile(rb"IBKR se za .* nep")
#: Dva soubory téhož kontejneru nesou týž start; značka se liší nejvýš o zaokrouhlení
SAME_START = dt.timedelta(seconds=1)
#: Soubor začíná startem procesu, když řádek startu přijde do pěti sekund od prvního řádku
#: (před ním bývá jen varování interpretu a první řádky logování)
HEAD = dt.timedelta(seconds=5)


@dataclass
class Start:
    """Jeden start procesu enginu a konec jeho startovního doplnění barů po symbolech."""

    ts: dt.datetime
    file: str
    done: dict[str, dt.datetime] = field(default_factory=dict)
    failed: set[str] = field(default_factory=set)
    without_ibkr: bool = False

    def seconds(self, symbol: str) -> int | None:
        """Sekundy od startu po konec doplnění symbolu; None = v logu konec není."""
        end = self.done.get(symbol)
        return None if end is None else int((end - self.ts).total_seconds())


def read_starts(paths: list[Path]) -> tuple[list[Start], list[tuple[str, dt.datetime]]]:
    """Starty procesu ze souborů (bez opakování) a soubory, které startem nezačínají."""
    starts: list[Start] = []
    mid_run: list[tuple[str, dt.datetime]] = []
    for path in sorted(paths):
        current: Start | None = None
        first: dt.datetime | None = None
        first_start: dt.datetime | None = None
        with path.open("rb") as handle:
            for line in handle:
                stamp = STAMP.match(line)
                if stamp is None:
                    continue
                ts = dt.datetime.fromisoformat(
                    f"{stamp.group(1).decode()}T{stamp.group(2).decode()}+00:00"
                )
                if START.search(line):
                    first_start = first_start or ts
                    known = next((s for s in starts if abs(s.ts - ts) <= SAME_START), None)
                    current = known or Start(ts, path.name)
                    if known is None:
                        starts.append(current)
                first = first or ts
                if current is None:
                    continue
                done = DONE.search(line)
                if done is not None:
                    current.done.setdefault(done.group(1).decode(), ts)
                failed = FAILED.search(line)
                if failed is not None:
                    current.failed.add(failed.group(1).decode())
                if WITHOUT_IBKR.search(line):
                    current.without_ibkr = True
        if first is not None and (first_start is None or first_start - first > HEAD):
            mid_run.append((path.name, first))
    return sorted(starts, key=lambda start: start.ts), mid_run


def in_globex_pause(ts: dt.datetime) -> bool:
    """Leží čas v denní pauze Globexu (16:00–17:00 CT)? Bez importu enginu, jen pro popisek."""
    return ts.astimezone(CME_TZ).hour == 16


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("logs", type=Path, help="adresář s uloženými logy enginu")
    args = parser.parse_args()
    starts, mid_run = read_starts(list(args.logs.glob("engine-*.log")))
    print(f"startů procesu: {len(starts)}")
    for start in starts:
        cells = [f"{symbol} {start.seconds(symbol)} s" for symbol in ("ES", "NQ")]
        notes = [
            "pauza Globexu" if in_globex_pause(start.ts) else "",
            f"selhalo {','.join(sorted(start.failed))}" if start.failed else "",
            "start bez IBKR" if start.without_ibkr else "",
        ]
        print(f"{start.ts:%Y-%m-%d %H:%M:%S}  {'  '.join(cells)}  {' '.join(filter(None, notes))}")
    for symbol in ("ES", "NQ"):
        seconds = [s for start in starts if (s := start.seconds(symbol)) is not None]
        missing = len(starts) - len(seconds)
        span = f"{min(seconds)} až {max(seconds)} s" if seconds else "—"
        print(
            f"{symbol}: doplnění skončilo v {len(seconds)} startech ({span}), bez konce {missing}"
        )
    pause = [start for start in starts if in_globex_pause(start.ts)]
    print(f"startů v pauze Globexu: {len(pause)}")
    print(f"startů bez IBKR: {sum(start.without_ibkr for start in starts)}")
    print(f"startů se selháním doplnění: {sum(bool(start.failed) for start in starts)}")
    for name, first in mid_run:
        print(f"soubor nezačíná startem procesu: {name} (první řádek {first:%Y-%m-%d %H:%M:%S})")


if __name__ == "__main__":
    main()
