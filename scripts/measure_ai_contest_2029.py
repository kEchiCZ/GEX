"""Čtyři veřejné strategie ze soutěže AI modelů na futures ES a NQ (#2029).

Pravidla pocházejí z veřejného repozitáře https://github.com/Revelio-Trading/ai-trading-contest
(commit bdf40d9 z 6. 12. 2026, licence MIT): čtyři AI modely navrhly každý jednu strategii na
cenách 2012–2020, hodnotilo se na letech 2021 – 11/2026 podle Calmar ratio. Kód repozitáře se
nepřebírá. Pravidla, převod na futures, hranice období a metriky jsou zapsané v
`docs/research/2029-soutez-ai-strategie-futures.md`; tento skript je jejich přepis.

Spouštět z kořene repa (`<ext>` = složka denních řad Yahoo z archivu laboratoře #1901):

    uv run python scripts/measure_ai_contest_2029.py audit-daily --daily-dir <ext> --to 2019-12-31
    uv run python scripts/measure_ai_contest_2029.py audit-overlap --daily-dir <ext> \
        --from 2024-07-29 --to 2025-12-31
    uv run python scripts/measure_ai_contest_2029.py replicate --daily-dir <ext>
    uv run python scripts/measure_ai_contest_2029.py run grok --daily-dir <ext> --to 2019-12-31
    uv run python scripts/measure_ai_contest_2029.py run gemini --daily-dir <ext> \
        --from 2020-01-01 --to 2026-11-25
    uv run python scripts/measure_ai_contest_2029.py run chatgpt --from 2024-07-29 --to 2025-12-31
    uv run python scripts/measure_ai_contest_2029.py run claude --from 2026-01-01 --to 2026-12-16
    uv run python scripts/measure_ai_contest_2029.py check gemini --daily-dir <ext> --to 2019-12-31

Simulátor (stejná pravidla jako rozhodčí soutěže): strategie rozhoduje na close baru a vidí jen
uzavřené bary; příkaz se plní na open dalšího baru; stop se plní ve své ceně, a když bar otevře
za ním, na open; velikost je procento hodnoty účtu v okamžiku plnění; páka nejvýš 1:30; účet
začíná s 10 000 $ a jeho hodnota se zapisuje jednou za obchodní den.

Převod na futures:
- Instrument ES nebo NQ, každý na vlastním účtu. Ceny MES/MNQ jsou stejné.
- Náklady: pevně v bodech za round-trip na jednotku pozice (ES 0,744 b, NQ 1,11 b = poplatek
  a jeden tick skluzu na stranu, čísla #1901), strhávají se při otevření obchodu. Financování
  se neúčtuje: u futures je v ceně kontraktu.
- Denní bary: Yahoo ES=F a NQ=F (seance Globexu). Datum baru se v letním čase posouvá o den,
  bar dne expirace je useknutý v 9:30 ET a další bar je už nový kontrakt; `prepare_daily` to
  opravuje (`docs/research/…` kap. Data). Mezera rollu se odhaduje z báze proti indexu.
  Všechno, co srovnává ceny z různých dnů (průměry, ATR, stopy, výsledek obchodu), se počítá
  v cenách „cena − součet mezer rollů do toho dne"; velikost pozice ze skutečné ceny.
- 5min bary: složené z minutových barů aplikace (`data/derived/{ES,NQ}/bars`).

Výstup má dva pohledy: účet soutěže (velikost pozic jako v soutěži) a 1 mikro kontrakt v USD.
"""

from __future__ import annotations

import argparse
import datetime as dt
import math
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

from gexlens_engine.compute.expiry_calendar import next_quarterly_expiry
from gexlens_engine.compute.settle import is_trading_session

ET = ZoneInfo("America/New_York")
NY = "America/New_York"
LONDON = "Europe/London"
SYMBOLS = ("ES", "NQ")
YAHOO = {"ES": ("ESF", "GSPC"), "NQ": ("NQF", "NDX")}  # futures, index pro bázi
COST_POINTS = {"ES": 0.744, "NQ": 1.11}  # round-trip na jednotku, 1 tick skluzu na stranu (#1901)
POINT_USD = {"ES": 5.0, "NQ": 2.0}  # MES, MNQ
TICK = 0.25
START_CASH = 10_000.0
MAX_LEVERAGE = 30.0
YEAR_DAYS = 365.25
MIN_NS = 60_000_000_000
DAY_NS = 1440 * MIN_NS
BAR_NS = 5 * MIN_NS
QUARTER_SESSIONS = 63  # obchodních dnů mezi kvartálními expiracemi (rozpad báze)
BASIS_BARS = 3  # barů na každé straně rollu pro medián báze
JUMP_REPORT = 0.004  # skok mezi sousedními minutovými bary, který se hlásí (roll, vadná data)


# ── data ─────────────────────────────────────────────────────────────────────
@dataclass
class Bars:
    """Bary jednoho trhu. `g` = součet mezer rollů do baru včetně (body); 0 bez rollů."""

    sym: str
    t: np.ndarray  # datetime64[ns] UTC, otevření baru (denní bar: půlnoc dne seance)
    day: np.ndarray  # datetime64[D], obchodní den baru
    o: np.ndarray
    h: np.ndarray
    lo: np.ndarray
    c: np.ndarray
    g: np.ndarray
    step_min: int
    notes: list[str] = field(default_factory=list)
    jumps: list[tuple[int, float]] = field(default_factory=list)  # (UTC ns, skok) mezi minutami

    def __len__(self) -> int:
        return len(self.t)

    def head(self, n: int) -> Bars:
        """Prvních n barů (test uříznutí)."""
        return Bars(
            self.sym,
            self.t[:n],
            self.day[:n],
            self.o[:n],
            self.h[:n],
            self.lo[:n],
            self.c[:n],
            self.g[:n],
            self.step_min,
        )


def read_yahoo(path: Path, last: dt.date) -> pd.DataFrame:
    """Denní CSV Yahoo; řádky za hranicí `last` se zahodí hned po načtení."""
    if not path.exists():
        raise SystemExit(f"Chybí {path} (denní řady Yahoo, --daily-dir)")
    df = pd.read_csv(path, usecols=["date", "open", "high", "low", "close"], parse_dates=["date"])
    df = df[df["date"].dt.date <= last]
    values = df[["open", "high", "low", "close"]]
    ok = np.isfinite(values).all(axis=1) & (values > 0).all(axis=1)
    df = df[ok].reset_index(drop=True)
    df.attrs["dropped"] = int((~ok).sum())  # řádky bez ceny (NaN, nula) se vyřazují a hlásí
    if df.empty:
        raise SystemExit(f"{path.name}: žádný řádek do {last}")
    return df


def _is_dst(d: dt.date) -> bool:
    return bool(dt.datetime(d.year, d.month, d.day, 12, tzinfo=ET).dst())


def yahoo_sessions(stamps: list[dt.date]) -> list[dt.date | None]:
    """Datum řádku Yahoo futures → obchodní den seance (None = seance jen na Globexu, svátek).

    Yahoo značí denní bar futures začátkem seance: v letním čase o den dřív (neděle místo
    pondělí), v zimním správně. Kolem svátků je značka bez posunu (seance 3. 7. má značku 3. 7.),
    proto platí: je-li posunuté datum mimo seance NYSE a značka sama volnou seancí je,
    bere se značka.
    """
    out: list[dt.date | None] = []
    used: set[dt.date] = set()
    for d in stamps:
        cand = d + dt.timedelta(days=1) if _is_dst(d) else d
        if not is_trading_session(cand) and is_trading_session(d) and d not in used:
            cand = d
        if is_trading_session(cand) and cand not in used:
            out.append(cand)
            used.add(cand)
        else:
            out.append(None)
    return out


def expiry_sessions(first: dt.date, last: dt.date) -> list[dt.date]:
    """Kvartální expirace v rozsahu; na den bez seance (Velký pátek 2008) → seance před ním."""
    out: list[dt.date] = []
    raw = next_quarterly_expiry(first)
    while raw <= last + dt.timedelta(days=7):
        e = raw
        while not is_trading_session(e):
            e -= dt.timedelta(days=1)
        if first <= e <= last:
            out.append(e)
        raw = next_quarterly_expiry(raw + dt.timedelta(days=1))
    return out


def _on_tick(x: float) -> bool:
    return abs(x / TICK - round(x / TICK)) < 1e-6


@dataclass(frozen=True)
class Splice:
    expiry: dt.date
    first_new: dt.date
    gap: float  # body, o které se posouvá „cena − g" od prvního baru nového kontraktu
    rel: float  # odhad nový / starý kontrakt − 1 v den expirace (carry na kvartál)
    n_old: int
    n_new: int
    rebuilt: bool  # bar dne expirace dopočtený z indexu


def prepare_daily(sym: str, daily_dir: Path, last: dt.date) -> tuple[Bars, list[Splice]]:
    """Denní bary futures z Yahoo s opraveným datem, dopočteným barem expirace a mezerami rollů."""
    fut_name, idx_name = YAHOO[sym]
    f = read_yahoo(daily_dir / f"{fut_name}.csv", last)
    dropped = int(f.attrs["dropped"])
    x = read_yahoo(daily_dir / f"{idx_name}.csv", last).set_index("date")
    stamps = [t.date() for t in f["date"]]
    sess = yahoo_sessions(stamps)
    keep = [s is not None and s <= last for s in sess]
    holiday_rows = len(keep) - sum(keep)
    f = f[keep].reset_index(drop=True)
    days = [s for s, k in zip(sess, keep, strict=True) if k]
    if any(b <= a for a, b in zip(days, days[1:], strict=False)):
        raise SystemExit(f"{sym}: seance z Yahoo nejsou rostoucí")
    o = f["open"].to_numpy(float).copy()
    h = f["high"].to_numpy(float).copy()
    lo = f["low"].to_numpy(float).copy()
    c = f["close"].to_numpy(float).copy()
    n = len(days)
    pos = {d: i for i, d in enumerate(days)}
    ix_h = np.array([x["high"].get(pd.Timestamp(d), np.nan) for d in days], float)
    ix_l = np.array([x["low"].get(pd.Timestamp(d), np.nan) for d in days], float)
    ix_c = np.array([x["close"].get(pd.Timestamp(d), np.nan) for d in days], float)
    ratio = c / ix_c  # báze futures / index (close 17:00 ET proti 16:00 ET)

    g = np.zeros(n)
    splices: list[Splice] = []
    expiry_rows: set[int] = set()
    carry_prev = 0.0  # carry minulého rollu: jediné, co o rozpadu báze víme před rollem
    for e in expiry_sessions(days[0], days[-1]):
        p = pos.get(e)
        first_new = p + 1 if p is not None else int(np.searchsorted(np.array(days), e))
        last_old = p - 1 if p is not None else first_new - 1
        if p is not None:
            expiry_rows.add(p)
        old = [i for i in range(max(0, last_old - BASIS_BARS + 1), last_old + 1)]
        new = [i for i in range(first_new, min(n, first_new + BASIS_BARS))]
        old = [i for i in old if np.isfinite(ratio[i]) and i not in expiry_rows]
        new = [i for i in new if np.isfinite(ratio[i])]
        if not old:
            if first_new < n:
                raise SystemExit(
                    f"{sym}: roll {e} nemá před expirací bar s indexem, mezeru nejde určit"
                )
            continue
        # báze starého kontraktu v den expirace: medián tří barů před ní, zmenšený o rozpad báze
        # odhadnutý z minulého rollu → bar expirace nezávisí na žádném pozdějším baru
        r_old = float(np.median(ratio[old]))
        k_old = float(np.median([last_old + 1 - i for i in old]))
        r0 = r_old - carry_prev * k_old / QUARTER_SESSIONS
        rebuilt = False
        if p is not None and np.isfinite(ix_c[p]):
            # bar dne expirace je useknutý v 9:30 ET a close je finální vypořádání:
            # zbytek dne se dopočte z indexu v cenách starého kontraktu
            c[p] = ix_c[p] * r0
            hi_ok = h[p] if _on_tick(h[p]) else o[p]
            lo_ok = lo[p] if _on_tick(lo[p]) else o[p]
            h[p] = max(o[p], c[p], hi_ok, ix_h[p] * r0)
            lo[p] = min(o[p], c[p], lo_ok, ix_l[p] * r0)
            rebuilt = True
        if first_new >= n:
            continue  # data končí na starém kontraktu
        if not new:
            raise SystemExit(f"{sym}: roll {e} nemá po expiraci bar s indexem, mezeru nejde určit")
        # mezera = nový − starý kontrakt v den expirace; báze nového z mediánu tří barů po rollu
        # (jediné místo, kde příprava dat čte pozdější bary; viz dokument, kap. Data)
        k_new = float(np.median([i - first_new + 1 for i in new]))
        r_new = float(np.median(ratio[new]))
        carry = (r_new - r_old) / (1.0 - (k_old + k_new) / QUARTER_SESSIONS)
        ref = c[p] / r0 if rebuilt else c[last_old] / r_old  # hodnota indexu v cenách futures
        gap = ref * (r_new + carry * k_new / QUARTER_SESSIONS - r0)
        g[first_new:] += gap
        splices.append(Splice(e, days[first_new], gap, carry, len(old), len(new), rebuilt))
        carry_prev = carry
    # zbylé nekonzistentní bary (close mimo high/low) srovnat
    fixed = int(((h < np.maximum(o, c)) | (lo > np.minimum(o, c))).sum())
    h = np.maximum(h, np.maximum(o, c))
    lo = np.minimum(lo, np.minimum(o, c))
    day = np.array(days, dtype="datetime64[D]")
    bars = Bars(sym, day.astype("datetime64[ns]"), day, o, h, lo, c, g, 1440)
    bars.notes = [
        f"denní Yahoo {fut_name}: {n} seancí {days[0]} … {days[-1]}, vyřazeno {holiday_rows} řádků"
        f" mimo seance a {dropped} řádků bez ceny, rollů {len(splices)} (z toho"
        f" {sum(s.rebuilt for s in splices)} s dopočteným barem expirace), srovnáno {fixed}"
        " nekonzistentních barů"
    ]
    return bars, splices


def plain_daily(name: str, daily_dir: Path, last: dt.date) -> Bars:
    """Denní bary bez úprav (ETF, akciový index): datum = obchodní den, žádné rolly."""
    f = read_yahoo(daily_dir / f"{name}.csv", last)
    day = f["date"].to_numpy().astype("datetime64[D]")
    zero = np.zeros(len(f))
    return Bars(
        name,
        day.astype("datetime64[ns]"),
        day,
        f["open"].to_numpy(float),
        f["high"].to_numpy(float),
        f["low"].to_numpy(float),
        f["close"].to_numpy(float),
        zero,
        1440,
    )


def load_minutes(sym: str, bars_dir: Path, last: dt.date) -> pd.DataFrame:
    """Minutové bary aplikace do seance `last` včetně; partice za hranicí se vůbec nečtou."""
    files = sorted((bars_dir / sym / "bars").glob("*.parquet"))
    files = [p for p in files if dt.date.fromisoformat(p.stem) <= last]
    if not files:
        raise SystemExit(f"Žádné minutové bary do {last} v {bars_dir / sym / 'bars'} (--bars-dir)")
    cols = ["ts_min", "open", "high", "low", "close"]
    df = pd.concat(pd.read_parquet(p, columns=cols) for p in files)
    df = df.drop_duplicates("ts_min").sort_values("ts_min").reset_index(drop=True)
    et = df["ts_min"].dt.tz_convert(ET)
    df["d"] = (et + pd.Timedelta(hours=6)).dt.date  # seance Globexu 18:00 → 17:00 ET
    df["k"] = ((et.dt.hour * 60 + et.dt.minute) - 18 * 60) % 1440
    return df[(df["k"] < 1380) & (df["d"] <= last)].reset_index(drop=True)


def minute_jumps(df: pd.DataFrame) -> list[tuple[int, float]]:
    """Skoky ≥ JUMP_REPORT mezi sousedními minutovými bary: (UTC ns první minuty po skoku, skok).

    Roll kontraktu, vadná data nebo skutečný pohyb trhu; skript je jen hlásí.
    """
    r = df["open"].to_numpy(float)[1:] / df["close"].to_numpy(float)[:-1] - 1
    ts = df["ts_min"].dt.tz_convert("UTC").dt.tz_localize(None).to_numpy().astype("datetime64[ns]")
    return [
        (int(ts[j + 1].astype("int64")), float(r[j]))
        for j in np.nonzero(np.abs(r) >= JUMP_REPORT)[0]
    ]


def fmt_jump(ns: int, r: float) -> str:
    t = pd.Timestamp(ns, tz="UTC")
    return f"{t:%Y-%m-%d %H:%M} UTC ({t.tz_convert(ET):%H:%M} ET) {r:+.2%}"


def to_m5(sym: str, df: pd.DataFrame) -> Bars:
    """5min bary z minutových: bar existuje, když má aspoň jednu minutu."""
    ts = df["ts_min"].dt.tz_convert("UTC").dt.tz_localize(None)
    key = ts.dt.floor("5min")
    grp = df.groupby(key.to_numpy(), sort=True)
    agg = grp.agg(o=("open", "first"), h=("high", "max"), lo=("low", "min"), c=("close", "last"))
    day = pd.Series(df["d"].to_numpy(), index=key.to_numpy()).groupby(level=0).first()
    t = agg.index.to_numpy().astype("datetime64[ns]")
    bars = Bars(
        sym,
        t,
        day.to_numpy().astype("datetime64[D]"),
        agg["o"].to_numpy(float),
        agg["h"].to_numpy(float),
        agg["lo"].to_numpy(float),
        agg["c"].to_numpy(float),
        np.zeros(len(agg)),
        5,
    )
    bars.jumps = minute_jumps(df)
    listed = "; ".join(fmt_jump(ns, r) for ns, r in bars.jumps) or "žádný"
    bars.notes = [
        f"5min bary z minut: {len(bars)} barů, seance {df['d'].iloc[0]} … {df['d'].iloc[-1]}",
        f"skoky ≥ 0,4 % mezi minutami (roll, vadná data nebo pohyb trhu): {listed}",
    ]
    return bars


def session_bars(df: pd.DataFrame) -> pd.DataFrame:
    """Denní bary seance Globexu z minut (jen pro audit proti Yahoo)."""
    grp = df.groupby("d", sort=True)
    out = grp.agg(o=("open", "first"), h=("high", "max"), lo=("low", "min"), c=("close", "last"))
    out["k_first"] = grp["k"].min()
    out["k_last"] = grp["k"].max()
    rth = df[df["k"] < 1320].groupby("d")["close"].last()  # cena v 16:00 ET
    out["c16"] = rth.reindex(out.index)
    return out


# ── simulátor ────────────────────────────────────────────────────────────────
@dataclass
class Order:
    side: int
    size_pct: float | None
    risk_pct: float | None
    stop: float | None
    tag: str
    qty: float
    expire_ns: int | None


@dataclass
class Trade:
    side: int
    units: float
    entry: float  # v cenách „cena − g"
    entry_actual: float
    entry_i: int
    stop: float | None
    tag: str
    qty: float
    cost: float
    risk: float | None  # vzdálenost stopu při plnění (body)
    exit: float | None = None
    exit_i: int | None = None
    reason: str = ""
    rolls: int = 0
    close_req: bool = False
    cut: bool = False

    @property
    def gross_points(self) -> float:
        assert self.exit is not None
        return self.side * (self.exit - self.entry)


class Strategy(Protocol):
    name: str

    def on_bar(self, sim: Sim, i: int, live: bool) -> None: ...


class Sim:
    """Přehrává bary jednoho trhu. `usd_per_point` zapne pevnou velikost (qty kontraktů)."""

    def __init__(
        self,
        bars: Bars,
        *,
        cost_points: float,
        start_day: dt.date | None = None,
        usd_per_point: float | None = None,
        spread_pct: float = 0.0,
    ) -> None:
        self.b = bars
        self.cost = cost_points
        self.fixed = usd_per_point is not None
        self.usd = usd_per_point or 1.0
        self.spread_pct = spread_pct
        self.balance = 0.0 if self.fixed else START_CASH
        self.trades: list[Trade] = []
        self.orders: list[Order] = []
        self.closed: list[Trade] = []
        self.marks: list[tuple[np.datetime64, float]] = []
        self.dead = False
        self.rejected = 0
        self.last = 0.0
        self.tn = bars.t.astype("int64")
        self.step_ns = bars.step_min * MIN_NS
        if start_day is None:
            self.start_i = 0
        else:
            self.start_i = int(np.searchsorted(bars.day, np.datetime64(start_day, "D")))
        if self.start_i >= len(bars):
            raise SystemExit(f"{bars.sym}: žádný bar od {start_day}")
        # start před prvním barem nebo v něm = účet od prvního baru (jako rozhodčí soutěže)
        late = start_day is not None and self.start_i > 0
        self.start_day = np.datetime64(start_day) if late else bars.day[self.start_i]

    # ---- rozhraní pro strategie
    @property
    def positions(self) -> list[Trade]:
        return list(self.trades)

    def equity(self) -> float:
        return self.balance + sum(t.units * t.side * (self.last - t.entry) for t in self.trades)

    def _order(self, side: int, i: int, **kw: Any) -> Order:
        size_pct, risk_pct, stop = kw.get("size_pct"), kw.get("risk_pct"), kw.get("stop")
        if (size_pct is None) == (risk_pct is None):
            raise ValueError("právě jedno z size_pct a risk_pct")
        if risk_pct is not None and stop is None:
            raise ValueError("risk_pct potřebuje stop")
        for label, v in (("velikost", size_pct if risk_pct is None else risk_pct), ("stop", stop)):
            if v is not None and not (math.isfinite(v) and v > 0):
                raise ValueError(f"{label} musí být kladné číslo, je {v!r} (bar {i})")
        bars = kw.get("expire_bars")
        expire = None if bars is None else int(self.tn[i]) + (1 + int(bars)) * self.step_ns
        od = Order(
            side, size_pct, risk_pct, stop, str(kw.get("tag", "")), kw.get("qty", 1.0), expire
        )
        self.orders.append(od)
        return od

    def buy(self, i: int, **kw: Any) -> Order:
        return self._order(1, i, **kw)

    def sell(self, i: int, **kw: Any) -> Order:
        if self.spread_pct:
            raise ValueError("spread_pct je jen pro long (replikace QQQ)")
        return self._order(-1, i, **kw)

    def close(self, trade: Trade) -> None:
        trade.close_req = True

    # ---- přehrání
    def _open(self, od: Order, i: int) -> None:
        b = self.b
        actual = float(b.o[i]) * (1.0 + self.spread_pct)
        px = actual - float(b.g[i])
        cut = False
        if od.risk_pct is not None and od.stop is not None and (px - od.stop) * od.side <= 0:
            self.rejected += 1  # stop na špatné straně ceny plnění
            return
        if self.fixed:
            units = od.qty * self.usd
        else:
            eq = self.equity()
            if eq <= 0:
                return
            if od.risk_pct is not None:
                assert od.stop is not None
                dist = (px - od.stop) * od.side
                if dist <= 0:
                    self.rejected += 1
                    return
                units = eq * od.risk_pct / 100.0 / dist
            else:
                assert od.size_pct is not None
                units = eq * od.size_pct / 100.0 / actual
            gross = sum(t.units * (self.last + float(b.g[i])) for t in self.trades)
            most = (MAX_LEVERAGE * eq - gross) / (actual + MAX_LEVERAGE * self.cost)
            if units > most:
                if most <= 0:
                    self.rejected += 1
                    return
                units, cut = most, True
        cost = units * self.cost
        risk = None if od.stop is None else abs(px - od.stop)
        self.balance -= cost
        self.trades.append(
            Trade(od.side, units, px, actual, i, od.stop, od.tag, od.qty, cost, risk, cut=cut)
        )

    def _close(self, t: Trade, px: float, i: int, reason: str) -> None:
        self.balance += t.side * t.units * (px - t.entry)
        t.exit, t.exit_i, t.reason = px, i, reason
        self.trades.remove(t)
        self.closed.append(t)

    def _die(self, i: int) -> None:
        self.dead = True
        for t in list(self.trades):
            self._close(t, self.last, i, "účet na nule")
        self.orders.clear()
        self.balance = 0.0

    def _bar(self, i: int) -> None:
        b = self.b
        gi = float(b.g[i])
        o, h, lo, c = (
            float(b.o[i]) - gi,
            float(b.h[i]) - gi,
            float(b.lo[i]) - gi,
            float(b.c[i]) - gi,
        )
        if i > 0 and gi != float(b.g[i - 1]):  # nový kontrakt: otevřená pozice se roluje
            for t in self.trades:
                extra = t.units * self.cost
                t.rolls += 1
                t.cost += extra
                self.balance -= extra
        self.last = o
        for t in list(self.trades):  # 1) výstupy na open
            if t.close_req:
                self._close(t, o, i, "strategie")
            elif t.stop is not None and (o <= t.stop if t.side > 0 else o >= t.stop):
                self._close(t, o, i, "stop")
        if not self.fixed and self.equity() <= 0:
            self._die(i)
            return
        for od in list(self.orders):  # 2) vstupy na open
            self.orders.remove(od)
            if od.expire_ns is None or int(self.tn[i]) < od.expire_ns:
                self._open(od, i)
        for t in list(self.trades):  # 3) stopy uvnitř baru
            if t.stop is not None and (lo <= t.stop if t.side > 0 else h >= t.stop):
                self._close(t, min(t.stop, o) if t.side > 0 else max(t.stop, o), i, "stop")
        self.last = c
        if not self.fixed:
            lean = sum(t.units * t.side for t in self.trades)
            if self.equity() + min((lo - c) * lean, (h - c) * lean) <= 0:
                self._die(i)

    def run(self, strat: Strategy) -> Sim:
        b = self.b
        n = len(b)
        for i in range(n):
            live = i >= self.start_i
            if live and not self.dead:
                self._bar(i)
            if live and (i == n - 1 or b.day[i + 1] != b.day[i]):
                self.marks.append((b.day[i], 0.0 if self.dead else self.equity()))
            if not self.dead:
                strat.on_bar(self, i, live)
        return self

    def all_trades(self) -> list[Trade]:
        return sorted(self.closed + self.trades, key=lambda t: t.entry_i)


# ── strategie ────────────────────────────────────────────────────────────────
class Grok:
    """Tři klouzavé průměry: třetina účtu za každý z průměrů 50/150/200, nad kterým je close."""

    name = "grok"
    WINDOWS = (50, 150, 200)
    SIZE_TIMES = 1.0

    def on_bar(self, sim: Sim, i: int, live: bool) -> None:
        if not live or i + 1 < max(self.WINDOWS):
            return
        u = sim.b.c[: i + 1] - sim.b.g[: i + 1]
        price = u[-1]
        slices = sum(1 for w in self.WINDOWS if price > u[-w:].mean())
        held = sim.positions
        if slices == sum(int(t.tag) for t in held):
            return
        for t in held:  # celá pozice se zavře a nová velikost se koupí na témže open
            sim.close(t)
        if slices:
            size = 100.0 * self.SIZE_TIMES / len(self.WINDOWS) * slices
            sim.buy(i, size_pct=size, tag=str(slices), qty=slices / len(self.WINDOWS))


class Gemini:
    """Nákup slabého závěru: close ve spodní pětině rozpětí dne, ven po silném dni nebo 2 barech."""

    name = "gemini"
    IBS_EDGE = 0.20
    IBS_MID = 0.50
    MAX_HOLD_BARS = 2
    ATR_BARS = 20
    STOP_ATR = 2.5
    SIZE_TIMES = 2.29
    RISK_PCT = 3.5 * SIZE_TIMES
    MAX_SIZE_PCT = 300.0 * SIZE_TIMES

    def on_bar(self, sim: Sim, i: int, live: bool) -> None:
        b = sim.b
        if not live or i + 1 < self.ATR_BARS + 1:
            return
        high, low, close = float(b.h[i]), float(b.lo[i]), float(b.c[i])
        if high - low <= 0.0:
            return
        ibs = (close - low) / (high - low)
        held = sim.positions
        if held:
            for t in held:
                if ibs > self.IBS_MID or i - t.entry_i + 1 >= self.MAX_HOLD_BARS:
                    sim.close(t)
            return
        if not ibs < self.IBS_EDGE:
            return
        n = self.ATR_BARS
        gi = float(b.g[i])
        prev_close = b.c[i - n : i] - b.g[i - n : i]
        hi, lw = (
            b.h[i - n + 1 : i + 1] - b.g[i - n + 1 : i + 1],
            b.lo[i - n + 1 : i + 1] - b.g[i - n + 1 : i + 1],
        )
        atr = float((np.maximum(hi, prev_close) - np.minimum(lw, prev_close)).mean())
        if atr <= 0.0:
            return
        stop_dist = self.STOP_ATR * atr
        if close - stop_dist <= 0.0:
            return
        stop = close - gi - stop_dist
        implied = self.RISK_PCT / (stop_dist / close)
        if implied <= self.MAX_SIZE_PCT:
            sim.buy(i, risk_pct=self.RISK_PCT, stop=stop, tag="reb")
        else:
            sim.buy(i, size_pct=self.MAX_SIZE_PCT, stop=stop, tag="reb")


def _local(t_ns: np.ndarray, zone: str) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """UTC ns → (číslo dne, den v týdnu 0 = pondělí, minuta dne) na hodinách zóny."""
    idx = pd.DatetimeIndex(t_ns.astype("datetime64[ns]"), tz="UTC").tz_convert(zone)
    local = idx.tz_localize(None).asi8
    day = local // DAY_NS
    return day, (day + 3) % 7, (local - day * DAY_NS) // MIN_NS


class ChatGPT:
    """Opening range breakout: pásmo prvních 30 minut, průraz ve směru prvních 30 minut."""

    name = "chatgpt"
    OPEN_MINUTE = 570  # 9:30 New York
    RANGE_MINUTES, ENTRY_END, EXIT_MINUTES = 30, 90, 150
    SIZE_TIMES = 2.03
    MIN_SPREADS, RISK_PCT, MAX_SIZE_PCT = 20.0, 2.5 * SIZE_TIMES, 1000.0 * SIZE_TIMES
    ACTIVITY_DAYS = 20
    # filtr „pásmo aspoň 20 spreadů": spread soutěže jako zlomek ceny (US500 pro ES, USTEC pro NQ)
    SPREAD_FRACTION = {"ES": 0.00006, "NQ": 0.00003}

    def __init__(self, bars: Bars) -> None:
        close_ns = bars.t.astype("int64") + BAR_NS
        self.day, self.wd, self.minute = _local(close_ns, NY)
        self.tn = bars.t.astype("int64")
        self.day_open = _local(self.tn, NY)[0]
        self.frac = self.SPREAD_FRACTION[bars.sym]
        self.history: list[float] = []
        self.state: dict[str, Any] = {"day": None}

    def _opening_range(self, b: Bars, index: int, open_ns: int) -> tuple[float, ...] | None:
        end = index + self.RANGE_MINUTES // 5
        want = open_ns + BAR_NS * np.arange(self.RANGE_MINUTES // 5)
        if end > len(self.tn) or not np.array_equal(self.tn[index:end], want):
            return None
        o, h, lo, c = b.o[index:end], b.h[index:end], b.lo[index:end], b.c[index:end]
        for v in (o, h, lo, c):
            if not np.all(np.isfinite(v)) or np.any(v <= 0):
                return None
        if np.any(h < np.maximum(o, c)) or np.any(lo > np.minimum(o, c)) or np.any(h < lo):
            return None
        high, low, final = float(h.max()), float(lo.min()), float(c[-1])
        return high, low, float(end), final, final - float(o[0]), (high - low) / final

    def on_bar(self, sim: Sim, i: int, live: bool) -> None:
        b = sim.b
        day, wd = int(self.day[i]), int(self.wd[i])
        elapsed = int(self.minute[i]) - self.OPEN_MINUTE
        if live:
            for t in sim.positions:
                if (
                    int(self.day_open[t.entry_i]) != day
                    or elapsed >= self.EXIT_MINUTES
                    or elapsed < 0
                    or wd >= 5
                ):
                    sim.close(t)
        if wd >= 5:
            return
        st = self.state
        if st["day"] != day:
            st = self.state = {
                "day": day,
                "attempted": False,
                "collected": False,
                "eligible": False,
                "range": None,
                "direction": 0,
            }
        if not st["collected"] and elapsed >= self.RANGE_MINUTES:
            st["collected"] = True
            now_ns = int(self.tn[i]) + BAR_NS
            open_ns = now_ns - elapsed * MIN_NS
            index = int(np.searchsorted(self.tn[: i + 1], open_ns))
            res = self._opening_range(b.head(i + 1), index, open_ns) if index <= i else None
            if res is not None:
                high, low, end, final, body, activity = res
                prior = (
                    float(np.median(self.history))
                    if len(self.history) == self.ACTIVITY_DAYS
                    else None
                )
                self.history.append(activity)
                del self.history[: -self.ACTIVITY_DAYS]
                width = high - low
                st["range"] = (high, low, int(end))
                st["direction"] = 1 if body > 0 else -1
                st["eligible"] = (
                    width > 0
                    and width >= self.MIN_SPREADS * final * self.frac
                    and abs(body) >= 0.5 * width
                    and prior is not None
                    and activity >= prior
                )
        if not live or not (self.RANGE_MINUTES < elapsed <= self.ENTRY_END):
            return
        if st["attempted"] or not st["eligible"]:
            return
        high, low, index = st["range"]
        closes = b.c[index : i + 1]
        breaks = np.flatnonzero((closes > high) | (closes < low))
        if len(breaks) == 0:
            return
        st["attempted"] = True
        if index + int(breaks[0]) != i or sim.positions or sim.orders:
            return
        if not sim.fixed and sim.equity() <= 0:
            return
        price = float(b.c[i])
        side = 1 if price > high else -1
        if side != st["direction"]:
            return
        # data jsou obchodní ceny, ne bid: stop je přesně druhá strana pásma na obou stranách
        stop = low if side > 0 else high
        distance = side * (price - stop)
        if distance <= 0 or stop <= 0:
            return
        size = min(self.MAX_SIZE_PCT, self.RISK_PCT * price / distance)
        order = sim.buy if side > 0 else sim.sell
        order(i, size_pct=size, stop=stop, expire_bars=1, tag="orb")


class Claude:
    """Tři obchody podle hodin: Tokio 9:30–9:55 long, 9:55–10:30 short, Londýn 9:00–13:00 short."""

    name = "claude"
    # tag, strana, hodiny, vstup, výstup, váha, denní pohyb v bp (hodnoty soutěže), jen platební dny
    TRADES = (
        ("yen_buy", +1, "Tokyo", (9, 30), (9, 55), 1.0, 8.28, True),
        ("yen_short", -1, "Tokyo", (9, 55), (10, 30), 0.5, 9.89, True),
        ("euro_short", -1, "London", (9, 0), (13, 0), 1.0, 21.98, False),
    )
    SIZE_TIMES = 2.26
    SIZE = 629.0 * SIZE_TIMES
    LIMIT_PCT = 1000.0 * SIZE_TIMES
    STOP_QUICK_PCT, STOP_SLOW_PCT, QUICK_MINUTES = 0.5, 1.0, 65
    SWITCH = {False: 500, True: 140}
    BARS_BEFORE = 12
    WARMUP_BARS = 600
    SETTLEMENT_DATES = (5, 10, 15, 20, 25, 30)

    def __init__(self, bars: Bars) -> None:
        self.tn = bars.t.astype("int64")
        close_ns = self.tn + BAR_NS
        self.clock = {"Tokyo": _local_fixed(close_ns, 9 * 60), "London": _local(close_ns, LONDON)}
        self.cost = COST_POINTS[bars.sym]
        self.paper: dict[str, dict[str, Any]] = {}
        self.by_tag = {row[0]: row for row in self.TRADES}

    @staticmethod
    def _minute(hm: tuple[int, int]) -> int:
        return hm[0] * 60 + hm[1]

    def _length(self, row: tuple[Any, ...]) -> int:
        return self._minute(row[4]) - self._minute(row[3])

    @staticmethod
    def _utc_of(day: int, minute: int, clock: str) -> int:
        local = day * DAY_NS + minute * MIN_NS
        if clock == "Tokyo":
            return local - 9 * 60 * MIN_NS
        return int(pd.Timestamp(local).tz_localize(LONDON).value)

    def settlement_day(self, day: int) -> bool:
        def dom(number: int) -> int:
            return int(str(np.datetime64(int(number), "D"))[8:10])

        if dom(day) in self.SETTLEMENT_DATES:
            return True
        friday = (day + 3) % 7 == 4
        dates = self.SETTLEMENT_DATES
        return friday and (dom(day + 1) in dates or dom(day + 2) in dates)

    def _ready(self, i: int, now_ns: int) -> bool:
        if i + 1 < self.WARMUP_BARS:
            return False
        want = now_ns - BAR_NS * np.arange(self.BARS_BEFORE, 0, -1)
        return bool(np.array_equal(self.tn[i + 1 - self.BARS_BEFORE : i + 1], want))

    def _paper_result(
        self, b: Bars, n: int, side: int, entry_ns: int, exit_ns: int
    ) -> tuple[bool, float | None]:
        """Papírový výsledek jednoho minulého dne v bp po nákladech; vidí jen prvních n barů."""
        time = self.tn[:n]
        k = int(np.searchsorted(time, entry_ns))
        if k >= n or k < self.WARMUP_BARS or int(time[k]) != entry_ns:
            return False, None
        want = entry_ns - BAR_NS * np.arange(self.BARS_BEFORE, 0, -1)
        if not np.array_equal(time[k - self.BARS_BEFORE : k], want):
            return False, None
        j = int(np.searchsorted(time, exit_ns))
        if j >= n:
            return True, None
        p_in, p_out = float(b.o[k]), float(b.o[j])
        if not (math.isfinite(p_in) and math.isfinite(p_out) and p_in > 0 and p_out > 0):
            return False, None
        return True, side * 1e4 * math.log(p_out / p_in) - self.cost / p_in * 1e4

    def _past_results(self, b: Bars, n: int, row: tuple[Any, ...], today: int) -> list[float]:
        tag, side, clock, entry, exit_, _, _, settlement_only = row
        memo = self.paper.get(tag)
        if memo is None:
            memo = self.paper[tag] = {"results": [], "next": int(self.tn[0]) // DAY_NS - 1}
        day = memo["next"]
        while day < today:
            if (day + 3) % 7 <= 4 and (not settlement_only or self.settlement_day(day)):
                signal, value = self._paper_result(
                    b,
                    n,
                    side,
                    self._utc_of(day, self._minute(entry), clock),
                    self._utc_of(day, self._minute(exit_), clock),
                )
                if signal and value is None:
                    break
                if signal and value is not None:
                    memo["results"].append(value)
            day += 1
        memo["next"] = day
        results: list[float] = memo["results"]
        return results

    def _due(self, t: Trade, now_ns: int) -> bool:
        row = self.by_tag.get(t.tag.split(" ")[0])
        return row is not None and now_ns >= int(self.tn[t.entry_i]) + self._length(row) * MIN_NS

    def on_bar(self, sim: Sim, i: int, live: bool) -> None:
        if not live:
            return
        b = sim.b
        now_ns = int(self.tn[i]) + BAR_NS
        for t in sim.positions:
            if self._due(t, now_ns):
                sim.close(t)
        used: float | None = None
        for row in self.TRADES:
            tag, side, clock, entry, _, weight, sd_bp, settlement_only = row
            day_a, wd_a, minute_a = self.clock[clock]
            day, weekday, minute = int(day_a[i]), int(wd_a[i]), int(minute_a[i])
            if weekday > 4 or minute != self._minute(entry):
                continue
            if settlement_only and not self.settlement_day(day):
                continue
            if not self._ready(i, now_ns):
                continue
            results = self._past_results(b, i + 1, row, day)
            count = self.SWITCH[settlement_only]
            if len(results) >= count and not sum(results[-count:]) > 0:
                continue
            size = weight * self.SIZE * 10.0 / sd_bp
            if not sim.fixed:
                if used is None:
                    eq = sim.equity()
                    if eq <= 0:
                        used = float("inf")
                    else:
                        live_value = sum(
                            t.units * (sim.last + float(b.g[i]))
                            for t in sim.positions
                            if not self._due(t, now_ns)
                        )
                        used = live_value / eq * 100.0 + sum(o.size_pct or 0.0 for o in sim.orders)
                room = self.LIMIT_PCT - used
                if room <= 0:
                    continue
                if size > room:
                    size, tag = room, tag + " cut"
                used += size
            last = float(b.c[i])
            if not (math.isfinite(last) and last > 0):
                continue
            quick = self._length(row) <= self.QUICK_MINUTES
            stop_pct = self.STOP_QUICK_PCT if quick else self.STOP_SLOW_PCT
            order = sim.buy if side > 0 else sim.sell
            order(
                i,
                size_pct=size,
                stop=last * (1.0 - side * stop_pct / 100.0),
                expire_bars=1,
                tag=tag,
            )


def _local_fixed(t_ns: np.ndarray, minutes_ahead: int) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Hodiny bez letního času (Tokio = UTC + 9 h)."""
    local = t_ns + minutes_ahead * MIN_NS
    day = local // DAY_NS
    return day, (day + 3) % 7, (local - day * DAY_NS) // MIN_NS


STRATEGIES = {"grok": "D1", "gemini": "D1", "chatgpt": "M5", "claude": "M5"}


def make_strategy(name: str, bars: Bars) -> Strategy:
    if name == "grok":
        return Grok()
    if name == "gemini":
        return Gemini()
    if name == "chatgpt":
        return ChatGPT(bars)
    if name == "claude":
        return Claude(bars)
    raise SystemExit(f"Neznámá strategie {name}")


# ── vyhodnocení ──────────────────────────────────────────────────────────────
def contest_metrics(days: np.ndarray, eq: np.ndarray, start: np.datetime64) -> dict[str, Any]:
    """Čísla soutěže: roční výnos složeně, největší propad z denních hodnot účtu, Calmar."""
    t = np.concatenate([[np.datetime64(start, "D")], days.astype("datetime64[D]")])
    e = np.concatenate([[START_CASH], eq])
    years = float((t[-1] - t[0]).astype(int)) / YEAR_DAYS
    cagr = -1.0
    if e[-1] > 0:
        cagr = (e[-1] / e[0]) ** (1.0 / years) - 1.0 if years > 0 else 0.0
    peak = np.maximum.accumulate(e)
    dd_series = (peak - e) / peak
    dd = float(dd_series.max())
    low = int(dd_series.argmax())
    high = int(e[: low + 1].argmax())
    calmar = cagr / dd if dd > 0 else (math.inf if cagr > 0 else 0.0)
    return {
        "years": years,
        "end": float(e[-1]),
        "cagr": cagr,
        "maxdd": dd,
        "calmar": calmar,
        "dd_from": t[high].astype(object),
        "dd_to": t[low].astype(object),
    }


def monthly_returns(days: np.ndarray, eq: np.ndarray) -> pd.Series:
    s = pd.Series(eq, index=pd.DatetimeIndex(days.astype("datetime64[ns]")))
    month_end = s.groupby([s.index.year, s.index.month]).last()
    values = np.concatenate([[START_CASH], month_end.to_numpy()])
    return pd.Series(values[1:] / values[:-1] - 1.0, index=month_end.index)


def yearly_returns(days: np.ndarray, eq: np.ndarray) -> dict[int, float]:
    s = pd.Series(eq, index=pd.DatetimeIndex(days.astype("datetime64[ns]")))
    year_end = s.groupby(s.index.year).last()
    values = np.concatenate([[START_CASH], year_end.to_numpy()])
    return {int(y): float(values[k + 1] / values[k] - 1.0) for k, y in enumerate(year_end.index)}


def sr_se(sr: float, n: int) -> float:
    """Směrodatná chyba ročního Sharpe z n denních hodnot (Lo 2002, nezávislé dny)."""
    return math.sqrt((1 + sr * sr / 504) * 252 / n)


def fmt_contest(sim: Sim) -> list[str]:
    days = np.array([m[0] for m in sim.marks])
    eq = np.array([m[1] for m in sim.marks], float)
    m = contest_metrics(days, eq, sim.start_day)
    mr = monthly_returns(days, eq)
    yr = yearly_returns(days, eq)
    trades = sim.all_trades()
    done = [t for t in trades if t.exit is not None]
    wins = sum(1 for t in done if t.side * t.units * (t.exit - t.entry) - t.cost > 0)  # type: ignore[operator]
    sd = float(mr.std(ddof=1)) if len(mr) > 1 else 0.0
    down = float(np.sqrt(np.mean(np.minimum(mr.to_numpy(), 0.0) ** 2))) if len(mr) else 0.0
    sharpe = float(mr.mean()) / sd * math.sqrt(12) if sd > 0 else float("nan")
    sortino = float(mr.mean()) / down * math.sqrt(12) if down > 0 else float("nan")
    lines = [
        f"  účet soutěže: konec {m['end']:,.0f} $ · ročně {m['cagr']:+.1%} · max. propad"
        f" {m['maxdd']:.1%} ({m['dd_from']} … {m['dd_to']}) · Calmar {m['calmar']:.2f}"
        + (" · ÚČET NA NULE" if sim.dead else ""),
        f"    Sharpe {sharpe:.2f} · Sortino {sortino:.2f} · volatilita {sd * math.sqrt(12):.1%}"
        f" · ziskové měsíce {float((mr > 0).mean()):.0%} · nejlepší {float(mr.max()):+.1%}"
        f" · nejhorší {float(mr.min()):+.1%} · let {m['years']:.2f}",
        f"    obchodů {len(trades)} ({len(trades) / m['years']:.0f} za rok) · ziskových"
        f" {wins / len(done):.1%}"
        if done
        else "    obchodů 0",
    ]
    if done:
        lines[-1] += (
            f" · na stopu {sum(t.reason == 'stop' for t in done)}"
            f" · přes roll {sum(t.rolls > 0 for t in trades)}"
            f" · zmenšeno pákou {sum(t.cut for t in trades)} · odmítnuto {sim.rejected}"
        )
    lines.append("    po letech: " + " · ".join(f"{y} {r:+.1%}" for y, r in yr.items()))
    return lines


def fmt_micro(sim: Sim, sym: str) -> list[str]:
    eq = np.array([m[1] for m in sim.marks], float)
    x = np.diff(np.concatenate([[0.0], eq]))
    n = len(x)
    lines = []
    head = f"  1 mikro ({'MES' if sym == 'ES' else 'MNQ'}): dnů {n} · Σ {x.sum():+,.0f} $"
    if n >= 3 and x.std(ddof=1) > 0:
        sr = float(x.mean() / x.std(ddof=1) * math.sqrt(252))
        se = sr_se(sr, n)
        run = np.cumsum(x)
        dd = float((run - np.maximum.accumulate(np.maximum(run, 0.0))).min())
        head += (
            f" · Sharpe {sr:+.2f} ± {se:.2f} (95 % {sr - 1.96 * se:+.2f} … {sr + 1.96 * se:+.2f})"
            f" · t {sr * math.sqrt(n / 252):+.2f} · max. propad {dd:+,.0f} $"
            f" · nejhorší den {x.min():+,.0f} $"
        )
    lines.append(head)
    usd = POINT_USD[sym]
    done = [t for t in sim.all_trades() if t.exit is not None]
    for tag in sorted({t.tag.split(" ")[0] for t in done}):
        sel = [t for t in done if t.tag.split(" ")[0] == tag]
        gross = np.array([t.gross_points for t in sel])
        net = np.array([t.gross_points - t.cost / t.units for t in sel])
        usd_net = float(np.mean([n * t.qty for n, t in zip(net, sel, strict=True)])) * usd
        line = (
            f"    {tag}: obchodů {len(sel)} · ziskových {float((net > 0).mean()):.1%}"
            f" · průměr hrubý {gross.mean():+.2f} b, čistý {net.mean():+.2f} b"
            f" ({usd_net:+.2f} $ při velikosti obchodu)"
        )
        if len(sel) > 2 and net.std(ddof=1) > 0:
            line += f" · t {net.mean() / net.std(ddof=1) * math.sqrt(len(sel)):+.2f}"
        risk = np.array([t.risk for t in sel if t.risk], float)
        if len(risk) == len(sel) and len(sel) > 2:
            r = net / risk
            t_r = r.mean() / r.std(ddof=1) * math.sqrt(len(r))
            line += f" · průměr {r.mean():+.3f} R (t {t_r:+.2f})"
        lines.append(line)
    return lines


def fmt_hold(bars: Bars, start_i: int, start_day: np.datetime64) -> str:
    """Držení 1× futures bez pravidla a bez nákladů (měřítko)."""
    u = bars.c - bars.g
    first = float(bars.o[start_i] - bars.g[start_i])
    units = START_CASH / float(bars.o[start_i])
    eq = START_CASH + units * (u[start_i:] - first)
    idx = np.nonzero(np.r_[bars.day[start_i + 1 :] != bars.day[start_i:-1], True])[0]
    m = contest_metrics(bars.day[start_i:][idx], eq[idx], start_day)
    return (
        f"  držení futures bez pravidla (1× účet při startu, bez nákladů): konec {m['end']:,.0f} $"
        f" · ročně {m['cagr']:+.1%} · max. propad {m['maxdd']:.1%} · Calmar {m['calmar']:.2f}"
    )


# ── běh ──────────────────────────────────────────────────────────────────────
def load_bars(
    kind: str,
    sym: str,
    last: dt.date,
    daily_dir: Path | None,
    bars_dir: Path,
    adjust: bool = True,
) -> Bars:
    if kind == "D1":
        if daily_dir is None:
            raise SystemExit("Denní strategie potřebuje --daily-dir")
        bars = prepare_daily(sym, daily_dir, last)[0]
        if (
            not adjust
        ):  # diagnostika: cenová řada bez odečtení mezer rollů (jako index bez financování)
            bars.g[:] = 0.0
            bars.notes.append("BEZ odečtení mezer rollů (diagnostika, ne výsledek futures)")
        return bars
    return to_m5(sym, load_minutes(sym, bars_dir, last))


def simulate(
    name: str, bars: Bars, start: dt.date | None, *, fixed: bool, spread_pct: float = 0.0
) -> Sim:
    sym = bars.sym
    cost = COST_POINTS.get(sym, 0.0)
    usd = POINT_USD[sym] if fixed else None
    sim = Sim(bars, cost_points=cost, start_day=start, usd_per_point=usd, spread_pct=spread_pct)
    return sim.run(make_strategy(name, bars))


def cmd_run(a: argparse.Namespace) -> None:
    kind = STRATEGIES[a.strategy]
    for sym in a.symbols:
        bars = load_bars(kind, sym, a.to, a.daily_dir, a.bars_dir, not a.no_roll_adjust)
        acct = simulate(a.strategy, bars, a.start, fixed=False)
        micro = simulate(a.strategy, bars, a.start, fixed=True)
        first = bars.day[acct.start_i]
        print(f"== {a.strategy} · {sym} · {first} … {bars.day[-1]}")
        for note in bars.notes:
            print(f"  data: {note}")
        for line in fmt_contest(acct) + fmt_micro(micro, sym):
            print(line)
        print(fmt_hold(bars, acct.start_i, acct.start_day))
        for line in trades_over_jumps(micro):
            print(line)
        if a.trades:
            usd = POINT_USD[sym]
            for t in micro.all_trades():
                if t.exit is None or t.exit_i is None:
                    continue
                net = (t.gross_points - t.cost / t.units) * usd * t.qty
                side = "L" if t.side > 0 else "S"
                out = t.exit + float(bars.g[t.exit_i])
                print(
                    f"    {bars.t[t.entry_i]} → {bars.t[t.exit_i]} {t.tag} {side}"
                    f" {t.entry_actual:.2f} → {out:.2f} {t.reason} {net:+.0f} $"
                )


def trades_over_jumps(sim: Sim) -> list[str]:
    """Obchody, v jejichž trvání leží skok mezi minutami (roll, vadná data nebo pohyb trhu)."""
    b = sim.b
    out = []
    for t in sim.all_trades():
        t0 = int(sim.tn[t.entry_i])
        t1 = int(sim.tn[t.exit_i if t.exit_i is not None else len(b) - 1]) + sim.step_ns
        inside = [(ns, r) for ns, r in b.jumps if t0 < ns <= t1]
        if inside:
            listed = "; ".join(fmt_jump(ns, r) for ns, r in inside)
            out.append(f"  POZOR obchod {t.tag} od {b.t[t.entry_i]} má uvnitř skok: {listed}")
    return out or (["  obchod se skokem ≥ 0,4 % uvnitř: žádný"] if b.jumps else [])


def truncation_report(name: str, bars: Bars, start: dt.date | None) -> list[tuple[int, int, bool]]:
    """Test uříznutí: obchody a účet před hranicí jsou stejné na celých i uříznutých datech.

    Vrací (počet barů řezu, obchodů v uříznutém běhu, shoda) pro tři řezy.
    """
    full = simulate(name, bars, start, fixed=False)
    ref = {m[0]: m[1] for m in full.marks}
    out = []
    for share in (0.35, 0.6, 0.85):
        n = full.start_i + int((len(bars) - full.start_i) * share)
        part = simulate(name, bars.head(n), start, fixed=False)
        days = sorted({m[0] for m in part.marks})[:-1]  # poslední den řezu je neúplný
        got = {m[0]: m[1] for m in part.marks}
        bad = [d for d in days if not math.isclose(ref[d], got[d], rel_tol=1e-9, abs_tol=1e-6)]
        a_tr = [(t.entry_i, t.side, round(t.units, 6)) for t in full.all_trades() if t.entry_i < n]
        b_tr = [(t.entry_i, t.side, round(t.units, 6)) for t in part.all_trades()]
        out.append((n, len(b_tr), not bad and a_tr == b_tr))
    return out


def cmd_check(a: argparse.Namespace) -> None:
    kind = STRATEGIES[a.strategy]
    for sym in a.symbols:
        bars = load_bars(kind, sym, a.to, a.daily_dir, a.bars_dir, not a.no_roll_adjust)
        for n, trades, ok in truncation_report(a.strategy, bars, a.start):
            print(
                f"{a.strategy} {sym}: řez po {n} barech ({bars.day[n - 1]}): obchodů {trades},"
                f" {'shoda' if ok else 'NESHODA'}"
            )
            if not ok:
                raise SystemExit("Test uříznutí selhal")
            if kind == "D1":
                # i příprava dat nesmí záviset na budoucnosti: bary připravené z dat uříznutých
                # v témže dni se smějí lišit jen v posledních BASIS_BARS barech (odhad mezery rollu)
                cut_day = bars.day[n - 1].astype(object)
                part = load_bars(kind, sym, cut_day, a.daily_dir, a.bars_dir, not a.no_roll_adjust)
                m = n - BASIS_BARS
                same = len(part) == n and all(
                    np.allclose(x[:m], y[:m], rtol=0, atol=1e-9)
                    for x, y in zip(_arrays(part)[2:], _arrays(bars)[2:], strict=True)
                )
                verdict = "shoda" if same else "NESHODA"
                print(f"{a.strategy} {sym}: příprava dat do {cut_day}: {verdict}")
                if not same:
                    raise SystemExit("Příprava denních dat závisí na pozdějších barech")


def cmd_replicate(a: argparse.Namespace) -> None:
    """Kontrola simulátoru: zveřejněná čísla strategie Grok na QQQ (spread 0,003 %, bez komise)."""
    if a.daily_dir is None:
        raise SystemExit("replicate potřebuje --daily-dir")
    published = {
        "2012–2020": "26 220 $ · +11,4 % · propad 18,6 % · Calmar 0,61 · 187 obchodů",
        "2021 – 27. 11. 2026": "20 811 $ · +13,2 % · propad 14,3 % · Calmar 0,92 · 130 obchodů",
    }
    full = plain_daily("QQQ", a.daily_dir, dt.date(2026, 11, 27))
    cut = int(np.searchsorted(full.day, np.datetime64("2021-01-01")))
    # první den cenového souboru autora není zveřejněný;
    # zveřejněná čísla vycházejí přesně pro 19. 1. 2012
    first = int(np.searchsorted(full.day, np.datetime64("2012-01-19")))
    runs = {
        "2012–2020": (Bars("QQQ", *(v[first:cut] for v in _arrays(full)), 1440), None),
        "2021 – 27. 11. 2026": (full, dt.date(2021, 1, 1)),
    }
    for label, (bars, start) in runs.items():
        sim = Sim(bars, cost_points=0.0, start_day=start, spread_pct=0.00003).run(Grok())
        print(f"== Grok na QQQ {label} (data do {bars.day[-1]})")
        print(f"  zveřejněno: {published[label]}")
        for line in fmt_contest(sim)[:3]:
            print(line)


def _arrays(b: Bars) -> tuple[np.ndarray, ...]:
    return (b.t, b.day, b.o, b.h, b.lo, b.c, b.g)


def cmd_audit_daily(a: argparse.Namespace) -> None:
    if a.daily_dir is None:
        raise SystemExit("audit-daily potřebuje --daily-dir")
    for sym in a.symbols:
        bars, splices = prepare_daily(sym, a.daily_dir, a.to)
        print(f"== {sym}: {bars.notes[0]}")
        rel = np.array([s.rel for s in splices])
        print(
            f"  mezera rollu / cena: medián {np.median(rel):+.2%}, rozsah {rel.min():+.2%} …"
            f" {rel.max():+.2%}; součet mezer {bars.g[-1]:+.1f} b"
        )
        by_year: dict[int, list[float]] = {}
        for s in splices:
            by_year.setdefault(s.expiry.year, []).append(s.rel)
        print(
            "  roční součet mezer: " + " · ".join(f"{y} {sum(v):+.2%}" for y, v in by_year.items())
        )
        idx = read_yahoo(a.daily_dir / f"{YAHOO[sym][1]}.csv", a.to).set_index("date")["close"]
        u = pd.Series(bars.c - bars.g, index=pd.DatetimeIndex(bars.day.astype("datetime64[ns]")))
        prev_close = pd.Series(bars.c, index=u.index).shift(1)
        both = pd.concat([u.diff() / prev_close, idx.pct_change()], axis=1, sort=True)
        both = both.dropna()
        diff = both.iloc[:, 0] - both.iloc[:, 1]
        big = int((diff.abs() > 0.01).sum())
        print(
            f"  denní výnos futures (cena − g) proti indexu: korelace {both.corr().iloc[0, 1]:.4f}"
            f" · σ rozdílu {diff.std() * 1e4:.1f} bp · |rozdíl| > 1 % u {big} dnů z {len(diff)}"
        )
        weak = [s for s in splices if s.n_old < BASIS_BARS or s.n_new < BASIS_BARS or not s.rebuilt]
        print(
            f"  rolly s neúplným okolím nebo bez dopočteného baru: {[str(s.expiry) for s in weak]}"
        )


def cmd_audit_overlap(a: argparse.Namespace) -> None:
    """Denní bary z Yahoo proti seancím z minutových barů aplikace; žádný výnos strategie."""
    if a.daily_dir is None or a.start is None:
        raise SystemExit("audit-overlap potřebuje --daily-dir a --from")
    for sym in a.symbols:
        bars, splices = prepare_daily(sym, a.daily_dir, a.to)
        mins = load_minutes(sym, a.bars_dir, a.to)
        sb = session_bars(mins)
        sb = sb[[d >= a.start for d in sb.index]]
        y = pd.DataFrame(
            {"o": bars.o, "h": bars.h, "lo": bars.lo, "c": bars.c, "g": bars.g},
            index=[d.astype(object) for d in bars.day],
        )
        m = sb.join(y, how="inner", rsuffix="_y")
        full = m[(m["k_first"] == 0) & (m["k_last"] == 1379)]
        print(
            f"== {sym}: seancí z minut {len(sb)}, společných s Yahoo {len(m)}, úplných {len(full)}"
        )
        for col, ref in (("o", "o"), ("h", "h"), ("lo", "lo"), ("c", "c"), ("c", "c16")):
            d = full[f"{col}_y"] - full[ref]
            hit = float((d.abs() < TICK / 2).mean())
            print(
                f"  Yahoo {col} − minuty {ref}: shoda na tick {hit:.0%}"
                f" · medián |rozdílu| {float(d.abs().median()):.2f} b · 95. percentil"
                f" {float(d.abs().quantile(0.95)):.2f} b"
            )
        ibs_y = (full["c_y"] - full["lo_y"]) / (full["h_y"] - full["lo_y"])
        ibs_m = (full["c"] - full["lo"]) / (full["h"] - full["lo"])
        print(
            f"  IBS: |rozdíl| > 0,1 u {float(((ibs_y - ibs_m).abs() > 0.1).mean()):.1%} seancí;"
            f" shoda stavu IBS < 0,2 u {float(((ibs_y < 0.2) == (ibs_m < 0.2)).mean()):.1%}"
        )
        # mezery rollů: skok open − předchozí close na hranici seancí v minutách aplikace
        gaps = (sb["o"] - sb["c"].shift(1)) / sb["c"].shift(1)
        for s in splices:
            if s.expiry < a.start:
                continue
            win = gaps[[abs((d - s.expiry).days) <= 12 for d in gaps.index]]
            true = win[win.abs() > 0.005]
            got = "; ".join(f"{d} {v:+.2%}" for d, v in true.items()) or "nenalezena"
            print(
                f"  roll {s.expiry}: odhad z báze {s.rel:+.2%} ({s.gap:+.1f} b) · v minutách: {got}"
            )


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = p.add_subparsers(dest="cmd", required=True)

    def common(s: argparse.ArgumentParser) -> None:
        s.add_argument("--symbol", dest="symbols", choices=SYMBOLS, action="append")
        s.add_argument("--from", dest="start", type=dt.date.fromisoformat, default=None)
        s.add_argument("--to", type=dt.date.fromisoformat, required=True)
        s.add_argument("--daily-dir", type=Path, default=None)
        s.add_argument("--bars-dir", type=Path, default=Path("data/derived"))

    for name, fn in (("run", cmd_run), ("check", cmd_check)):
        s = sub.add_parser(name)
        s.add_argument("strategy", choices=sorted(STRATEGIES))
        s.add_argument("--trades", action="store_true", help="vypsat obchody (1 mikro)")
        s.add_argument(
            "--no-roll-adjust",
            action="store_true",
            help="diagnostika denních strategií: neodečítat mezery rollů",
        )
        common(s)
        s.set_defaults(fn=fn)
    for name, fn in (("audit-daily", cmd_audit_daily), ("audit-overlap", cmd_audit_overlap)):
        s = sub.add_parser(name)
        common(s)
        s.set_defaults(fn=fn)
    s = sub.add_parser("replicate")
    s.add_argument("--daily-dir", type=Path, default=None)
    s.set_defaults(fn=cmd_replicate)
    a = p.parse_args()
    if getattr(a, "symbols", None) is None:
        a.symbols = list(SYMBOLS)
    a.fn(a)


if __name__ == "__main__":
    main()
