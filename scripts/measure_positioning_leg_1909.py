"""Noha K1 nad opčním positioningem ES a knihy MES / MNQ k cíli Sharpe ≥ 2 (#1909) — jen čtení.

Předregistrace: `docs/research/1909-noha-opcni-positioning.md`, zapsaná 1. 12. 2026 před jediným
během tohoto skriptu na historii. **Po sloučení do `main` se skript nemění:** jiné pravidlo, práh
nebo váha = nový skript a nová předregistrace. Podle těchto pravidel se neobchoduje.
Zmrazené skripty #1901 se jen importují (`measure_portfolio_legs_1901.py`: mřížka seancí, rolly,
nohy `a1_ES`, `fomc_night_NQ`, `s1_NQ` a kniha `K3v`).

Data (produkce, jen čtení): minutové bary `data/derived/ES/bars/` přes mřížku zmrazeného skriptu
(minuta k seance od 18:00 ET; chybějící minuta = plochý bar na posledním close) a úrovně řetězu
0DTE `data/derived/ES/{YYYYMMDD}/levels/{den}.parquet` (expirace = den seance; sloupce `ts_min`,
`flip`, `total_gex`; engine je zapisuje každou minutu). Opční data jsou jen vstup pravidla,
měří se jen futures MES a MNQ.

Pravidlo K1 (1 MES, nejvýš 1 obchod denně):
  1. Den: obchodní seance, ne zkrácená, bar 15:29 ET je v datech; bez rollu s prvním barem
     nového kontraktu po 9:30 a nejpozději v 16:00 ET.
  2. P = close baru 15:29 ET (cena v 15:30:00). C = close poslední minuty RTH bezprostředně
     předchozí obchodní seance (15:59 ET, ve zkrácené 12:59 ET), převedený do cen kontraktu dne;
     seance musí mít v posledních 5 minutách RTH aspoň jeden bar. Chybí-li C nebo P = C, den je
     bez obchodu.
  3. Režim = `setups.gex_regime(P, flip, total_gex)` z posledního řádku levels se štítkem
     15:24 až 15:28 ET. Řádek se štítkem 15:29 vzniká až po 15:29:10 a čas zápisu se neukládá,
     proto se nečte. Bez řádku v okně je režim neurčený.
  4. Režim „positive" → vstup proti pohybu P − C (P > C short, P < C long) za open baru 15:30 ET.
  5. Stop 10 b od vstupu (50 $ na 1 MES, ADR-0038), pevný. Kontrola každou minutu 15:30–15:59 ET
     na high / low; plnění za cenu stopu, a otevře-li bar až za stopem, za jeho open.
  6. Jinak výstup za open baru 16:00 ET.
  7. Čisté USD = (hrubé body − 0,744 b) × 5 $; denní řada přes všechny obchodní dny včetně nul.
Vedlejší varianty (vykazují se vždy, o ničem nerozhodují):
  (a) totéž při režimu „negative";  (b) totéž bez podmínky režimu (každý den, který projde 1–2;
  vykazuje se i od první seance barů, kde úrovně 0DTE ještě nejsou).
Výběr dne používá jen údaje známé v 15:30:00 ET. Chybí-li po vstupu bary (méně než 28 z 30
minut 15:30–15:59 ET nebo bar 16:00 ET), obchod se počítá z mřížky a vypíše se mezi výhradami.

Knihy (celé mikro kontrakty; váhy jsou poměr rizika, ne účet):
  kniha MES = 2× `a1_ES` + w× K1, w = max(1, ⌊2 σ(a1_ES) / σ(K1) + 0,5⌋); σ = směrodatná odchylka
     denních čistých USD 1 mikra do HISTORY_TO včetně nul: `a1_ES` od první seance barů, K1 od
     HISTORY_FROM. Váha z běhu na historii se zapíše do předregistrace a dál se nemění
     (`--weight`, kdyby přepis starých dat dal jiné číslo).
  kniha MNQ = 5× `fomc_night_NQ` + 1× `s1_NQ` (beze změny, váhy z `K3v`).
  Doplňkově: `K3v` a `K3v` + w× K1 (společná kniha ES + NQ není cíl), kniha MES 2 : 1.

Statistika: Sharpe = Ø / σ denních čistých USD × √252, chyba podle Lo (2002) jako ve zmrazeném
skriptu. Hlavní testy jsou v #1909 nejvýš tři (kniha MES, kniha MNQ, kniha MES s případnou druhou
hypotézou), proto jednostranně α = 0,05 / 3, z = 2,128:
  „SR > 0 doloženo"  = SR − z × SE(SR) > 0;   „SR > 2 doloženo" = SR − z × SE(SR) > 2;
  „SR ≥ 2 zamítnuto" = SR < 2 − z × SE(2);    „kolaps" = t denního průměru < −1,96.
Kontrolní body 60 / 126 / 252 / 504 / 756 obchodních dnů od FORWARD_FROM, závazné 252 / 504 / 756.
Přínos positioningu (vedlejší): Welchovo t rozdílu Ø čistých bodů obchodu K1 − (a) ≥ 1,645.
Po běhu na historii: Ø denních USD K1 ≤ 0 → hypotéza končí a dopředně se neměří.

Kalendář a rolly jako u zmrazeného skriptu (CSV `ts_event,name`; `--roll [SYM=]UTC`); výhrady
k barům (skoky, neúplné seance, rolly) vypisuje zmrazený skript nad stejným obdobím.
Spuštění z kořene repa:
  uv run python scripts/measure_positioning_leg_1909.py --calendar usd_high.csv \
      --from 2026-07-20 --to 2026-12-01                 # jediný běh na historii
  uv run python scripts/measure_positioning_leg_1909.py --calendar usd_high.csv \
      --from 2026-12-02 --to 2027-12-02 --roll …        # kontrolní bod
"""

from __future__ import annotations

import argparse
import datetime as dt
import math
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from statistics import NormalDist

import numpy as np
import pandas as pd
from measure_intraday_candidates_1901 import DATA, cost_points, point_usd
from measure_portfolio_legs_1901 import (
    BALANCED,
    BINDING,
    CHECKPOINTS,
    K_EARLY,
    K_FILL,
    K_OPEN,
    TARGET_SR,
    Events,
    Grid,
    check_fomc_coverage,
    parse_roll,
    run,
    sr_se,
    stat,
)

from gexlens_engine.compute.settle import is_trading_session, us_open_ts
from gexlens_engine.compute.setups import gex_regime

SYM = "ES"
HISTORY_FROM = dt.date(2026, 7, 20)  # první den s úrovněmi 0DTE v datech
HISTORY_TO = dt.date(2026, 12, 1)  # poslední seance jediného běhu na historii
FORWARD_FROM = dt.date(2026, 12, 2)  # první dopředná seance; kontrolní body se počítají odtud
K_DECIDE = K_OPEN + 360  # bar 15:30 ET; rozhoduje se na close baru K_DECIDE − 1
LEVELS_MIN = (354, 358)  # štítky levels 15:24 až 15:28 ET v minutách od 9:30 ET
CLOSE_WINDOW = 5  # předchozí close: aspoň jeden bar v posledních 5 minutách RTH
STOP_POINTS = 10.0  # 50 $ na 1 MES (ADR-0038); nezvětšuje se
MIN_CLOSE_BARS = 28  # z 30 minut 15:30–15:59 ET; méně = výhrada u obchodu
MAIN_TESTS = 3  # kniha MES, kniha MNQ, kniha MES s případnou druhou hypotézou #1909
Z_MAIN = NormalDist().inv_cdf(1 - 0.05 / MAIN_TESTS)
Z_SIDE = 1.645  # vedlejší kritérium přínosu positioningu, jednostranně 95 %
A1_WEIGHT = BALANCED["a1_ES"]
MNQ_BOOK = {leg: BALANCED[leg] for leg in ("fomc_night_NQ", "s1_NQ")}

LevelsReader = Callable[[dt.date], pd.DataFrame | None]


@dataclass(frozen=True)
class Trade:
    day: dt.date
    side: int  # +1 long, −1 short (proti pohybu od předchozího close)
    regime: str | None  # „positive" / „negative" / None = neurčený
    has_levels: bool  # v okně 15:24–15:28 ET byl řádek levels
    entry: float
    exit: float
    stopped: bool
    thin: bool  # po vstupu chybí bary — výhrada

    @property
    def gross(self) -> float:
        return self.side * (self.exit - self.entry)


# ── data ─────────────────────────────────────────────────────────────────────
def read_levels(day: dt.date) -> pd.DataFrame | None:
    """Úrovně řetězu 0DTE dne (expirace = den seance); None = partice neexistuje."""
    path = DATA / SYM / day.strftime("%Y%m%d") / "levels" / f"{day.isoformat()}.parquet"
    if not path.exists():
        return None
    return pd.read_parquet(path, columns=["ts_min", "flip", "total_gex"])


def levels_at_decision(lv: pd.DataFrame | None, day: dt.date) -> tuple[float | None, float] | None:
    """Flip a TotalGEX z posledního řádku se štítkem 15:24–15:28 ET; None = v okně nic není."""
    if lv is None or lv.empty:
        return None
    open_ts = pd.Timestamp(us_open_ts(day))
    first, last = (open_ts + pd.Timedelta(minutes=m) for m in LEVELS_MIN)
    rows = lv[(lv["ts_min"] >= first) & (lv["ts_min"] <= last)].sort_values("ts_min")
    if rows.empty:
        return None
    row = rows.iloc[-1]
    flip = None if pd.isna(row["flip"]) else float(row["flip"])
    total = 0.0 if pd.isna(row["total_gex"]) else float(row["total_gex"])
    return flip, total


def presence(raw: pd.DataFrame, grid: Grid) -> np.ndarray:
    """Které minuty mřížky mají v datech skutečný bar (mřížka chybějící minuty vyplňuje)."""
    pos = {d: i for i, d in enumerate(grid.dates)}
    out = np.zeros(grid.c.shape, dtype=bool)
    out[raw["d"].map(pos).to_numpy(int), raw["k"].to_numpy(int)] = True
    return out


# ── pravidlo ─────────────────────────────────────────────────────────────────
def previous_close(grid: Grid, present: np.ndarray, i: int) -> float | None:
    """Close poslední minuty RTH bezprostředně předchozí obchodní seance v cenách seance i."""
    day = grid.dates[i] - dt.timedelta(days=1)
    while not is_trading_session(day):
        day -= dt.timedelta(days=1)
    j = i - 1
    while j >= 0 and grid.dates[j] > day:
        j -= 1
    if j < 0 or grid.dates[j] != day:
        return None
    end = K_EARLY if grid.early_close[j] else K_FILL
    if not present[j, end - CLOSE_WINDOW : end].any():
        return None
    return grid.conv(float(grid.c[j, end - 1]), j, i)


def stop_exit(
    side: int, op: np.ndarray, hi: np.ndarray, lo: np.ndarray, exit_px: float
) -> tuple[float, bool]:
    """Výstupní cena a příznak stopu; vstup = open prvního baru, stop STOP_POINTS od vstupu."""
    stop_px = float(op[0]) - side * STOP_POINTS
    for j in range(len(op)):
        if j and side * (float(op[j]) - stop_px) <= 0:  # bar otevřel až za stopem
            return float(op[j]), True
        worst = float(lo[j]) if side == 1 else float(hi[j])
        if side * (worst - stop_px) <= 0:
            return stop_px, True
    return exit_px, False


def find_trades(
    grid: Grid, present: np.ndarray, levels: LevelsReader
) -> tuple[list[Trade], Events]:
    """Obchody varianty (b) s režimem dne; K1 a (a) jsou její podmnožiny podle režimu."""
    mixed = {r.boundary for r in grid.rolls if K_OPEN < r.k <= K_FILL}
    window = slice(K_DECIDE, K_FILL)
    trades: list[Trade] = []
    events: Events = []
    for i, day in enumerate(grid.dates):
        if not grid.is_session[i] or grid.early_close[i]:
            continue
        if day in mixed:
            events.append((day, "vyřazeno — roll mezi 9:30 a 16:00 ET"))
            continue
        if not present[i, K_DECIDE - 1]:
            events.append((day, "bez obchodu — chybí bar 15:29 ET"))
            continue
        prev = previous_close(grid, present, i)
        if prev is None:
            events.append((day, "bez obchodu — předchozí seance bez barů v závěru RTH"))
            continue
        price = float(grid.c[i, K_DECIDE - 1])
        if price == prev:
            events.append((day, "bez obchodu — cena v 15:30 ET = předchozí close"))
            continue
        side = -1 if price > prev else 1
        found = levels_at_decision(levels(day), day)
        regime = None if found is None else gex_regime(price, found[0], found[1])
        exit_px, stopped = stop_exit(
            side,
            grid.o[i, window],
            grid.h[i, window],
            grid.lo[i, window],
            float(grid.o[i, K_FILL]),
        )
        thin = int(present[i, window].sum()) < MIN_CLOSE_BARS or not present[i, K_FILL]
        trades.append(
            Trade(
                day=day,
                side=side,
                regime=regime,
                has_levels=found is not None,
                entry=float(grid.o[i, K_DECIDE]),
                exit=exit_px,
                stopped=stopped,
                thin=bool(thin),
            )
        )
    return trades, events


def daily_usd(trades: list[Trade], days: list[dt.date], regime: str | None) -> pd.Series:
    """Čisté denní USD 1 MES; `regime` None = bez podmínky režimu (varianta b)."""
    cost, usd = cost_points(SYM), point_usd(SYM)
    out = pd.Series(0.0, index=days)
    known = set(days)
    for t in trades:
        if t.day in known and (regime is None or t.regime == regime):
            out[t.day] += (t.gross - cost) * usd
    return out


# ── vyhodnocení ──────────────────────────────────────────────────────────────
def leg_weight(sigma_base: float, sigma_leg: float) -> int | None:
    """Celé kontrakty nové nohy, aby nesla stejné denní riziko jako základ knihy."""
    if not (sigma_base > 0 and sigma_leg > 0):
        return None
    return max(1, math.floor(sigma_base / sigma_leg + 0.5))


def sharpe(x: np.ndarray) -> float | None:
    if len(x) < 3 or x.std(ddof=1) == 0:
        return None
    return float(x.mean() / x.std(ddof=1) * math.sqrt(252))


def criteria(x: np.ndarray, z: float = Z_MAIN) -> str:
    """Kritéria předregistrace #1909 (docstring modulu, „Statistika")."""
    sr = sharpe(x)
    if sr is None:
        return "kritéria až od 3 dnů s nenulovým rozptylem"
    n = len(x)
    lower = sr - z * sr_se(sr, n)
    reject_at = TARGET_SR - z * sr_se(TARGET_SR, n)
    return (
        f"SR > 0 {'doloženo' if lower > 0 else 'nedoloženo'} (dolní mez {lower:+.2f})"
        f" · SR ≥ 2 {'ZAMÍTNUTO' if sr < reject_at else 'nezamítnuto'} (práh {reject_at:+.2f})"
        f" · SR > 2 {'doloženo' if lower > TARGET_SR else 'nedoloženo'}"
        f" · kolaps {'ANO' if sr * math.sqrt(n / 252) < -1.96 else 'ne'}"
    )


def welch_t(a: np.ndarray, b: np.ndarray) -> float | None:
    """t rozdílu průměrů dvou nezávislých vzorků s různým rozptylem."""
    if len(a) < 2 or len(b) < 2:
        return None
    var = a.var(ddof=1) / len(a) + b.var(ddof=1) / len(b)
    return None if var == 0 else float((a.mean() - b.mean()) / math.sqrt(var))


def checkpoint_dates() -> dict[int, dt.date]:
    """Datum n-té obchodní seance od FORWARD_FROM pro každý kontrolní bod."""
    out: dict[int, dt.date] = {}
    n, day = 0, FORWARD_FROM
    while n < CHECKPOINTS[-1]:
        if is_trading_session(day):
            n += 1
            if n in CHECKPOINTS:
                out[n] = day
        day += dt.timedelta(days=1)
    return out


def run_role(start: dt.date | None, end: dt.date, n_days: int) -> str:
    if start == HISTORY_FROM and end == HISTORY_TO:
        return "jediný běh na historii: popis, ne důkaz; řádky kritérií nejsou verdikt"
    if start != FORWARD_FROM:
        return "mimo předregistrovaná období, řádky kritérií nejsou verdikt"
    if n_days in BINDING:
        return "závazný kontrolní bod"
    if n_days in CHECKPOINTS:
        return "kontrolní bod, rozhoduje jen kolaps"
    return "mimo kontrolní bod, řádky kritérií nejsou verdikt"


def trade_line(name: str, trades: list[Trade]) -> str:
    if not trades:
        return f"{name:<4} obchodů   0"
    net = np.array([t.gross for t in trades]) - cost_points(SYM)
    stops = sum(t.stopped for t in trades)
    head = f"{name:<4} obchodů {len(net):>3} · stop {stops:>3}× · Ø {net.mean():+6.2f} b"
    if len(net) < 2 or net.std(ddof=1) == 0:
        return head
    t = net.mean() / net.std(ddof=1) * math.sqrt(len(net))
    return f"{head} · t {t:+5.2f} · kladných {(net > 0).mean():4.0%}"


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    ap.add_argument("--calendar", type=Path, required=True, help="CSV ts_event,name (High USD)")
    ap.add_argument("--from", dest="start", type=dt.date.fromisoformat, default=None)
    ap.add_argument("--to", dest="end", type=dt.date.fromisoformat, default=None)
    ap.add_argument("--roll", action="append", type=parse_roll, default=[], metavar="[SYM=]UTC")
    ap.add_argument(
        "--roll-unchecked", action="append", type=parse_roll, default=[], metavar="[SYM=]UTC"
    )
    ap.add_argument("--weight", type=int, default=None, help="váha K1 zapsaná v předregistraci")
    ap.add_argument("--events", action="store_true", help="vypsat každý obchod v období")
    args = ap.parse_args()
    rolls = [(s, t, True) for s, t in args.roll] + [(s, t, False) for s, t in args.roll_unchecked]
    res = run(args.calendar, args.end, rolls, pd.Timestamp.now("UTC"))
    all_days = list(res.series["a1_ES"].index)
    check_fomc_coverage(all_days, [d for d, _ in res.events["fomc_night_NQ"]])
    days = [d for d in all_days if args.start is None or d >= args.start]
    if not days:
        raise SystemExit("V období není žádný dokončený obchodní den")
    start, end = days[0], days[-1]
    role = run_role(args.start, end, len(days))
    marks = " · ".join(f"{n}: {d}" for n, d in checkpoint_dates().items())
    print(f"Období {start} – {end}: {len(days)} obchodních dnů — {role}")
    print(f"Kontrolní body od {FORWARD_FROM} (obchodních dnů: datum): {marks}")

    grid = res.grids[SYM]
    trades, events = find_trades(grid, presence(res.raws[SYM], grid), read_levels)
    a1 = res.series["a1_ES"]
    k1 = daily_usd(trades, all_days, "positive")
    side_a = daily_usd(trades, all_days, "negative")
    side_b = daily_usd(trades, all_days, None)

    hist = [d for d in all_days if d <= HISTORY_TO]
    hist_k1 = [d for d in hist if d >= HISTORY_FROM]
    sigma_a1 = float(a1.loc[hist].std(ddof=1)) if len(hist) > 2 else 0.0
    sigma_k1 = float(k1.loc[hist_k1].std(ddof=1)) if len(hist_k1) > 2 else 0.0
    computed = leg_weight(A1_WEIGHT * sigma_a1, sigma_k1)
    weight = args.weight if args.weight is not None else computed
    whole = bool(hist) and hist[-1] == HISTORY_TO
    print(
        f"Váha K1 v knize MES: {weight if weight is not None else 'nejde určit'}"
        f" (ze vzorce {computed}; σ {A1_WEIGHT}× a1_ES {A1_WEIGHT * sigma_a1:.1f} $/den za "
        f"{len(hist)} dnů, σ K1 {sigma_k1:.1f} $/den za {len(hist_k1)} dnů do {HISTORY_TO}"
        f"{'' if whole else ' — okno historie není celé'})"
    )

    inside = [t for t in trades if start <= t.day <= end]
    by_regime = {r: [t for t in inside if t.regime == r] for r in ("positive", "negative", None)}
    no_rows = [t.day for t in inside if not t.has_levels]
    print(f"\n== Data K1 ({SYM})")
    print(
        f"   dnů s rozhodnutím {len(inside)} z {len(days)} · režim kladný "
        f"{len(by_regime['positive'])} / záporný {len(by_regime['negative'])} / neurčený "
        f"{len(by_regime[None])} (z toho bez řádku levels 15:24–15:28 ET: {len(no_rows)})"
    )
    print(f"   bez řádku levels: {', '.join(str(d) for d in no_rows) or 'žádný'}")
    skipped = [(d, text) for d, text in events if start <= d <= end]
    print("\n== Výhrady k datům (verdikt platí, až je každá vysvětlená v #1909)")
    caveats = [f"{d} {text}" for d, text in skipped]
    caveats += [f"{t.day} obchod s neúplnými bary 15:30–16:00 ET" for t in inside if t.thin]
    for line in caveats or ["žádná"]:
        print(f"   {line}")

    def x(series: pd.Series) -> np.ndarray:
        return series.loc[days].to_numpy(float)

    print("\n== Noha a varianty (čisté USD, 1 MES)")
    for name, daily in (("K1", k1), ("(a)", side_a), ("(b)", side_b)):
        print(f"   {name:<16} {stat(x(daily))}")
    full = side_b.loc[[d for d in all_days if d <= end]].to_numpy(float)
    print(f"   {'(b) od 1. seance':<16} {stat(full)}  [od {all_days[0]}]")
    print("   " + trade_line("K1", by_regime["positive"]))
    print("   " + trade_line("(a)", by_regime["negative"]))
    print("   " + trade_line("(b)", inside))
    cost = cost_points(SYM)
    net_k1 = np.array([t.gross - cost for t in by_regime["positive"]])
    net_a = np.array([t.gross - cost for t in by_regime["negative"]])
    t_diff = welch_t(net_k1, net_a)
    if t_diff is None:
        print("   přínos positioningu: nejde spočítat (méně než 2 obchody nebo nulový rozptyl)")
    else:
        shown = "doložen" if t_diff >= Z_SIDE else "nedoložen"
        print(
            f"   přínos positioningu: Ø K1 − Ø (a) = {net_k1.mean() - net_a.mean():+.2f} b, "
            f"t {t_diff:+.2f} — {shown} (práh {Z_SIDE})"
        )

    mnq = pd.Series(0.0, index=all_days)
    for leg, w in MNQ_BOOK.items():
        mnq = mnq + w * res.series[leg]
    mes_name = f"kniha MES {A1_WEIGHT} : {weight}"
    books: dict[str, pd.Series] = {}
    for leg in ("a1_ES", "fomc_night_NQ", "s1_NQ"):
        books[leg] = res.series[leg]
    if weight is not None:
        books[mes_name] = A1_WEIGHT * a1 + weight * k1
    books[f"kniha MES {A1_WEIGHT} : 1"] = A1_WEIGHT * a1 + k1
    books["kniha MNQ 5 : 1"] = mnq
    books["K3v"] = res.series["K3v"]
    if weight is not None:
        books["K3v + w× K1"] = res.series["K3v"] + weight * k1
    print("\n== Nohy po 1 mikru a knihy (čisté USD)")
    for name, daily in books.items():
        print(f"   {name:<16} {stat(x(daily))}")
    xa, xk = x(a1), x(k1)
    both = int(((xa != 0) & (xk != 0)).sum())
    if xa.std() > 0 and xk.std() > 0:
        corr = float(np.corrcoef(xa, xk)[0, 1])
        print(f"   korelace K1 × a1_ES {corr:+.3f} (dnů, kdy jsou aktivní obě: {both})")
    else:
        print("   korelace K1 × a1_ES nejde (nulový rozptyl)")

    print(f"\n== Kritéria předregistrace (z = {Z_MAIN:.3f}) — {role}")
    main_rows = [("kniha MNQ 5 : 1", mnq), ("a1_ES (kniha MES bez K1)", a1), ("K1 (popisně)", k1)]
    if weight is not None:
        main_rows.insert(0, (mes_name, books[mes_name]))
    for name, daily in main_rows:
        print(f"   {name:<24} {criteria(x(daily))}")

    if args.start == HISTORY_FROM and end == HISTORY_TO:
        mean = float(k1.loc[days].mean())
        ends = mean <= 0
        print("\n== Pravidlo po běhu na historii")
        print(
            f"   Ø denních USD K1 {mean:+.2f} $ → "
            f"{'hypotéza K1 končí, dopředně se neměří' if ends else 'K1 se měří dopředně'}"
        )

    if args.events:
        print("\n== Obchody v období (varianta b; K1 = režim positive)")
        usd = point_usd(SYM)
        for t in inside:
            print(
                f"   {t.day} {'long ' if t.side == 1 else 'short'} {t.regime or 'neurčený':<9}"
                f" {t.entry:.2f} → {t.exit:.2f}{' stop' if t.stopped else ''}"
                f" {(t.gross - cost) * usd:+.0f} $"
            )


if __name__ == "__main__":
    main()
