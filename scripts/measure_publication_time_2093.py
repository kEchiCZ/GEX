"""Dopad pravidla „čas zveřejnění známý“ na čtení (#2093, ADR-0065) — jen čtení.

Srovná tentýž kód s pravidlem a bez něj (SQL protějšek se pro „bez“ nahradí
výrazem TRUE), nic nezapisuje (PG spojení `default_transaction_read_only`):

1. **Shoda v PG:** SQL protějšek proti čisté funkci nad všemi zprávami Alpaca.
2. **Brány signálů:** `news_model_stats` v paměti (`ModelStatsJob.iter_samples`
   + `aggregate_by_regime` + `signal_gate.gate_open`) — které brány se zavřou
   nebo otevřou, proti stavu v tabulce.
3. **Váhy predikcí** ES a NQ (`PredictionJob.load_hit_counts` + `compute_weights`).
4. **Retro kontaminace:** `contamination.recompute_contamination` nad celou
   historií s kontaminujícími se známým časem a se všemi; rozdíl = změny, které
   provede `scripts/reclassify_news_rules.py --phase contamination` kvůli
   pravidlu, zbytek je drift nezávislý na #2093. Změny reakcí zpráv od
   17. 10. (`--since` skriptu) uloží do `--changes` (JSON).
5. **Brány po retro kontaminaci:** jako 2 s pravidlem, ale s příznaky `cont_*`
   ze souboru `--changes` — stav po nasazení a jednorázovém přepočtu.

Spuštění na PC (heslo z prostředí, ne z argumentu):
    export GEXLENS_PG_PASSWORD=...   # bez výpisu, viz AGENTS.md
    python scripts/measure_publication_time_2093.py --data data --out report.md
"""

from __future__ import annotations

import argparse
import dataclasses
import datetime as dt
import json
import os
import sys
import time
from collections import Counter
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from sqlalchemy import URL, create_engine, select, true
from sqlalchemy.engine import Engine

ROOT = Path(__file__).resolve().parents[1]
for _path in (ROOT / "engine" / "src", ROOT / "news-engine" / "src"):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from gexlens_engine.compute.news_published import publication_time_known  # noqa: E402
from gexlens_engine.compute.signal_gate import gate_open  # noqa: E402
from gexlens_engine.storage.sentiment import (  # noqa: E402
    news_events,
    news_model_stats,
    publication_time_known_sql,
)
from gexlens_news import model_stats_job, prediction_job  # noqa: E402
from gexlens_news.contamination import (  # noqa: E402
    Contaminators,
    FirstBars,
    classified_events,
    reaction_rows,
    recompute_contamination,
)
from gexlens_news.model_stats import aggregate_by_regime  # noqa: E402
from gexlens_news.prediction_job import PredictionJob, compute_weights  # noqa: E402

#: Od té chvíle nemá žádná zpráva Alpaca odkaz na benzinga.com (měření #2093)
CUTOVER = dt.datetime(2026, 10, 21, 12, 43, tzinfo=dt.UTC)
#: `--since` retro kontaminace: základ reakce leží nejvýš 4 dny před zprávou
RETRO_SINCE = dt.datetime(2026, 10, 17, tzinfo=dt.UTC)


def make_engine() -> Engine:
    password = os.environ.get("GEXLENS_PG_PASSWORD")
    if not password:
        raise SystemExit("Chybí GEXLENS_PG_PASSWORD")
    url = URL.create(
        "postgresql+psycopg",
        username="gexlens",
        password=password,
        host="127.0.0.1",
        port=55432,
        database="gexlens",
    )
    options = "-c default_transaction_read_only=on -c max_parallel_workers_per_gather=0"
    return create_engine(url, connect_args={"options": options})


@contextmanager
def without_rule(*modules: Any) -> Iterator[None]:
    """Dočasně nahradí SQL protějšek pravidla výrazem TRUE (stav před #2093)."""
    saved = [module.publication_time_known_sql for module in modules]
    for module in modules:
        module.publication_time_known_sql = true
    try:
        yield
    finally:
        for module, original in zip(modules, saved, strict=True):
            module.publication_time_known_sql = original


def _utc(value: dt.datetime) -> dt.datetime:
    return value if value.tzinfo else value.replace(tzinfo=dt.UTC)


def check_equivalence(engine: Engine, log: Callable[[str], None]) -> list[str]:
    url = news_events.c.raw["benzinga_url"].as_string()
    stmt = select(
        news_events.c.ts_event, url.label("url"), publication_time_known_sql().label("known")
    ).where(news_events.c.source == "alpaca")
    counts: Counter[tuple[str, bool]] = Counter()
    mismatches = 0
    with engine.connect() as conn:
        for row in conn.execute(stmt):
            python = publication_time_known("alpaca", {"benzinga_url": row.url})
            mismatches += python is not bool(row.known)
            period = "před 21. 10. 12:43" if _utc(row.ts_event) < CUTOVER else "od 21. 10. 12:43"
            counts[(period, bool(row.known))] += 1
    log(f"  shoda: {sum(counts.values())} zpráv Alpaca, neshod {mismatches}")
    lines = [
        "## 1. Shoda SQL protějšku s čistou funkcí v PG",
        "",
        f"Zpráv Alpaca {sum(counts.values())}, neshod {mismatches}.",
        "",
        "| období | čas známý | čas neznámý |",
        "|---|---|---|",
    ]
    for period in ("před 21. 10. 12:43", "od 21. 10. 12:43"):
        lines.append(f"| {period} | {counts[(period, True)]} | {counts[(period, False)]} |")
    return lines + [""]


def _gates(engine: Engine) -> tuple[dict[tuple[Any, ...], Any], int]:
    job = model_stats_job.ModelStatsJob(engine)
    seen = 0

    def counted() -> Iterator[Any]:
        nonlocal seen
        for sample in job.iter_samples():
            seen += 1
            yield sample

    stats = aggregate_by_regime(counted())
    return {(regime, *dataclasses.astuple(item.key)): item for regime, item in stats}, seen


def _label(key: tuple[Any, ...]) -> str:
    regime, category, importance, surprise, deferred, window, symbol = key
    return (
        f"{regime} · {symbol} · {category} · imp {importance} · {surprise} · "
        f"{'odložená' if deferred else 'živá'} · {window} min"
    )


def compare_gates(engine: Engine, log: Callable[[str], None]) -> list[str]:
    began = time.perf_counter()
    new, seen_new = _gates(engine)
    with without_rule(model_stats_job):
        old, seen_old = _gates(engine)
    log(f"  brány: oken {seen_old} → {seen_new} ({time.perf_counter() - began:.0f} s)")
    with engine.connect() as conn:
        stored = {
            (
                row.regime,
                row.category,
                row.importance,
                row.surprise_bucket,
                row.deferred,
                row.window_min,
                row.symbol,
            )
            for row in conn.execute(select(news_model_stats).where(news_model_stats.c.gate_open))
        }

    def is_open(item: Any) -> bool:
        return bool(gate_open(item.n, item.hit_rate_lb, item.ret_mean_bp))

    open_old = {key for key, item in old.items() if is_open(item)}
    open_new = {key for key, item in new.items() if is_open(item)}
    lines = [
        "## 2. Brány signálů (`news_model_stats`)",
        "",
        f"Oken reakcí bez pravidla {seen_old}, s pravidlem {seen_new} "
        f"(−{seen_old - seen_new}). Bucketů {len(old)} → {len(new)}.",
        f"Otevřených bran: v tabulce {len(stored)}, v paměti bez pravidla {len(open_old)} "
        f"(shoda s tabulkou {len(stored & open_old)}), s pravidlem {len(open_new)}.",
        "",
    ]
    for title, keys in (
        ("Zavřou se", sorted(open_old - open_new, key=str)),
        ("Otevřou se", sorted(open_new - open_old, key=str)),
    ):
        lines += [f"**{title} ({len(keys)})**", ""]
        if keys:
            lines += [
                "| brána | n | hit LB | průměr bp | → n | → hit LB | → průměr bp |",
                "|---|---|---|---|---|---|---|",
            ]
        for key in keys:
            before, after = old.get(key), new.get(key)

            def cells(item: Any) -> str:
                if item is None:
                    return "— | — | —"
                lb = "—" if item.hit_rate_lb is None else f"{item.hit_rate_lb:.3f}"
                return f"{item.n} | {lb} | {item.ret_mean_bp:+.2f}"

            lines.append(f"| {_label(key)} | {cells(before)} | {cells(after)} |")
        lines.append("")
    return lines


def compare_weights(engine: Engine, now: dt.datetime) -> list[str]:
    job = PredictionJob(engine)
    lines = [
        "## 3. Váhy predikcí (`news_weights`)",
        "",
        "| symbol | kategorie | predictor | n | váha | → n | → váha |",
        "|---|---|---|---|---|---|---|",
    ]
    for symbol in ("ES", "NQ"):
        new = {
            (w.category, w.predictor): w for w in compute_weights(job.load_hit_counts(now, symbol))
        }
        with without_rule(prediction_job):
            old = {
                (w.category, w.predictor): w
                for w in compute_weights(job.load_hit_counts(now, symbol))
            }
        for key in sorted(set(old) | set(new), key=str):
            before, after = old.get(key), new.get(key)
            if before and after and before.n == after.n:
                continue
            b = f"{before.n} | {before.weight:.3f}" if before else "— | —"
            a = f"{after.n} | {after.weight:.3f}" if after else "— | —"
            lines.append(f"| {symbol} | {key[0]} | {key[1]} | {b} | {a} |")
    lines.append("")
    lines.append("Řádky beze změny n vynechané.")
    return lines + [""]


def compare_contamination(
    engine: Engine, data_dir: Path, log: Callable[[str], None], dump: Path | None
) -> list[str]:
    began = time.perf_counter()
    with engine.connect() as conn:
        classified = classified_events(conn)
        reactions = reaction_rows(conn)
    events = {int(row.id): (_utc(row.ts_event), row.category) for row in classified}
    first_bars = FirstBars(data_dir)
    known = recompute_contamination(
        reactions,
        events,
        Contaminators.build(
            (_utc(row.ts_event), row.category, row.importance)
            for row in classified
            if row.time_known
        ),
        first_bars,
    )
    everything = recompute_contamination(
        reactions,
        events,
        Contaminators.build(
            (_utc(row.ts_event), row.category, row.importance) for row in classified
        ),
        first_bars,
    )
    log(
        f"  kontaminace: {len(reactions)} řádků, změn s pravidlem {len(known)}, "
        f"bez pravidla {len(everything)} ({time.perf_counter() - began:.0f} s)"
    )
    drift = {(c.event_id, c.symbol): c for c in everything}
    flips: Counter[tuple[int, str]] = Counter()
    before_cutover = 0
    for change in known:
        if events[change.event_id][0] < CUTOVER - dt.timedelta(days=4):
            before_cutover += 1
        for window, value in change.new.items():
            if value != change.old[window]:
                flips[(window, "True → False" if change.old[window] else "False → True")] += 1
    rule_only = [c for c in known if drift.get((c.event_id, c.symbol)) != c]
    retro = [c for c in known if events[c.event_id][0] >= RETRO_SINCE]
    if dump is not None:
        dump.write_text(
            json.dumps(
                [[c.event_id, c.symbol, {str(w): v for w, v in c.new.items()}] for c in retro]
            ),
            encoding="utf-8",
        )
    lines = [
        "## 4. Retro kontaminace (celá historie, jako skript `--phase contamination`)",
        "",
        f"Řádků reakcí {len(reactions)}. Změn s pravidlem {len(known)}, z toho kvůli "
        f"pravidlu {len(rule_only)}; bez pravidla (drift nezávislý na #2093) "
        f"{len(everything)}. Změn u zpráv starších než 17. 10. {before_cutover}; "
        f"`--since 2026-10-17` zapíše {len(retro)}.",
        "",
        "| okno | změna | řádků |",
        "|---|---|---|",
    ]
    for (window, kind), count in sorted(flips.items()):
        lines.append(f"| {window} min | {kind} | {count} |")
    return lines + [""]


def gates_after_retro(engine: Engine, changes: Path, log: Callable[[str], None]) -> list[str]:
    overrides: dict[tuple[int, str], dict[str, bool | None]] = {
        (int(event_id), str(symbol)): {f"cont_{w}": value for w, value in new.items()}
        for event_id, symbol, new in json.loads(changes.read_text(encoding="utf-8"))
    }
    original = model_stats_job.unpivot_reaction

    def patched(row: Any) -> Any:
        new = overrides.get((int(row["event_id"]), str(row["symbol"])))
        return original({**row, **new} if new else row)

    began = time.perf_counter()
    model_stats_job.unpivot_reaction = patched
    try:
        after, seen = _gates(engine)
    finally:
        model_stats_job.unpivot_reaction = original
    log(f"  brány po retro: {seen} oken ({time.perf_counter() - began:.0f} s)")
    with engine.connect() as conn:
        stored = {
            (
                row.regime,
                row.category,
                row.importance,
                row.surprise_bucket,
                row.deferred,
                row.window_min,
                row.symbol,
            ): row
            for row in conn.execute(select(news_model_stats).where(news_model_stats.c.gate_open))
        }
    open_after = {
        key for key, item in after.items() if gate_open(item.n, item.hit_rate_lb, item.ret_mean_bp)
    }
    lines = [
        "## 5. Brány po nasazení a retro kontaminaci (pravidlo + nové `cont_*`)",
        "",
        f"Přepsaných reakcí {len(overrides)}, oken {seen}. Otevřených bran: v tabulce "
        f"{len(stored)}, po nasazení {len(open_after)}; zavře se "
        f"{len(set(stored) - open_after)}, otevře {len(open_after - set(stored))}.",
        "",
    ]
    for title, keys in (
        ("Zavřou se", sorted(set(stored) - open_after, key=str)),
        ("Otevřou se", sorted(open_after - set(stored), key=str)),
    ):
        lines += [f"**{title} ({len(keys)})**", ""]
        if keys:
            lines += [
                "| brána | n | hit LB | průměr bp | → n | → hit LB | → průměr bp |",
                "|---|---|---|---|---|---|---|",
            ]
        for key in keys:
            before, now = stored.get(key), after.get(key)
            b = (
                f"{before.n} | {before.hit_rate_lb:.3f} | {before.ret_mean_bp:+.2f}"
                if before is not None
                else "— | — | —"
            )
            lb = "—" if now is None or now.hit_rate_lb is None else f"{now.hit_rate_lb:.3f}"
            a = f"{now.n} | {lb} | {now.ret_mean_bp:+.2f}" if now is not None else "— | — | —"
            lines.append(f"| {_label(key)} | {b} | {a} |")
        lines.append("")
    return lines


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path, default=ROOT / "data", help="adresář data/ (bary)")
    parser.add_argument("--out", type=Path, default=None, help="kam uložit report (Markdown)")
    parser.add_argument(
        "--parts",
        default="1234",
        help="které části (1 shoda, 2 brány, 3 váhy, 4 K1, 5 brány po K1 ze souboru --changes)",
    )
    parser.add_argument("--changes", type=Path, default=None, help="JSON změn K1 (část 4 → 5)")
    args = parser.parse_args()
    engine = make_engine()
    now = dt.datetime.now(dt.UTC)
    report = [f"# Pravidlo „čas zveřejnění známý“ (#2093) — měření {now:%Y-%m-%d %H:%M} UTC", ""]
    if "1" in args.parts:
        print("1/4 shoda v PG", flush=True)
        report += check_equivalence(engine, print)
    if "2" in args.parts:
        print("2/4 brány", flush=True)
        report += compare_gates(engine, print)
    if "3" in args.parts:
        print("3/4 váhy", flush=True)
        report += compare_weights(engine, now)
    if "4" in args.parts:
        print("4/4 kontaminace", flush=True)
        report += compare_contamination(engine, args.data, print, args.changes)
    if "5" in args.parts:
        if args.changes is None:
            raise SystemExit("část 5 potřebuje --changes z části 4")
        print("5/5 brány po retro kontaminaci", flush=True)
        report += gates_after_retro(engine, args.changes, print)
    text = "\n".join(report)
    if args.out:
        args.out.write_text(text, encoding="utf-8")
    print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
