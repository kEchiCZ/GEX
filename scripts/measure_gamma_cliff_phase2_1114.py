"""Fáze 2 gamma útesu (#576, připomínka #1114): podíl útesu × chování další seance, jen čtení.

Otázky z #1114, ES a NQ zvlášť:

1. Spearman `cliff_share` × `next_range_atr`, medián rozsahu a podíl dnů > 1 ATR nad a pod
   mediánem podílu, koše; vzorek fáze 2 z 9. 9. (do 8. 9.) proti novým datům, bez OPEX
   a po odečtení dne v týdnu (pořadí v rámci dne).
2. Osa `next_outside_share` a podíl fade (T1 `wall_bounce`, T3 `max_pain_pin`) proti
   momentum (T4 `gamma_momentum`, T7 `trend_continuation`) v `next_setups`; OPEX zvlášť.
3. Varianta B z 9. 9.: absolutní odpadlá gamma (`gex_expiring`) místo podílu a rozsah první
   hodiny po US openu (v násobcích průměru prvních hodin 14 předchozích seancí) místo dne.
4. Posun zdí a flipu: shoda znaménka s pohybem settle → settle další seance (směr) a
   |posun| × rozsah (volatilita).

Zdroje: tabulka `gamma_cliff` přes `scripts/prod.py psql` (spojení jen pro čtení, heslo se
nikde neobjeví) a partice minutových barů `{data}/derived/{sym}/bars/{den}.parquet`
(RTH leží v UTC partici dne seance). p-hodnoty z permutací (pevný seed). Nic nezapisuje.

Spuštění z kořene repa (PC):
    uv run python -X utf8 scripts/measure_gamma_cliff_phase2_1114.py --data data
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

import numpy as np
import pyarrow.parquet as pq

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "engine" / "src"))
sys.path.insert(0, str(REPO_ROOT / "scripts"))

import prod  # noqa: E402

from gexlens_engine.compute.settle import (  # noqa: E402
    is_trading_session,
    settle_ts,
    us_open_ts,
)

FADE = ("wall_bounce", "max_pain_pin")
MOMENTUM = ("gamma_momentum", "trend_continuation")
#: Předběžné vyhodnocení fáze 2 (9. 9. 2026) stálo na seancích do 8. 9.
PHASE2_CUTOFF = dt.date(2026, 9, 9)
#: Seance s `gex_before` z |NetGEX| (partice bez profilu) — absolutní gamma nesrovnatelná
FALLBACK_DAYS = {dt.date(2026, 7, 20), dt.date(2026, 7, 21)}
#: Absolutní gamma NQ má v červenci jiný řád než od srpna — varianta B i jen od 1. 8.
STABLE_FROM = dt.date(2026, 8, 1)
FIRST_HOUR = dt.timedelta(minutes=60)
FIRST_HOUR_MIN_BARS = 50
RTH_MIN_BARS = 300
ATR_WINDOW = 14
ATR_MIN_SESSIONS = 10
SHARE_THRESHOLD = 0.8

SQL = (
    "select row_to_json(t) from (select session_date, symbol, gex_before, gex_expiring,"
    " cliff_share, is_opex, flip_shift, call_wall_shift, put_wall_shift, next_range_atr,"
    " next_setups, next_outside_share from gamma_cliff order by session_date, symbol) t"
)


def load_cliff(target: prod.Target) -> list[dict[str, Any]]:
    """Řádky `gamma_cliff`; psql vypíše jeden JSON objekt na řádek."""
    out = prod.run(target, prod.psql_argv(SQL)).decode("utf-8")
    rows = [json.loads(line.strip()) for line in out.splitlines() if line.strip().startswith("{")]
    if not rows:
        raise SystemExit("gamma_cliff: dotaz nevrátil žádný řádek")
    return rows


class Bars:
    """Minutové bary z partic (cache per symbol a UTC den)."""

    def __init__(self, data: Path) -> None:
        self.data = data
        self._cache: dict[tuple[str, dt.date], list[dict[str, Any]]] = {}

    def window(self, symbol: str, day: dt.date, start: dt.datetime, end: dt.datetime) -> list:
        key = (symbol, day)
        if key not in self._cache:
            path = self.data / "derived" / symbol / "bars" / f"{day.isoformat()}.parquet"
            rows = (
                pq.read_table(path, columns=["ts_min", "high", "low", "close"]).to_pylist()
                if path.exists()
                else []
            )
            self._cache[key] = sorted(rows, key=lambda row: row["ts_min"])
        return [row for row in self._cache[key] if start <= row["ts_min"] < end]

    def first_hour_range(self, symbol: str, day: dt.date) -> float | None:
        start = us_open_ts(day)
        rows = self.window(symbol, day, start, start + FIRST_HOUR)
        if len(rows) < FIRST_HOUR_MIN_BARS:
            return None
        return float(max(row["high"] for row in rows) - min(row["low"] for row in rows))

    def first_hour_atr(self, symbol: str, day: dt.date) -> float | None:
        current = self.first_hour_range(symbol, day)
        if current is None:
            return None
        previous = [self.first_hour_range(symbol, d) for d in sessions_before(day, ATR_WINDOW)]
        values = [value for value in previous if value]
        if len(values) < ATR_MIN_SESSIONS:
            return None
        return current / (sum(values) / len(values))

    def settle_close(self, symbol: str, day: dt.date) -> float | None:
        rows = self.window(symbol, day, us_open_ts(day), settle_ts(day))
        return float(rows[-1]["close"]) if len(rows) >= RTH_MIN_BARS else None


def next_session(day: dt.date) -> dt.date:
    following = day + dt.timedelta(days=1)
    while not is_trading_session(following):
        following += dt.timedelta(days=1)
    return following


def sessions_before(day: dt.date, count: int) -> list[dt.date]:
    out: list[dt.date] = []
    current = day
    while len(out) < count:
        current -= dt.timedelta(days=1)
        if is_trading_session(current):
            out.append(current)
    return out


def ranks(values: np.ndarray) -> np.ndarray:
    """Pořadí s průměrem shod (Spearman)."""
    order = values.argsort(kind="mergesort")
    raw = np.empty(len(values))
    raw[order] = np.arange(len(values))
    _, inverse, counts = np.unique(values, return_inverse=True, return_counts=True)
    return (np.bincount(inverse, weights=raw) / counts)[inverse]


def spearman(
    x: Sequence[float | None], y: Sequence[float | None], rng: np.random.Generator
) -> tuple[int, float, float]:
    """(n, ρ, oboustranné p z 20 000 permutací); páry s None se vynechají."""
    pairs = [(a, b) for a, b in zip(x, y, strict=True) if a is not None and b is not None]
    if len(pairs) < 8:
        return len(pairs), float("nan"), float("nan")
    rx = ranks(np.array([a for a, _ in pairs], float))
    ry = ranks(np.array([b for _, b in pairs], float))
    rho = float(np.corrcoef(rx, ry)[0, 1])
    hits = sum(
        abs(np.corrcoef(rx, rng.permutation(ry))[0, 1]) >= abs(rho) - 1e-12 for _ in range(20000)
    )
    return len(pairs), rho, (hits + 1) / 20001


def within_groups(values: Sequence[float], groups: Sequence[int]) -> list[float]:
    """Percentilové pořadí uvnitř skupiny (den v týdnu) — efekt bez rozdílu mezi dny."""
    out = [0.0] * len(values)
    for group in set(groups):
        idx = [i for i, g in enumerate(groups) if g == group]
        order = ranks(np.array([values[i] for i in idx], float))
        for position, i in enumerate(idx):
            out[i] = (order[position] + 0.5) / len(idx)
    return out


def num(value: float | None, digits: int = 2) -> str:
    if value is None or (isinstance(value, float) and np.isnan(value)):
        return "—"
    return f"{value:.{digits}f}".replace(".", ",")


def build_rows(cliff: list[dict[str, Any]], bars: Bars) -> list[dict[str, Any]]:
    rows = []
    for record in cliff:
        day = dt.date.fromisoformat(record["session_date"])
        symbol = record["symbol"]
        following = next_session(day)
        setups = record["next_setups"] or {}

        def total(names: tuple[str, ...], field: str, setups: dict = setups) -> float:
            return float(sum(setups.get(name, {}).get(field, 0) for name in names))

        before, after = bars.settle_close(symbol, day), bars.settle_close(symbol, following)
        rows.append(
            {
                "day": day,
                "symbol": symbol,
                "share": record["cliff_share"],
                "expiring": record["gex_expiring"],
                "opex": record["is_opex"],
                "range": record["next_range_atr"],
                "outside": record["next_outside_share"],
                "fade_n": total(FADE, "count"),
                "fade_r": total(FADE, "sum_r"),
                "momentum_n": total(MOMENTUM, "count"),
                "momentum_r": total(MOMENTUM, "sum_r"),
                "first_hour": bars.first_hour_atr(symbol, following),
                "move": after - before if before is not None and after is not None else None,
                "flip": record["flip_shift"],
                "call_wall": record["call_wall_shift"],
                "put_wall": record["put_wall_shift"],
            }
        )
    return rows


def column(rows: list[dict[str, Any]], key: str) -> list[float | None]:
    return [None if row[key] is None else float(row[key]) for row in rows]


def halves(rows: list[dict[str, Any]], key: str, target: str) -> str:
    pairs = [(row[key], row[target]) for row in rows if row[key] is not None and row[target]]
    median = float(np.median([a for a, _ in pairs]))
    high = np.array([b for a, b in pairs if a > median])
    low = np.array([b for a, b in pairs if a <= median])
    return (
        f"medián {key} {num(median)}: medián {target} nad/pod {num(float(np.median(high)))}/"
        f"{num(float(np.median(low)))}, > 1 {(high > 1).mean():.0%}/{(low > 1).mean():.0%}"
        f" (n {len(high)}/{len(low)})"
    )


def setups_split(rows: list[dict[str, Any]], key: str, label: str) -> None:
    values = [row[key] for row in rows if row[key] is not None]
    median = float(np.median(values))
    for side, keep in (("nad", lambda v: v > median), ("pod", lambda v: v <= median)):
        sub = [row for row in rows if row[key] is not None and keep(row[key])]
        fade_n, fade_r = sum(r["fade_n"] for r in sub), sum(r["fade_r"] for r in sub)
        mom_n, mom_r = sum(r["momentum_n"] for r in sub), sum(r["momentum_r"] for r in sub)
        if fade_n + mom_n == 0:
            continue
        print(
            f"    {label} {side} mediánem {num(median)}: fade {int(fade_n)} "
            f"({num(fade_r / fade_n if fade_n else None)} R/setup), momentum {int(mom_n)} "
            f"({num(mom_r / mom_n if mom_n else None)} R/setup), podíl fade "
            f"{fade_n / (fade_n + mom_n):.0%}"
        )


def report(symbol: str, rows: list[dict[str, Any]], rng: np.random.Generator) -> None:
    rows = [row for row in rows if row["share"] is not None and row["range"] is not None]
    print(f"\n===== {symbol}: {len(rows)} seancí {rows[0]['day']} – {rows[-1]['day']} =====")
    subsets: list[tuple[str, Callable[[dict[str, Any]], bool]]] = [
        ("vše", lambda r: True),
        (f"do {PHASE2_CUTOFF - dt.timedelta(days=1):%d. %m.}", lambda r: r["day"] < PHASE2_CUTOFF),
        (f"od {PHASE2_CUTOFF:%d. %m.}", lambda r: r["day"] >= PHASE2_CUTOFF),
        ("bez OPEX", lambda r: not r["opex"]),
    ]
    for label, keep in subsets:
        sub = [row for row in rows if keep(row)]
        n, rho, p = spearman(column(sub, "share"), column(sub, "range"), rng)
        print(f"[1] {label}: n {n}, ρ {num(rho)} (p {num(p, 3)}); {halves(sub, 'share', 'range')}")
    shares = [row["share"] for row in rows]
    weekdays = [row["day"].weekday() for row in rows]
    n, rho, p = spearman(
        within_groups(shares, weekdays),
        within_groups([row["range"] for row in rows], weekdays),
        rng,
    )
    print(f"[1] v rámci dne v týdnu: n {n}, ρ {num(rho)} (p {num(p, 3)})")
    for low, high in ((0.0, 0.6), (0.6, 0.7), (0.7, 0.8), (0.8, 0.9), (0.9, 1.01)):
        values = np.array([r["range"] for r in rows if low <= r["share"] < high and r["range"]])
        if len(values):
            print(
                f"    koš {low:.0%}–{min(high, 1.0):.0%}: n {len(values)}, medián "
                f"{num(float(np.median(values)))}, > 1 ATR {(values > 1).mean():.0%}"
            )
    for weekday, name in enumerate(("po", "út", "st", "čt", "pá")):
        sub = [r for r in rows if r["day"].weekday() == weekday]
        high_ = [r["range"] for r in sub if r["share"] >= SHARE_THRESHOLD]
        low_ = [r["range"] for r in sub if r["share"] < SHARE_THRESHOLD]
        print(
            f"    {name}: n {len(sub)}, podíl ≥ {num(SHARE_THRESHOLD, 1)} {len(high_)}×, medián"
            f" rozsahu ≥/< {num(float(np.median(high_)) if high_ else None)}/"
            f"{num(float(np.median(low_)) if low_ else None)}"
        )
    opex = [(r["day"].isoformat(), num(r["share"]), num(r["range"])) for r in rows if r["opex"]]
    print("    OPEX (den, podíl, rozsah další seance):", opex)

    n, rho, p = spearman(column(rows, "share"), column(rows, "outside"), rng)
    print(f"[2] podíl × next_outside_share: n {n}, ρ {num(rho)} (p {num(p, 3)})")
    n, rho, p = spearman(column(rows, "outside"), column(rows, "range"), rng)
    print(f"    next_outside_share × rozsah: n {n}, ρ {num(rho)} (p {num(p, 3)})")
    setups_split(rows, "share", "podíl")
    setups_split(rows, "outside", "outside")

    clean = [r for r in rows if r["day"] not in FALLBACK_DAYS]
    stable = [r for r in rows if r["day"] >= STABLE_FROM]
    for label, sub in (("bez fallbacku", clean), (f"od {STABLE_FROM:%d. %m.}", stable)):
        for x, y in (("expiring", "range"), ("share", "first_hour"), ("expiring", "first_hour")):
            n, rho, p = spearman(column(sub, x), column(sub, y), rng)
            print(f"[3] {label}: {x} × {y}: n {n}, ρ {num(rho)} (p {num(p, 3)})")
    print(f"    {halves(clean, 'share', 'first_hour')}")

    for key in ("flip", "call_wall", "put_wall"):
        pairs = [(r[key], r["move"]) for r in rows if r[key] and r["move"] is not None]
        agree = np.mean([np.sign(a) == np.sign(b) for a, b in pairs]) if pairs else float("nan")
        n, rho, p = spearman(column(rows, key), column(rows, "move"), rng)
        absolute = [None if r[key] is None else abs(r[key]) for r in rows]
        n2, rho2, p2 = spearman(absolute, column(rows, "range"), rng)
        print(
            f"[4] {key}: posun ≠ 0 {len(pairs)}×, shoda znaménka s pohybem settle → settle "
            f"{num(float(agree) * 100, 0)} %, ρ(posun, pohyb) {num(rho)} (p {num(p, 3)}); "
            f"ρ(|posun|, rozsah) {num(rho2)} (p {num(p2, 3)}, n {n2})"
        )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--data", type=Path, default=Path("data"), help="kořen dat (PC)")
    parser.add_argument("--target", choices=prod.TARGETS, default="pc", help="odkud číst PG")
    args = parser.parse_args()
    bars = Bars(args.data)
    rows = build_rows(load_cliff(args.target), bars)
    for symbol in sorted({row["symbol"] for row in rows}):
        report(
            symbol, [row for row in rows if row["symbol"] == symbol], np.random.default_rng(1114)
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
