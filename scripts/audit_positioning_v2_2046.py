"""Audit dat positioningu k okamžiku rozhodnutí denního setupu (#2046, #2039). Jen čte.

Pro každý obchodní den D zjistí, co je o opčním řetězu DALŠÍHO obchodního dne známo ve chvíli, kdy
denní setup „Slabý závěr“ rozhoduje: řádek `levels` (flip, put wall, total GEX) a jeho stáří, max
pain ze dvou zdrojů (log `features`, archiv OI) a put wall řetězu téhož dne, jak byla známá při
US openu. Počítá pokrytí po měsících, četnost podmínek kandidátů pravidla v2 přes všechny seance,
jejich vzájemnou shodu a kolik slabých závěrů by která podmínka nechala.

**Žádný obchod a žádný výnos.** Stav „slabý závěr“ (IBS < 0,2) se počítá jen do 25. 11. 2026, tedy
na datech, na kterých se pravidlo v1 už měřilo (#2029); slouží jen k počtu, nic se z něj neoceňuje.

    uv run python scripts/audit_positioning_v2_2046.py --to 2026-12-17 --oi-export oi_eod.txt

Export archivu OI (jen čtení, `scripts/prod.py`; bez něj se zdroj „archiv OI“ vynechá):

    python scripts/prod.py psql "select symbol, expiry, date, strike, \\"right\\", sum(oi) as oi,
      to_char(max(captured_ts) at time zone 'UTC', 'YYYY-MM-DD HH24:MI') as last_ts from oi_eod
      where symbol in ('ES','NQ') and date between '2026-07-20' and '2026-12-17'
      and to_date(expiry,'YYYYMMDD') > date and to_date(expiry,'YYYYMMDD') <= date + 5
      group by 1,2,3,4,5 order by 1,3,2,4,5" > oi_eod.txt

Zvažované chvíle rozhodnutí (ADR-0064 bod 3):
- `settle`: settle seance (16:00 ET, zkrácená seance 13:00 ET);
- `konec`: konec obchodování seance na Globexu (17:00 ET, zkrácená seance 13:15 ET).

K rozhodnutí v čase T se čte jen řádek se štítkem minuty `ts ≤ T − 1 min`; jeho stáří je
`T − (ts + 1 min)`. Řádek starší než 15 minut nebo s nulovým total GEX (prázdný profil) se bere
jako chybějící.
"""

from __future__ import annotations

import argparse
import datetime as dt
import functools
import sys
from dataclasses import asdict, dataclass, replace
from pathlib import Path

import pandas as pd

from gexlens_engine.compute.expiry_calendar import next_quarterly_expiry, roll_date
from gexlens_engine.compute.marketclock import EARLY_CLOSE_CT, daily_close_utc
from gexlens_engine.compute.settle import (
    CME_TZ,
    is_early_close,
    is_trading_session,
    is_us_market_holiday,
    session_bounds,
    session_time_utc,
    settle_ts,
    us_open_ts,
)
from gexlens_engine.compute.setups import gex_regime, max_pain_strike

MOMENTS = ("settle", "konec")
MINUTE = dt.timedelta(minutes=1)
FIRST_SESSION = dt.date(2026, 7, 20)
MEASURED_END = dt.date(2026, 11, 25)  # konec změřených dat #2029; stav IBS se dál nepočítá
STALE_MIN = 15.0  # řádek starší než tolik minut se bere jako chybějící
IBS_EDGE = 0.2
V1_TRADES_PER_YEAR = 37  # obchodů v1 ročně na instrument v měření #2029
INPUTS = ("gamma_rezim_kladny", "zaver_nad_put_wall_dne", "max_pain_nad_cenou")
CONDITIONS = (*INPUTS, "zaver_nad_put_wall_dalsi_seance", "max_pain_log_nad_cenou", "dva_ze_tri")
OiKey = tuple[str, str, dt.date]


@dataclass(frozen=True)
class OiExport:
    """Archiv OI po strikách: (symbol, expirace, den) → {(strike, právo): OI} a čas pořízení."""

    oi: dict[OiKey, dict[tuple[float, str], float]]
    captured: dict[OiKey, dt.datetime]


@dataclass(frozen=True)
class Snapshot:
    """Co je k jednomu rozhodnutí známo. `reason` "" = platný řádek řetězu dalšího dne."""

    symbol: str
    session: dt.date
    moment: str
    next_expiry: str
    close: float | None  # závěr dne: close poslední minuty před settle
    weak_close: bool | None  # IBS < 0,2 podle definice v1; None po MEASURED_END nebo bez baru
    reason: str = ""
    age_min: float | None = None
    flip: float | None = None
    put_wall: float | None = None
    total_gex: float | None = None
    max_pain_log: float | None = None  # log features, řádek dostupný před rozhodnutím
    max_pain_log_age_min: float | None = None
    max_pain_oi: float | None = None  # archiv OI dne D pro řetěz dalšího dne
    oi_captured_before: bool | None = None  # pořízeno před rozhodnutím? None = čas neznámý
    day_put_wall: float | None = None  # put wall řetězu téhož dne při US openu
    day_put_wall_reason: str = ""
    day_put_wall_gap: float | None = None  # o kolik % ceny ležela pod cenou při US openu


def next_trading_session(day: dt.date) -> dt.date:
    """Nejbližší obchodní den po `day` (`compute/settle.is_trading_session`)."""
    nxt = day + dt.timedelta(days=1)
    while not is_trading_session(nxt):
        nxt += dt.timedelta(days=1)
    return nxt


def decision_ts(day: dt.date, moment: str) -> dt.datetime:
    """Okamžik rozhodnutí dne `day` v UTC."""
    if moment == "settle":
        return settle_ts(day)
    if is_early_close(day):
        return session_time_utc(day, EARLY_CLOSE_CT.hour, EARLY_CLOSE_CT.minute, CME_TZ)
    return daily_close_utc(day)


def bar_start(day: dt.date) -> dt.datetime:
    """Začátek denního baru: začátek seance, po svátku v pondělí až čtvrtek začátek té sváteční."""
    first = day
    while is_us_market_holiday(first - dt.timedelta(days=1)):
        first -= dt.timedelta(days=1)
    return session_bounds(first)[0]


def in_roll_week(day: dt.date) -> bool:
    """Leží `day` mezi dnem rollu (expirace − 8 dnů) a kvartální expirací včetně?"""
    expiry = next_quarterly_expiry(day)
    return roll_date(expiry) <= day <= expiry


@functools.lru_cache(maxsize=64)
def _read(path: Path, ts_col: str) -> pd.DataFrame | None:
    if not path.exists():
        return None
    df = pd.read_parquet(path)
    df[ts_col] = pd.to_datetime(df[ts_col], utc=True)
    return df.sort_values(ts_col, kind="stable")  # stejný štítek: platí později zapsaný řádek


def _num(value: float | None) -> float | None:
    return None if value is None or pd.isna(value) else float(value)


def minutes_between(
    derived: Path, symbol: str, start: dt.datetime, end: dt.datetime
) -> pd.DataFrame:
    """Minutové bary s `start ≤ ts_min < end` z partic UTC dnů okna."""
    frames = []
    day = start.astimezone(dt.UTC).date()
    while day <= end.astimezone(dt.UTC).date():
        bars = _read(derived / symbol / "bars" / f"{day.isoformat()}.parquet", "ts_min")
        if bars is not None:
            frames.append(bars[(bars["ts_min"] >= start) & (bars["ts_min"] < end)])
        day += dt.timedelta(days=1)
    if not frames:
        return pd.DataFrame(columns=["ts_min", "high", "low", "close"])
    return pd.concat(frames, ignore_index=True)


def daily_bar(derived: Path, symbol: str, day: dt.date) -> tuple[float | None, bool | None]:
    """(závěr dne, slabý závěr?) podle definice v1: maximum a minimum z celého baru, závěr před
    settle. Stav slabého závěru se po MEASURED_END nepočítá (None)."""
    minutes = minutes_between(derived, symbol, bar_start(day), decision_ts(day, "konec"))
    before = minutes[minutes["ts_min"] < settle_ts(day)]
    if before.empty:
        return None, None
    close = float(before["close"].iloc[-1])
    if day > MEASURED_END:
        return close, None
    high, low = float(minutes["high"].max()), float(minutes["low"].min())
    if high <= low:
        return close, None
    return close, (close - low) / (high - low) < IBS_EDGE


def last_valid_row(
    levels: pd.DataFrame | None, last_ts: dt.datetime
) -> tuple[pd.Series | None, float | None, str]:
    """Poslední řádek `levels` se štítkem ≤ `last_ts`: (řádek, stáří v minutách, důvod)."""
    if levels is None:
        return None, None, "bez partice dne"
    rows = levels[levels["ts_min"] <= last_ts]
    if rows.empty:
        return None, None, "žádný řádek před rozhodnutím"
    row = rows.iloc[-1]
    age = (last_ts - row["ts_min"]).total_seconds() / 60
    if age > STALE_MIN:
        return None, age, "řádek starší než 15 minut"
    if _num(row["total_gex"]) in (None, 0.0):
        return None, age, "prázdný profil (total GEX 0)"
    return row, age, ""


def day_put_wall(
    derived: Path, symbol: str, day: dt.date
) -> tuple[float | None, str, float | None]:
    """Put wall řetězu expirujícího v den `day` při US openu: (úroveň, důvod, % pod cenou)."""
    at = us_open_ts(day)
    path = derived / symbol / day.strftime("%Y%m%d") / "levels" / f"{at.date().isoformat()}.parquet"
    row, _age, reason = last_valid_row(_read(path, "ts_min"), at - MINUTE)
    if row is None:
        return None, reason, None
    wall = _num(row["put_wall"])
    if wall is None:
        return None, "řádek bez put wall", None
    before = minutes_between(derived, symbol, at - dt.timedelta(minutes=30), at)
    price = None if before.empty else float(before["close"].iloc[-1])
    return wall, "", None if not price else (price - wall) / price * 100


def log_max_pain(
    derived: Path, symbol: str, utc_day: str, expiry: str, last_ts: dt.datetime
) -> tuple[float | None, float | None]:
    """Max pain řetězu `expiry` z logu features: (hodnota, stáří); starší než 15 minut se nebere."""
    feats = _read(derived / symbol / "features" / f"{utc_day}.parquet", "ts")
    if feats is None:
        return None, None
    mine = feats[(feats["expiry"] == expiry) & (feats["ts"] <= last_ts)]
    if mine.empty:
        return None, None
    age = (last_ts - mine.iloc[-1]["ts"]).total_seconds() / 60
    if age > STALE_MIN:
        return None, None
    return _num(mine.iloc[-1]["max_pain"]), age


def snapshot(
    derived: Path, symbol: str, day: dt.date, moment: str, oi: OiExport | None = None
) -> Snapshot:
    """Stav řetězu dalšího obchodního dne dostupný k rozhodnutí dne `day`."""
    at = decision_ts(day, moment)
    last_ts = at - MINUTE
    expiry = next_trading_session(day).strftime("%Y%m%d")
    utc_day = at.astimezone(dt.UTC).date().isoformat()
    close, weak = daily_bar(derived, symbol, day)
    wall, wall_reason, gap = day_put_wall(derived, symbol, day)
    pain_log, pain_log_age = log_max_pain(derived, symbol, utc_day, expiry, last_ts)
    snap = Snapshot(
        symbol,
        day,
        moment,
        expiry,
        close,
        weak,
        max_pain_log=pain_log,
        max_pain_log_age_min=pain_log_age,
        day_put_wall=wall,
        day_put_wall_reason=wall_reason,
        day_put_wall_gap=gap,
    )
    if oi is not None:
        book = oi.oi.get((symbol, expiry, day))
        captured = oi.captured.get((symbol, expiry, day))
        snap = replace(
            snap,
            max_pain_oi=max_pain_strike(book) if book else None,
            oi_captured_before=None if captured is None or not book else captured <= at,
        )
    week = " (týden rollu)" if in_roll_week(day) else ""
    expiry_dir = derived / symbol / expiry
    if not expiry_dir.exists():
        return replace(snap, reason=f"řetěz dalšího dne se nesleduje{week}")
    row, age, reason = last_valid_row(
        _read(expiry_dir / "levels" / f"{utc_day}.parquet", "ts_min"), last_ts
    )
    if row is None:
        return replace(snap, reason=f"{reason}{week}", age_min=age)
    return replace(
        snap,
        age_min=age,
        flip=_num(row["flip"]),
        put_wall=_num(row["put_wall"]),
        total_gex=_num(row["total_gex"]),
    )


def conditions(snap: Snapshot) -> dict[str, bool | None]:
    """Podmínky kandidátů v2 (None = chybí vstup). Čte jen závěr dne a snímky řetězů.

    `max_pain_nad_cenou` bere archiv OI, je-li k dispozici, jinak log features.
    """
    c = snap.close
    regime = None
    if c is not None and snap.total_gex is not None:
        # jediná definice režimu v aplikaci (#209): poloha vůči flipu, bez flipu znaménko total GEX
        regime = gex_regime(c, snap.flip, snap.total_gex)
    gamma = None if regime is None else regime == "positive"
    put_next = None if c is None or snap.put_wall is None else c > snap.put_wall
    put_day = None if c is None or snap.day_put_wall is None else c > snap.day_put_wall
    pain_log = None if c is None or snap.max_pain_log is None else snap.max_pain_log > c
    level = snap.max_pain_oi if snap.max_pain_oi is not None else snap.max_pain_log
    pain = None if c is None or level is None else level > c
    votes = (gamma, put_day, pain)
    vote = None if any(v is None for v in votes) else sum(bool(v) for v in votes) >= 2
    return {
        "gamma_rezim_kladny": gamma,
        "zaver_nad_put_wall_dne": put_day,
        "max_pain_nad_cenou": pain,
        "zaver_nad_put_wall_dalsi_seance": put_next,
        "max_pain_log_nad_cenou": pain_log,
        "dva_ze_tri": vote,
    }


def read_oi_export(path: Path) -> OiExport:
    """Výstup `prod.py psql` (řádky `symbol | expirace | den | strike | právo | OI | čas`)."""
    oi: dict[OiKey, dict[tuple[float, str], float]] = {}
    captured: dict[OiKey, dt.datetime] = {}
    with path.open(encoding="utf-8", errors="replace") as handle:
        for line in handle:
            parts = [part.strip() for part in line.split("|")]
            if len(parts) != 7 or len(parts[1]) != 8 or not parts[1].isdigit():
                continue
            key = (parts[0], parts[1], dt.date.fromisoformat(parts[2]))
            oi.setdefault(key, {})[(float(parts[3]), parts[4])] = float(parts[5])
            if parts[6]:
                ts = dt.datetime.strptime(parts[6], "%Y-%m-%d %H:%M").replace(tzinfo=dt.UTC)
                captured[key] = max(captured.get(key, ts), ts)
    if not oi:
        raise SystemExit(f"{path}: žádný řádek archivu OI (čekám výstup prod.py psql)")
    return OiExport(oi, captured)


def trading_sessions(first: dt.date, last: dt.date) -> list[dt.date]:
    days, day = [], first
    while day <= last:
        if is_trading_session(day):
            days.append(day)
        day += dt.timedelta(days=1)
    return days


def collect(
    derived: Path, symbol: str, first: dt.date, last: dt.date, oi: OiExport | None = None
) -> pd.DataFrame:
    rows = []
    for day in trading_sessions(first, last):
        for moment in MOMENTS:
            snap = snapshot(derived, symbol, day, moment, oi)
            rows.append({**asdict(snap), **conditions(snap)})
    return pd.DataFrame(rows)


def pct(share: float) -> str:
    return "—" if pd.isna(share) else f"{share:.0%}"


def dates(days: pd.Series, limit: int) -> str:
    listed = ", ".join(d.isoformat() for d in list(days)[:limit])
    return listed + ("" if len(days) <= limit else f" … (+{len(days) - limit})")


def report_coverage(m: pd.DataFrame, limit: int) -> None:
    """Pokrytí řádkem `levels` řetězu dalšího dne po měsících a chybějící dny s důvodem."""
    print(
        "    měsíc | seancí | platný řádek levels | stáří medián / nejvíc (min) | flip chybí"
        " | max pain z logu | max pain z archivu OI"
    )
    for month, g in m.groupby("month"):
        ok = g[g["reason"] == ""]
        age = ok["age_min"]
        print(
            f"    {month} | {len(g)} | {len(ok)} | "
            + (f"{age.median():.0f} / {age.max():.0f}" if len(ok) else "—")
            + f" | {int(ok['flip'].isna().sum())} | {int(g['max_pain_log'].notna().sum())}"
            f" | {int(g['max_pain_oi'].notna().sum())}"
        )
    ok = m[m["reason"] == ""]
    print(
        f"    celkem: platný řádek {len(ok)} ze {len(m)} ({pct(len(ok) / len(m))}), flip chybí"
        f" u {int(ok['flip'].isna().sum())}, den bez závěru z barů: {int(m['close'].isna().sum())}"
    )
    for reason, g in m[m["reason"] != ""].groupby("reason"):
        print(f"    chybí — {reason}: {len(g)}× ({dates(g['session'], limit)})")


def report_max_pain(m: pd.DataFrame, limit: int) -> None:
    """Max pain řetězu dalšího dne: log features proti archivu OI."""
    log, arch = m["max_pain_log"].notna(), m["max_pain_oi"].notna()
    age = m.loc[log, "max_pain_log_age_min"]
    line = f"    z logu features: {int(log.sum())} dnů"
    if log.any():
        line += f", stáří medián {age.median():.0f} / nejvíc {age.max():.0f} min"
    print(line)
    if not arch.any():
        print("    z archivu OI: bez exportu (--oi-export)")
        return
    known = m["oi_captured_before"].notna()
    before = m["oi_captured_before"] == True  # noqa: E712 - sloupec nese i None
    both = log & arch
    same = int(((m["max_pain_log"] - m["max_pain_oi"]).abs() < 1e-9)[both].sum())
    print(
        f"    z archivu OI: {int(arch.sum())} dnů (chybí {dates(m.loc[~arch, 'session'], limit)});"
        f" čas pořízení známý u {int((known & arch).sum())}, z toho před rozhodnutím"
        f" {int((before & arch).sum())}; shoda s logem {same} z {int(both.sum())}"
    )


def report_day_wall(m: pd.DataFrame, limit: int) -> None:
    """Put wall dne při US openu: pokrytí, důvody a vzdálenost pod cenou."""
    ok = m[m["day_put_wall"].notna()]
    gap = ok["day_put_wall_gap"].dropna()
    print(
        f"    platná u {len(ok)} ze {len(m)} dnů; pod cenou při US openu o"
        f" {gap.quantile(0.25):.2f} / {gap.median():.2f} / {gap.quantile(0.75):.2f} % ceny"
        " (dolní kvartil / medián / horní kvartil)"
    )
    for reason, g in m[m["day_put_wall"].isna()].groupby("day_put_wall_reason"):
        print(f"    chybí — {reason}: {len(g)}× ({dates(g['session'], limit)})")


def wilson(kept: int, total: int, z: float = 1.96) -> tuple[float, float]:
    """Wilsonův interval podílu `kept / total` (95 %)."""
    if total == 0:
        return 0.0, 1.0
    share = kept / total
    mid = share + z * z / (2 * total)
    half = z * ((share * (1 - share) + z * z / (4 * total)) / total) ** 0.5
    scale = 1 + z * z / total
    return max(0.0, (mid - half) / scale), min(1.0, (mid + half) / scale)


def report_conditions(m: pd.DataFrame) -> None:
    """Jak často podmínky platí, jak se shodují a kolik slabých závěrů by nechaly."""
    total = len(m)
    weak = m[m["weak_close"] == True]  # noqa: E712 - sloupec nese i None
    scored = int(m["weak_close"].notna().sum())
    print(
        f"    slabých závěrů (IBS < 0,2, jen do {MEASURED_END}): {len(weak)} z {scored} dnů"
        " s vyhodnoceným barem"
    )
    print(
        "    podmínka: platí / jde vyhodnotit / všech dnů · ze slabých závěrů nechá / jde"
        f" vyhodnotit / všech · obchodů ročně = {V1_TRADES_PER_YEAR} × podíl (Wilson 95 %)"
    )
    for name in CONDITIONS:
        known = m[name].dropna().astype(bool)
        kept = weak[name].dropna().astype(bool)
        share = pct(float(known.mean())) if len(known) else "—"
        line = (
            f"    {name}: {int(known.sum())} / {len(known)} / {total} ({share})"
            f" · {int(kept.sum())} / {len(kept)} / {len(weak)}"
        )
        if len(kept):
            lo, hi = wilson(int(kept.sum()), len(kept))
            year = V1_TRADES_PER_YEAR
            line += (
                f" · {year * kept.mean():.0f} ({year * lo:.0f}–{year * hi:.0f});"
                f" chybí = nebere: {year * kept.sum() / len(weak):.0f}"
            )
        print(line)
    full = m.dropna(subset=list(INPUTS))
    if full.empty:
        return
    pairs = ((INPUTS[0], INPUTS[1]), (INPUTS[0], INPUTS[2]), (INPUTS[1], INPUTS[2]))
    agree = "; ".join(
        f"{a} × {b} {int((full[a].astype(bool) == full[b].astype(bool)).sum())}" for a, b in pairs
    )
    same = int((full["dva_ze_tri"].astype(bool) == full[INPUTS[1]].astype(bool)).sum())
    print(f"    shoda vstupů ve {len(full)} dnech se všemi třemi: {agree}")
    print(f"    dva_ze_tri dá totéž co zaver_nad_put_wall_dne v {same} z {len(full)} dnů")


def report(symbol: str, df: pd.DataFrame, limit: int) -> None:
    if df.empty:
        print(f"== {symbol}: obchodních dnů 0")
        return
    print(f"== {symbol}: obchodních dnů {df['session'].nunique()}")
    df = df.assign(month=[d.strftime("%Y-%m") for d in df["session"]])
    for moment in MOMENTS:
        m = df[df["moment"] == moment]
        print(f"  [{moment}] řádek levels řetězu dalšího dne:")
        report_coverage(m, limit)
        print(f"  [{moment}] max pain řetězu dalšího dne:")
        report_max_pain(m, limit)
        print(f"  [{moment}] podmínky:")
        report_conditions(m)
    print("  put wall dne (nezávisí na chvíli rozhodnutí):")
    report_day_wall(df[df["moment"] == MOMENTS[0]], limit)


def last_finished_session(now: dt.datetime) -> dt.date:
    """Poslední obchodní den, jehož konec na Globexu už uplynul."""
    day = now.astimezone(dt.UTC).date()
    while not (is_trading_session(day) and decision_ts(day, "konec") <= now):
        day -= dt.timedelta(days=1)
    return day


def main() -> None:
    p = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    p.add_argument("--derived-dir", type=Path, default=Path("data/derived"))
    p.add_argument("--from", dest="start", type=dt.date.fromisoformat, default=FIRST_SESSION)
    p.add_argument("--to", type=dt.date.fromisoformat, default=None, help="poslední den včetně")
    p.add_argument("--symbols", nargs="+", default=["ES", "NQ"])
    p.add_argument("--oi-export", type=Path, default=None, help="výstup prod.py psql nad oi_eod")
    p.add_argument("--list", type=int, default=12, help="kolik dnů vypsat v seznamech")
    a = p.parse_args()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")  # přesměrovaný výstup na Windows neumí „≤“
    last = a.to or last_finished_session(dt.datetime.now(dt.UTC))
    oi = read_oi_export(a.oi_export) if a.oi_export else None
    print(
        f"Audit positioningu k rozhodnutí, obchodní dny {a.start} až {last}; žádný obchod ani"
        f" výnos, stav slabého závěru jen do {MEASURED_END}"
    )
    for symbol in a.symbols:
        report(symbol, collect(a.derived_dir, symbol, a.start, last, oi), a.list)


if __name__ == "__main__":
    main()
