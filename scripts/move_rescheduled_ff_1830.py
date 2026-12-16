"""Přesun posunutých releasů kalendáře FF na čas FF v historii (#1830, dodatek ADR-0018 16. 12.).

Živý sběr ukládá čas položky z widget feedu FF před releasem. FF ho po zveřejnění posouvá
na skutečný čas (tentative releasy, aukce, BOJ, čínská data). Do #1830 zůstal řádek na
původním čase (posun 1:1, #1298) a reakce, outcomes predikcí i K1 sousedů se měřily od
minuty, kdy nic nevyšlo. Od #1830 přesouvá posun živý zápis sám (`ffcalendar.move_rescheduled`).
Skript srovná řádky uložené dřív:

1. stáhne historické stránky FF (`ffhistory.fetch_week`, à 2 s, cache v `--cache-dir`) od
   nejstaršího řádku živého sběru (bez `raw.id`) po dnešek a spáruje je s DB stejným
   párováním jako živý zápis (`ffcalendar.match_feed`);
2. vezme posuny 1:1 s oběma časy staršími než `--min-age-days` (výchozí 8). Aktuální týden
   drží widget feed a živý zápis. Stránka a widget se mohou chvíli lišit a skript by
   řádek přesunul proti feedu;
3. spočítá K1 sousedních reakcí se starými a s novými časy přesouvaných řádků s importance
   ≥ 2 (`contamination.recompute_contamination`, časy barů z `--data-dir`). Hodinový
   přepočet v news-engine vidí jen posledních 7 dní;
4. s `--apply` nejdřív zapíše K1 jen u oken, která přesun mění (`write_contamination`), pak
   přesune řádky (`ffcalendar.move_row`: čas, `dedup_hash`, `source_uid`, smazání reakcí
   a outcomes predikcí; každý řádek ve vlastní transakci). Pořadí drží opakovaný běh po
   přerušení správně: K1 zbylých posunů se spočítá znovu a stejně.

Reakce přesunutých řádků přeměří běžící news-engine (`ReactionJob` bere události bez
reakce bez ohledu na stáří). Outcomes dopočítá noční průchod vyhodnocení predikcí, první noc
po opravě proto hlásí tisíce „oken navíc“ (#1996). Predikce zůstávají (S11).

Dry-run (výchozí) jen čte (PG `default_transaction_read_only`) a vypíše plán. Idempotentní:
po `--apply` druhý běh posuny nenajde.

**Pořadí:** zastavit news-engine → záloha PG → `--apply` → spustit news-engine s #1830.

Použití z hostitele (PG produkce na :55432, heslo z `GEXLENS_PG_PASSWORD`, nevypisuje se):
    uv run python scripts/move_rescheduled_ff_1830.py --cache-dir <adresář> --data-dir data
    pwsh scripts/backup-postgres.ps1
    uv run python scripts/move_rescheduled_ff_1830.py --cache-dir <adresář> --data-dir data --apply
"""

from __future__ import annotations

import argparse
import datetime as dt
import sys
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from backfill_ff_scheduled_1298 import cached_fetch, history_weeks  # noqa: E402
from reclassify_news_rules import database_url, make_engine  # noqa: E402
from sqlalchemy import func, select  # noqa: E402
from sqlalchemy.engine import Engine  # noqa: E402

from gexlens_engine.storage.sentiment import (  # noqa: E402
    news_events,
    news_prediction_outcomes,
    news_predictions,
    news_reactions,
)
from gexlens_news.contamination import (  # noqa: E402
    CONTAMINATION_SPAN,
    ContaminationChange,
    Contaminators,
    FirstBars,
    recompute_contamination,
    write_contamination,
)
from gexlens_news.ffcalendar import (  # noqa: E402
    CalendarRow,
    match_feed,
    move_rescheduled,
    rows_for_feed,
)
from gexlens_news.ffhistory import (  # noqa: E402
    FetchPage,
    extract_days,
    fetch_week,
    normalize_entry,
)
from gexlens_news.model import NewsEvent  # noqa: E402
from gexlens_news.reaction_job import CLOSURE_LOOKAHEAD_DAYS, CLOSURE_LOOKBACK_DAYS  # noqa: E402
from gexlens_news.reactions import DEFAULT_WINDOWS  # noqa: E402
from gexlens_news.store import FF_SOURCE, SCHEDULED_KIND  # noqa: E402

THROTTLE_S = 2.0
MIN_AGE_DAYS = 8
#: Kontaminuje jen event s importance ≥ 2 (`reaction_job.CONTAMINATION_MIN_IMPORTANCE`)
CONTAMINATING = 2
#: Reakce, kterou může kontaminovat event v čase T, má zprávu nejvýš tolik před T
#: (odložená reakce přes celou uzavírku, `CLOSURE_LOOKBACK_DAYS`) a nejvýš okno po T
REACTION_BEFORE = dt.timedelta(days=CLOSURE_LOOKBACK_DAYS)
REACTION_AFTER = CONTAMINATION_SPAN
#: Posuny s importance ≥ 2 bližší než tohle se počítají v jednom rozsahu
GROUP_GAP = dt.timedelta(days=CLOSURE_LOOKBACK_DAYS + 1)
BATCH = 1000

Pair = tuple[CalendarRow, NewsEvent]


def _utc(value: dt.datetime) -> dt.datetime:
    return value.astimezone(dt.UTC) if value.tzinfo else value.replace(tzinfo=dt.UTC)


@dataclass
class Plan:
    weeks: int = 0
    weeks_failed: list[str] = field(default_factory=list)
    history: int = 0
    db_rows: int = 0
    pairs: list[Pair] = field(default_factory=list)
    #: Posuny 1:1 mladší než `min_age_days` (nechávají se živému zápisu)
    too_recent: int = 0
    unclear: int = 0
    importance: dict[int, int | None] = field(default_factory=dict)
    reactions: int = 0
    outcomes: int = 0
    k1: list[ContaminationChange] = field(default_factory=list)
    k1_freed: int = 0
    k1_new: int = 0


def first_live_row(engine: Engine) -> dt.datetime | None:
    """Nejstarší řádek kalendáře FF ze živého sběru (widget feed nenese FF `id`)."""
    with engine.connect() as conn:
        first = conn.execute(
            select(func.min(news_events.c.ts_event)).where(
                news_events.c.source == FF_SOURCE,
                news_events.c.kind == SCHEDULED_KIND,
                news_events.c.raw["id"].as_string().is_(None),
            )
        ).scalar()
    return None if first is None else _utc(first)


def fetch_history(
    fetch: FetchPage, first: dt.datetime, now: dt.datetime, plan: Plan
) -> list[NewsEvent]:
    """Proběhlé položky historických stránek od týdne před `first` po dnešek."""
    history: list[NewsEvent] = []
    for week in history_weeks(first.date(), now.date()):
        try:
            html = fetch(week)
        except Exception as error:  # noqa: BLE001 — chyba týdne se hlásí, běh pokračuje
            plan.weeks_failed.append(f"{week} ({type(error).__name__})")
            continue
        plan.weeks += 1
        count = 0
        for day in extract_days(html):
            for entry in day.get("events") or []:
                if isinstance(entry, dict):
                    event = normalize_entry(entry, fetched_at=now)
                    if event is not None and event.ts_event <= now:
                        history.append(event)
                        count += 1
        if count == 0:
            plan.weeks_failed.append(f"{week} (0 položek)")
    return history


Flags = dict[int, bool | None]


def _stored_flags(row: Any) -> Flags:
    return {
        w: None if row._mapping[f"cont_{w}"] is None else bool(row._mapping[f"cont_{w}"])
        for w in DEFAULT_WINDOWS
    }


def _final_flags(
    reactions: Sequence[Any],
    events: Sequence[Any],
    times: dict[int, dt.datetime],
    first_bars: FirstBars,
) -> dict[tuple[int, str], Flags]:
    """K1 všech řádků reakcí při časech událostí `times` (ostatní z DB), uložené + změny."""
    known = {int(e.id): (times.get(int(e.id), _utc(e.ts_event)), e.category) for e in events}
    contaminators = Contaminators.build(
        (known[int(e.id)][0], e.category, e.importance) for e in events
    )
    out = {(int(r.event_id), str(r.symbol)): _stored_flags(r) for r in reactions}
    for change in recompute_contamination(reactions, known, contaminators, first_bars):
        out[(change.event_id, change.symbol)] = change.new
    return out


def contamination_changes(
    engine: Engine, data_dir: Path, pairs: Sequence[Pair], importance: dict[int, int | None]
) -> list[ContaminationChange]:
    """K1 sousedních reakcí, které přesun řádků s importance ≥ 2 mění (nová hodnota oken).

    Rozsahy se počítají po skupinách blízkých posunů. Reakce přesouvaných řádků se
    vynechávají, přesun je smaže a přeměří je `ReactionJob`. Zapisuje se jen okno, které
    se starými a novými časy vychází jinak: drift K1 bez souvislosti s přesunem nechává
    skript beze změny.
    """
    moving = [(r, e) for r, e in pairs if (importance.get(r.id) or 0) >= CONTAMINATING]
    if not moving:
        return []
    moved_ids = {row.id for row, _ in pairs}
    old_times = {row.id: row.ts_event for row, _ in pairs}
    new_times = {row.id: _utc(event.ts_event) for row, event in pairs}
    spans = sorted(
        (min(r.ts_event, _utc(e.ts_event)), max(r.ts_event, _utc(e.ts_event))) for r, e in moving
    )
    groups: list[list[dt.datetime]] = []
    for lo, hi in spans:
        if groups and lo - groups[-1][1] < GROUP_GAP:
            groups[-1][1] = max(groups[-1][1], hi)
        else:
            groups.append([lo, hi])
    first_bars = FirstBars(data_dir)
    changes: list[ContaminationChange] = []
    for lo, hi in groups:
        react_lo, react_hi = lo - REACTION_BEFORE, hi + REACTION_AFTER
        with engine.connect() as conn:
            events = conn.execute(
                select(
                    news_events.c.id,
                    news_events.c.ts_event,
                    news_events.c.category,
                    news_events.c.importance,
                ).where(
                    news_events.c.ts_event >= react_lo - dt.timedelta(days=CLOSURE_LOOKBACK_DAYS),
                    news_events.c.ts_event
                    <= react_hi + dt.timedelta(days=CLOSURE_LOOKAHEAD_DAYS) + CONTAMINATION_SPAN,
                )
            ).fetchall()
            reactions = [
                row
                for row in conn.execute(
                    select(
                        news_reactions.c.event_id,
                        news_reactions.c.symbol,
                        news_reactions.c.deferred_min,
                        news_reactions.c.closure_open_ts,
                        *(news_reactions.c[f"cont_{w}"] for w in DEFAULT_WINDOWS),
                    )
                    .join(news_events, news_events.c.id == news_reactions.c.event_id)
                    .where(
                        news_reactions.c.computed_at_min.is_not(None),
                        news_events.c.ts_event >= react_lo,
                        news_events.c.ts_event <= react_hi,
                    )
                )
                if int(row.event_id) not in moved_ids
            ]
        before = _final_flags(reactions, events, old_times, first_bars)
        after = _final_flags(reactions, events, new_times, first_bars)
        stored = {(int(r.event_id), str(r.symbol)): _stored_flags(r) for r in reactions}
        changes += [
            ContaminationChange(key[0], key[1], stored[key], after[key])
            for key in sorted(before)
            if before[key] != after[key]
        ]
    return changes


def plan_moves(
    engine: Engine,
    *,
    fetch: FetchPage,
    now: dt.datetime,
    data_dir: Path,
    min_age_days: int = MIN_AGE_DAYS,
) -> Plan:
    plan = Plan()
    first = first_live_row(engine)
    if first is None:
        return plan
    history = fetch_history(fetch, first, now, plan)
    plan.history = len(history)
    if not history:
        return plan
    with engine.connect() as conn:
        # Celé dny UTC pokryté historií: řádek posunutý dopředu leží před první položkou
        db = rows_for_feed(conn, history)
    plan.db_rows = len(db)
    cutoff = now - dt.timedelta(days=min_age_days)
    for match in match_feed(history, db).values():
        if (pair := match.rescheduled) is not None:
            row, event = pair
            if max(row.ts_event, _utc(event.ts_event)) < cutoff:
                plan.pairs.append(pair)
            else:
                plan.too_recent += 1
        elif match.unmatched and match.rows_left:
            plan.unclear += 1
    plan.pairs.sort(key=lambda pair: pair[0].ts_event)
    ids = [row.id for row, _ in plan.pairs]
    if not ids:
        return plan
    with engine.connect() as conn:
        plan.importance = {
            int(r.id): r.importance
            for r in conn.execute(
                select(news_events.c.id, news_events.c.importance).where(news_events.c.id.in_(ids))
            )
        }
        plan.reactions = conn.execute(
            select(func.count())
            .select_from(news_reactions)
            .where(news_reactions.c.event_id.in_(ids))
        ).scalar_one()
        plan.outcomes = conn.execute(
            select(func.count())
            .select_from(news_prediction_outcomes)
            .join(
                news_predictions, news_predictions.c.id == news_prediction_outcomes.c.prediction_id
            )
            .where(news_predictions.c.event_id.in_(ids))
        ).scalar_one()
    plan.k1 = contamination_changes(engine, data_dir, plan.pairs, plan.importance)
    for change in plan.k1:
        for window in DEFAULT_WINDOWS:
            old, new = change.old[window], change.new[window]
            plan.k1_freed += bool(old) and not new
            plan.k1_new += bool(new) and not old
    return plan


@dataclass
class Applied:
    k1_rows: int = 0
    moved: int = 0
    reactions: int = 0
    outcomes: int = 0
    skipped: list[str] = field(default_factory=list)


def apply_plan(engine: Engine, plan: Plan) -> Applied:
    """K1 sousedů, pak přesun řádků (opakovaný běh po přerušení spočítá zbytek stejně)."""
    applied = Applied(k1_rows=write_contamination(engine, plan.k1, batch=BATCH))
    for (row, _event), result in zip(plan.pairs, move_rescheduled(engine, plan.pairs), strict=True):
        if result.moved:
            applied.moved += 1
            applied.reactions += result.reactions
            applied.outcomes += result.outcomes
        else:
            applied.skipped.append(f"{row.id} {row.title}: {result.reason}")
    return applied


def format_report(plan: Plan, applied: Applied | None) -> str:
    verb = "zapsáno" if applied is not None else "dry-run"
    impact = Counter(str(event.raw.get("impactName") or "?") for _, event in plan.pairs)
    important = sum(1 for row, _ in plan.pairs if (plan.importance.get(row.id) or 0) >= 2)
    lines = [
        f"## Přesun posunutých releasů FF ({verb}, #1830)",
        f"Týdnů: {plan.weeks}, chyb: {len(plan.weeks_failed)}"
        + (f" ({', '.join(plan.weeks_failed[:10])})" if plan.weeks_failed else ""),
        f"Položek historie: {plan.history}, řádků FF v DB: {plan.db_rows}",
        f"Posunů 1:1 k přesunu: {len(plan.pairs)} (dopad {dict(impact.most_common())}, "
        f"importance ≥ 2: {important}); mladších než limit (nechává se živému zápisu): "
        f"{plan.too_recent}; nejasných skupin: {plan.unclear}",
        f"Smaže se reakcí (řádků symbolu): {plan.reactions}, outcomes: {plan.outcomes}",
        f"K1 sousedů: řádků {len(plan.k1)}, oken přestane být kontaminovaných {plan.k1_freed}, "
        f"nově kontaminovaných {plan.k1_new}",
    ]
    if applied is not None:
        lines.append(
            f"Zapsáno K1: {applied.k1_rows} řádků; přesunuto {applied.moved} řádků, smazáno "
            f"reakcí {applied.reactions}, outcomes {applied.outcomes}; nepřesunuto "
            f"{len(applied.skipped)}"
        )
        lines += [f"  nepřesunuto: {line}" for line in applied.skipped]
    lines += ["", "| id | řada | DB (UTC) | FF (UTC) | posun min | dopad | importance |"]
    lines.append("|---|---|---|---|---|---|---|")
    for row, event in plan.pairs:
        new = _utc(event.ts_event)
        lines.append(
            f"| {row.id} | {row.title} | {row.ts_event:%Y-%m-%d %H:%M} | {new:%Y-%m-%d %H:%M} "
            f"| {round((new - row.ts_event).total_seconds() / 60)} "
            f"| {event.raw.get('impactName')} | {plan.importance.get(row.id)} |"
        )
    return "\n".join(lines)


def main(argv: list[str] | None = None, *, fetch: FetchPage | None = None) -> int:
    # Konzole Windows (cp1250) neumí „→“ a „≥“: výstup v UTF-8
    reconfigure: Callable[..., object] | None = getattr(sys.stdout, "reconfigure", None)
    if reconfigure is not None:
        reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    parser.add_argument("--db", default=None, help="SQLAlchemy URL (jinak z prostředí)")
    parser.add_argument("--apply", action="store_true", help="zapsat (jinak dry-run jen čtením)")
    parser.add_argument("--cache-dir", type=Path, default=None, help="stažené stránky FF")
    parser.add_argument("--data-dir", type=Path, required=True, help="data/ s derived/*/bars")
    parser.add_argument("--min-age-days", type=int, default=MIN_AGE_DAYS)
    parser.add_argument("--throttle", type=float, default=THROTTLE_S)
    args = parser.parse_args(argv)
    if not (args.data_dir / "derived").is_dir():
        raise SystemExit(f"{args.data_dir} nemá derived/ — K1 sousedů by se nespočítala")

    engine = make_engine(database_url(args.db), read_only=not args.apply)
    if args.cache_dir is not None:
        args.cache_dir.mkdir(parents=True, exist_ok=True)
    page = fetch or cached_fetch(args.cache_dir, fetch_week, throttle_s=args.throttle)
    plan = plan_moves(
        engine,
        fetch=page,
        now=dt.datetime.now(dt.UTC),
        data_dir=args.data_dir,
        min_age_days=args.min_age_days,
    )
    applied = apply_plan(engine, plan) if args.apply else None
    print(format_report(plan, applied))
    return 0


if __name__ == "__main__":
    sys.exit(main())
