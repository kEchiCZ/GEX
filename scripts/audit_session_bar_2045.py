"""Audit stavby baru seance pro denní setupy (#2045, ADR-0064). Jen čte, nepočítá žádný obchod.

Pravidlo „Slabý závěr“ se měřilo na denní řadě Yahoo (#2029). Aplikace ho bude počítat z vlastních
minutových barů, takže je potřeba říct, které minuty tvoří denní bar. Skript porovnává stavby baru
s řadou Yahoo a vypisuje fakta o seancích: úplnost minut, zkrácené a sváteční seance a skoky mezi
sousedními minutami (rolly kontraktu). Čte jen data do `--to`, nejdál do 25. 11. 2026 (konec
změřených dat); partice za hranicí se vůbec neotevřou.

    uv run python scripts/audit_session_bar_2045.py --daily-dir <ext>

`<ext>` je složka denních řad Yahoo z archivu laboratoře #1901 (`dl_ext/`, mimo repo). Čtení minut
a příprava řady Yahoo se berou ze zmrazeného skriptu `measure_ai_contest_2029.py`, aby se audit
díval na stejná data jako měření.

Stavby (čas ET; seance dne D začíná v 18:00 ET dne D−1):
- `settle`: open, maximum, minimum i závěr z minut před settle (16:00 ET, zkrácená seance 13:00 ET);
- `hybrid`: maximum a minimum z celé seance do 17:00 ET, závěr z poslední minuty před settle;
- `globex`: všechno z celé seance do 17:00 ET (touto stavbou počítal audit překryvu v #2029).

Sváteční seance Globexu (den mimo `is_trading_session`, který má bary) jde přiřadit třemi způsoby:
- `zadna`: do žádného baru;
- `vsechny`: k baru nejbližšího dalšího obchodního dne (obchodní den burzy);
- `bez_vikendu`: k baru dalšího obchodního dne, jen když mezi nimi není víkend.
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
MEASURED_END = dt.date(2026, 11, 25)  # konec změřených dat #2029; dál se nečte
VARIANTS = ("settle", "hybrid", "globex")
HOLIDAY_MODES = ("zadna", "vsechny", "bez_vikendu")
SESSION_OPEN_MIN = 18 * 60  # 18:00 ET = minuta 0 seance
LAST_MIN = 1379  # 16:59 ET, poslední minuta běžné seance
LAST_MIN_EARLY = 1154  # 13:14 ET, poslední minuta zkrácené seance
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


def next_trading_session(day: dt.date) -> dt.date:
    nxt = day + dt.timedelta(days=1)
    while not is_trading_session(nxt):
        nxt += dt.timedelta(days=1)
    return nxt


def bar_day(day: dt.date, holidays: str) -> dt.date | None:
    """Obchodní den, k jehož baru patří minuty seance `day` (None = k žádnému)."""
    if is_trading_session(day):
        return day
    nxt = next_trading_session(day)
    if holidays == "vsechny" or (holidays == "bez_vikendu" and (nxt - day).days == 1):
        return nxt
    return None


def session_bars(minutes: pd.DataFrame, holidays: str = "zadna") -> pd.DataFrame:
    """Denní bary všech tří staveb z minut se sloupci `d` (seance) a `k` (minuta od 18:00 ET).

    Minuty musí být seřazené podle času. Minuty sváteční seance přiřazené k dalšímu obchodnímu dni
    leží celé před jeho settle, patří tedy i do stavby `settle`.
    """
    owner = {d: bar_day(d, holidays) for d in minutes["d"].unique()}
    df = minutes.assign(t=minutes["d"].map(owner))
    df = df[df["t"].notna()]
    df = df.assign(ks=df["t"].map({t: settle_minute(t) for t in df["t"].unique()}))
    own = df[df["d"] == df["t"]]
    before = df[(df["d"] != df["t"]) | (df["k"] < df["ks"])].groupby("t", sort=True)
    whole = df.groupby("t", sort=True)
    out = pd.DataFrame(
        {
            "o": whole["open"].first(),
            "h_globex": whole["high"].max(),
            "lo_globex": whole["low"].min(),
            "c_globex": whole["close"].last(),
            "k_first": own.groupby("t")["k"].min(),
            "k_last": own.groupby("t")["k"].max(),
            "ks": whole["ks"].first(),
            "merged": whole["d"].nunique() > 1,
        }
    )
    out["h_settle"] = before["high"].max()
    out["lo_settle"] = before["low"].min()
    out["c_settle"] = own[own["k"] < own["ks"]].groupby("t")["close"].last()
    out["k_last_pre"] = own[own["k"] < own["ks"]].groupby("t")["k"].max()
    out["h_hybrid"], out["lo_hybrid"], out["c_hybrid"] = (
        out["h_globex"],
        out["lo_globex"],
        out["c_settle"],
    )
    out.index.name = "d"
    return out


def ibs(b: pd.DataFrame, variant: str) -> pd.Series:
    """IBS = (závěr − minimum) / (maximum − minimum) dané stavby; bar bez rozpětí dá NaN."""
    spread = b[f"h_{variant}"] - b[f"lo_{variant}"]
    return (b[f"c_{variant}"] - b[f"lo_{variant}"]) / spread.where(spread > 0)


def is_complete(b: pd.DataFrame) -> pd.Series:
    """Má seance první a poslední minutu podle rozvrhu (běžná 16:59 ET, zkrácená 13:14 ET)?"""
    last = pd.Series([LAST_MIN_EARLY if is_early_close(d) else LAST_MIN for d in b.index], b.index)
    return (b["k_first"] == 0) & (b["k_last"] == last) & b["c_settle"].notna()


def agreement(b: pd.DataFrame, yahoo: pd.DataFrame, variant: str) -> dict[str, float]:
    """Shoda jedné stavby s denní řadou na seancích společných oběma (sloupce `*_y`)."""
    m = b.join(yahoo, how="inner")
    x = ibs(m, variant)
    y = (m["c_y"] - m["lo_y"]) / (m["h_y"] - m["lo_y"])
    both = x.notna() & y.notna()
    low_x, low_y = (x < IBS_EDGE)[both], (y < IBS_EDGE)[both]

    def on_tick(col: str, ref: str) -> float:
        return float(((m[f"{col}_y"] - m[ref]).abs() < TICK / 2).mean())

    return {
        "sessions": float(len(m)),
        "open_tick": on_tick("o", "o"),
        "high_tick": on_tick("h", f"h_{variant}"),
        "low_tick": on_tick("lo", f"lo_{variant}"),
        "close_tick": on_tick("c", f"c_{variant}"),
        "ibs_far": float(((x - y).abs() > 0.1)[both].mean()),
        "low_state": float((low_x == low_y).mean()),
        "high_state": float(((x > IBS_MID) == (y > IBS_MID))[both].mean()),
        "signals_daily": float(low_y.sum()),
        "signals_bar": float(low_x.sum()),
        "signals_both": float((low_x & low_y).sum()),
    }


def pct(share: float) -> str:
    return f"{share:.1%}".replace(".", ",")


def report_sessions(sym: str, minutes: pd.DataFrame, b: pd.DataFrame) -> None:
    """Fakta o seancích: sváteční, zkrácené a neúplné."""
    days = sorted(minutes["d"].unique())
    other = [d for d in days if not is_trading_session(d)]
    print(f"== {sym}: seancí s bary {len(days)}, obchodních {len(b)}, ostatních {len(other)}")
    span = minutes[minutes["d"].isin(other[-6:])].groupby("d")["k"].agg(["min", "max"])
    stamps = "; ".join(f"{d} (minuty {r['min']}–{r['max']})" for d, r in span.iterrows())
    print(f"  seance mimo obchodní dny (svátek, posledních 6): {stamps or 'žádná'}")
    early = b[[is_early_close(d) for d in b.index]]
    stamps = "; ".join(
        f"{d} (poslední minuta před settle {int(r.k_last_pre)}, poslední minuta seance"
        f" {int(r.k_last)})"
        for d, r in early.iterrows()
    )
    print(f"  zkrácené seance: {stamps or 'žádná'}")
    late = b[b["k_first"] > 0]
    short = b[b["k_last_pre"] < b["ks"] - 1]
    print(
        f"  první minuta chybí (bar nezačíná v 18:00 ET): {len(late)} seancí"
        f" · poslední minuta před settle chybí: {len(short)}"
        f" · žádná minuta před settle: {int(b['c_settle'].isna().sum())}"
        f" · úplných podle rozvrhu: {int(is_complete(b).sum())}"
    )
    for name, frame in (("pozdní začátek", late), ("chybí konec", short)):
        if len(frame):
            rows = "; ".join(
                f"{d} ({int(r.k_first)}–{int(r.k_last_pre)})" for d, r in frame.tail(5).iterrows()
            )
            print(f"    {name}, posledních 5: {rows}")


def report_variants(b: pd.DataFrame) -> None:
    """Stavby mezi sebou na obchodních seancích aplikace (bez Yahoo)."""
    ok = b.dropna(subset=["c_settle"])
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


def fmt_agreement(a: dict[str, float]) -> str:
    return (
        f"open na tick {a['open_tick']:.0%} · maximum {a['high_tick']:.0%} · minimum"
        f" {a['low_tick']:.0%} · závěr {a['close_tick']:.0%} · |rozdíl IBS| > 0,1 u"
        f" {pct(a['ibs_far'])} · shoda stavu IBS < 0,2 {pct(a['low_state'])}"
        f" (Yahoo {a['signals_daily']:.0f}, stavba {a['signals_bar']:.0f},"
        f" obě {a['signals_both']:.0f}) · shoda stavu IBS > 0,5 {pct(a['high_state'])}"
    )


def report_yahoo(minutes: pd.DataFrame, yahoo: pd.DataFrame) -> None:
    """Stavby proti řadě Yahoo na úplných seancích; zvlášť seance po sváteční seanci Globexu."""
    plain = session_bars(minutes)
    full = plain[is_complete(plain)]
    common = len(plain.join(yahoo, how="inner"))
    print(f"  společných seancí s Yahoo {common}, úplných {len(full.join(yahoo, how='inner'))}")
    for v in VARIANTS:
        print(f"  {v:<6}: {fmt_agreement(agreement(full, yahoo, v))}")
    by_mode = {mode: session_bars(minutes, mode) for mode in HOLIDAY_MODES}
    merged = by_mode["vsechny"]
    after = full.index.intersection(merged.index[merged["merged"]])
    print(f"  seance hned po sváteční seanci Globexu: {len(after)} (stavba hybrid)")
    for mode, bars in by_mode.items():
        bars = bars[is_complete(bars)]
        near = fmt_agreement(agreement(bars.loc[bars.index.intersection(after)], yahoo, "hybrid"))
        print(f"    svátky {mode:<11} jen tyto seance: {near}")
        every = fmt_agreement(agreement(bars, yahoo, "hybrid"))
        print(f"    svátky {mode:<11} všechny seance:  {every}")


def report_jumps(frozen: Any, minutes: pd.DataFrame, limit: int) -> None:
    """Skoky mezi sousedními minutami (roll kontraktu, vadná data nebo pohyb trhu)."""
    jumps = frozen.minute_jumps(minutes)
    print(
        f"  skoky ≥ {frozen.JUMP_REPORT:.1%} mezi sousedními minutami: {len(jumps)}"
        f" (posledních {min(limit, len(jumps))})"
    )
    for ns, r in jumps[-limit:]:
        print(f"    {frozen.fmt_jump(ns, r)}")


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    p.add_argument("--daily-dir", type=Path, required=True, help="denní řady Yahoo (dl_ext/)")
    p.add_argument("--bars-dir", type=Path, default=Path("data/derived"))
    p.add_argument("--from", dest="start", type=dt.date.fromisoformat, default=dt.date(2024, 7, 29))
    p.add_argument("--to", type=dt.date.fromisoformat, default=MEASURED_END)
    p.add_argument("--symbols", nargs="+", default=["ES", "NQ"])
    p.add_argument("--jumps", type=int, default=12, help="kolik posledních skoků vypsat")
    a = p.parse_args(argv)
    if a.to > MEASURED_END:
        raise SystemExit(
            f"--to {a.to} je za koncem změřených dat ({MEASURED_END}); audit dál nečte, protože"
            " tiskne stavy IBS"
        )
    return a


def main() -> None:
    a = parse_args()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(
            encoding="utf-8"
        )  # přesměrovaný výstup na Windows (cp1250) neumí „≥“
    frozen = load_frozen()
    print(f"Audit stavby baru seance, seance {a.start} až {a.to}; žádný obchod ani výnos")
    for sym in a.symbols:
        minutes = frozen.load_minutes(sym, a.bars_dir, a.to)
        minutes = minutes[minutes["d"] >= a.start].reset_index(drop=True)
        plain = session_bars(minutes)
        report_sessions(sym, minutes, plain)
        report_variants(plain)
        bars, _splices = frozen.prepare_daily(sym, a.daily_dir, a.to)
        yahoo = pd.DataFrame(
            {"o_y": bars.o, "h_y": bars.h, "lo_y": bars.lo, "c_y": bars.c},
            index=[d.astype(object) for d in bars.day],
        )
        report_yahoo(minutes, yahoo)
        report_jumps(frozen, minutes, a.jumps)


if __name__ == "__main__":
    main()
