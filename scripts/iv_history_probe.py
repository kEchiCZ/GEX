"""Sonda historické IV z IBKR (`whatToShow=OPTION_IMPLIED_VOLATILITY`).

#871 fáze 0 (26. 8.): dává IBKR denní IV pro ES/NQ futures? Vrátila ji, ale
dokumentace TWS API („Available Data per Product") má u futures pro tento
typ dat **N** — podporu mají jen akcie, ETF a indexy. Řada z futures je
kvantovaná po √252/400 (#1905).

#1905 (30. 12.): totéž pro indexový podklad (SPX pro ES, NDX pro NQ) a pro
srovnání front future. U každé řady vypíše počet barů, podíl dnů na mřížce
√252/400, rozsah a poslední hodnoty; `--out` uloží bary do JSON.

Jeden request per kontrakt, žádná market data linka (historická data mají
vlastní pacing), vlastní clientId mimo produkční engine. Jen se svolením
vlastníka a mimo RTH (AGENTS.md: IBKR se v testech nevolá).

Spuštění (host):
    python scripts/iv_history_probe.py --port 4001 --future-expiry 20270319 --out iv.json
"""

import argparse
import asyncio
import json
import math
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "engine" / "src"))

from ib_async import IB, Contract, Future, Index  # noqa: E402

#: Mimo rozsah enginu (ten používá nízká ID) — souběh nesmí kolidovat
CLIENT_ID = 917
#: Krok mřížky řady z futures (#1905): denní IV po 0,25 % × √252
GRID_STEP = math.sqrt(252) / 400
GRID_TOLERANCE = 1e-4


def candidates(future_expiry: str) -> list[tuple[str, Contract]]:
    return [
        ("SPX index", Index("SPX", "CBOE", "USD")),
        ("NDX index", Index("NDX", "NASDAQ", "USD")),
        (f"ES future {future_expiry}", Future("ES", future_expiry, "CME")),
        (f"NQ future {future_expiry}", Future("NQ", future_expiry, "CME")),
    ]


def on_grid(value: float) -> bool:
    steps = value / GRID_STEP
    return abs(steps - round(steps)) * GRID_STEP < GRID_TOLERANCE


async def probe(ib: IB, label: str, contract: Contract) -> list[tuple[str, float]]:
    try:
        qualified = await ib.qualifyContractsAsync(contract)
        first = qualified[0] if qualified else None
        if not isinstance(first, Contract):
            print(f"{label}: kontrakt se nepodařilo kvalifikovat")
            return []
        bars = await ib.reqHistoricalDataAsync(
            first,
            endDateTime="",
            durationStr="1 Y",
            barSizeSetting="1 day",
            whatToShow="OPTION_IMPLIED_VOLATILITY",
            useRTH=True,
            formatDate=1,
        )
    except Exception as exc:  # noqa: BLE001 — sonda referuje, nepadá
        print(f"{label}: CHYBA {type(exc).__name__}: {exc}")
        return []
    series = [(str(bar.date), float(bar.close)) for bar in bars]
    if not series:
        print(f"{label}: 0 barů — IV historie NENÍ")
        return []
    values = [value for _, value in series]
    grid = sum(on_grid(value) for value in values)
    print(
        f"{label}: {len(series)} barů {series[0][0]} → {series[-1][0]}, "
        f"na mřížce {grid}/{len(series)}, různých hodnot {len(set(values))}, "
        f"min {min(values):.4f}, max {max(values):.4f}"
    )
    print("  poslední: " + ", ".join(f"{day} {value:.4f}" for day, value in series[-5:]))
    return series


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=4001)
    parser.add_argument("--future-expiry", required=True, help="front future, např. 20270319")
    parser.add_argument("--out", type=Path, help="JSON s bary per kontrakt")
    args = parser.parse_args()
    ib = IB()
    await ib.connectAsync(args.host, args.port, clientId=CLIENT_ID, timeout=15, readonly=True)
    result: dict[str, list[tuple[str, float]]] = {}
    try:
        for label, contract in candidates(args.future_expiry):
            result[label] = await probe(ib, label, contract)
            await asyncio.sleep(2)  # pacing historických requestů
    finally:
        ib.disconnect()
    if args.out is not None:
        args.out.write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")


if __name__ == "__main__":
    asyncio.run(main())
