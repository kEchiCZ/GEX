"""Audit stavby baru seance pro denní setupy (#2045, ADR-0064). Jen čte, nepočítá žádný obchod.

Pravidlo „Slabý závěr“ se měřilo na denní řadě Yahoo (#2029). Aplikace ho bude počítat z vlastních
minutových barů, takže je potřeba říct, které minuty tvoří denní bar. Skript porovnává tři stavby
baru s řadou Yahoo a vypisuje fakta o seancích: úplnost minut, zkrácené a sváteční seance a skoky
mezi sousedními minutami (rolly kontraktu). Čte jen data do `--to` (výchozí 25. 11. 2026, konec
změřených dat); partice za hranicí se vůbec neotevřou.

    uv run python scripts/audit_session_bar_2045.py --daily-dir <ext>

`<ext>` je složka denních řad Yahoo z archivu laboratoře #1901 (`dl_ext/`, mimo repo). Čtení minut
a příprava řady Yahoo se berou ze zmrazeného skriptu `measure_ai_contest_2029.py`, aby se audit
díval na stejná data jako měření.

Stavby (čas ET; seance dne D začíná v 18:00 ET dne D−1):
- `settle`: open, maximum, minimum i závěr z minut před settle (16:00 ET, zkrácená seance 13:00 ET);
- `hybrid`: maximum a minimum z celé seance do 17:00 ET, závěr z poslední minuty před settle;
- `globex`: všechno z celé seance do 17:00 ET (touto stavbou počítal audit překryvu v #2029).
"""

from __future__ import annotations

import argparse
import datetime as dt
import importlib.util
import sys
from pathlib import Path
from typing import Any

import pandas as pd

from gexlens_engine.compute.settle import ET_TZ, is_early_close, is_trading_session, settle_ts

FROZEN = Path(__file__).resolve().parent / "measure_ai_contest_2029.py"
VARIANTS = ("settle", "hybrid", "globex")
SESSION_OPEN_MIN = 18 * 60  # 18:00 ET = minuta 0 seance
FULL_SESSION_MIN = 1380  # 18:00 → 17:00 ET
TICK = 0.25
IBS_EDGE = 0.2
IBS_MID = 0.5


def load_frozen() -> Any:
    """Zmrazený skript #2029 jako modul (čtení minut a řady Yahoo)."""
    spec = importlib.util.spec_from_file_location("measure_ai_contest_2029", FROZEN)
    if spec is None or spec.loader is None:
        raise SystemExit(f"Nejde načíst {FROZEN}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def settle_minute(day: dt.date) -> int:
    """Pořadí první minuty po settle seance `day`, počítáno od 18:00 ET (1320, zkrácená 1140)."""
    local = settle_ts(day).astimezone(ET_TZ)
    return (local.hour * 60 + local.minute - SESSION_OPEN_MIN) % 1440


def session_bars(minutes: pd.DataFrame) -> pd.DataFrame:
    """Denní bary všech tří staveb z minut se sloupci `d` (seance) a `k` (minuta od 18:00 ET)."""
    cut = {d: settle_minute(d) for d in minutes["d"].unique()}
    df = minutes.assign(ks=minutes["d"].map(cut))
    whole = df.groupby("d", sort=True)
    before = df[df["k"] < df["ks"]].groupby("d", sort=True)
    out = pd.DataFrame(
        {
            "o": whole["open"].first(),
            "h_globex": whole["high"].max(),
            "lo_globex": whole["low"].min(),
            "c_globex": whole["close"].last(),
            "k_first": whole["k"].min(),
            "k_last": whole["k"].max(),
            "ks": whole["ks"].first(),
        }
    )
    out["h_settle"] = before["high"].max()
    out["lo_settle"] = before["low"].min()
    out["c_settle"] = before["close"].last()
    out["k_last_pre"] = before["k"].max()
    out["h_hybrid"], out["lo_hybrid"], out["c_hybrid"] = (
        out["h_globex"],
        out["lo_globex"],
        out["c_settle"],
    )
    return out


def ibs(b: pd.DataFrame, variant: str) -> pd.Series:
    """IBS = (závěr − minimum) / (maximum − minimum) dané stavby; bar bez rozpětí dá NaN."""
    spread = b[f"h_{variant}"] - b[f"lo_{variant}"]
    return (b[f"c_{variant}"] - b[f"lo_{variant}"]) / spread.where(spread > 0)


def pct(share: float) -> str:
    return f"{share:.1%}".replace(".", ",")


def report_sessions(sym: str, b: pd.DataFrame) -> pd.DataFrame:
    """Fakta o seancích; vrací jen obchodní seance (podle `is_trading_session`)."""
    trading = pd.Series([is_trading_session(d) for d in b.index], index=b.index)
    t, other = b[trading], b[~trading]
    print(f"== {sym}: seancí s bary {len(b)}, z toho obchodních {len(t)}, ostatních {len(other)}")
    stamps = "; ".join(
        f"{d} (minuty {int(r.k_first)}–{int(r.k_last)})" for d, r in other.tail(6).iterrows()
    )
    print(f"  seance mimo obchodní dny (svátek, posledních 6): {stamps or 'žádná'}")
    early = t[[is_early_close(d) for d in t.index]]
    stamps = "; ".join(
        f"{d} (settle {int(r.ks)}, poslední minuta před ním {int(r.k_last_pre)},"
        f" poslední minuta seance {int(r.k_last)})"
        for d, r in early.iterrows()
    )
    print(f"  zkrácené seance: {stamps or 'žádná'}")
    late = t[t["k_first"] > 0]
    short = t[t["k_last_pre"] < t["ks"] - 1]
    empty = t[t["k_last_pre"].isna()]
    print(
        f"  první minuta chybí (bar nezačíná v 18:00 ET): {len(late)} seancí"
        f" · poslední minuta před settle chybí: {len(short)}"
        f" · žádná minuta před settle: {len(empty)}"
    )
    for name, frame in (("pozdní začátek", late), ("chybí konec", short)):
        if len(frame):
            rows = "; ".join(
                f"{d} ({int(r.k_first)}–{int(r.k_last_pre)})" for d, r in frame.tail(5).iterrows()
            )
            print(f"    {name}, posledních 5: {rows}")
    return t


def report_variants(t: pd.DataFrame) -> None:
    """Stavby mezi sebou na obchodních seancích aplikace (bez Yahoo)."""
    ok = t.dropna(subset=["c_settle"])
    after = (ok["h_globex"] > ok["h_settle"]) | (ok["lo_globex"] < ok["lo_settle"])
    print(
        f"  maximum nebo minimum seance padlo až po settle: {pct(float(after.mean()))}"
        f" ({int(after.sum())} z {len(ok)})"
    )
    base = ibs(ok, "settle")
    for other in ("hybrid", "globex"):
        x = ibs(ok, other)
        both = base.notna() & x.notna()
        low = float(((base < IBS_EDGE) == (x < IBS_EDGE))[both].mean())
        high = float(((base > IBS_MID) == (x > IBS_MID))[both].mean())
        print(
            f"  settle × {other}: shoda stavu IBS < 0,2 {pct(low)}, IBS > 0,5 {pct(high)}"
            f" · seancí s IBS < 0,2: {int((base < IBS_EDGE).sum())} × {int((x < IBS_EDGE).sum())}"
        )
    flat = int((ok["h_settle"] <= ok["lo_settle"]).sum())
    print(f"  seance bez rozpětí (maximum = minimum): {flat}")


def report_yahoo(t: pd.DataFrame, yahoo: pd.DataFrame) -> None:
    """Každá stavba proti řadě Yahoo, jen na úplných seancích (minuty 0 až 1379)."""
    m = t.join(yahoo, how="inner")
    full = m[(m["k_first"] == 0) & (m["k_last"] == FULL_SESSION_MIN - 1)].dropna(
        subset=["c_settle"]
    )
    print(f"  společných seancí s Yahoo {len(m)}, úplných {len(full)}")
    ibs_y = (full["c_y"] - full["lo_y"]) / (full["h_y"] - full["lo_y"])
    for v in VARIANTS:
        parts = []
        for col in ("h", "lo", "c"):
            d = (full[f"{col}_y"] - full[f"{col}_{v}"]).abs()
            parts.append(f"{col} na tick {float((d < TICK / 2).mean()):.0%}")
        x = ibs(full, v)
        both = x.notna() & ibs_y.notna()
        low_y, low_x = (ibs_y < IBS_EDGE)[both], (x < IBS_EDGE)[both]
        high = float(((ibs_y > IBS_MID) == (x > IBS_MID))[both].mean())
        print(
            f"  {v:<6}: {' · '.join(parts)} · |rozdíl IBS| > 0,1 u"
            f" {pct(float(((ibs_y - x).abs() > 0.1)[both].mean()))}"
            f" · shoda stavu IBS < 0,2 {pct(float((low_y == low_x).mean()))}"
            f" (Yahoo {int(low_y.sum())}, stavba {int(low_x.sum())},"
            f" obě {int((low_y & low_x).sum())}) · shoda stavu IBS > 0,5 {pct(high)}"
        )


def report_jumps(frozen: Any, minutes: pd.DataFrame, limit: int) -> None:
    """Skoky mezi sousedními minutami (roll kontraktu, vadná data nebo pohyb trhu)."""
    jumps = frozen.minute_jumps(minutes)
    print(
        f"  skoky ≥ {frozen.JUMP_REPORT:.1%} mezi sousedními minutami: {len(jumps)}"
        f" (posledních {min(limit, len(jumps))})"
    )
    for ns, r in jumps[-limit:]:
        print(f"    {frozen.fmt_jump(ns, r)}")


def main() -> None:
    p = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    p.add_argument("--daily-dir", type=Path, required=True, help="denní řady Yahoo (dl_ext/)")
    p.add_argument("--bars-dir", type=Path, default=Path("data/derived"))
    p.add_argument("--from", dest="start", type=dt.date.fromisoformat, default=dt.date(2024, 7, 29))
    p.add_argument("--to", type=dt.date.fromisoformat, default=dt.date(2026, 11, 25))
    p.add_argument("--symbols", nargs="+", default=["ES", "NQ"])
    p.add_argument("--jumps", type=int, default=12, help="kolik posledních skoků vypsat")
    a = p.parse_args()
    frozen = load_frozen()
    print(f"Audit stavby baru seance, seance {a.start} až {a.to}; žádný obchod ani výnos")
    for sym in a.symbols:
        minutes = frozen.load_minutes(sym, a.bars_dir, a.to)
        minutes = minutes[minutes["d"] >= a.start].reset_index(drop=True)
        t = report_sessions(sym, session_bars(minutes))
        report_variants(t)
        bars, _splices = frozen.prepare_daily(sym, a.daily_dir, a.to)
        yahoo = pd.DataFrame(
            {"h_y": bars.h, "lo_y": bars.lo, "c_y": bars.c},
            index=[d.astype(object) for d in bars.day],
        )
        report_yahoo(t, yahoo)
        report_jumps(frozen, minutes, a.jumps)


if __name__ == "__main__":
    main()
