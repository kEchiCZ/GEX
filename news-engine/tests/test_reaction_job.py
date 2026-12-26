"""Integrační test dopočtu reakcí (#276): DB + parquet archiv + kontaminace."""

import datetime as dt
import errno
from pathlib import Path
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from sqlalchemy import create_engine, insert, select
from sqlalchemy.engine import Engine

from gexlens_engine.compute.marketclock import is_market_closed
from gexlens_engine.storage import partition_read
from gexlens_engine.storage.sentiment import (
    ReactionWindow,
    ensure_sentiment_schema,
    news_events,
    news_reactions,
    reaction_ret,
    unpivot_reaction,
)
from gexlens_news.bars import BarsRepository, CachedBars
from gexlens_news.contamination import CONTAMINATION_REFRESH_LOOKBACK, ContaminationJob
from gexlens_news.reaction_job import ReactionJob, _base_spot
from gexlens_news.reactions import Bar

DAY = dt.date(2026, 7, 28)
EVENT_TS = dt.datetime(2026, 7, 28, 14, 30, tzinfo=dt.UTC)
NOW = EVENT_TS + dt.timedelta(hours=3)


def write_bars(data_dir: Path, symbol: str, day: dt.date, *, drift_bp: float = 0.0) -> None:
    """Den plochých barů s lineárním driftem — snadno kontrolovatelný výsledek."""
    directory = data_dir / "derived" / symbol / "bars"
    directory.mkdir(parents=True, exist_ok=True)
    start = dt.datetime.combine(day, dt.time(0, 0), tzinfo=dt.UTC)
    rows = []
    base = 7000.0
    for minute in range(24 * 60):
        ts = start + dt.timedelta(minutes=minute)
        price = base * (1 + drift_bp / 10_000 * (1 if ts >= EVENT_TS else 0))
        rows.append(
            {
                "ts_min": ts,
                "open": price,
                "high": price + 1,
                "low": price - 1,
                "close": price,
                "volume": 100.0,
            }
        )
    pq.write_table(pa.Table.from_pylist(rows), directory / f"{day.isoformat()}.parquet")


def add_event(
    engine: Engine,
    ts: dt.datetime,
    *,
    importance: int | None,
    title: str,
    category: str | None = None,
) -> int:
    with engine.begin() as conn:
        key = conn.execute(
            insert(news_events).values(
                ts_event=ts,
                ts_ingested=ts,
                source="finnhub",
                kind="headline",
                title=title,
                importance=importance,
                category=category,
                symbols=[],
                market_closed=False,
                dedup_hash=title,
                raw={},
            )
        ).inserted_primary_key
    assert key is not None
    return int(key[0])


def make_env(tmp_path: Path) -> tuple[Engine, ReactionJob]:
    engine = create_engine(f"sqlite+pysqlite:///{tmp_path / 'news.sqlite'}")
    ensure_sentiment_schema(engine)
    write_bars(tmp_path / "data", "ES", DAY, drift_bp=20.0)
    write_bars(tmp_path / "data", "NQ", DAY)
    return engine, ReactionJob(engine, BarsRepository(tmp_path / "data"))


def reaction_windows(engine: Engine, event_id: int) -> list[tuple[str, ReactionWindow]]:
    """Naměřená okna eventu jako (symbol, okno) — široký řádek rozložený (#998)."""
    with engine.connect() as conn:
        rows = (
            conn.execute(select(news_reactions).where(news_reactions.c.event_id == event_id))
            .mappings()
            .all()
        )
    return [(str(row["symbol"]), window) for row in rows for window in unpivot_reaction(row)]


def test_job_measures_all_windows_for_both_symbols(tmp_path: Path) -> None:
    engine, job = make_env(tmp_path)
    event_id = add_event(engine, EVENT_TS, importance=1, title="Solo headline")

    assert job.run(NOW) == 8  # 4 okna × 2 symboly

    rows = reaction_windows(engine, event_id)
    by_key = {(symbol, window.window_min): window for symbol, window in rows}
    assert sorted({k[1] for k in by_key}) == [1, 5, 15, 60]
    # ES má drift +20 bps po zprávě, NQ je plochý
    assert by_key[("ES", 5)].ret_bp > 19
    assert abs(by_key[("NQ", 5)].ret_bp) < 0.01
    # Archiv má jen jeden den → baseline nestačí, vol_z zůstává None
    assert all(window.vol_z is None for _, window in rows)
    assert all(not window.deferred for _, window in rows)
    # Široký tvar: jeden řádek per symbol, denní fáze zatím prázdná
    with engine.connect() as conn:
        wide = conn.execute(select(news_reactions)).mappings().all()
    assert sorted(row["symbol"] for row in wide) == ["ES", "NQ"]
    assert all(row["computed_at_daily"] is None for row in wide)


def test_job_flags_contaminated_windows_only(tmp_path: Path) -> None:
    """Druhý high-impact event kazí jen okna, do kterých spadne (SPEC 5.1)."""
    engine, job = make_env(tmp_path)
    event_id = add_event(engine, EVENT_TS, importance=1, title="První zpráva")
    add_event(engine, EVENT_TS + dt.timedelta(minutes=12), importance=3, title="FOMC")

    job.run(NOW)

    contaminated = {
        window.window_min: window.contaminated
        for symbol, window in reaction_windows(engine, event_id)
        if symbol == "ES"
    }
    assert contaminated == {1: False, 5: False, 15: True, 60: True}


def test_job_skips_events_with_open_windows_and_is_idempotent(tmp_path: Path) -> None:
    engine, job = make_env(tmp_path)
    add_event(engine, EVENT_TS, importance=1, title="Hotová")
    # Zpráva stará 10 min — nejdelší okno (60) ještě neuplynulo
    add_event(engine, NOW - dt.timedelta(minutes=10), importance=1, title="Čerstvá")

    first = job.run(NOW)
    assert first == 8  # jen ta s uzavřenými okny

    # Opakovaný běh už nic nepřidá — eventy s reakcemi se přeskakují
    assert job.run(NOW) == 0


def test_low_importance_event_does_not_contaminate(tmp_path: Path) -> None:
    engine, job = make_env(tmp_path)
    event_id = add_event(engine, EVENT_TS, importance=1, title="Hlavní")
    add_event(engine, EVENT_TS + dt.timedelta(minutes=2), importance=1, title="Nedůležitá")
    add_event(engine, EVENT_TS + dt.timedelta(minutes=3), importance=None, title="Neklasifikovaná")

    job.run(NOW)

    assert all(not window.contaminated for _, window in reaction_windows(engine, event_id))


def test_same_category_coverage_does_not_contaminate(tmp_path: Path) -> None:
    """K1 (ADR-0045): pokrytí téže události (stejná kategorie) okno nekazí, jiná kategorie ano."""
    engine, job = make_env(tmp_path)
    event_id = add_event(
        engine, EVENT_TS, importance=3, title="USD CPI m/m", category="MACRO_INFLATION"
    )
    # Řádek releasu minutu po kalendáři — tatáž událost, jiný zdroj
    add_event(
        engine,
        EVENT_TS + dt.timedelta(minutes=1),
        importance=3,
        title="USA CPI (MoM) For August 0.4% Vs 0.3% Est.",
        category="MACRO_INFLATION",
    )
    # Jiná kategorie ve 12. minutě kontaminuje okna 15 a 60
    add_event(
        engine,
        EVENT_TS + dt.timedelta(minutes=12),
        importance=3,
        title="Oil surges",
        category="ENERGY",
    )

    job.run(NOW)

    contaminated = {
        window.window_min: window.contaminated
        for symbol, window in reaction_windows(engine, event_id)
        if symbol == "ES"
    }
    assert contaminated == {1: False, 5: False, 15: True, 60: True}


def write_holiday_bars(data_dir: Path, symbol: str, day: dt.date) -> None:
    """Zavřený den: bary jen do 12:00 UTC, pak celý den nic.

    Zrcadlí svátek — rozvrh Globexu by tvrdil, že se obchoduje, ale žádný bar
    neexistuje.
    """
    directory = data_dir / "derived" / symbol / "bars"
    directory.mkdir(parents=True, exist_ok=True)
    start = dt.datetime.combine(day, dt.time(0, 0), tzinfo=dt.UTC)
    rows = [
        {
            "ts_min": start + dt.timedelta(minutes=minute),
            "open": 7000.0,
            "high": 7001.0,
            "low": 6999.0,
            "close": 7000.0,
            "volume": 100.0,
        }
        for minute in range(12 * 60)
    ]
    pq.write_table(pa.Table.from_pylist(rows), directory / f"{day.isoformat()}.parquet")


def test_market_closed_se_opravi_podle_baru(tmp_path: Path) -> None:
    """Svátek: rozvrh říká „otevřeno", bary říkají pravdu (#339)."""
    engine = create_engine(f"sqlite+pysqlite:///{tmp_path / 'news.sqlite'}")
    ensure_sentiment_schema(engine)
    # Zpráva ve 14:30 UTC ve všední den — rozvrh Globexu = otevřeno
    for symbol in ("ES", "NQ"):
        write_holiday_bars(tmp_path / "data", symbol, DAY)
        write_bars(tmp_path / "data", symbol, DAY + dt.timedelta(days=1))
    job = ReactionJob(engine, BarsRepository(tmp_path / "data"))
    event_id = add_event(engine, EVENT_TS, importance=1, title="Svátek headline")

    # Odložená okna běží od prvního baru dalšího dne (00:00 UTC): změří se až po
    # jejich uzavření (#1574), ne v NOW téhož dne nad bary „z budoucnosti“
    assert job.run(NOW) == 0
    job.run(dt.datetime.combine(DAY + dt.timedelta(days=1), dt.time(2, 0), tzinfo=dt.UTC))

    with engine.connect() as conn:
        row = conn.execute(select(news_events).where(news_events.c.id == event_id)).fetchone()
    assert row is not None
    assert row.market_closed is True


def test_dira_v_datech_jednoho_symbolu_neni_zavreny_trh(tmp_path: Path) -> None:
    """Chybějící bary jednoho symbolu nesmí předstírat zavřený trh (#339)."""
    engine = create_engine(f"sqlite+pysqlite:///{tmp_path / 'news.sqlite'}")
    ensure_sentiment_schema(engine)
    write_bars(tmp_path / "data", "ES", DAY)  # ES obchoduje
    write_holiday_bars(tmp_path / "data", "NQ", DAY)  # NQ má díru
    write_bars(tmp_path / "data", "NQ", DAY + dt.timedelta(days=1))
    job = ReactionJob(engine, BarsRepository(tmp_path / "data"))
    event_id = add_event(engine, EVENT_TS, importance=1, title="Díra v NQ")

    job.run(NOW)

    with engine.connect() as conn:
        row = conn.execute(select(news_events).where(news_events.c.id == event_id)).fetchone()
    assert row is not None
    assert row.market_closed is False


def test_vikendova_zprava_dostane_deferred_reakci(tmp_path: Path) -> None:
    """Sobotní geopolitika je příklad ze SPEC 5.1 — dřív nedostala reakci žádnou.

    Job načítal bary jen 30 min zpět, takže přes zavřený víkend nenašel základní
    cenu a `compute_reactions` vrátil prázdno. Deferred tím nikdy nevystřelilo.
    """
    engine = create_engine(f"sqlite+pysqlite:///{tmp_path / 'news.sqlite'}")
    ensure_sentiment_schema(engine)
    patek = dt.date(2026, 7, 24)
    pondeli = dt.date(2026, 7, 27)
    for symbol in ("ES", "NQ"):
        write_bars(tmp_path / "data", symbol, patek)
        write_bars(tmp_path / "data", symbol, pondeli)  # sobota a neděle chybí

    sobota = dt.datetime(2026, 7, 25, 14, 0, tzinfo=dt.UTC)
    event_id = add_event(engine, sobota, importance=3, title="Víkendová geopolitika")

    job = ReactionJob(engine, BarsRepository(tmp_path / "data"))
    assert job.run(dt.datetime(2026, 7, 27, 12, 0, tzinfo=dt.UTC)) == 8

    with engine.connect() as conn:
        event = conn.execute(select(news_events).where(news_events.c.id == event_id)).fetchone()
    assert all(window.deferred for _, window in reaction_windows(engine, event_id))
    assert event is not None
    assert event.market_closed is True


# ── Denní okna (#564) ──────────────────────────────────────────────


def make_daily_env(tmp_path: Path) -> tuple[Engine, ReactionJob]:
    engine = create_engine(f"sqlite+pysqlite:///{tmp_path / 'news.sqlite'}")
    ensure_sentiment_schema(engine)
    for offset in range(4):  # DAY..DAY+3 — dost na okna 1d a 2d
        write_bars(tmp_path / "data", "ES", DAY + dt.timedelta(days=offset), drift_bp=20.0)
        write_bars(tmp_path / "data", "NQ", DAY + dt.timedelta(days=offset))
    job = ReactionJob(engine, BarsRepository(tmp_path / "data"), daily_window_days=(1, 2))
    return engine, job


def daily_rows(engine: Engine, event_id: int) -> list[tuple[str, int, float]]:
    return sorted(
        (symbol, window.window_min, window.ret_bp)
        for symbol, window in reaction_windows(engine, event_id)
        if window.window_min >= 1440
    )


def test_job_dopocita_denni_okna_a_je_idempotentni(tmp_path: Path) -> None:
    engine, job = make_daily_env(tmp_path)
    event_id = add_event(engine, EVENT_TS, importance=2, title="CPI")
    now = EVENT_TS + dt.timedelta(days=20)  # nejdelší okno dávno uzavřené
    job.run(now)

    rows = daily_rows(engine, event_id)
    assert [(symbol, window) for symbol, window, _ in rows] == [
        ("ES", 1440),
        ("ES", 2880),
        ("NQ", 1440),
        ("NQ", 2880),
    ]
    # ES drift +20 bp od eventu → settle close 1d i 2d o 20 bp nad základnou
    es_1d = next(ret for symbol, window, ret in rows if symbol == "ES" and window == 1440)
    assert es_1d == pytest.approx(20.0, abs=0.1)
    # Idempotence: druhý běh nic nepřidá
    assert job.run(now + dt.timedelta(minutes=1)) == 0
    assert daily_rows(engine, event_id) == rows
    # Denní fáze doplnila TENTÝŽ řádek (#998): minutová okna zůstala, obě
    # fáze mají vlastní computed_at
    with engine.connect() as conn:
        es = (
            conn.execute(
                select(news_reactions).where(
                    news_reactions.c.event_id == event_id, news_reactions.c.symbol == "ES"
                )
            )
            .mappings()
            .one()
        )
    assert es["ret_5"] is not None
    assert es["computed_at_min"] is not None
    assert es["computed_at_daily"] is not None


def test_denni_faze_zalozi_radek_a_domeri_minutovou_fazi(tmp_path: Path) -> None:
    """Denní fáze zapíše event, který minutová fronta ještě neměřila (#1494, D).

    Do #1494 tím event z minutové fronty („bez jakéhokoli řádku“) navždy
    vypadl — backfill 17. 8. tak nechal 27 968 párů bez minutové fáze. Denní
    fáze řádek založí (INSERT, #998) a minutovou fázi doměří touž cestou.
    """
    engine, job = make_daily_env(tmp_path)
    event_id = add_event(engine, EVENT_TS, importance=2, title="CPI")
    now = EVENT_TS + dt.timedelta(days=20)
    # Minutová fronta event nevzala (souběh front při backfillu): rovnou denní fáze
    assert job._pending_daily_events(now, limit=10) == [(event_id, EVENT_TS)]
    assert job._run_daily(now, limit=10) == 4 + 8  # 2 denní + 4 minutová okna × 2 symboly
    with engine.connect() as conn:
        rows = conn.execute(select(news_reactions)).mappings().all()
    assert sorted(row["symbol"] for row in rows) == ["ES", "NQ"]
    assert all(row["computed_at_min"] is not None and row["ret_5"] is not None for row in rows)
    # SQLite vrací naivní datetime — porovnání v UTC
    assert all(row["computed_at_daily"].replace(tzinfo=dt.UTC) == now for row in rows)
    assert all(row["ret_1440"] is not None for row in rows)
    assert job._pending_daily_events(now, limit=10) == []
    assert job._pending_events(now, limit=10) == []


def test_denni_faze_neprepise_existujici_minutovou_fazi(tmp_path: Path) -> None:
    engine, job = make_daily_env(tmp_path)
    event_id = add_event(engine, EVENT_TS, importance=2, title="NFP")
    with engine.begin() as conn:  # ES změřené dřív, NQ v T+60 bez barů
        conn.execute(
            insert(news_reactions).values(
                event_id=event_id, symbol="ES", ret_5=99.0, range_5=1.0, computed_at_min=NOW
            )
        )
    job._run_daily(EVENT_TS + dt.timedelta(days=20), limit=10)
    rets = {
        symbol: window.ret_bp
        for symbol, window in reaction_windows(engine, event_id)
        if window.window_min == 5
    }
    assert rets["ES"] == 99.0  # nepřepsáno
    assert rets["NQ"] == pytest.approx(0.0, abs=0.01)  # doměřeno


def test_vypadek_symbolu_se_domeri_do_hodiny(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A (#1494): NQ v T+60 bez barů → zapíše se jen ES a event z fronty vypadne.

    Bary NQ doplní později `ibkr_hist`; job minutovou fázi NQ doměří při
    nejbližším hodinovém průchodu. Pár bez barů se mezitím nezkouší každý
    cyklus (past #655).
    """
    engine = create_engine(f"sqlite+pysqlite:///{tmp_path / 'news.sqlite'}")
    ensure_sentiment_schema(engine)
    write_bars(tmp_path / "data", "ES", DAY, drift_bp=20.0)
    job = ReactionJob(engine, BarsRepository(tmp_path / "data"), daily_window_days=())
    event_id = add_event(engine, EVENT_TS, importance=1, title="Tariff headline")
    measured: list[dt.datetime] = []
    original = job.measure_minute

    def counting(ts_event: dt.datetime, *args: Any, **kwargs: Any) -> Any:
        measured.append(ts_event)
        return original(ts_event, *args, **kwargs)

    monkeypatch.setattr(job, "measure_minute", counting)

    assert job.run(NOW) == 4  # jen ES; hodinový průchod NQ nenašel bary
    assert len(measured) == 2  # běžná fronta + první hodinový průchod
    for minutes in (5, 10, 30):  # další cykly v téže hodině pár nezkoušejí
        job.run(NOW + dt.timedelta(minutes=minutes))
    assert len(measured) == 2
    assert {symbol for symbol, _ in reaction_windows(engine, event_id)} == {"ES"}

    write_bars(tmp_path / "data", "NQ", DAY)  # backfill barů NQ
    assert job.run(NOW + dt.timedelta(minutes=30)) == 0  # brána: ještě ne
    assert job.run(NOW + dt.timedelta(minutes=61)) == 4  # NQ doměřeno, ES nepřepsáno
    windows = {(symbol, w.window_min): w.ret_bp for symbol, w in reaction_windows(engine, event_id)}
    assert windows[("NQ", 5)] == pytest.approx(0.0, abs=0.01)
    assert windows[("ES", 5)] > 19
    # Idempotence: další hodinový průchod už nic nedoměřuje
    assert job.run(NOW + dt.timedelta(minutes=122)) == 0


def test_hodinovy_pruchod_nebere_eventy_starsi_tri_dnu(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Pár bez barů se po 3 dnech přestane zkoušet — převezme ho denní fáze (D)."""
    engine = create_engine(f"sqlite+pysqlite:///{tmp_path / 'news.sqlite'}")
    ensure_sentiment_schema(engine)
    write_bars(tmp_path / "data", "ES", DAY, drift_bp=20.0)
    job = ReactionJob(engine, BarsRepository(tmp_path / "data"), daily_window_days=())
    add_event(engine, EVENT_TS, importance=1, title="Old headline")
    job.run(NOW)
    calls: list[object] = []
    monkeypatch.setattr(job, "measure_minute", lambda *args, **kwargs: calls.append(args))
    job.run(EVENT_TS + dt.timedelta(days=3, hours=2))
    assert calls == []


def test_hodinovy_pruchod_bere_eventy_tesne_pod_tremi_dny(tmp_path: Path) -> None:
    engine = create_engine(f"sqlite+pysqlite:///{tmp_path / 'news.sqlite'}")
    ensure_sentiment_schema(engine)
    write_bars(tmp_path / "data", "ES", DAY, drift_bp=20.0)
    job = ReactionJob(engine, BarsRepository(tmp_path / "data"), daily_window_days=())
    event_id = add_event(engine, EVENT_TS, importance=1, title="Late NQ bars")
    job.run(NOW)
    write_bars(tmp_path / "data", "NQ", DAY)
    assert job.run(EVENT_TS + dt.timedelta(days=2, hours=23)) == 4
    assert {symbol for symbol, _ in reaction_windows(engine, event_id)} == {"ES", "NQ"}


def test_soubeh_front_v_plnem_behu_jobu(tmp_path: Path) -> None:
    """Minutová fronta (limit 1) je obsazená čerstvým eventem bez barů, denní
    fronta mezitím vezme starší event — ten musí dostat i minutovou fázi (D)."""
    engine, job = make_daily_env(tmp_path)
    old = add_event(engine, EVENT_TS, importance=2, title="Old CPI")
    now = EVENT_TS + dt.timedelta(days=20)
    add_event(engine, now - dt.timedelta(hours=2), importance=2, title="Fresh, no bars")
    job.run(now, limit=1)
    with engine.connect() as conn:
        rows = (
            conn.execute(select(news_reactions).where(news_reactions.c.event_id == old))
            .mappings()
            .all()
        )
    assert sorted(row["symbol"] for row in rows) == ["ES", "NQ"]
    assert all(row["computed_at_min"] is not None for row in rows)
    assert all(row["computed_at_daily"] is not None for row in rows)


def test_chyba_jednoho_paru_nezastavi_doplneni_ostatnich(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    engine, job = make_daily_env(tmp_path)
    first = add_event(engine, EVENT_TS, importance=2, title="CPI")
    second = add_event(engine, EVENT_TS + dt.timedelta(hours=1), importance=2, title="PPI")
    original = job.measure_minute

    def flaky(ts_event: dt.datetime, *args: Any, **kwargs: Any) -> Any:
        if ts_event == EVENT_TS:
            raise OSError("nečitelná partice")
        return original(ts_event, *args, **kwargs)

    monkeypatch.setattr(job, "measure_minute", flaky)
    job._run_daily(EVENT_TS + dt.timedelta(days=20), limit=10)
    minute = {
        event_id: {s for s, window in reaction_windows(engine, event_id) if window.window_min == 5}
        for event_id in (first, second)
    }
    assert minute == {first: set(), second: {"ES", "NQ"}}


def test_job_ceka_na_uzavreni_nejdelsiho_denniho_okna(tmp_path: Path) -> None:
    engine, job = make_daily_env(tmp_path)
    event_id = add_event(engine, EVENT_TS, importance=2, title="Fed speech")
    # Event mladší než DAILY_READY_CALENDAR_DAYS → denní fáze ho nebere,
    # minutová okna se ale dopočítají normálně
    job.run(EVENT_TS + dt.timedelta(days=2))
    assert daily_rows(engine, event_id) == []
    with engine.connect() as conn:
        minute_count = conn.execute(
            select(news_reactions.c.event_id).where(
                news_reactions.c.event_id == event_id,
                reaction_ret(5).is_not(None),
            )
        ).fetchall()
    assert len(minute_count) > 0


def test_event_pred_pokrytim_baru_dostane_tombstone(tmp_path: Path) -> None:
    """#655: event bez barů (před archivem) se označí a přestane vybírat."""
    engine, job = make_daily_env(tmp_path)
    # Event rok před prvním barem — základní cena neexistuje a existovat nebude
    prehistoricky = add_event(
        engine, EVENT_TS - dt.timedelta(days=365), importance=2, title="Starý CPI"
    )
    now = EVENT_TS + dt.timedelta(days=20)
    job.run(now)

    assert daily_rows(engine, prehistoricky) == []
    with engine.connect() as conn:
        event = conn.execute(
            select(news_events).where(news_events.c.id == prehistoricky)
        ).fetchone()
    assert event is not None
    assert event.daily_uncomputable is True
    # Pending dotaz ho už nevybírá — další běh ho nezpracovává znovu
    assert job._pending_daily_events(now, limit=200) == []


def test_cekajici_event_tombstone_nedostane(tmp_path: Path) -> None:
    """Dočasné wait_for_close (neuzavřené okno) se NESMÍ zaměnit s trvalým."""
    engine, job = make_daily_env(tmp_path)
    event_id = add_event(engine, EVENT_TS, importance=2, title="CPI")
    # Event už je přes práh 16 dní, ale bary končí DAY+3 → 2d okno nejde
    # uzavřít (chybí settle) — to je dočasný stav, ne tombstone
    now = EVENT_TS + dt.timedelta(days=20)
    job._daily_window_days = [1, 30]  # 30d okno se z 4 dnů barů neuzavře
    job.run(now)

    with engine.connect() as conn:
        event = conn.execute(select(news_events).where(news_events.c.id == event_id)).fetchone()
    assert event is not None
    assert event.daily_uncomputable is not True
    # a zůstává v pending — příští běh to zkusí znovu
    assert (event_id, EVENT_TS) in [
        (eid, ts) for eid, ts in job._pending_daily_events(now, limit=200)
    ]


# ── Kontaminace pozdě zapsaných eventů (#1522) ─────────────────────


def es_contamination(engine: Engine, event_id: int) -> dict[int, bool]:
    return {
        window.window_min: window.contaminated
        for symbol, window in reaction_windows(engine, event_id)
        if symbol == "ES"
    }


def test_pozde_zapsany_event_nastavi_kontaminaci(tmp_path: Path) -> None:
    """Event zapsaný po výpočtu reakce s `ts_event` v okně nastaví `cont_*` (AC #1522)."""
    engine, job = make_env(tmp_path)
    event_id = add_event(engine, EVENT_TS, importance=1, title="Zpráva", category="TECH")
    job.run(NOW)
    assert es_contamination(engine, event_id) == {1: False, 5: False, 15: False, 60: False}

    # Finnhub doručí FOMC z 12. minuty až po změření reakce
    add_event(
        engine, EVENT_TS + dt.timedelta(minutes=12), importance=3, title="FOMC", category="FED"
    )
    refresh = ContaminationJob(engine, tmp_path / "data")

    assert refresh.run(NOW + dt.timedelta(minutes=5)) == 2  # ES i NQ
    # Totéž, co by job naměřil s eventem v DB (test_job_flags_contaminated_windows_only)
    assert es_contamination(engine, event_id) == {1: False, 5: False, 15: True, 60: True}


def test_prepocet_kontaminace_hodinovy_a_idempotentni(tmp_path: Path) -> None:
    engine, job = make_env(tmp_path)
    event_id = add_event(engine, EVENT_TS, importance=1, title="Zpráva", category="TECH")
    job.run(NOW)
    refresh = ContaminationJob(engine, tmp_path / "data")
    assert refresh.run(NOW) == 0

    add_event(
        engine, EVENT_TS + dt.timedelta(minutes=12), importance=3, title="FOMC", category="FED"
    )
    # Do hodiny od posledního přepočtu se nic nečte
    assert refresh.run(NOW + dt.timedelta(minutes=59)) == 0
    assert es_contamination(engine, event_id)[60] is False
    assert refresh.run(NOW + dt.timedelta(hours=1)) == 2
    # Druhý přepočet nad týmiž daty nic nemění
    assert refresh.run(NOW + dt.timedelta(hours=2)) == 0


def test_zmena_kategorie_kontaminaci_zrusi(tmp_path: Path) -> None:
    """Přepočet je úplný: event, který dostal stejnou kategorii, už okno nekazí (K1)."""
    engine, job = make_env(tmp_path)
    event_id = add_event(engine, EVENT_TS, importance=1, title="Zpráva", category="TECH")
    other = add_event(
        engine, EVENT_TS + dt.timedelta(minutes=12), importance=3, title="FOMC", category="FED"
    )
    job.run(NOW)
    assert es_contamination(engine, event_id)[60] is True

    with engine.begin() as conn:
        conn.execute(news_events.update().where(news_events.c.id == other).values(category="TECH"))
    assert ContaminationJob(engine, tmp_path / "data").run(NOW) == 2
    assert es_contamination(engine, event_id) == {1: False, 5: False, 15: False, 60: False}


def test_zprava_s_neznamym_casem_okno_nekontaminuje(tmp_path: Path) -> None:
    """#2093: tisková zpráva Alpaca (čas = doručení) okna nekazí — ani při měření
    reakce, ani v hodinovém přepočtu; zpráva Benzinga kontaminuje jako dřív."""
    engine, job = make_env(tmp_path)
    event_id = add_event(engine, EVENT_TS, importance=1, title="Zpráva", category="TECH")
    press = add_event(
        engine, EVENT_TS + dt.timedelta(minutes=12), importance=3, title="Tisková", category="FED"
    )
    with engine.begin() as conn:
        conn.execute(
            news_events.update()
            .where(news_events.c.id == press)
            .values(source="alpaca", raw={"benzinga_url": "https://fiscal.ai/x"})
        )
    job.run(NOW)
    assert es_contamination(engine, event_id) == {1: False, 5: False, 15: False, 60: False}
    assert ContaminationJob(engine, tmp_path / "data").run(NOW) == 0

    with engine.begin() as conn:
        conn.execute(
            news_events.update()
            .where(news_events.c.id == press)
            .values(raw={"benzinga_url": "https://www.benzinga.com/x"})
        )
    assert ContaminationJob(engine, tmp_path / "data").run(NOW) == 2  # ES i NQ
    assert es_contamination(engine, event_id) == {1: False, 5: False, 15: True, 60: True}


def test_prepocet_kontaminace_nebere_reakce_starsi_sedmi_dnu(tmp_path: Path) -> None:
    """Starší historii (backfill, první stažení zdroje) pokryje skript reklasifikace."""
    engine, job = make_env(tmp_path)
    event_id = add_event(engine, EVENT_TS, importance=1, title="Zpráva", category="TECH")
    job.run(NOW)
    add_event(
        engine, EVENT_TS + dt.timedelta(minutes=12), importance=3, title="FOMC", category="FED"
    )

    later = EVENT_TS + CONTAMINATION_REFRESH_LOOKBACK + dt.timedelta(minutes=1)
    assert ContaminationJob(engine, tmp_path / "data").run(later) == 0
    assert es_contamination(engine, event_id)[60] is False


# ── Odložená reakce až po uzavření oken (#1574) ─────────────────────


def write_open_bars(data_dir: Path, symbol: str, day: dt.date, *, start_price: float) -> None:
    """Bary dne jen v minutách, kdy podle rozvrhu CME obchod běží (UTC partice)."""
    directory = data_dir / "derived" / symbol / "bars"
    directory.mkdir(parents=True, exist_ok=True)
    start = dt.datetime.combine(day, dt.time(0, 0), tzinfo=dt.UTC)
    rows = []
    for minute in range(24 * 60):
        ts = start + dt.timedelta(minutes=minute)
        if is_market_closed(ts):
            continue
        price = start_price + minute / 100
        rows.append(
            {
                "ts_min": ts,
                "open": price,
                "high": price,
                "low": price,
                "close": price,
                "volume": 1.0,
            }
        )
    pq.write_table(pa.Table.from_pylist(rows), directory / f"{day.isoformat()}.parquet")


def test_odlozena_zprava_se_nemeri_pred_uzavrenim_oken_po_otevreni(tmp_path: Path) -> None:
    """#1574: pátek 21:04 UTC po close. V neděli 22:02 (2 min po otevření) se nevybere
    ani nezapíše nic; po 23:01 dostane plná okna od otevření. Zpráva v neděli 22:10
    kazí jen okna, která po otevření ještě běží (15 a 60 min, #1659 = A, #1679)."""
    engine = create_engine(f"sqlite+pysqlite:///{tmp_path / 'news.sqlite'}")
    ensure_sentiment_schema(engine)
    for symbol in ("ES", "NQ"):
        write_open_bars(tmp_path / "data", symbol, dt.date(2026, 10, 16), start_price=7000.0)
        write_open_bars(tmp_path / "data", symbol, dt.date(2026, 10, 18), start_price=7100.0)
    event_ts = dt.datetime(2026, 10, 16, 21, 4, tzinfo=dt.UTC)
    event_id = add_event(engine, event_ts, importance=3, title="Páteční zpráva", category="FED")
    add_event(
        engine,
        dt.datetime(2026, 10, 18, 22, 10, tzinfo=dt.UTC),
        importance=3,
        title="Nedělní zpráva po otevření",
        category="GEOPOLITICS",
    )
    job = ReactionJob(engine, BarsRepository(tmp_path / "data"))
    open_ts = dt.datetime(2026, 10, 18, 22, 0, tzinfo=dt.UTC)

    early = open_ts + dt.timedelta(minutes=2)
    assert all(row[0] != event_id for row in job._pending_events(early, 200))
    assert job.run(early) == 0
    assert reaction_windows(engine, event_id) == []

    assert job.run(open_ts + dt.timedelta(minutes=61)) >= 8
    windows = reaction_windows(engine, event_id)
    assert sorted({window.window_min for _, window in windows}) == [1, 5, 15, 60]
    assert all(window.deferred for _, window in windows)
    es = {window.window_min: window for symbol, window in windows if symbol == "ES"}
    # Okno 60 od otevření: poslední bar 22:59 (minuta dne 1379), ne bar v době měření
    base, last = 7000.0 + 1259 / 100, 7100.0 + 1379 / 100  # pá 20:59 a ne 22:59 UTC
    assert es[60].ret_bp == pytest.approx((last - base) / base * 10_000)
    assert {minutes: es[minutes].contaminated for minutes in (1, 5, 15, 60)} == {
        1: False,
        5: False,
        15: True,
        60: True,
    }
    # Hodinový přepočet K1 počítá týmž rozsahem (ADR-0045 bod 7) — nic nezmění
    k1 = ContaminationJob(engine, tmp_path / "data")
    assert k1.run(open_ts + dt.timedelta(minutes=62)) == 0


def test_neodlozena_zprava_pred_close_se_meri_i_behem_nezrale_pauzy(tmp_path: Path) -> None:
    """#1574: řez nezralé uzavírky (−5 min) nezdrží zprávu, jejíž okno už skončilo
    a která odložená není — út 20:50 UTC, měření ve 21:51 během denní pauzy."""
    engine = create_engine(f"sqlite+pysqlite:///{tmp_path / 'news.sqlite'}")
    ensure_sentiment_schema(engine)
    for symbol in ("ES", "NQ"):
        write_open_bars(tmp_path / "data", symbol, dt.date(2026, 10, 20), start_price=7000.0)
    event_id = add_event(
        engine,
        dt.datetime(2026, 10, 20, 20, 50, tzinfo=dt.UTC),
        importance=3,
        title="Út před close",
    )
    job = ReactionJob(engine, BarsRepository(tmp_path / "data"))
    assert job.run(dt.datetime(2026, 10, 20, 21, 51, tzinfo=dt.UTC)) >= 8
    windows = reaction_windows(engine, event_id)
    assert windows and not any(window.deferred for _, window in windows)


def test_zprava_tesne_pred_close_se_vybere_az_po_zralosti_jako_odlozena(tmp_path: Path) -> None:
    """#1574: pá 20:59:30 UTC — první bar je až po otevření, takže je odložená. Řez
    nezralé uzavírky (−5 min) ji v neděli 22:30 nevybere, po 23:01 se změří."""
    engine = create_engine(f"sqlite+pysqlite:///{tmp_path / 'news.sqlite'}")
    ensure_sentiment_schema(engine)
    for symbol in ("ES", "NQ"):
        write_open_bars(tmp_path / "data", symbol, dt.date(2026, 10, 16), start_price=7000.0)
        write_open_bars(tmp_path / "data", symbol, dt.date(2026, 10, 18), start_price=7100.0)
    event_id = add_event(
        engine, dt.datetime(2026, 10, 16, 20, 59, 30, tzinfo=dt.UTC), importance=3, title="Pá 20:59"
    )
    job = ReactionJob(engine, BarsRepository(tmp_path / "data"))
    sunday = dt.datetime(2026, 10, 18, 22, 30, tzinfo=dt.UTC)
    assert all(row[0] != event_id for row in job._pending_events(sunday, 200))
    assert job.run(dt.datetime(2026, 10, 18, 23, 1, tzinfo=dt.UTC)) >= 8
    windows = reaction_windows(engine, event_id)
    assert windows and all(window.deferred for _, window in windows)


# ── K1 odložené reakce přes celou uzavírku (#1659 = A, #1679) ─────────

FRIDAY_NEWS = dt.datetime(2026, 10, 16, 21, 4, tzinfo=dt.UTC)  # pá po close
SUNDAY_OPEN = dt.datetime(2026, 10, 18, 22, 0, tzinfo=dt.UTC)
NO_CONTAMINATION = {1: False, 5: False, 15: False, 60: False}
ALL_CONTAMINATED = {1: True, 5: True, 15: True, 60: True}


def make_closure_env(tmp_path: Path, *days: dt.date) -> tuple[Engine, ReactionJob]:
    engine = create_engine(f"sqlite+pysqlite:///{tmp_path / 'news.sqlite'}")
    ensure_sentiment_schema(engine)
    for symbol in ("ES", "NQ"):
        for index, day in enumerate(days):
            write_open_bars(tmp_path / "data", symbol, day, start_price=7000.0 + 100 * index)
    return engine, ReactionJob(engine, BarsRepository(tmp_path / "data"))


def contamination_by_symbol(engine: Engine, event_id: int) -> dict[str, dict[int, bool]]:
    result: dict[str, dict[int, bool]] = {}
    for symbol, window in reaction_windows(engine, event_id):
        result.setdefault(symbol, {})[window.window_min] = window.contaminated
    return result


@pytest.mark.parametrize(
    ("other_ts", "other_category", "expected"),
    [
        # Sobota: uzavírka je celá před otevřením → kazí všechna okna
        (dt.datetime(2026, 10, 17, 12, 0, tzinfo=dt.UTC), "GEOPOLITICS", ALL_CONTAMINATED),
        # Neděle před otevřením
        (SUNDAY_OPEN - dt.timedelta(minutes=30), "GEOPOLITICS", ALL_CONTAMINATED),
        # V okně po otevření: jen okna, která v 22:10 ještě běží
        (
            SUNDAY_OPEN + dt.timedelta(minutes=10),
            "GEOPOLITICS",
            {1: False, 5: False, 15: True, 60: True},
        ),
        # Přesně na konci okna 15 min: [začátek, začátek + okno) ji nemá
        (
            SUNDAY_OPEN + dt.timedelta(minutes=15),
            "GEOPOLITICS",
            {1: False, 5: False, 15: False, 60: True},
        ),
        (SUNDAY_OPEN + dt.timedelta(minutes=60), "GEOPOLITICS", NO_CONTAMINATION),
        # Stejná kategorie nekontaminuje (K1) ani přes uzavírku
        (dt.datetime(2026, 10, 17, 12, 0, tzinfo=dt.UTC), "FED", NO_CONTAMINATION),
    ],
    ids=["sobota", "nedele-pred-otevrenim", "v-okne", "konec-okna", "konec-60", "stejna"],
)
def test_k1_odlozene_reakce_pres_celou_uzavirku(
    tmp_path: Path, other_ts: dt.datetime, other_category: str, expected: dict[int, bool]
) -> None:
    engine, job = make_closure_env(tmp_path, dt.date(2026, 10, 16), dt.date(2026, 10, 18))
    event_id = add_event(engine, FRIDAY_NEWS, importance=3, title="Páteční", category="FED")
    add_event(engine, other_ts, importance=2, title="Jiná zpráva", category=other_category)

    assert job.run(SUNDAY_OPEN + dt.timedelta(minutes=61)) >= 8
    assert contamination_by_symbol(engine, event_id) == {"ES": expected, "NQ": expected}
    # Parita job × hodinový K1 (ADR-0045 bod 7): přepočet nad týmiž daty nic nemění
    assert ContaminationJob(engine, tmp_path / "data").run(SUNDAY_OPEN + dt.timedelta(hours=2)) == 0


def test_k1_odlozene_reakce_v_denni_pauze(tmp_path: Path) -> None:
    """Út 21:10 UTC v denní pauze (16:00–17:00 CT): zpráva ve 21:40, ještě v pauze,
    kazí všechna okna od otevření 22:00; zpráva ve 22:30 jen okno 60 min."""
    engine, job = make_closure_env(tmp_path, dt.date(2026, 10, 20))
    news = dt.datetime(2026, 10, 20, 21, 10, tzinfo=dt.UTC)
    event_id = add_event(engine, news, importance=3, title="Pauza", category="FED")
    in_pause = add_event(
        engine, news + dt.timedelta(minutes=30), importance=2, title="V pauze", category="MACRO"
    )
    job.run(dt.datetime(2026, 10, 20, 23, 2, tzinfo=dt.UTC))
    assert contamination_by_symbol(engine, event_id)["ES"] == ALL_CONTAMINATED

    # Kategorie zprávy v pauze se změní na stejnou → zbude jen zpráva ve 22:30
    with engine.begin() as conn:
        conn.execute(
            news_events.update().where(news_events.c.id == in_pause).values(category="FED")
        )
    add_event(
        engine,
        dt.datetime(2026, 10, 20, 22, 30, tzinfo=dt.UTC),
        importance=2,
        title="Po otevření",
        category="MACRO",
    )
    assert (
        ContaminationJob(engine, tmp_path / "data").run(
            dt.datetime(2026, 10, 20, 23, 3, tzinfo=dt.UTC)
        )
        >= 2
    )
    assert contamination_by_symbol(engine, event_id)["ES"] == {
        1: False,
        5: False,
        15: False,
        60: True,
    }


def test_hodinovy_k1_doplni_pozde_zapsanou_zpravu_z_uzavirky(tmp_path: Path) -> None:
    """Pozdní příjem zprávy ze soboty nastaví K1 odložené reakce (False → True).

    Začátek oken bere hodinový K1 z uloženého `closure_open_ts` (#1574); řádek
    bez něj (starší data) z prvního baru archivu — výsledek je týž.
    """
    engine, job = make_closure_env(tmp_path, dt.date(2026, 10, 16), dt.date(2026, 10, 18))
    event_id = add_event(engine, FRIDAY_NEWS, importance=3, title="Páteční", category="FED")
    job.run(SUNDAY_OPEN + dt.timedelta(minutes=61))
    assert contamination_by_symbol(engine, event_id)["ES"] == NO_CONTAMINATION

    with engine.begin() as conn:
        conn.execute(
            news_reactions.update()
            .where(news_reactions.c.event_id == event_id, news_reactions.c.symbol == "NQ")
            .values(closure_open_ts=None)
        )
    add_event(
        engine,
        dt.datetime(2026, 10, 17, 9, 0, tzinfo=dt.UTC),
        importance=3,
        title="Sobotní geopolitika",
        category="GEOPOLITICS",
    )
    assert ContaminationJob(engine, tmp_path / "data").run(SUNDAY_OPEN + dt.timedelta(hours=2)) == 2
    assert contamination_by_symbol(engine, event_id) == {
        "ES": ALL_CONTAMINATED,
        "NQ": ALL_CONTAMINATED,
    }


# ── #1502: základ před zprávou, kontaminace měřeného úseku (a) ──────

MID_MINUTE = EVENT_TS + dt.timedelta(seconds=40)  # 14:30:40, základ = close baru 14:29


def test_kontaminace_mezi_zakladem_a_zpravou_job_i_prepocet(tmp_path: Path) -> None:
    """Event jiné kategorie mezi close základu (14:30:00) a zprávou kontaminuje (#1502 = a).

    Hodinový přepočet (`ContaminationJob`) dá totéž co job — jinak by příznak
    přepínal tam a zpátky. Event před close základu nekontaminuje.
    """
    engine, job = make_env(tmp_path)
    event_id = add_event(engine, MID_MINUTE, importance=1, title="Zpráva", category="TECH")
    add_event(
        engine, EVENT_TS + dt.timedelta(seconds=20), importance=2, title="Jiná", category="FED"
    )
    add_event(
        engine, EVENT_TS - dt.timedelta(seconds=10), importance=3, title="Dřív", category="FED"
    )

    job.run(NOW)

    assert es_contamination(engine, event_id) == {1: True, 5: True, 15: True, 60: True}
    assert ContaminationJob(engine, tmp_path / "data").run(NOW) == 0


def test_pozde_zapsany_event_pred_zpravou_nastavi_kontaminaci(tmp_path: Path) -> None:
    """Přepočet K1 bere i eventy mezi základem a zprávou, zapsané po měření (#1502 = a)."""
    engine, job = make_env(tmp_path)
    event_id = add_event(engine, MID_MINUTE, importance=1, title="Zpráva", category="TECH")
    job.run(NOW)
    assert es_contamination(engine, event_id) == {1: False, 5: False, 15: False, 60: False}

    add_event(
        engine, EVENT_TS + dt.timedelta(seconds=20), importance=2, title="Jiná", category="FED"
    )
    assert ContaminationJob(engine, tmp_path / "data").run(NOW + dt.timedelta(minutes=5)) == 2
    assert es_contamination(engine, event_id) == {1: True, 5: True, 15: True, 60: True}


def test_zprava_uprostred_minuty_ma_zaklad_pred_zpravou(tmp_path: Path) -> None:
    """ES má drift +20 bp od baru 14:30: zpráva v 14:30:40 ho má v reakci celý (#1502 = V2).

    Dřív byl základ close baru 14:30, tedy cena už po skoku, a reakce vyšla ~0 bp.
    """
    engine, job = make_env(tmp_path)
    event_id = add_event(engine, MID_MINUTE, importance=1, title="Zpráva")
    job.run(NOW)
    by_key = {(s, w.window_min): w for s, w in reaction_windows(engine, event_id)}
    assert by_key[("ES", 1)].ret_bp == pytest.approx(20.0)
    assert abs(by_key[("NQ", 1)].ret_bp) < 0.01


def test_spot_rezimu_je_close_zakladu() -> None:
    """GEX režim reakce bere spot základu, ne close baru minuty zprávy (#1502)."""
    series = [
        Bar(EVENT_TS + dt.timedelta(minutes=offset), close, close, close, close, 1.0)
        for offset, close in ((-2, 6990.0), (-1, 7000.0), (0, 7014.0), (1, 7020.0))
    ]
    assert _base_spot(series, MID_MINUTE) == 7000.0
    assert _base_spot(series, EVENT_TS) == 7000.0
    assert _base_spot(series, EVENT_TS - dt.timedelta(minutes=2)) is None


def write_bars_without(
    data_dir: Path, symbol: str, day: dt.date, skip: frozenset[dt.datetime] = frozenset()
) -> None:
    """Den plochých barů (7000) bez minut `skip` — díra v datech."""
    directory = data_dir / "derived" / symbol / "bars"
    directory.mkdir(parents=True, exist_ok=True)
    start = dt.datetime.combine(day, dt.time(0, 0), tzinfo=dt.UTC)
    rows = [
        {
            "ts_min": ts,
            "open": 7000.0,
            "high": 7001.0,
            "low": 6999.0,
            "close": 7000.0,
            "volume": 100.0,
        }
        for ts in (start + dt.timedelta(minutes=m) for m in range(24 * 60))
        if ts not in skip
    ]
    pq.write_table(pa.Table.from_pylist(rows), directory / f"{day.isoformat()}.parquet")


def gap_env(
    tmp_path: Path, *days: dt.date, skip: frozenset[dt.datetime] = frozenset()
) -> tuple[Engine, ReactionJob]:
    engine = create_engine(f"sqlite+pysqlite:///{tmp_path / 'news.sqlite'}")
    ensure_sentiment_schema(engine)
    for symbol in ("ES", "NQ"):
        for day in days:
            write_bars_without(tmp_path / "data", symbol, day, skip)
    return engine, ReactionJob(engine, BarsRepository(tmp_path / "data"))


def assert_job_and_refresh_agree(
    tmp_path: Path, engine: Engine, job: ReactionJob, event_id: int, now: dt.datetime
) -> dict[int, bool]:
    job.run(now)
    measured = es_contamination(engine, event_id)
    assert ContaminationJob(engine, tmp_path / "data").run(now) == 0
    assert es_contamination(engine, event_id) == measured
    return measured


def test_k1_zaklad_v_predchozi_utc_partici(tmp_path: Path) -> None:
    """Zpráva v 00:00:30: základ je bar 23:59 z partice předchozího dne (#1002, #1502)."""
    news = dt.datetime(2026, 7, 29, 0, 0, 30, tzinfo=dt.UTC)
    engine, job = gap_env(tmp_path, DAY, DAY + dt.timedelta(days=1))
    event_id = add_event(engine, news, importance=1, title="Zpráva", category="TECH")
    # Mezi close základu (00:00:00) a zprávou kontaminuje, před ním ne
    add_event(engine, news - dt.timedelta(seconds=20), importance=2, title="Po", category="FED")
    add_event(engine, news - dt.timedelta(seconds=40), importance=3, title="Před", category="FED")
    assert assert_job_and_refresh_agree(tmp_path, engine, job, event_id, news + NOW_AFTER) == (
        ALL_CONTAMINATED
    )


def test_k1_dira_pred_zpravou_posune_zacatek_useku(tmp_path: Path) -> None:
    """Chybí bar 14:29: základ je bar 14:28, úsek začíná v 14:29:00 (#1502 = a)."""
    engine, job = gap_env(tmp_path, DAY, skip=frozenset({EVENT_TS - dt.timedelta(minutes=1)}))
    event_id = add_event(engine, MID_MINUTE, importance=1, title="Zpráva", category="TECH")
    add_event(
        engine, EVENT_TS - dt.timedelta(seconds=30), importance=2, title="V díře", category="FED"
    )
    assert assert_job_and_refresh_agree(tmp_path, engine, job, event_id, NOW) == ALL_CONTAMINATED


def test_k1_chybejici_posledni_bar_okna_zkrati_usek(tmp_path: Path) -> None:
    """Chybí bar 14:34: okno 5 končí barem 14:33 (14:34:00), event v 14:34:20 ho nekazí."""
    engine, job = gap_env(tmp_path, DAY, skip=frozenset({EVENT_TS + dt.timedelta(minutes=4)}))
    event_id = add_event(engine, MID_MINUTE, importance=1, title="Zpráva", category="TECH")
    add_event(
        engine,
        EVENT_TS + dt.timedelta(minutes=4, seconds=20),
        importance=2,
        title="Po okně 5",
        category="FED",
    )
    assert assert_job_and_refresh_agree(tmp_path, engine, job, event_id, NOW) == {
        1: False,
        5: False,
        15: True,
        60: True,
    }


NOW_AFTER = dt.timedelta(hours=3)


# --- Chyba čtení partice není den bez barů (#1528) ---


def break_partitions(monkeypatch: pytest.MonkeyPatch, names: set[str], exc: OSError) -> None:
    """Čtení vyjmenovaných partic selže, jako když je engine právě vyměňuje."""
    monkeypatch.setattr(partition_read, "RETRY_DELAYS_S", (0.0, 0.0))
    real = pq.read_table

    def read_table(path: Any, *args: Any, **kwargs: Any) -> Any:
        if Path(path).name in names:
            raise exc
        return real(path, *args, **kwargs)

    monkeypatch.setattr(pq, "read_table", read_table)


def test_load_day_partice_zmizi_mezi_exists_a_ctenim_neni_prazdny_den(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_bars(tmp_path / "data", "ES", DAY)
    names = {f"{DAY.isoformat()}.parquet"}
    break_partitions(monkeypatch, names, FileNotFoundError(errno.ENOENT, "No such file"))
    repository = BarsRepository(tmp_path / "data")
    with pytest.raises(FileNotFoundError):
        repository.load_day("ES", DAY)
    # Chybějící partice dál znamená den bez barů
    assert repository.load_day("ES", DAY + dt.timedelta(days=1)) == []


def test_cached_bars_necachuje_selhane_cteni(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_bars(tmp_path / "data", "ES", DAY)
    names = {f"{DAY.isoformat()}.parquet"}
    break_partitions(monkeypatch, names, OSError("Page was smaller (539) than expected (545)"))
    bars = CachedBars(tmp_path / "data")
    with pytest.raises(OSError, match="Page was smaller"):
        bars.load_day("ES", DAY)
    names.clear()  # výměna souboru skončila
    assert len(bars.load_day("ES", DAY)) == 24 * 60


def test_daily_sessions_necachuje_radu_nad_selhanym_ctenim(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    engine, job = make_daily_env(tmp_path)
    names = {f"{(DAY + dt.timedelta(days=1)).isoformat()}.parquet"}
    break_partitions(monkeypatch, names, OSError(errno.ENODATA, "No data available"))
    with pytest.raises(OSError, match="No data available"):
        job.daily_sessions("ES")
    names.clear()
    fresh = ReactionJob(engine, BarsRepository(tmp_path / "data"), daily_window_days=(1, 2))
    assert job.daily_sessions("ES") == fresh.daily_sessions("ES")
