"""Dopředné měření nohou portfolia z výzkumu Sharpe > 2 (#1901, varianta B) — jen čtení.

Předregistrace: `docs/research/1901-dopredne-mereni-noh.md`; původ pravidel a jediný běh holdoutu:
`docs/research/1901-portfolio-sharpe2-holdout.md`. Pravidla jsou zmrazená nad daty do 25. 11. 2026.
**Po sloučení do `main` se skript nemění** (otisk blobu je v předregistraci): vyhodnocení je týž
kód s `--from 2026-11-26`. Jiná pravidla = nový skript a nová předregistrace, ne úprava tohoto.
Podle pravidel se neobchoduje (`a1_ES` nemá stop, do rozpočtu ADR-0038 se nevejde).

Nohy (1 mikro kontrakt, čisté USD; náklad round-trip = `cost_points` zmrazeného skriptu #1901):
  a1_ES          swing po slabém závěru, jen long, 1 MES. Denní svíčka seance z RTH (O = 9:30,
                 H/L = 9:30–16:00, C = 16:00 ET; obchodní dny s ≥ 200 minutami RTH), řada navázaná
                 poměrem close/close s odečtenou mezerou rollu. Stavy po každé svíčce:
                   IBS      flat → long při IBS < 0,2; long → flat při IBS > 0,8
                   RSI2     flat → long při RSI(2) < 10 a C > SMA(200); long → flat při C > SMA(5)
                   3× RSI   flat → long při RSI(5) < 30, třech poklesech RSI(5) po sobě,
                            RSI(5)[t−3] < 60 a C > SMA(200); long → flat při RSI(5) > 50
                   pondělí  zapnuto na jednu svíčku, když je pondělí a C < předchozí C
                 Long, když jsou zapnuté aspoň 2 stavy ze 4. Pozice podle stavu po svíčce seance i
                 se drží od 16:00 ET seance i do 16:00 ET další seance; příkazy jen v plné seanci
                 (≥ 380 minut RTH, ne zkrácená), jinak se pozice nese. Bez stopu.
                 Výzkum zahříval indikátory historií ETF; tady jen futures od 7/2024 — pravidla
                 jsou poměrová, shoda denní řady s výzkumem je v předregistraci.
  fomc_night_NQ  noc před FOMC, long 1 MNQ: vstup v 16:00 ET (13:00 ET ve zkrácené seanci)
                 poslední seance s hotovostním trhem (≥ 200 minut RTH) před dnem řádku
                 „FOMC Statement" kalendáře, výstup v 9:30 ET dne FOMC. Bez stopu, bez filtru.
  s1_NQ          momentum z pásma šumu s tvrdým stopem 50 b, 1 MNQ: funkce `s1` zmrazeného
                 `measure_intraday_candidates_1901.py` beze změny, tady jen součet po dnech.
Knihy: K2  = a1_ES + fomc_night_NQ (dvojice složená až po holdoutu),
       K3  = K2 + s1_NQ (1 mikro na nohu; 80 % rozptylu nese s1_NQ),
       K3v = 2× a1_ES + 5× fomc_night_NQ + 1× s1_NQ — váhy ≈ 1/σ denních USD nohou do
             25. 11. 2026 (109 / 48 / 242 $); hlavní test cíle Sharpe > 2. Míra efektu, ne
             účet: marže ani propad se do 5 000 $ nevejdou.

Mřížka seance: řádek = seance Globexu (den = datum ET + 6 h), 1380 minut od 18:00 ET (k = 930 je
9:30, k = 1320 je 16:00); chybějící minuta = plochý bar na posledním close. Vyhodnocují se jen
dokončené seance (konec 17:00 ET). Denní řada = všechny obchodní dny (`is_trading_session`) od
první seance v barech NQ po poslední dokončenou, včetně nul a dnů bez barů; výsledek seance bez
US trhu padá na nejbližší další obchodní den.

Rolly: bary nenesou kontrakt, takže hranice rollu je vstup, ne odhad. Devět rollů do 9/2026 je
v `KNOWN_ROLLS` (seance otevírá na novém kontraktu); další se deklarují `--roll [SYM=]<UTC čas
prvního baru nového kontraktu>` podle logu enginu (bez restartu přepíná minutu po settle, tedy
kolem 16:01 ET osm dní před expirací). Každá hranice se ověří na datech (mezera +0,6 … +1,6 %
ceny) a skript skončí chybou, když data přejdou kvartální expiraci bez deklarovaného rollu nebo
když je v okně 14 dní před expirací nedeklarovaný skok téže velikosti (tržní gap od rollu podle
velikosti nepoznáš). Skutečný roll s mezerou mimo pásmo (mezera = kalendářní spread + pohyb trhu
mezi posledním barem starého a prvním barem nového kontraktu) se deklaruje `--roll-unchecked`:
pásmo se nekontroluje, hranice musí ležet 14 dní před až 7 dní po expiraci a výstup ji vede mezi
výhradami. Roll uvnitř seance: bary seance před hranicí se převedou do cen nového kontraktu
(hranice po 16:00 ET: bary za ní do cen starého a roll se počítá k další seanci). Držení přes
roll stojí jeden round-trip navíc.

Statistika: Sharpe = Ø / σ denních USD × √252; směrodatná chyba √((1 + SR²/504) × 252 / n)
(Lo 2002, nezávislé dny), tj. ≈ 1/√roky. Kritéria předregistrace (jednostranně 95 %):
  „SR > 0 doloženo"  dolní mez SR − 1,645 × SE > 0
  „SR ≥ 2 zamítnuto" SR < 2 − 1,645 × SE(2)
  „SR > 2 doloženo"  dolní mez > 2
  „kolaps"           t denního průměru < −1,96
Kontrolní body = 60 / 126 / 252 / 504 / 756 obchodních dnů od `--from 2026-11-26`; závazný verdikt
jen při 252 / 504 / 756, v ostatních rozhoduje jen kolaps. Jinde řádky kritérií verdikt nejsou.

Výhrady k datům (oddíl výstupu): roll bez kontroly pásma, skok ≥ 0,5 % uvnitř seance mimo roll,
obchodní den bez barů nebo s neúplnou RTH (pod 380 minut, ve zkrácené seanci pod 200) a seance NQ
bez baru 9:30 ET (zmrazená `s1` pak mlčí ten den a 14 dalších seancí). Běh nezastaví; verdikt
platí až po jejich vysvětlení.
Náklad a USD za bod se berou z enginu a skript skončí chybou, když se liší od hodnot ze dne
zmrazení (MNQ 1,11 b a 2 $, MES 0,744 b a 5 $).

Kalendář (CSV `ts_event,name`; jen SELECT nad `news_events`) — týž export jako u zmrazeného skriptu:
  docker exec gex-postgres-1 psql -U gexlens -d gexlens -c "COPY (SELECT ts_event,
    coalesce(raw->>'name', raw->>'title') AS name FROM news_events WHERE source = 'forexfactory'
    AND coalesce(raw->>'country', raw->>'currency') = 'USD'
    AND lower(coalesce(raw->>'impact', raw->>'impactName')) = 'high' ORDER BY ts_event)
    TO STDOUT WITH CSV HEADER" > usd_high.csv
Spuštění z kořene repa (data produkce jen čte); kontrolní bod vždy s `--to <datum bodu>`:
  uv run python scripts/measure_portfolio_legs_1901.py --calendar usd_high.csv --from 2026-11-26
  uv run python scripts/measure_portfolio_legs_1901.py --calendar usd_high.csv --from 2026-11-26 \
      --to 2027-02-24 --roll 2026-12-10T21:01
"""

from __future__ import annotations

import argparse
import datetime as dt
import math
import sys
from dataclasses import dataclass
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
from measure_intraday_candidates_1901 import (
    DATA,
    LOOKBACK,
    add_features,
    build_days,
    cost_points,
    load_catalyst_days,
    point_usd,
    s1,
)

from gexlens_engine.compute.expiry_calendar import next_quarterly_expiry
from gexlens_engine.compute.settle import is_early_close, is_trading_session

ET = ZoneInfo("America/New_York")
SYMBOLS = ("NQ", "ES")
N = 1380  # minut seance Globexu 18:00–17:00 ET
K_OPEN, K_FILL, K_EARLY = 930, 1320, 1140  # 9:30, 16:00 a 13:00 ET
MIN_RTH_BARS, FULL_RTH_BARS = 200, 380
IBS_LO, IBS_HI = 0.2, 0.8
RSI2_ENTER, SMA_TREND, SMA_EXIT = 10.0, 200, 5
NEED = 2
FOMC_EVENT = "FOMC Statement"
FOMC_MAX_GAP_SESSIONS = 45  # mezi FOMC je nejvýš ~35 seancí; delší mezera = díra v kalendáři
# seance, které otevírají na novém kontraktu (z dat, ověřuje se mezerou při každém běhu)
KNOWN_ROLLS = tuple(
    dt.date.fromisoformat(x)
    for x in (
        "2024-09-20",
        "2024-12-18",
        "2025-03-21",
        "2025-06-19",
        "2025-09-19",
        "2025-12-17",
        "2026-03-20",
        "2026-06-18",
        "2026-09-17",
    )
)
ROLL_MIN, ROLL_MAX = 0.006, 0.016  # mezera rollu / cena; známé rolly 0,83–1,38 %
ROLL_WINDOW = dt.timedelta(days=14)
ROLL_LATE = dt.timedelta(days=7)  # první bar nového kontraktu nejpozději 7 dní po expiraci
JUMP_REPORT = 0.005
OHLC = ["open", "high", "low", "close"]
Z95 = 1.645
TARGET_SR = 2.0
# celé mikro kontrakty v poměru 1/σ denních USD nohou do 25. 11. 2026 (zmrazeno 28. 11. 2026)
BALANCED = {"a1_ES": 2, "fomc_night_NQ": 5, "s1_NQ": 1}
FORWARD_FROM = dt.date(2026, 11, 26)  # začátek dopředného měření; kontrolní body se počítají odtud
CHECKPOINTS = (60, 126, 252, 504, 756)  # obchodní dny od FORWARD_FROM; kolaps v každém
BINDING = (252, 504, 756)  # závazný verdikt K3v
# round-trip v bodech a USD za bod v den zmrazení; jiné hodnoty enginu = jiné měření
COST_POINTS = {"NQ": 1.11, "ES": 0.744}
POINT_USD = {"NQ": 2.0, "ES": 5.0}

Events = list[tuple[dt.date, str]]
Declared = tuple[str | None, pd.Timestamp, bool]  # symbol, první bar, kontrolovat pásmo mezery


@dataclass(frozen=True)
class Roll:
    first_bar: pd.Timestamp  # první bar nového kontraktu (UTC)
    boundary: dt.date  # seance, ve které k přechodu došlo
    session: dt.date | None  # seance vedená jako „otevírá na novém kontraktu"
    k: int  # minuta seance prvního baru nového kontraktu
    gap: float  # body
    ratio: float
    checked: bool  # mezera prošla pásmem ROLL_MIN … ROLL_MAX
    pause_min: int  # minut od posledního baru starého kontraktu


@dataclass
class Grid:
    sym: str
    dates: list[dt.date]
    o: np.ndarray
    h: np.ndarray
    lo: np.ndarray
    c: np.ndarray
    rth_bars: np.ndarray
    is_session: np.ndarray
    early_close: np.ndarray
    ok_rth: np.ndarray
    roll: np.ndarray  # seance otevírá na novém kontraktu
    adj: np.ndarray  # součet mezer rollů PO seanci
    rolls: list[Roll]
    unused: list[pd.Timestamp]  # deklarované rolly za posledním barem

    @property
    def n(self) -> int:
        return len(self.dates)

    def conv(self, px: float, j: int, i: int) -> float:
        """Cena ze seance j v cenách kontraktu seance i."""
        return float(px + self.adj[j] - self.adj[i])


# ── data ─────────────────────────────────────────────────────────────────────
def load_bars(sym: str, cutoff: dt.date) -> pd.DataFrame:
    files = sorted((DATA / sym / "bars").glob("*.parquet"))
    if not files:
        raise SystemExit(f"Žádné bary v {DATA / sym / 'bars'} (spouštět z kořene repa)")
    df = pd.concat(pd.read_parquet(p, columns=["ts_min", *OHLC]) for p in files)
    df = df.drop_duplicates("ts_min").sort_values("ts_min")
    et = df["ts_min"].dt.tz_convert(ET)
    df["d"] = (et + pd.Timedelta(hours=6)).dt.date
    df["k"] = ((et.dt.hour * 60 + et.dt.minute) - 18 * 60) % 1440
    df = df[(df["k"] < N) & (df["d"] <= cutoff)].reset_index(drop=True)
    if df.empty:
        raise SystemExit(f"{sym}: žádné bary do {cutoff}")
    return df


def jump_rows(df: pd.DataFrame, lo: float) -> pd.DataFrame:
    """Skoky open[t+1] / close[t] − 1 mezi sousedními bary s |skokem| ≥ lo."""
    r = df["open"].to_numpy(float)[1:] / df["close"].to_numpy(float)[:-1] - 1
    idx = np.nonzero(np.abs(r) >= lo)[0] + 1
    out = df.iloc[idx][["ts_min", "d", "k"]].copy()
    out["jump"] = r[idx - 1]
    d = df["d"].to_numpy()
    out["inside"] = d[idx] == d[idx - 1]  # předchozí bar je z téže seance
    return out


def fmt_jumps(rows: pd.DataFrame) -> str:
    return (
        "; ".join(
            f"{t.ts_min:%Y-%m-%d %H:%M} UTC (seance {t.d}, k={t.k}) {t.jump:+.2%}"
            for t in rows.itertuples()
        )
        or "žádný"
    )


def apply_rolls(
    sym: str, df: pd.DataFrame, declared: list[tuple[pd.Timestamp, bool]]
) -> tuple[pd.DataFrame, list[Roll], list[pd.Timestamp]]:
    """Ověří hranice rollů na datech a seanci s rollem uvnitř převede do cen jednoho kontraktu.

    Třetí položka = deklarované hranice za posledním barem (nepoužité, typicky běh s `--to`).
    """
    firsts = df.groupby("d")["ts_min"].min()
    last_date, last_ts = df["d"].iloc[-1], df["ts_min"].iloc[-1]
    boundaries: list[tuple[pd.Timestamp, bool]] = []
    for d in KNOWN_ROLLS:
        if d > last_date:
            continue
        if d not in firsts.index:
            raise SystemExit(f"{sym}: seance známého rollu {d} v datech chybí")
        boundaries.append((firsts[d], True))
    boundaries += [(t, strict) for t, strict in declared if t <= last_ts]
    unused = sorted(t for t, _ in declared if t > last_ts)
    df = df.copy()
    sessions = sorted(firsts.index)
    rolls: list[Roll] = []
    for t, strict in sorted(boundaries):
        p = int(df["ts_min"].searchsorted(t))
        if p == 0 or p >= len(df):
            raise SystemExit(f"{sym}: roll {t} leží mimo data")
        before, first = df.iloc[p - 1], df.iloc[p]
        gap = float(first["open"] - before["close"])
        ratio = gap / float(before["close"])
        if strict and not ROLL_MIN < ratio < ROLL_MAX:
            raise SystemExit(
                f"{sym}: na hranici rollu {first['ts_min']:%Y-%m-%d %H:%M} UTC je skok "
                f"{ratio:+.2%}, čekáno +{ROLL_MIN:.1%} … +{ROLL_MAX:.1%} — hranice nesedí s daty. "
                "Potvrzuje-li přepnutí kontraktu v tu minutu log enginu, deklaruj ji přes "
                "--roll-unchecked a zapiš do #1901."
            )
        pause_min = int((first["ts_min"] - before["ts_min"]).total_seconds() // 60)
        boundary: dt.date = first["d"]
        session: dt.date | None = boundary
        if before["d"] == boundary:  # roll uvnitř seance
            same = df["d"] == boundary
            if first["k"] <= K_FILL:
                df.loc[same & (df["ts_min"] < first["ts_min"]), OHLC] += gap
            else:
                df.loc[same & (df["ts_min"] >= first["ts_min"]), OHLC] -= gap
                later = [d for d in sessions if d > boundary]
                session = later[0] if later else None
        rolls.append(
            Roll(first["ts_min"], boundary, session, int(first["k"]), gap, ratio, strict, pause_min)
        )
    return df, rolls, unused


def check_roll_calendar(sym: str, raw: pd.DataFrame, rolls: list[Roll]) -> None:
    """Každá kvartální expirace v datech má právě jeden roll; skok v otevřeném okně se nehádá."""
    first, last = raw["d"].iloc[0], raw["d"].iloc[-1]
    by_expiry: dict[dt.date, Roll] = {}
    for r in rolls:
        # roll patří expiraci, kterou opouští; první bar nového kontraktu smí přijít až po ní
        expiry = next_quarterly_expiry(r.boundary - ROLL_LATE)
        if not r.checked and r.boundary < expiry - ROLL_WINDOW:
            raise SystemExit(
                f"{sym}: --roll-unchecked {r.first_bar:%Y-%m-%d %H:%M} UTC leží mimo okno "
                f"expirace {expiry} (−{ROLL_WINDOW.days} … +{ROLL_LATE.days} dní)"
            )
        if expiry in by_expiry:
            raise SystemExit(
                f"{sym}: dva rolly pro expiraci {expiry}: {by_expiry[expiry].first_bar} a "
                f"{r.first_bar}"
            )
        by_expiry[expiry] = r
    expiry = next_quarterly_expiry(first)
    while expiry - ROLL_WINDOW <= last:
        if expiry not in by_expiry:
            in_window = (raw["d"] >= expiry - ROLL_WINDOW) & (raw["d"] <= expiry + ROLL_LATE)
            jumps = jump_rows(raw[in_window], 0.004)
            if last > expiry:
                raise SystemExit(
                    f"{sym}: data sahají za expiraci {expiry}, ale roll není deklarovaný. "
                    f"Skoky v okně: {fmt_jumps(jumps)}. Doplň --roll {sym}=<UTC čas prvního baru "
                    "nového kontraktu> podle logu enginu."
                )
            candidates = jumps[(jumps["jump"] > ROLL_MIN) & (jumps["jump"] < ROLL_MAX)]
            if len(candidates):
                raise SystemExit(
                    f"{sym}: v okně rollu před expirací {expiry} je skok, který může být roll: "
                    f"{fmt_jumps(candidates)}. Deklaruj ho přes --roll, nebo vyhodnoť "
                    "s --to před ním."
                )
        expiry = next_quarterly_expiry(expiry + dt.timedelta(days=1))


def build_grid(
    sym: str, cutoff: dt.date, declared: list[tuple[pd.Timestamp, bool]]
) -> tuple[Grid, pd.DataFrame]:
    raw = load_bars(sym, cutoff)
    df, rolls, unused = apply_rolls(sym, raw, declared)
    check_roll_calendar(sym, raw, rolls)
    dates = sorted(df["d"].unique())
    pos = {d: i for i, d in enumerate(dates)}
    n = len(dates)
    ii, kk = df["d"].map(pos).to_numpy(), df["k"].to_numpy()
    arr = {}
    for col in OHLC:
        arr[col] = np.full((n, N), np.nan)
        arr[col][ii, kk] = df[col].to_numpy(float)
    miss = np.isnan(arr["close"])
    c = pd.DataFrame(arr["close"]).ffill(axis=1).to_numpy().copy()
    first_open = pd.DataFrame(arr["open"]).bfill(axis=1).to_numpy()[:, 0]
    lead = np.isnan(c)  # minuty před prvním barem seance = první open
    c[lead] = np.broadcast_to(first_open[:, None], c.shape)[lead]
    gap = np.zeros(n)
    for r in rolls:
        if r.session is not None:
            gap[pos[r.session]] = r.gap
    is_session = np.array([is_trading_session(d) for d in dates])
    early_close = np.array([is_early_close(d) for d in dates])
    rth_bars = (~miss[:, K_OPEN:K_FILL]).sum(axis=1)
    grid = Grid(
        sym=sym,
        dates=dates,
        o=np.where(miss, c, arr["open"]),
        h=np.where(miss, c, arr["high"]),
        lo=np.where(miss, c, arr["low"]),
        c=c,
        rth_bars=rth_bars,
        is_session=is_session,
        early_close=early_close,
        ok_rth=is_session & ~early_close & (rth_bars >= FULL_RTH_BARS),
        roll=gap != 0,
        adj=np.concatenate([np.cumsum(gap[::-1])[::-1][1:], [0.0]]),
        rolls=rolls,
        unused=unused,
    )
    return grid, raw


# ── a1: swing po slabém závěru ───────────────────────────────────────────────
def chained_bars(grid: Grid) -> dict[str, np.ndarray]:
    """Denní svíčky RTH navázané poměrem close/close (mezera rollu odečtena přes `conv`)."""
    has = grid.is_session & (grid.rth_bars >= MIN_RTH_BARS)
    out: dict[str, list[float]] = {k: [] for k in "OHLC"}
    sess: list[int] = []
    j, cprev = -1, 0.0
    for i in range(grid.n):
        if not has[i]:
            continue
        ci = float(grid.c[i, K_FILL - 1])
        cc = ci if j < 0 else cprev * ci / grid.conv(float(grid.c[j, K_FILL - 1]), j, i)
        out["C"].append(cc)
        out["O"].append(cc * float(grid.o[i, K_OPEN]) / ci)
        out["H"].append(cc * float(grid.h[i, K_OPEN:K_FILL].max()) / ci)
        out["L"].append(cc * float(grid.lo[i, K_OPEN:K_FILL].min()) / ci)
        sess.append(i)
        j, cprev = i, cc
    if len(sess) <= SMA_TREND:
        raise SystemExit(f"{grid.sym}: jen {len(sess)} denních svíček, SMA({SMA_TREND}) nejde")
    bars = {k: np.array(v, float) for k, v in out.items()}
    bars["wd"] = np.array([grid.dates[i].weekday() for i in sess])
    bars["sess"] = np.array(sess)
    return bars


def ibs(bars: dict[str, np.ndarray]) -> np.ndarray:
    rng = bars["H"] - bars["L"]
    return np.where(rng > 0, (bars["C"] - bars["L"]) / np.where(rng > 0, rng, 1.0), 0.5)


def sma(x: np.ndarray, n: int) -> np.ndarray:
    return pd.Series(x).rolling(n).mean().to_numpy()


def rsi(c: np.ndarray, n: int) -> np.ndarray:
    """Wilderovo RSI; zárodek = prostý průměr prvních n zisků / ztrát."""
    d = np.diff(c)
    gain, loss = np.maximum(d, 0.0), np.maximum(-d, 0.0)
    out = np.full(len(c), np.nan)
    ag, al = gain[:n].mean(), loss[:n].mean()
    for t in range(n, len(c)):
        if t > n:
            ag = (ag * (n - 1) + gain[t - 1]) / n
            al = (al * (n - 1) + loss[t - 1]) / n
        out[t] = 50.0 if ag + al == 0 else 100.0 * ag / (ag + al)
    return out


def machine(enter: np.ndarray, leave: np.ndarray) -> np.ndarray:
    state = np.zeros(len(enter), int)
    cur = 0
    for t in range(len(enter)):
        if cur == 0:
            if enter[t]:
                cur = 1
        elif leave[t]:
            cur = 0
        state[t] = cur
    return state


def prev(x: np.ndarray, k: int = 1) -> np.ndarray:
    out = np.full(len(x), np.nan)
    out[k:] = x[:-k]
    return out


def rule_state(bars: dict[str, np.ndarray]) -> np.ndarray:
    c = bars["C"]
    trend = c > sma(c, SMA_TREND)
    x = ibs(bars)
    st_ibs = machine(x < IBS_LO, x > IBS_HI)
    st_rsi2 = machine((rsi(c, 2) < RSI2_ENTER) & trend, c > sma(c, SMA_EXIT))
    r5 = rsi(c, 5)
    falling = (r5 < prev(r5)) & (prev(r5) < prev(r5, 2)) & (prev(r5, 2) < prev(r5, 3))
    st_triple = machine((r5 < 30) & falling & (prev(r5, 3) < 60) & trend, r5 > 50)
    st_monday = ((bars["wd"] == 0) & (c < prev(c))).astype(int)
    return ((st_ibs + st_rsi2 + st_triple + st_monday) >= NEED).astype(int)


def session_position(grid: Grid, bars: dict[str, np.ndarray], state: np.ndarray) -> np.ndarray:
    bar_of = {int(s): t for t, s in enumerate(bars["sess"])}
    pos = np.zeros(grid.n)
    cur = 0.0
    for i in range(1, grid.n):
        if grid.ok_rth[i] and i in bar_of:
            cur = float(state[bar_of[i]])
        pos[i] = cur
    return pos


def position_pnl(grid: Grid, pos: np.ndarray, days: list[dt.date]) -> pd.Series:
    """Čisté denní USD pozice držené od 16:00 ET seance i do 16:00 ET seance i + 1.

    Náklad: půl round-tripu při každé změně pozice a celý za kontrakt nesený přes roll.
    """
    cost, usd = cost_points(grid.sym), point_usd(grid.sym)
    px = grid.o[:, K_FILL] + grid.adj
    pnl = np.zeros(grid.n)
    pnl[1:] = pos[:-1] * np.diff(px) * usd
    traded = np.abs(np.diff(np.concatenate([[0.0], pos])))
    pnl -= traded * cost / 2 * usd
    pnl[1:] -= np.abs(pos[:-1]) * grid.roll[1:] * cost * usd
    j = np.searchsorted(np.array(days, dtype="O"), np.array(grid.dates, dtype="O"), side="left")
    out = np.zeros(len(days))
    ok = j < len(days)
    np.add.at(out, j[ok], pnl[ok])
    return pd.Series(out, index=days)


def a1_daily(grid: Grid, days: list[dt.date]) -> tuple[pd.Series, Events]:
    bars = chained_bars(grid)
    pos = session_position(grid, bars, rule_state(bars))
    events: Events = []
    for i in range(1, grid.n):
        if pos[i] != pos[i - 1]:
            px = float(grid.o[i, K_FILL])
            events.append(
                (grid.dates[i], f"{'long' if pos[i] else 'flat'} od 16:00 ET za {px:.2f}")
            )
    return position_pnl(grid, pos, days), events


# ── fomc_night: noc před FOMC ────────────────────────────────────────────────
def fomc_sessions(path: Path) -> set[dt.date]:
    cal = pd.read_csv(path)
    et = pd.to_datetime(cal["ts_event"], utc=True).dt.tz_convert(ET)
    k = ((et.dt.hour * 60 + et.dt.minute) - 18 * 60) % 1440
    keep = (cal["name"] == FOMC_EVENT) & (k < N)
    return set((et + pd.Timedelta(hours=6)).dt.date[keep])


def fomc_daily(grid: Grid, fomc: set[dt.date], days: list[dt.date]) -> tuple[pd.Series, Events]:
    cost, usd = cost_points(grid.sym), point_usd(grid.sym)
    cash = grid.is_session & (grid.rth_bars >= MIN_RTH_BARS)
    kc = np.where(grid.early_close, K_EARLY, K_FILL)
    out = pd.Series(0.0, index=days)
    events: Events = []
    for i in range(1, grid.n):
        if grid.dates[i] not in fomc or not grid.is_session[i]:
            continue
        js = np.nonzero(cash[:i])[0]
        if not len(js):
            continue
        j = int(js[-1])
        entry = float(grid.o[j, kc[j]])
        exit_px = grid.conv(float(grid.o[i, K_OPEN]), i, j)
        n_rolls = int(grid.roll[j + 1 : i + 1].sum())
        net = (exit_px - entry - (1 + n_rolls) * cost) * usd
        out[grid.dates[i]] += net
        events.append(
            (
                grid.dates[i],
                f"vstup {grid.dates[j]} za {entry:.2f} → 9:30 ET {exit_px:.2f}, {net:+.0f} $",
            )
        )
    return out, events


def check_fomc_coverage(days: list[dt.date], fomc_days: list[dt.date]) -> None:
    """Chybějící řádek kalendáře = noha tiše bez obchodu; mezera mezi FOMC je nejvýš ~35 seancí."""
    index = {d: i for i, d in enumerate(days)}
    marks = [-1, *sorted(index[d] for d in fomc_days if d in index), len(days)]
    for a, b in zip(marks, marks[1:], strict=False):
        if b - a > FOMC_MAX_GAP_SESSIONS:
            raise SystemExit(
                f"Mezi {days[a + 1]} a {days[b - 1]} ({b - a - 1} obchodních dnů) nemá noha "
                f"fomc_night_NQ žádnou noc: v kalendáři chybí řádek „{FOMC_EVENT}“ (neúplný "
                "export), nebo seance FOMC chybí v barech NQ"
            )


# ── s1: momentum z pásma šumu (zmrazený skript #1901) ────────────────────────
def s1_daily(
    sym: str, catalyst_days: set[dt.date], days: list[dt.date], rolls: list[Roll]
) -> tuple[pd.Series, Events, list[tuple[dt.date, dt.date]]]:
    """Denní čisté USD zmrazeného S1; den s rollem uvnitř RTH se nepočítá.

    Zmrazený skript čte bary bez znalosti kontraktu, takže roll mezi 9:30 a 16:00 ET by v pásmu
    šumu vypadal jako průraz o ~1 %. Třetí položka = seance bez baru 9:30 ET a poslední seance,
    kterou tím zmrazená `s1` umlčí: open je NaN a profil šumu ho drží LOOKBACK seancí.
    """
    cost, usd = cost_points(sym), point_usd(sym)
    sessions = build_days(sym)
    blind = [
        (x["day"], sessions[min(q + LOOKBACK, len(sessions) - 1)]["day"])
        for q, x in enumerate(sessions)
        if np.isnan(x["o"][0])
    ]
    add_features(sessions, catalyst_days)
    out = pd.Series(0.0, index=days)
    known = set(days)
    mixed = {r.boundary for r in rolls if K_OPEN < r.k < K_FILL}
    events: Events = [(d, "vyřazeno — roll uvnitř RTH") for d in sorted(mixed & known)]
    for t in s1(sym, sessions):
        if t["day"] not in known or t["day"] in mixed:  # nedokončená seance, den po --to
            continue
        net = (t["gross"] - cost) * usd
        out[t["day"]] += net
        events.append((t["day"], f"{'long' if t['dir'] == 1 else 'short'} {net:+.0f} $"))
    return out, events, blind


# ── vyhodnocení ──────────────────────────────────────────────────────────────
def sr_se(sr: float, n: int) -> float:
    """Směrodatná chyba ročního Sharpe z n denních hodnot (Lo 2002, nezávislé dny)."""
    return math.sqrt((1 + sr * sr / 504) * 252 / n)


def stat(x: np.ndarray) -> str:
    n, active = len(x), int((x != 0).sum())
    head = f"dnů {n:>3} · aktivních {active:>3} · Σ {x.sum():+8.0f} $"
    if n < 3 or x.std(ddof=1) == 0:
        return head + " · Sharpe nejde (méně než 3 dny nebo nulový rozptyl)"
    sr = x.mean() / x.std(ddof=1) * math.sqrt(252)
    se = sr_se(sr, n)
    eq = np.cumsum(x)
    dd = float((eq - np.maximum.accumulate(np.maximum(eq, 0.0))).min())
    return (
        f"{head} · Sharpe {sr:+5.2f} ± {se:.2f} "
        f"(95 % {sr - 1.96 * se:+.2f} … {sr + 1.96 * se:+.2f}) · t {sr * math.sqrt(n / 252):+5.2f}"
        f" · maxDD {dd:+7.0f} $ · nejhorší den {x.min():+6.0f} $"
    )


def verdict(x: np.ndarray) -> str:
    """Kritéria předregistrace (docstring modulu, „Statistika")."""
    n = len(x)
    if n < 3 or x.std(ddof=1) == 0:
        return "kritéria až od 3 dnů s nenulovým rozptylem"
    sr = x.mean() / x.std(ddof=1) * math.sqrt(252)
    lower = sr - Z95 * sr_se(sr, n)
    reject_at = TARGET_SR - Z95 * sr_se(TARGET_SR, n)
    return (
        f"SR > 0 {'doloženo' if lower > 0 else 'nedoloženo'} (dolní mez {lower:+.2f})"
        f" · SR ≥ 2 {'ZAMÍTNUTO' if sr < reject_at else 'nezamítnuto'} (práh {reject_at:+.2f})"
        f" · SR > 2 {'doloženo' if lower > TARGET_SR else 'nedoloženo'}"
        f" · kolaps {'ANO' if sr * math.sqrt(n / 252) < -1.96 else 'ne'}"
    )


def parse_roll(text: str) -> tuple[str | None, pd.Timestamp]:
    sym, _, when = text.rpartition("=")
    if sym and sym not in SYMBOLS:
        raise argparse.ArgumentTypeError(f"neznámý symbol {sym!r} v {text!r}")
    try:
        ts = pd.Timestamp(dt.datetime.fromisoformat(when))
    except ValueError as exc:
        raise argparse.ArgumentTypeError(
            f"{text!r}: čas musí být ISO v UTC, např. 2026-12-10T21:01"
        ) from exc
    return sym or None, ts.tz_localize("UTC") if ts.tzinfo is None else ts.tz_convert("UTC")


def check_frozen_costs() -> None:
    """Náklad a USD za bod počítá engine; měření platí jen pro hodnoty ze dne zmrazení."""
    for sym in SYMBOLS:
        cost, usd = cost_points(sym), point_usd(sym)
        if abs(cost - COST_POINTS[sym]) > 1e-9 or usd != POINT_USD[sym]:
            raise SystemExit(
                f"{sym}: engine dává náklad {cost!r} b a {usd!r} $ za bod, měření je zmrazené na "
                f"{COST_POINTS[sym]} b a {POINT_USD[sym]} $. Spusť kód zmrazeného commitu "
                "(předregistrace, oddíl Reprodukce)."
            )


@dataclass
class Measured:
    grids: dict[str, Grid]
    raws: dict[str, pd.DataFrame]
    series: dict[str, pd.Series]
    events: dict[str, Events]
    blind: list[tuple[dt.date, dt.date]]  # seance NQ bez baru 9:30 ET, poslední jí umlčená


def run(calendar: Path, end: dt.date | None, rolls: list[Declared], now: pd.Timestamp) -> Measured:
    """Denní řady nohou a knih přes všechny obchodní dny do `end` (jen dokončené seance)."""
    check_frozen_costs()
    if not calendar.is_file():
        raise SystemExit(f"Kalendář {calendar} neexistuje")
    try:
        fomc, catalyst = fomc_sessions(calendar), load_catalyst_days(calendar)
    except (KeyError, ValueError) as exc:
        raise SystemExit(f"Kalendář {calendar} nejde načíst: {exc}") from exc
    cutoff = (now.tz_convert(ET) - pd.Timedelta(hours=17)).date()  # seance končí v 17:00 ET
    if end is not None:
        cutoff = min(cutoff, end)
    grids: dict[str, Grid] = {}
    raws: dict[str, pd.DataFrame] = {}
    for sym in SYMBOLS:
        declared = [(t, strict) for s, t, strict in rolls if s in (None, sym)]
        grids[sym], raws[sym] = build_grid(sym, cutoff, declared)
    # dny z kalendáře, ne z barů: seance bez jediného baru zůstane v řadě jako nula a výhrada
    first = grids["NQ"].dates[0]
    span = (first + dt.timedelta(days=i) for i in range((cutoff - first).days + 1))
    days = [d for d in span if is_trading_session(d)]
    series: dict[str, pd.Series] = {}
    events: dict[str, Events] = {}
    series["a1_ES"], events["a1_ES"] = a1_daily(grids["ES"], days)
    series["fomc_night_NQ"], events["fomc_night_NQ"] = fomc_daily(grids["NQ"], fomc, days)
    series["s1_NQ"], events["s1_NQ"], blind = s1_daily("NQ", catalyst, days, grids["NQ"].rolls)
    series["K2"] = series["a1_ES"] + series["fomc_night_NQ"]
    series["K3"] = series["K2"] + series["s1_NQ"]
    series["K3v"] = pd.Series(0.0, index=days)
    for leg, weight in BALANCED.items():
        series["K3v"] = series["K3v"] + weight * series[leg]
    return Measured(grids, raws, series, events, blind)


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    ap.add_argument("--calendar", type=Path, required=True, help="CSV ts_event,name (High USD)")
    ap.add_argument("--from", dest="start", type=dt.date.fromisoformat, default=None)
    ap.add_argument("--to", dest="end", type=dt.date.fromisoformat, default=None)
    ap.add_argument(
        "--roll",
        action="append",
        type=parse_roll,
        default=[],
        metavar="[SYM=]UTC",
        help="první bar nového kontraktu, např. 2026-12-10T21:01 nebo NQ=2026-12-10T21:02",
    )
    ap.add_argument(
        "--roll-unchecked",
        action="append",
        type=parse_roll,
        default=[],
        metavar="[SYM=]UTC",
        help="roll potvrzený logem enginu, jehož mezera leží mimo pásmo +0,6 … +1,6 %%",
    )
    args = ap.parse_args()
    rolls = [(s, t, True) for s, t in args.roll] + [(s, t, False) for s, t in args.roll_unchecked]
    res = run(args.calendar, args.end, rolls, pd.Timestamp.now("UTC"))
    series, events = res.series, res.events
    days = [d for d in series["K2"].index if args.start is None or d >= args.start]
    if not days:
        raise SystemExit("V období není žádný dokončený obchodní den")
    start, end = days[0], days[-1]
    if args.start != FORWARD_FROM:
        role = f"mimo dopředné měření (--from {FORWARD_FROM}), řádky kritérií nejsou verdikt"
    elif len(days) in BINDING:
        role = "závazný kontrolní bod"
    elif len(days) in CHECKPOINTS:
        role = "kontrolní bod, rozhoduje jen kolaps"
    else:
        role = "mimo kontrolní bod, řádky kritérií nejsou verdikt"
    marks = " / ".join(str(c) for c in CHECKPOINTS)
    print(f"Období {start} – {end}: {len(days)} obchodních dnů — {role} (kontrolní body {marks})")

    caveats: list[str] = []
    print("\n== Data")
    for sym in SYMBOLS:
        grid = res.grids[sym]
        known = [r for r in grid.rolls if r.boundary in KNOWN_ROLLS and r.session == r.boundary]
        extra = [r for r in grid.rolls if r not in known]
        lo, hi = min(r.ratio for r in known), max(r.ratio for r in known)
        print(f"   {sym} rolly: {len(known)} známých ověřeno (mezera {lo:+.2%} … {hi:+.2%})")
        for r in extra:
            where = "otevření seance" if r.session == r.boundary else "uvnitř seance"
            text = (
                f"{r.first_bar:%Y-%m-%d %H:%M} UTC ({where} {r.boundary}): {r.gap:+.2f} b = "
                f"{r.ratio:+.2%}, předchozí bar o {r.pause_min} min dřív"
            )
            print(f"      deklarovaný {text}")
            if not r.checked:
                caveats.append(f"{sym} roll bez kontroly pásma {text}")
        for t in grid.unused:
            print(f"      deklarovaný {t:%Y-%m-%d %H:%M} UTC leží za posledním barem — nepoužit")
        index = {d: i for i, d in enumerate(grid.dates)}
        short = [str(d) for d in days if d not in index or not grid.ok_rth[index[d]]]
        print(f"   {sym} obchodní dny bez plné RTH seance: {', '.join(short) or 'žádný'}")
        need = np.where(grid.early_close, MIN_RTH_BARS, FULL_RTH_BARS)  # zkrácená má 225 minut
        thin = [
            f"{d} ({int(grid.rth_bars[index[d]])} min RTH)" if d in index else f"{d} (bez barů)"
            for d in days
            if d not in index or grid.rth_bars[index[d]] < need[index[d]]
        ]
        if thin:
            caveats.append(f"{sym} obchodní den bez barů nebo s neúplnou RTH: {', '.join(thin)}")
        jumps = jump_rows(res.raws[sym], JUMP_REPORT)
        jumps = jumps[(jumps["d"] >= start) & (jumps["d"] <= end)]
        jumps = jumps[~jumps["ts_min"].isin([r.first_bar for r in grid.rolls])]
        print(f"   {sym} skoky ≥ {JUMP_REPORT:.1%} mimo rolly: {fmt_jumps(jumps)}")
        if jumps["inside"].any():
            caveats.append(
                f"{sym} skok uvnitř seance mimo roll: {fmt_jumps(jumps[jumps['inside']])}"
            )
    blind = [f"{d} (do {last})" for d, last in res.blind if d <= end and last >= start]
    if blind:
        caveats.append(f"NQ seance bez baru 9:30 ET, s1_NQ mlčí: {', '.join(blind)}")
    print("\n== Výhrady k datům (verdikt platí, až je každá vysvětlená v #1901)")
    for line in caveats or ["žádná"]:
        print(f"   {line}")

    # přes celou historii, ne jen od --from: díru hned za začátkem období by okno nevidělo
    check_fomc_coverage(list(series["K2"].index), [d for d, _ in events["fomc_night_NQ"]])
    print("\n== Nohy a knihy (čisté USD; nohy, K2 a K3 po 1 mikru, K3v = 2 : 5 : 1)")
    for name, daily in series.items():
        x = daily.loc[days].to_numpy(float)
        print(f"   {name:<14} {stat(x)}")
    print(f"\n== Kritéria předregistrace — {role}")
    for name, daily in series.items():
        print(f"   {name:<14} {verdict(daily.loc[days].to_numpy(float))}")

    print("\n== Události v období")
    for name, items in events.items():
        inside = [(d, text) for d, text in items if start <= d <= end]
        print(f"   {name}: {len(inside)}")
        if len(inside) <= 40:
            for d, text in inside:
                print(f"      {d} {text}")


if __name__ == "__main__":
    main()
