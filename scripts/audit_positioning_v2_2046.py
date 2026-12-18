"""Audit dat positioningu k okamžiku rozhodnutí denního setupu (#2046, #2039). Jen čte.

Pro každou obchodní seanci D zjistí, co je o opčním řetězu DALŠÍ obchodní seance známo ve chvíli,
kdy denní setup „Slabý závěr“ rozhoduje: řádek `levels` (flip, call wall, put wall, total GEX),
jeho stáří, a max pain z logu `features`. K tomu put wall řetězu téže seance, jak byla známá při
US openu. Počítá pokrytí po měsících a četnost podmínek, které zvažují kandidáti pravidla v2,
přes všechny seance. **Žádný obchod, žádný stav IBS
a žádný výnos** — o pravidle v1 skript neví nic.

    uv run python scripts/audit_positioning_v2_2046.py --to 2026-12-17

Zvažované chvíle rozhodnutí (ADR-0064 bod 3):
- `settle`: settle seance (16:00 ET, zkrácená seance 13:00 ET);
- `konec`: konec obchodování seance na Globexu (17:00 ET, zkrácená seance 13:15 ET).

Řádek se štítkem minuty `ts` vzniká až po jejím konci. K rozhodnutí v čase T je proto dostupný
jen řádek s `ts ≤ T − 1 min`; jeho stáří je `T − (ts + 1 min)`.
"""

from __future__ import annotations

import argparse
import datetime as dt
from dataclasses import asdict, dataclass, replace
from pathlib import Path

import pandas as pd

from gexlens_engine.compute.expiry_calendar import next_quarterly_expiry, roll_date
from gexlens_engine.compute.marketclock import EARLY_CLOSE_CT, daily_close_utc
from gexlens_engine.compute.settle import (
    CME_TZ,
    is_early_close,
    is_trading_session,
    session_time_utc,
    settle_ts,
    us_open_ts,
)
from gexlens_engine.compute.setups import gex_regime

MOMENTS = ("settle", "konec")
MINUTE = dt.timedelta(minutes=1)
FIRST_SESSION = dt.date(2026, 7, 20)
STALE_MIN = 15.0  # řádek starší než tolik minut se hlásí zvlášť
CONDITIONS = (
    "gamma_rezim_kladny",
    "zaver_nad_put_wall_dalsi_seance",
    "zaver_nad_put_wall_dne",
    "max_pain_nad_cenou",
    "dva_ze_tri",
)


@dataclass(frozen=True)
class Snapshot:
    """Co je o řetězu další seance známo k jednomu rozhodnutí."""

    symbol: str
    session: dt.date
    moment: str
    next_expiry: str
    close: float | None  # závěr seance: close poslední minuty před settle
    day_put_wall: float | None  # put wall řetězu téže seance, známá při US openu
    reason: str  # "" = řádek levels je; jinak proč chybí
    age_min: float | None = None
    flip: float | None = None
    call_wall: float | None = None
    put_wall: float | None = None
    total_gex: float | None = None
    max_pain: float | None = None
    max_pain_age_min: float | None = None


def next_trading_session(day: dt.date) -> dt.date:
    """Nejbližší obchodní seance po `day` (`compute/settle.is_trading_session`)."""
    nxt = day + dt.timedelta(days=1)
    while not is_trading_session(nxt):
        nxt += dt.timedelta(days=1)
    return nxt


def decision_ts(day: dt.date, moment: str) -> dt.datetime:
    """Okamžik rozhodnutí seance `day` v UTC."""
    if moment == "settle":
        return settle_ts(day)
    if is_early_close(day):
        return session_time_utc(day, EARLY_CLOSE_CT.hour, EARLY_CLOSE_CT.minute, CME_TZ)
    return daily_close_utc(day)


def in_roll_week(day: dt.date) -> bool:
    """Leží `day` mezi dnem rollu (expirace − 8 dnů) a kvartální expirací včetně?"""
    expiry = next_quarterly_expiry(day)
    return roll_date(expiry) <= day <= expiry


def _read(path: Path, ts_col: str) -> pd.DataFrame | None:
    if not path.exists():
        return None
    df = pd.read_parquet(path)
    df[ts_col] = pd.to_datetime(df[ts_col], utc=True)
    return df.sort_values(ts_col)


def _nan_to_none(value: float | None) -> float | None:
    return None if value is None or pd.isna(value) else float(value)


def session_close(derived: Path, symbol: str, day: dt.date) -> float | None:
    """Závěr seance: close poslední minuty před settle (partice UTC dne settle)."""
    bars = _read(derived / symbol / "bars" / f"{day.isoformat()}.parquet", "ts_min")
    if bars is None:
        return None
    before = bars[bars["ts_min"] < settle_ts(day)]
    return None if before.empty else float(before["close"].iloc[-1])


def day_put_wall(derived: Path, symbol: str, day: dt.date) -> float | None:
    """Put wall řetězu expirujícího v seanci `day`, poslední řádek dostupný při US openu."""
    at = us_open_ts(day)
    path = derived / symbol / day.strftime("%Y%m%d") / "levels" / f"{at.date().isoformat()}.parquet"
    levels = _read(path, "ts_min")
    if levels is None:
        return None
    rows = levels[levels["ts_min"] <= at - MINUTE]
    return None if rows.empty else _nan_to_none(rows.iloc[-1]["put_wall"])


def snapshot(derived: Path, symbol: str, day: dt.date, moment: str) -> Snapshot:
    """Stav řetězu další seance dostupný k rozhodnutí seance `day`."""
    at = decision_ts(day, moment)
    last_ts = at - MINUTE
    expiry = next_trading_session(day).strftime("%Y%m%d")
    base = Snapshot(
        symbol,
        day,
        moment,
        expiry,
        session_close(derived, symbol, day),
        day_put_wall(derived, symbol, day),
        "",
    )
    utc_day = at.astimezone(dt.UTC).date().isoformat()
    expiry_dir = derived / symbol / expiry
    week = " (týden rollu)" if in_roll_week(day) else ""
    if not expiry_dir.exists():
        return replace(base, reason=f"řetěz další seance se nesleduje{week}")
    levels = _read(expiry_dir / "levels" / f"{utc_day}.parquet", "ts_min")
    if levels is None:
        return replace(base, reason=f"řetěz bez partice dne{week}")
    rows = levels[levels["ts_min"] <= last_ts]
    if rows.empty:
        return replace(base, reason=f"žádný řádek před rozhodnutím{week}")
    row = rows.iloc[-1]
    out = replace(
        base,
        age_min=(last_ts - row["ts_min"]).total_seconds() / 60,
        flip=_nan_to_none(row["flip"]),
        call_wall=_nan_to_none(row["call_wall"]),
        put_wall=_nan_to_none(row["put_wall"]),
        total_gex=_nan_to_none(row["total_gex"]),
    )
    feats = _read(derived / symbol / "features" / f"{utc_day}.parquet", "ts")
    if feats is None:
        return out
    mine = feats[(feats["expiry"] == expiry) & (feats["ts"] <= last_ts)]
    if mine.empty:
        return out
    frow = mine.iloc[-1]
    return replace(
        out,
        max_pain=_nan_to_none(frow["max_pain"]),
        max_pain_age_min=(last_ts - frow["ts"]).total_seconds() / 60,
    )


def conditions(snap: Snapshot) -> dict[str, bool | None]:
    """Podmínky kandidátů v2 (None = chybí vstup). Čte jen závěr seance a snímky řetězů."""
    c = snap.close
    regime = None
    if c is not None and snap.total_gex is not None:
        # jediná definice režimu v aplikaci (#209): poloha vůči flipu, bez flipu znaménko total GEX
        regime = gex_regime(c, snap.flip, snap.total_gex)
    gamma = None if regime is None else regime == "positive"
    put_next = None if c is None or snap.put_wall is None else c > snap.put_wall
    put_day = None if c is None or snap.day_put_wall is None else c > snap.day_put_wall
    pain = None if c is None or snap.max_pain is None else snap.max_pain > c
    votes = (gamma, put_day, pain)
    vote = None if any(v is None for v in votes) else sum(bool(v) for v in votes) >= 2
    return {
        "gamma_rezim_kladny": gamma,
        "zaver_nad_put_wall_dalsi_seance": put_next,
        "zaver_nad_put_wall_dne": put_day,
        "max_pain_nad_cenou": pain,
        "dva_ze_tri": vote,
    }


def trading_sessions(first: dt.date, last: dt.date) -> list[dt.date]:
    days, day = [], first
    while day <= last:
        if is_trading_session(day):
            days.append(day)
        day += dt.timedelta(days=1)
    return days


def collect(derived: Path, symbol: str, first: dt.date, last: dt.date) -> pd.DataFrame:
    rows = []
    for day in trading_sessions(first, last):
        for moment in MOMENTS:
            snap = snapshot(derived, symbol, day, moment)
            rows.append({**asdict(snap), **conditions(snap)})
    return pd.DataFrame(rows)


def pct(share: float) -> str:
    return "—" if pd.isna(share) else f"{share:.0%}".replace(".", ",")


def report(symbol: str, df: pd.DataFrame, list_missing: int) -> None:
    print(f"== {symbol}: obchodních seancí {df['session'].nunique()}")
    df = df.assign(month=[d.strftime("%Y-%m") for d in df["session"]], has=df["reason"] == "")
    for moment in MOMENTS:
        m = df[df["moment"] == moment]
        print(f"  [{moment}] pokrytí po měsících:")
        print(
            "    měsíc | seancí | s řádkem levels | stáří řádku medián / nejvíc (min)"
            f" | starší než {STALE_MIN:.0f} min | flip chybí | s max pain"
        )
        for month, g in m.groupby("month"):
            ok = g[g["has"]]
            age = ok["age_min"]
            print(
                f"    {month} | {len(g)} | {len(ok)} | "
                + (f"{age.median():.0f} / {age.max():.0f}" if len(ok) else "—")
                + f" | {int((age > STALE_MIN).sum())} | {int(ok['flip'].isna().sum())}"
                f" | {int(ok['max_pain'].notna().sum())}"
            )
        ok = m[m["has"]]
        print(
            f"    celkem: {len(ok)} z {len(m)} seancí s řádkem ({pct(len(ok) / len(m))}),"
            f" flip chybí u {int(ok['flip'].isna().sum())}, max pain je u"
            f" {int(ok['max_pain'].notna().sum())}, seance bez závěru z barů:"
            f" {int(m['close'].isna().sum())}"
        )
        missing = m[~m["has"]]
        for reason, g in missing.groupby("reason"):
            days = ", ".join(d.isoformat() for d in list(g["session"])[:list_missing])
            more = "" if len(g) <= list_missing else f" … (+{len(g) - list_missing})"
            print(f"    chybí — {reason}: {len(g)}× ({days}{more})")
        print(f"  [{moment}] jak často podmínka platí (ze seancí, kde jde vyhodnotit):")
        for name in CONDITIONS:
            known = m[name].dropna().astype(bool)
            share = pct(float(known.mean())) if len(known) else "—"
            print(f"    {name}: {share} ({int(known.sum())} z {len(known)})")


def last_finished_session(now: dt.datetime) -> dt.date:
    """Poslední obchodní seance, jejíž konec na Globexu už uplynul."""
    day = now.astimezone(dt.UTC).date()
    while not (is_trading_session(day) and decision_ts(day, "konec") <= now):
        day -= dt.timedelta(days=1)
    return day


def main() -> None:
    p = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    p.add_argument("--derived-dir", type=Path, default=Path("data/derived"))
    p.add_argument("--from", dest="start", type=dt.date.fromisoformat, default=FIRST_SESSION)
    p.add_argument("--to", type=dt.date.fromisoformat, default=None, help="poslední seance včetně")
    p.add_argument("--symbols", nargs="+", default=["ES", "NQ"])
    p.add_argument("--list-missing", type=int, default=12, help="kolik chybějících seancí vypsat")
    a = p.parse_args()
    last = a.to or last_finished_session(dt.datetime.now(dt.UTC))
    print(
        f"Audit positioningu k rozhodnutí, seance {a.start} až {last};"
        " žádný obchod, žádný stav IBS, žádný výnos"
    )
    for symbol in a.symbols:
        report(symbol, collect(a.derived_dir, symbol, a.start, last), a.list_missing)


if __name__ == "__main__":
    main()
