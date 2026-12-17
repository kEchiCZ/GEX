"""Zpráva o nákupu slabého závěru na ES a NQ (#2040): zisk 1 mikra v čase, náklady, riziko, grafy.

Pravidla ani simulátor tu nejsou. Skript volá zmrazený `measure_ai_contest_2029.py` (#2029, po
druhém období se nemění) se stejnými daty a obdobími a nad jeho obchody a denními hodnotami jen
sčítá a kreslí:

    uv run python scripts/report_ibs_2040.py --daily-dir <dl_ext> --out docs/img [--json <soubor>]

Vstup: denní řady Yahoo z archivu laboratoře #1901 (`ESF.csv`, `NQF.csv`, `GSPC.csv`, `NDX.csv`).
Výstup: tabulky v Markdownu na standardní výstup, grafy SVG do `--out`, volitelně řady v JSON.

Náklad round-tripu se dělí podle enginu (`compute/setup_summary.py`, #1402): poplatky mikra 1,22 $
(2 × 0,61 $: komise 0,25 + CME 0,35 + NFA 0,01) a zbytek je skluz 1 tick na stranu.
"""

from __future__ import annotations

import argparse
import datetime as dt
import importlib.util
import json
import math
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape

import numpy as np

FROZEN = Path(__file__).resolve().parent / "measure_ai_contest_2029.py"
STRATEGY = "gemini"
PERIODS: tuple[tuple[int, dt.date | None, dt.date], ...] = (
    (1, None, dt.date(2019, 12, 31)),
    (2, dt.date(2020, 1, 2), dt.date(2026, 11, 25)),
)
MICRO = {"ES": "MES", "NQ": "MNQ"}
FEE_RT_USD = 1.22  # poplatky mikra za round-trip (`fee_per_micro_contract_usd`, #1402)
COST_MULTIPLES = (1, 2, 3, 5)
NBSP = " "
MINUS = "−"


def load_frozen() -> Any:
    spec = importlib.util.spec_from_file_location("measure_ai_contest_2029", FROZEN)
    if spec is None or spec.loader is None:
        raise SystemExit(f"Nejde načíst {FROZEN}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


# ── data jednoho běhu ────────────────────────────────────────────────────────
@dataclass(frozen=True)
class Row:
    """Jeden obchod 1 mikra v USD."""

    entry_day: dt.date
    exit_day: dt.date | None  # None = otevřený na konci období, oceněný posledním závěrem
    entry_price: float
    sessions: int  # kolik závěrů seance obchod přečkal
    gross_usd: float
    fee_usd: float
    slip_usd: float
    stop_usd: float  # vzdálenost stopu při vstupu
    reason: str

    @property
    def cost_usd(self) -> float:
        return self.fee_usd + self.slip_usd

    @property
    def net_usd(self) -> float:
        return self.gross_usd - self.cost_usd


@dataclass(frozen=True)
class Cell:
    """Běh jednoho instrumentu v jednom období: denní součet zisku 1 mikra a jeho obchody."""

    sym: str
    period: int
    days: np.ndarray  # datetime64[D]
    equity: np.ndarray  # součet zisku po nákladech na konci dne (USD)
    notional: np.ndarray  # hodnota kontraktu na konci předchozího dne (USD)
    hold: np.ndarray  # denní zisk držení 1 mikra bez nákladů (USD)
    rows: tuple[Row, ...]

    @property
    def daily(self) -> np.ndarray:
        return np.asarray(np.diff(np.concatenate([[0.0], self.equity])))

    @property
    def closed(self) -> tuple[Row, ...]:
        return tuple(r for r in self.rows if r.exit_day is not None)


def _date(d: np.datetime64) -> dt.date:
    out = d.astype("datetime64[D]").astype(object)
    assert isinstance(out, dt.date)
    return out


def build_cell(sim: Any, sym: str, period: int, point_usd: float) -> Cell:
    """Převede běh zmrazeného simulátoru s pevnou velikostí (1 mikro) na denní řady a obchody."""
    b = sim.b
    days = np.array([m[0] for m in sim.marks]).astype("datetime64[D]")
    equity = np.array([m[1] for m in sim.marks], float)
    idx = np.arange(sim.start_i, sim.start_i + len(days))
    prev_close = np.where(idx > 0, b.c[np.maximum(idx - 1, 0)], b.o[idx])
    flat = b.c - b.g  # cena bez mezer rollů: zisk držení futures
    prev_flat = np.where(idx > 0, flat[np.maximum(idx - 1, 0)], b.o[idx] - b.g[idx])
    rows: list[Row] = []
    for t in sim.all_trades():
        is_open = t.exit is None
        end = sim.last if is_open else t.exit
        exit_i = len(b) - 1 if is_open else t.exit_i
        fee = FEE_RT_USD * t.qty * (1 + t.rolls)
        slip = t.cost - fee
        if slip < -1e-9:
            raise SystemExit(f"{sym}: náklad obchodu {t.cost:.2f} $ je menší než poplatky {fee}")
        rows.append(
            Row(
                entry_day=_date(b.day[t.entry_i]),
                exit_day=None if is_open else _date(b.day[exit_i]),
                entry_price=float(t.entry_actual),
                sessions=int(exit_i - t.entry_i) + (1 if is_open else 0),
                gross_usd=float(t.units * t.side * (end - t.entry)),
                fee_usd=float(fee),
                slip_usd=float(slip),
                stop_usd=float(t.units * t.risk) if t.risk else 0.0,
                reason="otevřený" if is_open else t.reason,
            )
        )
    return Cell(
        sym=sym,
        period=period,
        days=days,
        equity=equity,
        notional=prev_close * point_usd,
        hold=(flat[idx] - prev_flat) * point_usd,
        rows=tuple(rows),
    )


def collect(mod: Any, daily_dir: Path) -> dict[tuple[str, int], Cell]:
    """Stejné běhy jako v #2029: obě období, ES a NQ, 1 mikro s náklady zmrazeného skriptu."""
    cells: dict[tuple[str, int], Cell] = {}
    for sym in mod.SYMBOLS:
        for period, start, last in PERIODS:
            bars = mod.load_bars("D1", sym, last, daily_dir, Path("."))
            sim = mod.simulate(STRATEGY, bars, start, fixed=True)
            cells[(sym, period)] = build_cell(sim, sym, period, mod.POINT_USD[sym])
    return cells


# ── výpočty ──────────────────────────────────────────────────────────────────
def drawdown(equity: np.ndarray) -> tuple[float, int, int]:
    """Největší propad součtu zisku (USD ≤ 0) a indexy vrcholu a dna; vrchol se počítá od nuly."""
    peak = np.maximum.accumulate(np.maximum(equity, 0.0))
    under = equity - peak
    low = int(under.argmin())
    high = int(np.nonzero(peak[: low + 1] == peak[low])[0][0])
    return float(under[low]), high, low


def longest_underwater(days: np.ndarray, equity: np.ndarray) -> tuple[int, dt.date, dt.date]:
    """Nejdelší doba bez nového maxima součtu zisku v kalendářních dnech (od, do)."""
    best, since, peak = (0, days[0], days[0]), days[0], 0.0
    for day, value in zip(days, equity, strict=True):
        if value >= peak:
            peak, since = float(value), day
            continue
        span = int((day - since).astype(int))
        if span > best[0]:
            best = (span, since, day)
    return best[0], _date(best[1]), _date(best[2])


def cost_table(rows: tuple[Row, ...], multiples: tuple[int, ...]) -> list[tuple[int, float]]:
    """Čistý zisk při násobku nákladů; velikost je pevná a pravidla náklad nečtou."""
    gross = sum(r.gross_usd for r in rows)
    cost = sum(r.cost_usd for r in rows)
    return [(k, gross - k * cost) for k in multiples]


def by_year(days: np.ndarray, values: np.ndarray) -> dict[int, float]:
    years = days.astype("datetime64[Y]").astype(int) + 1970
    return {int(y): float(values[years == y].sum()) for y in np.unique(years)}


def summarize(cell: Cell) -> dict[str, Any]:
    """Čísla jedné buňky zprávy; součty berou i obchod otevřený na konci období."""
    rows, closed, daily = cell.rows, cell.closed, cell.daily
    net = np.array([r.net_usd for r in closed])
    gross = sum(r.gross_usd for r in rows)
    fee = sum(r.fee_usd for r in rows)
    slip = sum(r.slip_usd for r in rows)
    low, i_high, i_low = drawdown(cell.equity)
    water = longest_underwater(cell.days, cell.equity)
    stops = np.array([r.stop_usd for r in closed if r.stop_usd > 0])
    n = len(closed)
    years = float((cell.days[-1] - cell.days[0]).astype(int)) / 365.25
    return {
        "days": len(cell.days),
        "years": years,
        "trades": n,
        "open": len(rows) - n,
        "wins": float((net > 0).mean()) if n else 0.0,
        "gross": gross,
        "fee": fee,
        "slip": slip,
        "net": gross - fee - slip,
        "total": float(cell.equity[-1]),
        "cost_share": (fee + slip) / gross if gross > 0 else math.nan,
        "break_even": gross / (fee + slip) if fee + slip > 0 else math.nan,
        "avg_gross": float(np.mean([r.gross_usd for r in closed])) if n else 0.0,
        "avg_cost": float(np.mean([r.cost_usd for r in closed])) if n else 0.0,
        "avg_net": float(net.mean()) if n else 0.0,
        "t": float(net.mean() / net.std(ddof=1) * math.sqrt(n)) if n > 2 else math.nan,
        "best": float(net.max()) if n else 0.0,
        "worst": float(net.min()) if n else 0.0,
        "worst_day": float(daily.min()),
        "max_dd": low,
        "dd_from": _date(cell.days[i_high]),
        "dd_to": _date(cell.days[i_low]),
        "underwater_days": water[0],
        "underwater_from": water[1],
        "underwater_to": water[2],
        "stopped": sum(r.reason == "stop" for r in closed),
        "stop_median": float(np.median(stops)) if len(stops) else 0.0,
        "stop_max": float(stops.max()) if len(stops) else 0.0,
        "sessions": float(np.mean([r.sessions for r in closed])) if n else 0.0,
        "in_market": sum(r.sessions for r in rows) / len(cell.days),
    }


@dataclass(frozen=True)
class Chain:
    """Obě období jednoho instrumentu za sebou; druhé navazuje na konec prvního."""

    sym: str
    days: np.ndarray
    usd: np.ndarray  # součet zisku 1 mikra po nákladech
    pct: np.ndarray  # totéž v % hodnoty kontraktu (prostý součet denních výnosů)
    hold_pct: np.ndarray  # držení futures bez nákladů v % hodnoty kontraktu
    split: np.datetime64  # první den druhého období


def chain(first: Cell, second: Cell) -> Chain:
    days = np.concatenate([first.days, second.days])
    daily = np.concatenate([first.daily, second.daily])
    notional = np.concatenate([first.notional, second.notional])
    hold = np.concatenate([first.hold, second.hold])
    return Chain(
        sym=first.sym,
        days=days,
        usd=np.cumsum(daily),
        pct=np.cumsum(daily / notional * 100.0),
        hold_pct=np.cumsum(hold / notional * 100.0),
        split=second.days[0],
    )


# ── formát čísel ─────────────────────────────────────────────────────────────
def _sign(x: float, digits: int) -> str:
    if round(x, digits) == 0:
        return ""
    return "+" if x > 0 else MINUS


def fmt_usd(x: float, *, sign: bool = True) -> str:
    body = f"{abs(x):,.0f}".replace(",", NBSP)
    lead = _sign(x, 0) if sign else (MINUS if round(x) < 0 else "")
    return f"{lead}{body}{NBSP}$"


def fmt_num(x: float, digits: int = 2, *, sign: bool = False) -> str:
    if not math.isfinite(x):
        return "—"
    body = f"{abs(x):,.{digits}f}".replace(",", NBSP).replace(".", ",")
    lead = _sign(x, digits) if sign else (MINUS if round(x, digits) < 0 else "")
    return f"{lead}{body}"


def fmt_pct(x: float, digits: int = 1, *, sign: bool = True) -> str:
    return f"{fmt_num(x, digits, sign=sign)}{NBSP}%"


def fmt_day(d: dt.date) -> str:
    return f"{d.day}.{NBSP}{d.month}.{NBSP}{d.year}"


# ── tabulky ──────────────────────────────────────────────────────────────────
def _table(head: list[str], body: list[list[str]]) -> list[str]:
    lines = ["| " + " | ".join(head) + " |", "|" + "---|" * len(head)]
    return lines + ["| " + " | ".join(r) + " |" for r in body]


def report(cells: dict[tuple[str, int], Cell]) -> list[str]:
    keys = [(sym, p) for p in (1, 2) for sym in ("ES", "NQ")]
    stats = {k: summarize(cells[k]) for k in keys}
    name = {k: f"{MICRO[k[0]]} · období {k[1]}" for k in keys}
    out = ["### Zisk 1 mikro kontraktu po nákladech", ""]
    out += _table(
        ["Kontrakt · období", "Let", "Obchodů", "Ziskových", "Součet", "Na obchod", "t", "V trhu"],
        [
            [
                name[k],
                fmt_num(s["years"], 1),
                str(s["trades"]) + (" + 1 otevřený" if s["open"] else ""),
                fmt_pct(s["wins"] * 100, 0, sign=False),
                fmt_usd(s["total"]),
                fmt_usd(s["avg_net"]),
                fmt_num(s["t"], 2, sign=True),
                fmt_pct(s["in_market"] * 100, 0, sign=False),
            ]
            for k, s in stats.items()
        ],
    )
    out += ["", "### Náklady", ""]
    out += _table(
        [
            "Kontrakt · období",
            "Hrubý zisk",
            "Poplatky",
            "Skluz",
            "Čistý zisk",
            "Náklady z hrubého",
            "Bod zvratu",
        ],
        [
            [
                name[k],
                fmt_usd(s["gross"]),
                fmt_usd(-s["fee"]),
                fmt_usd(-s["slip"]),
                fmt_usd(s["net"]),
                fmt_pct(s["cost_share"] * 100, 0, sign=False),
                f"{fmt_num(s['break_even'], 1)}×",
            ]
            for k, s in stats.items()
        ],
    )
    out += ["", "### Čistý zisk při vyšších nákladech", ""]
    out += _table(
        ["Kontrakt · období"] + [f"náklady {k}×" for k in COST_MULTIPLES],
        [
            [name[k]] + [fmt_usd(v) for _, v in cost_table(cells[k].rows, COST_MULTIPLES)]
            for k in keys
        ],
    )
    out += ["", "### Riziko na 1 mikro", ""]
    out += _table(
        [
            "Kontrakt · období",
            "Největší propad",
            "Od – do",
            "Nejdéle bez nového maxima",
            "Nejhorší den",
            "Nejhorší obchod",
            "Na stopu",
            "Stop: medián / nejvíc",
        ],
        [
            [
                name[k],
                fmt_usd(s["max_dd"]),
                f"{fmt_day(s['dd_from'])} – {fmt_day(s['dd_to'])}",
                f"{fmt_num(s['underwater_days'] / 365.25, 1)} roku"
                f" (od {fmt_day(s['underwater_from'])})",
                fmt_usd(s["worst_day"]),
                fmt_usd(s["worst"]),
                f"{s['stopped']} z {s['trades']}",
                f"{fmt_usd(s['stop_median'], sign=False)} / {fmt_usd(s['stop_max'], sign=False)}",
            ]
            for k, s in stats.items()
        ],
    )
    out += ["", "### Po letech (1 mikro po nákladech)", ""]
    chains = {sym: chain(cells[(sym, 1)], cells[(sym, 2)]) for sym in ("ES", "NQ")}
    usd_year = {
        sym: by_year(c.days, np.diff(np.concatenate([[0.0], c.usd]))) for sym, c in chains.items()
    }
    pct_year = {
        sym: by_year(c.days, np.diff(np.concatenate([[0.0], c.pct]))) for sym, c in chains.items()
    }
    out += _table(
        ["Rok", "MES", "MES v % kontraktu", "MNQ", "MNQ v % kontraktu"],
        [
            [
                str(y),
                fmt_usd(usd_year["ES"][y]),
                fmt_pct(pct_year["ES"][y]),
                fmt_usd(usd_year["NQ"][y]),
                fmt_pct(pct_year["NQ"][y]),
            ]
            for y in sorted(usd_year["ES"])
        ],
    )
    return out


# ── grafy SVG ────────────────────────────────────────────────────────────────
CSS = (
    ":root{--surface:#ffffff;--ink:#191919;--ink2:#666666;--grid:#e7e7e7;--axis:#c2c2c2;"
    "--s1:#257de0;--s2:#f47230;--muted:#a3a3a3}"
    "@media (prefers-color-scheme: dark){:root{--surface:#191919;--ink:#efefef;--ink2:#9c9c9c;"
    "--grid:#303030;--axis:#474747;--s1:#338ced;--s2:#e76624;--muted:#6e6e6e}}"
    'text{font-family:system-ui,-apple-system,"Segoe UI",sans-serif;font-size:12px;'
    "fill:var(--ink2)}"
    ".title{font-size:16px;font-weight:600;fill:var(--ink)}.sub{font-size:13px}"
    ".val{fill:var(--ink);font-weight:600}.num{font-variant-numeric:tabular-nums}"
    ".bg{fill:var(--surface)}.grid{stroke:var(--grid);stroke-width:1}"
    ".axis{stroke:var(--axis);stroke-width:1}"
    ".ref{stroke:var(--ink2);stroke-width:1.5;stroke-dasharray:6 4}"
    ".line{fill:none;stroke-width:2;stroke-linejoin:round;stroke-linecap:round}"
    ".s1{stroke:var(--s1)}.s2{stroke:var(--s2)}.sm{stroke:var(--muted)}"
    ".f1{fill:var(--s1)}.f2{fill:var(--s2)}.fm{fill:var(--muted)}"
    ".ring{stroke:var(--surface);stroke-width:2}"
)
SERIES_CLASS = {"ES": "1", "NQ": "2"}


@dataclass(frozen=True)
class Line:
    name: str
    key: str  # 1 | 2 | m (barva řady)
    y: np.ndarray
    label: str  # hodnota na konci řady


def nice_ticks(lo: float, hi: float, target: int = 6) -> list[float]:
    """Kulaté dílky osy, které pokryjí rozsah lo…hi."""
    if hi <= lo:
        hi = lo + 1.0
    raw = (hi - lo) / target
    mag = 10.0 ** math.floor(math.log10(raw))
    step = next(m for m in (1.0, 2.0, 2.5, 5.0, 10.0) if m * mag >= raw) * mag
    first = math.floor(lo / step)
    last = math.ceil(hi / step)
    return [round(k * step, 10) for k in range(first, last + 1)]


def polyline(xs: np.ndarray, ys: np.ndarray) -> str:
    """Body čáry po sloupcích půl pixelu: první, nejnižší, nejvyšší a poslední bod sloupce."""
    col = np.round(xs * 2).astype(int)
    keep: list[int] = []
    start = 0
    for i in range(1, len(xs) + 1):
        if i == len(xs) or col[i] != col[start]:
            part = ys[start:i]
            keep += sorted({start, start + int(part.argmin()), start + int(part.argmax()), i - 1})
            start = i
    return " ".join(f"{xs[k]:.1f},{ys[k]:.1f}" for k in keep)


def _spread(ys: list[float], gap: float, lo: float, hi: float) -> list[float]:
    """Rozestup popisků konců řad, aby se nepřekrývaly; pořadí se zachová."""
    order = sorted(range(len(ys)), key=lambda i: ys[i])
    out = list(ys)
    for a, b in zip(order, order[1:], strict=False):
        if out[b] - out[a] < gap:
            out[b] = out[a] + gap
    shift = max(0.0, out[order[-1]] - hi) if order else 0.0
    return [max(lo, y - shift) for y in out]


def line_panel(
    lines: list[Line],
    days: np.ndarray,
    split: np.datetime64,
    box: tuple[float, float, float, float],
    ticks: list[float],
    tick_label: Any,
    *,
    heading: str = "",
) -> list[str]:
    """Čárový graf v obdélníku `box` (x, y, šířka, výška): mřížka, hranice období, popsané konce."""
    x0, y0, w, h = box
    t0, t1 = days[0], days[-1]
    span = float((t1 - t0).astype(int))
    lo, hi = ticks[0], ticks[-1]

    def sx(d: np.ndarray | np.datetime64) -> Any:
        return x0 + (d - t0).astype(int) / span * w

    def sy(v: Any) -> Any:
        return y0 + h - (v - lo) / (hi - lo) * h

    out: list[str] = []
    if heading:
        out.append(f'<text x="{x0:.0f}" y="{y0 - 12:.0f}" class="val">{escape(heading)}</text>')
    for v in ticks:
        cls = "axis" if v == 0 else "grid"
        out.append(
            f'<line x1="{x0:.0f}" x2="{x0 + w:.0f}" y1="{sy(v):.1f}" y2="{sy(v):.1f}"'
            f' class="{cls}"/>'
        )
        out.append(
            f'<text x="{x0 - 8:.0f}" y="{sy(v) + 4:.1f}" text-anchor="end" class="num">'
            f"{escape(tick_label(v))}</text>"
        )
    first_year = int(str(t0)[:4])
    last_year = int(str(t1)[:4])
    for year in range(first_year + (-first_year) % 5, last_year + 1, 5):
        x = float(sx(np.datetime64(f"{year}-01-01")))
        if x < x0 - 0.5:
            continue
        out.append(
            f'<line x1="{x:.1f}" x2="{x:.1f}" y1="{y0 + h:.0f}" y2="{y0 + h + 4:.0f}"'
            ' class="axis"/>'
        )
        out.append(
            f'<text x="{x:.1f}" y="{y0 + h + 18:.0f}" text-anchor="middle" class="num">'
            f"{year}</text>"
        )
    xs_split = float(sx(split))
    out.append(
        f'<line x1="{xs_split:.1f}" x2="{xs_split:.1f}" y1="{y0:.0f}" y2="{y0 + h:.0f}"'
        ' class="ref"/>'
    )
    out.append(
        f'<text x="{xs_split - 8:.1f}" y="{y0 + 12:.0f}" text-anchor="end">období 1</text>'
        f'<text x="{xs_split + 8:.1f}" y="{y0 + 12:.0f}">období 2</text>'
    )
    xs = np.asarray(sx(days), float)
    for ln in lines:
        cls = f"s{ln.key}"
        out.append(f'<polyline class="line {cls}" points="{polyline(xs, sy(ln.y))}"/>')
    ends = [float(sy(ln.y[-1])) for ln in lines]
    spots = _spread(ends, 30.0, y0 + 10, y0 + h - 4)
    for ln, end, spot in zip(lines, ends, spots, strict=True):
        if abs(spot - end) > 2:
            out.append(
                f'<line x1="{x0 + w:.0f}" x2="{x0 + w + 10:.0f}" y1="{end:.1f}" y2="{spot:.1f}"'
                ' class="axis"/>'
            )
        out.append(f'<circle cx="{x0 + w:.0f}" cy="{end:.1f}" r="4" class="f{ln.key} ring"/>')
        out.append(
            f'<text x="{x0 + w + 12:.0f}" y="{spot - 2:.1f}">{escape(ln.name)}</text>'
            f'<text x="{x0 + w + 12:.0f}" y="{spot + 12:.1f}" class="val num">'
            f"{escape(ln.label)}</text>"
        )
    return out


def _frame(width: int, height: int, title: str, sub: str, desc: str, body: list[str]) -> str:
    head = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}"'
        f' width="{width}" height="{height}" role="img">',
        f"<title>{escape(title)}</title>",
        f"<desc>{escape(desc)}</desc>",
        f"<style>{CSS}</style>",
        f'<rect class="bg" width="{width}" height="{height}"/>',
        f'<text x="24" y="30" class="title">{escape(title)}</text>',
        f'<text x="24" y="50" class="sub">{escape(sub)}</text>',
    ]
    return "\n".join(head + body + ["</svg>"]) + "\n"


def _legend(items: list[tuple[str, str]], x: float, y: float, *, bars: bool = False) -> list[str]:
    out: list[str] = []
    for name, key in items:
        if bars:
            out.append(f'<rect x="{x:.0f}" y="{y - 9:.0f}" width="12" height="10" class="f{key}"/>')
            x += 18
        else:
            out.append(
                f'<line x1="{x:.0f}" x2="{x + 20:.0f}" y1="{y - 4:.0f}" y2="{y - 4:.0f}"'
                f' class="line s{key}"/>'
            )
            x += 26
        out.append(f'<text x="{x:.0f}" y="{y:.0f}">{escape(name)}</text>')
        x += 8 + 7 * len(name)
    return out


def _tick_usd(v: float) -> str:
    return "0" if v == 0 else f"{fmt_num(v / 1000, 0)}{NBSP}tis."


def _tick_pct(v: float) -> str:
    return fmt_pct(v, 0, sign=False)


def chart_usd(chains: dict[str, Chain]) -> str:
    """Součet čistého zisku 1 mikra v USD, oba kontrakty na jedné ose."""
    width, height = 960, 470
    es, nq = chains["ES"], chains["NQ"]
    lines = [
        Line(MICRO[c.sym], SERIES_CLASS[c.sym], c.usd, fmt_usd(float(c.usd[-1]))) for c in (es, nq)
    ]
    lo = min(0.0, float(min(c.usd.min() for c in (es, nq))))
    hi = float(max(c.usd.max() for c in (es, nq)))
    body = _legend([(ln.name, ln.key) for ln in lines], 24, 76)
    body += line_panel(
        lines, es.days, es.split, (72, 96, 760, 330), nice_ticks(lo, hi, 8), _tick_usd
    )
    return _frame(
        width,
        height,
        "Nákup slabého závěru: součet zisku 1 mikro kontraktu po nákladech",
        "USD, denní hodnoty 18. 9. 2000 – 25. 11. 2026; druhé období navazuje na konec prvního",
        "Čárový graf součtu čistého zisku jednoho kontraktu MES a MNQ v čase, obě období.",
        body,
    )


def chart_pct(chains: dict[str, Chain]) -> str:
    """Součet zisku v % hodnoty kontraktu proti držení futures; dva panely se stejnou osou."""
    width, height = 960, 470
    cs = [chains["ES"], chains["NQ"]]
    lo = min(0.0, float(min(min(c.pct.min(), c.hold_pct.min()) for c in cs)))
    hi = float(max(max(c.pct.max(), c.hold_pct.max()) for c in cs))
    ticks = nice_ticks(lo, hi)
    body: list[str] = []
    for k, c in enumerate(cs):
        lines = [
            Line("držení", "m", c.hold_pct, fmt_pct(float(c.hold_pct[-1]), 0)),
            Line("pravidlo", SERIES_CLASS[c.sym], c.pct, fmt_pct(float(c.pct[-1]), 0)),
        ]
        box = (64 + k * 470, 104, 330, 322)
        body += line_panel(lines, c.days, c.split, box, ticks, _tick_pct, heading=MICRO[c.sym])
    return _frame(
        width,
        height,
        "Totéž v procentech hodnoty kontraktu, proti držení futures",
        "prostý součet denních výnosů v % hodnoty kontraktu; pravidlo po nákladech,"
        " držení bez nákladů",
        "Dva čárové grafy: součet výnosů pravidla a držení futures v procentech hodnoty kontraktu"
        " pro MES a MNQ.",
        body,
    )


def chart_years(chains: dict[str, Chain]) -> str:
    """Výsledek po letech v % hodnoty kontraktu: sloupce MES a MNQ vedle sebe na jedné ose."""
    width, height = 960, 430
    x0, y0, w, h = 64.0, 96.0, 872.0, 290.0
    per = {
        sym: by_year(c.days, np.diff(np.concatenate([[0.0], c.pct]))) for sym, c in chains.items()
    }
    years = sorted(per["ES"])
    values = [v for d in per.values() for v in d.values()]
    ticks = nice_ticks(min(0.0, min(values)), max(values))
    lo, hi = ticks[0], ticks[-1]

    def sy(v: float) -> float:
        return y0 + h - (v - lo) / (hi - lo) * h

    band = w / len(years)
    bar = min(24.0, (band - 8) / 2 - 1)
    body = _legend([("MES", "1"), ("MNQ", "2")], 24, 76, bars=True)
    for v in ticks:
        cls = "axis" if v == 0 else "grid"
        body.append(
            f'<line x1="{x0:.0f}" x2="{x0 + w:.0f}" y1="{sy(v):.1f}" y2="{sy(v):.1f}"'
            f' class="{cls}"/>'
        )
        body.append(
            f'<text x="{x0 - 8:.0f}" y="{sy(v) + 4:.1f}" text-anchor="end" class="num">'
            f"{escape(_tick_pct(v))}</text>"
        )
    base = sy(0.0)
    for k, year in enumerate(years):
        mid = x0 + (k + 0.5) * band
        for sym, left in (("ES", mid - bar - 1), ("NQ", mid + 1)):
            top = sy(per[sym][year])
            r = min(4.0, bar / 2, abs(top - base))
            side = -1.0 if top > base else 1.0  # sloupec dolů má zaoblený spodek
            path = (
                f"M{left:.1f},{base:.1f} V{top + side * r:.1f}"
                f" Q{left:.1f},{top:.1f} {left + r:.1f},{top:.1f} H{left + bar - r:.1f}"
                f" Q{left + bar:.1f},{top:.1f} {left + bar:.1f},{top + side * r:.1f}"
                f" V{base:.1f} Z"
            )
            body.append(f'<path d="{path}" class="f{SERIES_CLASS[sym]}"/>')
        if year % 2 == 0:
            body.append(
                f'<text x="{mid:.1f}" y="{y0 + h + 18:.0f}" text-anchor="middle" class="num">'
                f"{year}</text>"
            )
    split = x0 + years.index(2020) * band
    body.append(
        f'<line x1="{split:.1f}" x2="{split:.1f}" y1="{y0:.0f}" y2="{y0 + h:.0f}" class="ref"/>'
    )
    body.append(
        f'<text x="{split - 8:.1f}" y="{y0 + 12:.0f}" text-anchor="end">období 1</text>'
        f'<text x="{split + 8:.1f}" y="{y0 + 12:.0f}">období 2</text>'
    )
    return _frame(
        width,
        height,
        "Výsledek po letech",
        "čistý zisk 1 mikra za kalendářní rok v % hodnoty kontraktu (rok 2000 od 18. 9.,"
        " rok 2026 do 25. 11.)",
        "Sloupcový graf ročního výsledku pravidla pro MES a MNQ v procentech hodnoty kontraktu.",
        body,
    )


def series_json(chains: dict[str, Chain]) -> dict[str, Any]:
    return {
        MICRO[sym]: {
            "days": [str(d) for d in c.days],
            "usd": [round(float(v)) for v in c.usd],
            "pct": [round(float(v), 2) for v in c.pct],
            "hold_pct": [round(float(v), 2) for v in c.hold_pct],
            "split": str(c.split),
        }
        for sym, c in chains.items()
    }


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description="Zpráva o nákupu slabého závěru na ES a NQ (#2040)")
    ap.add_argument("--daily-dir", type=Path, required=True, help="složka s denními řadami Yahoo")
    ap.add_argument("--out", type=Path, required=True, help="složka pro grafy SVG")
    ap.add_argument("--json", type=Path, help="soubor pro denní řady (volitelné)")
    a = ap.parse_args()
    cells = collect(load_frozen(), a.daily_dir)
    chains = {sym: chain(cells[(sym, 1)], cells[(sym, 2)]) for sym in ("ES", "NQ")}
    print("\n".join(report(cells)))
    a.out.mkdir(parents=True, exist_ok=True)
    charts = {"zisk-usd": chart_usd, "zisk-procenta": chart_pct, "po-letech": chart_years}
    for name, draw in charts.items():
        (a.out / f"2040-ibs-{name}.svg").write_text(draw(chains), encoding="utf-8")
    if a.json:
        a.json.write_text(json.dumps(series_json(chains)), encoding="utf-8")


if __name__ == "__main__":
    main()
