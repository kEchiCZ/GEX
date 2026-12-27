"""Dostupnost a stáří vstupů tří pravidel v2 denního setupu „Slabý závěr“ (#2058, #2039). Jen čte.

Podklad pro otevřené detaily definice v2 (`docs/research/2039-denni-setup-slaby-zaver-v2.md`).
Pro každý obchodní den D měří ke konci obchodování (17:00 ET, zkrácená seance 13:15 ET):

- řádek `levels` řetězu dalšího obchodního dne (platnost a stáří, jako audit #2046);
- max pain téhož řetězu v logu `features` (platnost a stáří);
- archiv OI (`oi_eod`, klíč dne D): jestli řetěz má a kdy byl klíč naposledy zapsán;
- put wall řetězu dne D ve dvou zvažovaných minutách čtení: před US openem dne D a ke konci
  obchodování předchozího obchodního dne.

**Žádný obchod a žádný výnos.** Stav podmínky (závěr nad put wall dne) a stav „slabý závěr“ se
počítají jen do 25. 11. 2026 a jen k počtu, stejně jako v auditu #2046. Čtení řádků, platnost
a kalendář bere ze skriptu auditu `scripts/audit_positioning_v2_2046.py`.

    uv run python scripts/measure_v2_inputs_2058.py --to 2026-12-24 --oi-times oi_times.txt

Export časů zápisu archivu OI (jen čtení, `scripts/prod.py`; bez něj se archiv vynechá):

    python scripts/prod.py psql "select symbol, expiry, date, count(*) as n,
      to_char(max(captured_ts) at time zone 'UTC','YYYY-MM-DD HH24:MI:SS') as ibkr_ts,
      to_char(max(tasty_captured_ts) at time zone 'UTC','YYYY-MM-DD HH24:MI:SS') as tasty_ts,
      sum(oi) as oi from oi_eod where symbol in ('ES','NQ')
      and date between '2026-07-20' and '2026-12-24'
      and to_date(expiry,'YYYYMMDD') > date and to_date(expiry,'YYYYMMDD') <= date + 6
      group by 1,2,3 order by 1,3,2" > oi_times.txt
"""

from __future__ import annotations

import argparse
import collections
import datetime as dt
import sys
from pathlib import Path

import audit_positioning_v2_2046 as audit
import pandas as pd

LOG_FROM = dt.date(2026, 10, 7)  # od tohoto dne je řetěz dalšího dne po settle aktivní (#1331)
DECISION_AFTER_END = dt.timedelta(minutes=15)
ENTRY_AFTER_END = dt.timedelta(minutes=60)  # běžný den: konec 17:00 ET, vstupní minuta 18:00 ET
OiTimes = dict[tuple[str, str, dt.date], dt.datetime | None]
Reasons = dict[str, list[dt.date]]

WRITE_UNKNOWN = "čas zápisu neznámý"
WRITE_BEFORE_END = "poslední zápis do konce obchodování"
WRITE_BEFORE_DECISION = "poslední zápis mezi koncem a rozhodnutím"
WRITE_BEFORE_ENTRY = "poslední zápis po rozhodnutí, do hodiny po konci"
WRITE_AFTER_ENTRY = "poslední zápis později než hodinu po konci"


def read_oi_times(path: Path) -> OiTimes:
    """Výstup `prod.py psql`: (symbol, expirace, den) → poslední zápis klíče (IBKR i tasty)."""
    out: OiTimes = {}
    with path.open(encoding="utf-8", errors="replace") as handle:
        for line in handle:
            parts = [part.strip() for part in line.split("|")]
            if len(parts) != 7 or len(parts[1]) != 8 or not parts[1].isdigit():
                continue
            stamps = [
                dt.datetime.strptime(value, "%Y-%m-%d %H:%M:%S").replace(tzinfo=dt.UTC)
                for value in (parts[4], parts[5])
                if value
            ]
            key = (parts[0], parts[1], dt.date.fromisoformat(parts[2]))
            out[key] = max(stamps) if stamps else None
    if not out:
        raise SystemExit(f"{path}: žádný řádek archivu OI (čekám výstup prod.py psql)")
    return out


def write_class(last: dt.datetime | None, end: dt.datetime) -> str:
    """Kam padl poslední zápis klíče archivu proti konci obchodování dne."""
    if last is None:
        return WRITE_UNKNOWN
    if last <= end:
        return WRITE_BEFORE_END
    if last <= end + DECISION_AFTER_END:
        return WRITE_BEFORE_DECISION
    if last <= end + ENTRY_AFTER_END:
        return WRITE_BEFORE_ENTRY
    return WRITE_AFTER_ENTRY


def log_max_pain_state(
    derived: Path, symbol: str, utc_day: str, expiry: str, last_ts: dt.datetime
) -> tuple[str, float | None]:
    """Max pain řetězu `expiry` v logu features k `last_ts`: (důvod, stáří); "" = platný řádek."""
    feats = audit._read(derived / symbol / "features" / f"{utc_day}.parquet", "ts")
    if feats is None:
        return "bez partice logu", None
    mine = feats[(feats["expiry"] == expiry) & (feats["ts"] <= last_ts)]
    if mine.empty:
        return "žádný řádek řetězu před koncem", None
    age = (last_ts - mine.iloc[-1]["ts"]).total_seconds() / 60
    if age > audit.STALE_MIN:
        return "řádek starší než 15 minut", age
    if pd.isna(mine.iloc[-1]["max_pain"]):
        return "řádek bez max pain", age
    return "", age


def previous_trading_session(day: dt.date) -> dt.date:
    prev = day - dt.timedelta(days=1)
    while not audit.is_trading_session(prev):
        prev -= dt.timedelta(days=1)
    return prev


def day_put_wall_previous_end(derived: Path, symbol: str, day: dt.date) -> tuple[float | None, str]:
    """Put wall řetězu dne `day` ke konci obchodování předchozího obchodního dne."""
    at = audit.decision_ts(previous_trading_session(day), "konec")
    utc_day = at.astimezone(dt.UTC).date().isoformat()
    path = derived / symbol / day.strftime("%Y%m%d") / "levels" / f"{utc_day}.parquet"
    row, _age, reason = audit.last_valid_row(audit._read(path, "ts_min"), at - audit.MINUTE)
    if row is None:
        return None, reason
    wall = audit._num(row["put_wall"])
    return (wall, "") if wall is not None else (None, "řádek bez put wall")


def wall_vote(close: float | None, wall: float | None) -> str:
    """Stav podmínky „závěr nad put wall dne“ (ostrá nerovnost), jen k počtu."""
    if close is None or wall is None:
        return "bez dat"
    return "nechá" if close > wall else "vynechá"


def _ages(values: list[float]) -> str:
    if not values:
        return "—"
    series = pd.Series(values)
    return (
        f"medián {series.median():.0f}, 90. percentil {series.quantile(0.9):.0f},"
        f" nejvíc {series.max():.0f}"
    )


def _show(title: str, reasons: Reasons) -> None:
    total = sum(len(days) for days in reasons.values())
    print(f"  {title}: platný {len(reasons.get('', []))} z {total}")
    for reason, days in sorted(reasons.items()):
        if reason:
            listed = ", ".join(day.strftime("%d.%m.") for day in days)
            print(f"    chybí — {reason}: {len(days)}× ({listed})")


def measure(
    derived: Path, symbol: str, first: dt.date, last: dt.date, oi_times: OiTimes | None
) -> None:
    levels: Reasons = collections.defaultdict(list)
    log: Reasons = collections.defaultdict(list)
    wall_open: Reasons = collections.defaultdict(list)
    wall_prev: Reasons = collections.defaultdict(list)
    level_ages: list[float] = []
    log_ages: list[float] = []
    archive_missing: list[dt.date] = []
    archive_writes: collections.Counter[str] = collections.Counter()
    archive_after_end: list[float] = []  # minuty od konce obchodování k poslednímu zápisu
    weak: collections.Counter[str] = collections.Counter()
    equal: collections.Counter[str] = collections.Counter()
    days = audit.trading_sessions(first, last)
    for day in days:
        end = audit.decision_ts(day, "konec")
        last_ts = end - audit.MINUTE
        expiry = audit.next_trading_session(day).strftime("%Y%m%d")
        utc_day = end.astimezone(dt.UTC).date().isoformat()
        snap = audit.snapshot(derived, symbol, day, "konec")
        levels[snap.reason].append(day)
        if snap.reason == "" and snap.age_min is not None:
            level_ages.append(snap.age_min)
        log_reason, log_age = log_max_pain_state(derived, symbol, utc_day, expiry, last_ts)
        if day >= LOG_FROM:
            log[log_reason].append(day)
            if log_reason == "" and log_age is not None:
                log_ages.append(log_age)
        in_archive = oi_times is not None and (symbol, expiry, day) in oi_times
        if oi_times is not None:
            if in_archive:
                written = oi_times[(symbol, expiry, day)]
                archive_writes[write_class(written, end)] += 1
                if written is not None:
                    archive_after_end.append((written - end).total_seconds() / 60)
            else:
                archive_missing.append(day)
        at_open, open_reason, _gap = audit.day_put_wall(derived, symbol, day)
        at_prev, prev_reason = day_put_wall_previous_end(derived, symbol, day)
        wall_open[open_reason].append(day)
        wall_prev[prev_reason].append(day)
        if at_open is not None and at_prev is not None:
            equal["dnů s oběma úrovněmi"] += 1
            equal["úroveň je v obou minutách stejná"] += at_open == at_prev
        if day > audit.MEASURED_END:
            continue  # stav podmínky ani slabý závěr se po 25. 11. 2026 nepočítá
        close, is_weak = audit.daily_bar(derived, symbol, day)
        if close is not None:
            equal["dnů do 25. 11. se závěrem"] += 1
            equal["závěr = put wall dne (před US openem)"] += close == at_open
            equal["závěr = put wall dne (konec předchozího dne)"] += close == at_prev
        if not is_weak:
            continue
        weak["slabých závěrů"] += 1
        weak["levels řetězu dalšího dne platný"] += snap.reason == ""
        weak[f"slabých závěrů od {LOG_FROM}"] += day >= LOG_FROM
        weak[f"max pain v logu platný (od {LOG_FROM})"] += log_reason == "" and day >= LOG_FROM
        weak["max pain v logu platný (všechny dny)"] += log_reason == ""
        weak["archiv OI má řetěz dalšího dne"] += in_archive
        weak[f"put wall před US openem: {wall_vote(close, at_open)}"] += 1
        weak[f"put wall z konce předchozího dne: {wall_vote(close, at_prev)}"] += 1

    print(f"\n== {symbol}: obchodních dnů {len(days)}")
    _show("levels řetězu dalšího dne ke konci obchodování", levels)
    print(f"    stáří platného řádku (min): {_ages(level_ages)}")
    _show(f"max pain řetězu dalšího dne v logu features (dny od {LOG_FROM})", log)
    print(f"    stáří platného řádku (min): {_ages(log_ages)}")
    if oi_times is not None:
        listed = ", ".join(day.strftime("%d.%m.") for day in archive_missing)
        have = len(days) - len(archive_missing)
        print(
            f"  archiv OI, řetěz dalšího dne pod klíčem dne D: má {have} z {len(days)};"
            f" chybí {listed or '—'}"
        )
        for name, count in archive_writes.most_common():
            print(f"    {name}: {count}")
        if archive_after_end:
            print(f"    nejpozdější zápis {max(archive_after_end):.0f} minut po konci obchodování")
    _show("put wall řetězu dne před US openem", wall_open)
    _show("put wall řetězu dne ke konci obchodování předchozího dne", wall_prev)
    for name, count in equal.items():
        print(f"    {name}: {count}")
    print(f"  slabé závěry (IBS < 0,2) do {audit.MEASURED_END}, jen k počtu:")
    for name, count in weak.items():
        print(f"    {name}: {count}")


def main() -> None:
    p = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    p.add_argument("--derived-dir", type=Path, default=Path("data/derived"))
    p.add_argument("--from", dest="start", type=dt.date.fromisoformat, default=audit.FIRST_SESSION)
    p.add_argument("--to", type=dt.date.fromisoformat, default=None, help="poslední den včetně")
    p.add_argument("--symbols", nargs="+", default=["ES", "NQ"])
    p.add_argument("--oi-times", type=Path, default=None, help="výstup prod.py psql nad oi_eod")
    a = p.parse_args()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")  # přesměrovaný výstup na Windows neumí „≤“
    last = a.to or audit.last_finished_session(dt.datetime.now(dt.UTC))
    oi_times = read_oi_times(a.oi_times) if a.oi_times else None
    print(
        f"Vstupy pravidel v2 ke konci obchodování, obchodní dny {a.start} až {last}; žádný obchod"
        f" ani výnos, stav podmínky jen do {audit.MEASURED_END}"
    )
    for symbol in a.symbols:
        measure(a.derived_dir, symbol, a.start, last, oi_times)


if __name__ == "__main__":
    main()
