"""Kvalita dat téže seance: server (tasty) × PC (IBKR), po minutách US RTH (#1803, krok B F6).

Podklad otevřené otázky „server trvale aktivní“ v #1094. Oba stroje se jen čtou přes své API:
PC na `http://127.0.0.1:8010`, server přes SSH (`curl` na `127.0.0.1:8080/api` uvnitř serveru),
takže nic není potřeba otevírat ani kopírovat. Pro ES i NQ a 0DTE expiraci dne srovná:

- chybějící minuty RTH každého stroje (levels, snapshoty, bary, flow);
- spot (close 1min baru) a zdroj baru;
- úrovně zero gamma (`flip`), call wall, put wall a `total_gex`;
- GEX po strikech (`gex_1pt` × znaménko výchozího modelu dealerů, SPEC 4.1): korelace přes
  striky v každé společné minutě a relativní rozdíl L1, počet striků;
- pokrytí OI a greeks (podíl řádků snapshotu s hodnotou), shoda OI a odchylka IV a delty;
- CumΔ (opční tok) a CVD podkladu: korelace minutových přírůstků a změna za RTH.

Spuštění (PC, po seanci, ať čtení nezatěžuje API během RTH):
    uv run python scripts/compare_server_pc_1803.py --date 2026-11-30 \
        --server-ssh <uživatel>@<stroj>
Volitelně `--out soubor.md`. Chyba čtení kteréhokoli zdroje = konec s chybou, ne tichá mezera.
"""

from __future__ import annotations

import argparse
import datetime as dt
import io
import json
import shlex
import subprocess
import sys
import urllib.request
from typing import Any

import numpy as np
import pandas as pd
import pyarrow as pa

from gexlens_engine.compute.gex import gex_1pt
from gexlens_engine.compute.marketclock import outside_us_rth
from gexlens_engine.ticker import contract_multiplier

PC_BASE = "http://127.0.0.1:8010"
SERVER_BASE = "http://127.0.0.1:8080/api"
TIMEOUT_S = 120
ABS = r"\|Δ\| medián / p95 / max"


class Machine:
    """Zdroj dat jednoho stroje — jen GET na jeho API."""

    def __init__(self, name: str, ssh: str | None) -> None:
        self.name = name
        self.ssh = ssh

    def get(self, path: str) -> bytes:
        if self.ssh is None:
            with urllib.request.urlopen(PC_BASE + path, timeout=TIMEOUT_S) as resp:  # noqa: S310
                return bytes(resp.read())
        url = shlex.quote(SERVER_BASE + path)
        proc = subprocess.run(  # noqa: S603
            ["ssh", self.ssh, f"curl -sf -m {TIMEOUT_S} {url}"],  # noqa: S607
            capture_output=True,
            timeout=TIMEOUT_S + 30,
            check=False,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"{self.name}: GET {path} selhal (kód {proc.returncode})")
        return proc.stdout

    def json(self, path: str) -> Any:
        return json.loads(self.get(path))


def rth_minutes(day: dt.date) -> pd.DatetimeIndex:
    """Minuty US RTH dne v UTC (DST a zkrácená seance z marketclock, ne vlastní tabulka)."""
    start = dt.datetime.combine(day, dt.time(0), tzinfo=dt.UTC)
    every = pd.date_range(start, periods=24 * 60, freq="1min")
    return pd.DatetimeIndex([m for m in every if not outside_us_rth(m.to_pydatetime())])


def frame(records: list[dict[str, Any]], rth: pd.DatetimeIndex) -> pd.DataFrame:
    df = pd.DataFrame.from_records(records)
    if df.empty:
        return df
    df["ts_min"] = pd.to_datetime(df["ts_min"], utc=True)
    return df[df["ts_min"].isin(rth)]


def expiry_of(machine: Machine, symbol: str, day: dt.date) -> str:
    for item in machine.json(f"/instruments/{symbol}/days")["days"]:
        if item["date"] == day.isoformat():
            return str(item["expiry"])
    raise RuntimeError(f"{machine.name}: {symbol} nemá den {day}")


def snapshots(
    machine: Machine, symbol: str, expiry: str, day: dt.date, rth: pd.DatetimeIndex
) -> pd.DataFrame:
    span = f"from={rth[0].isoformat()}&to={rth[-1].isoformat()}".replace("+", "%2B")
    raw = machine.get(f"/snapshots/{symbol}/{expiry}?date={day}&raw=true&{span}")
    table = pa.ipc.open_stream(io.BytesIO(raw)).read_all()
    df = table.to_pandas()
    df["ts_min"] = pd.to_datetime(df["ts_min"], utc=True)
    return df[df["ts_min"].isin(rth)]


def stats_abs(diff: pd.Series) -> str:
    d = diff.abs().dropna()
    if d.empty:
        return "—"
    return f"{d.median():.2f} / {d.quantile(0.95):.2f} / {d.max():.2f}"


def corr(a: pd.Series, b: pd.Series) -> float:
    pair = pd.concat([a, b], axis=1).dropna()
    if len(pair) < 3 or pair.iloc[:, 0].std() == 0 or pair.iloc[:, 1].std() == 0:
        return float("nan")
    return float(pair.iloc[:, 0].corr(pair.iloc[:, 1]))


def strike_gex(snap: pd.DataFrame, multiplier: float) -> pd.DataFrame:
    """Čistý GEX_1pt po (minuta, strike); znaménko = NaiveDealerModel (call +1, put −1)."""
    sign = np.where(snap["right"] == "C", 1.0, -1.0)
    out = snap.assign(net=sign * gex_1pt(snap["gamma"], snap["oi"], multiplier))
    return out.groupby(["ts_min", "strike"], as_index=False)["net"].sum(min_count=1)


def compare_symbol(server: Machine, pc: Machine, symbol: str, day: dt.date) -> list[str]:
    rth = rth_minutes(day)
    n = len(rth)
    expiry = expiry_of(pc, symbol, day)
    if (server_expiry := expiry_of(server, symbol, day)) != expiry:
        raise RuntimeError(f"{symbol}: expirace dne server {server_expiry} × PC {expiry}")
    multiplier = contract_multiplier(symbol) or 1.0

    data: dict[str, dict[str, pd.DataFrame]] = {}
    for m in (server, pc):
        flow = m.json(f"/flow/{symbol}?date={day}")
        data[m.name] = {
            "levels": frame(m.json(f"/levels/{symbol}/{expiry}?date={day}")["levels"], rth),
            "bars": frame(m.json(f"/bars/{symbol}?date={day}")["bars"], rth),
            "flow": frame(flow["flow"], rth),
            "snap": snapshots(m, symbol, expiry, day, rth),
        }
    s, p = data[server.name], data[pc.name]
    rows = [
        f"#### {symbol} (expirace {expiry}, {n} minut RTH)",
        "",
        "| Metrika | Server | PC | Srovnání |",
        "|---|---|---|---|",
    ]

    def row(label: str, srv: object = "", pcv: object = "", cmp: str = "") -> None:
        rows.append(f"| {label} | {srv} | {pcv} | {cmp} |")

    for key, label in (
        ("levels", "levels"),
        ("snap", "snapshoty"),
        ("bars", "bary"),
        ("flow", "flow"),
    ):
        have_s = s[key]["ts_min"].nunique() if not s[key].empty else 0
        have_p = p[key]["ts_min"].nunique() if not p[key].empty else 0
        row(f"chybějící minuty ({label})", n - have_s, n - have_p)

    def sources(df: pd.DataFrame) -> str:
        return ",".join(sorted(df["source"].dropna().unique())) if "source" in df else "—"

    bars = s["bars"].merge(p["bars"], on="ts_min", suffixes=("_s", "_p"))
    spot = stats_abs(bars["close_s"] - bars["close_p"])
    row("spot (close), zdroj baru", sources(s["bars"]), sources(p["bars"]), f"{ABS} {spot} b")
    vol_s, vol_p = s["bars"]["volume"].sum(), p["bars"]["volume"].sum()
    row("objem podkladu za RTH", f"{vol_s:,.0f}", f"{vol_p:,.0f}")

    lv = s["levels"].merge(p["levels"], on="ts_min", suffixes=("_s", "_p"))
    for col, label in (
        ("flip", "zero gamma"),
        ("call_wall", "call wall"),
        ("put_wall", "put wall"),
    ):
        diff = lv[f"{col}_s"] - lv[f"{col}_p"]
        same = float((diff.abs() < 0.01).mean()) if len(diff) else float("nan")
        row(label, cmp=f"shoda {same:.0%} minut; {ABS} {stats_abs(diff)} b")
    ratio = (lv["total_gex_s"] / lv["total_gex_p"]).replace([np.inf, -np.inf], np.nan).dropna()
    total_corr = corr(lv["total_gex_s"], lv["total_gex_p"])
    row("total GEX", cmp=f"korelace {total_corr:.3f}; poměr server/PC medián {ratio.median():.2f}")

    gs, gp = strike_gex(s["snap"], multiplier), strike_gex(p["snap"], multiplier)
    both = gs.merge(gp, on=["ts_min", "strike"], how="outer", suffixes=("_s", "_p"))
    per_min = []
    for _, g in both.groupby("ts_min"):
        common = g.dropna(subset=["net_s", "net_p"])
        denom = common["net_p"].abs().sum()
        l1 = (common["net_s"] - common["net_p"]).abs().sum() / denom if denom else np.nan
        k_s, k_p = g["net_s"].notna().sum(), g["net_p"].notna().sum()
        per_min.append((corr(common["net_s"], common["net_p"]), l1, k_s, k_p))
    pm = pd.DataFrame(per_min, columns=["corr", "l1", "k_s", "k_p"])
    row("striky v minutě (medián)", f"{pm['k_s'].median():.0f}", f"{pm['k_p'].median():.0f}")
    gex_corr = f"korelace medián {pm['corr'].median():.3f} (p10 {pm['corr'].quantile(0.1):.3f})"
    gex_l1 = f"rel. L1 medián {pm['l1'].median():.1%} (p90 {pm['l1'].quantile(0.9):.1%})"
    row("GEX po strikech (společné striky)", cmp=f"{gex_corr}; {gex_l1}")

    for col, label in (("oi", "OI"), ("gamma", "greeks (gamma)"), ("iv", "IV")):
        cov_s = float(s["snap"][col].notna().mean()) if len(s["snap"]) else float("nan")
        cov_p = float(p["snap"][col].notna().mean()) if len(p["snap"]) else float("nan")
        row(f"pokrytí {label} (podíl řádků)", f"{cov_s:.1%}", f"{cov_p:.1%}")
    row_key = ["ts_min", "strike", "right"]
    cols = [*row_key, "oi", "iv", "delta"]
    sn = s["snap"][cols].merge(p["snap"][cols], on=row_key, suffixes=("_s", "_p"))
    oi_pair = sn.dropna(subset=["oi_s", "oi_p"])
    oi_eq = (oi_pair["oi_s"] - oi_pair["oi_p"]).abs() < 0.5
    oi_same = float(oi_eq.mean()) if len(oi_pair) else float("nan")
    row("OI shoda (společné řádky)", cmp=f"{oi_same:.1%} z {len(oi_pair):,}")
    row(f"IV {ABS}", cmp=f"{stats_abs((sn['iv_s'] - sn['iv_p']) * 100)} vol. b")
    row(f"delta {ABS}", cmp=stats_abs(sn["delta_s"] - sn["delta_p"]))

    fl = s["flow"].merge(p["flow"], on="ts_min", suffixes=("_s", "_p")).sort_values("ts_min")
    for col, label in (("cum_delta", "CumΔ (opce)"), ("futures_cvd", "CVD podkladu")):
        if f"{col}_s" not in fl or fl.empty:
            row(label, "—", "—", "řada chybí")
            continue
        a, b = fl[f"{col}_s"], fl[f"{col}_p"]
        inc, cum = corr(a.diff(), b.diff()), corr(a, b)
        chg_s, chg_p = a.iloc[-1] - a.iloc[0], b.iloc[-1] - b.iloc[0]
        cmp = f"korelace přírůstků {inc:.3f}, kumulativu {cum:.3f} ({len(fl)} min)"
        row(f"{label}: změna za RTH", f"{chg_s:,.0f}", f"{chg_p:,.0f}", cmp)
    return [*rows, ""]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--date", type=dt.date.fromisoformat, required=True, help="den seance (Globex den)"
    )
    parser.add_argument("--server-ssh", required=True, help="SSH cíl serveru, např. uživatel@stroj")
    parser.add_argument("--symbols", default="ES,NQ")
    parser.add_argument("--out", help="zapsat markdown i do souboru")
    args = parser.parse_args()

    server, pc = Machine("server", args.server_ssh), Machine("PC", None)
    head = f"Seance {args.date:%d. %m. %Y}, US RTH, server = tasty, PC = IBKR"
    lines = [f"{head} (|Δ| v bodech podkladu).", ""]
    for symbol in args.symbols.split(","):
        lines += compare_symbol(server, pc, symbol.strip(), args.date)
    text = "\n".join(lines)
    sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
    print(text)
    if args.out:
        with open(args.out, "w", encoding="utf-8") as fh:
            fh.write(text + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
