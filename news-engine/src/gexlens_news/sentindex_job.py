"""Výpočet a uložení SentIndexu (#283, SPEC 5.4, 5.5 a 7.1).

Ukládání podle SPEC 5.4: 1min řada do `data/derived/sentiment/` (podléhá
14denní retenci enginu, protože je to odvozená řada) a **denní OHLC do
PostgreSQL navždy** — z něj se počítají vlny (5.6) a svíčky (7.1).

News-engine je jediný zapisovatel do `derived/sentiment/`; datový engine si
tam nesahá. Sdílený adresář je tak rozdělený podle vlastnictví, ne zamykáním.
"""

import datetime as dt
import logging
from collections.abc import Sequence
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.engine import Engine

from gexlens_engine.storage.sentiment import (
    news_events,
    publication_time_known_sql,
    sentiment_daily,
)
from gexlens_news.prediction_job import event_weight, load_weight_map
from gexlens_news.sentindex import (
    ScoredEvent,
    TopicIndex,
    daily_ohlc,
    sent_index_series,
    topic_indexes,
)

logger = logging.getLogger(__name__)

SENTIMENT_SUBDIR = "sentiment"
# Jak daleko zpět se berou eventy do indexu. Delší historie nemá smysl —
# i nejpomalejší kategorie po pár dnech dohasne pod práh (SPEC 5.4).
LOOKBACK_DAYS = 7

SERIES_SCHEMA = pa.schema(
    [
        ("ts_min", pa.timestamp("us", tz="UTC")),
        ("value", pa.float64()),
    ]
)


class SentIndexJob:
    """Přepočte dnešní řadu indexu a uloží denní svíčku."""

    def __init__(
        self,
        engine: Engine,
        data_dir: Path,
        *,
        symbols: Sequence[str] = ("ES", "NQ"),
    ) -> None:
        self._engine = engine
        self._dir = data_dir / "derived" / SENTIMENT_SUBDIR
        # Index per symbol (ADR-0026, #579): tytéž eventy, váhy symbolu.
        # První symbol je primární — drží návratové hodnoty pro retro pass.
        self._symbols = list(symbols)
        # Poslední spočtená hodnota per symbol (plní run) — podklad WS pushů
        self.last_values: dict[str, float] = {}

    def load_events(self, until: dt.datetime, symbol: str = "ES") -> list[ScoredEvent]:
        """Klasifikované události v okně; bez skóre do indexu nevstupují.

        Skóre se škáluje váhou (kategorie, predictor) daného symbolu (SPEC 5.3,
        ADR-0026): kategorie, jejíž predikce historicky netrefovaly, přispívá
        do indexu míň — ale nikdy nulou (ADR-0036). Chybějící váha = 1.0.
        """
        weights = load_weight_map(self._engine, symbol)
        since = until - dt.timedelta(days=LOOKBACK_DAYS)
        stmt = select(
            news_events.c.ts_event,
            news_events.c.category,
            news_events.c.importance,
            news_events.c.sentiment_score,
            news_events.c.sentiment_source,
        ).where(
            news_events.c.ts_event >= since,
            news_events.c.ts_event <= until,
            news_events.c.sentiment_score.is_not(None),
            news_events.c.category.is_not(None),
            publication_time_known_sql(),  # neznámý čas zveřejnění (#2093)
        )
        with self._engine.connect() as conn:
            rows = conn.execute(stmt).fetchall()
        return [
            ScoredEvent(
                ts_event=_as_utc(row.ts_event),
                category=row.category,
                importance=int(row.importance or 1),
                score=float(row.sentiment_score)
                * event_weight(weights, row.category, row.sentiment_source),
            )
            for row in rows
            if row.sentiment_score
        ]

    def write_series(
        self, day: dt.date, series: Sequence[tuple[dt.datetime, float]], symbol: str = "ES"
    ) -> Path:
        """Přepíše denní partici symbolu — řada se počítá celá znovu z eventů.

        Layout `derived/sentiment/{SYMBOL}/{den}.parquet` (ADR-0026); historické
        ploché soubory zůstávají jako ES legacy, čte je API fallbackem.
        """
        target = self._dir / symbol
        target.mkdir(parents=True, exist_ok=True)
        path = target / f"{day.isoformat()}.parquet"
        table = pa.Table.from_pylist(
            [{"ts_min": moment, "value": value} for moment, value in series],
            schema=SERIES_SCHEMA,
        )
        pq.write_table(table, path)
        return path

    def store_daily(
        self, day: dt.date, series: Sequence[tuple[dt.datetime, float]], symbol: str = "ES"
    ) -> None:
        """Denní svíčka JEDNOHO symbolu — hodnoty se mezi symboly liší (ADR-0026)."""
        candle = daily_ohlc(series, day)
        if candle is None:
            return
        dialect = self._engine.dialect.name
        insert = pg_insert if dialect == "postgresql" else sqlite_insert
        now = dt.datetime.now(dt.UTC)
        values = {
            "date": day,
            "symbol": symbol,
            "open": candle.open,
            "high": candle.high,
            "low": candle.low,
            "close": candle.close,
            "update_time": now,
        }
        with self._engine.begin() as conn:
            stmt = insert(sentiment_daily).values(**values)
            conn.execute(
                stmt.on_conflict_do_update(
                    index_elements=[sentiment_daily.c.date, sentiment_daily.c.symbol],
                    set_={
                        key: values[key] for key in ("open", "high", "low", "close", "update_time")
                    },
                )
            )

    def refresh_z(self, symbol: str = "ES") -> int:
        """Škálová normalizace (#640): σ a close_z pro řádky, kde chybí + dnešek.

        σ(t) = std(close) PŘEDCHOZÍCH 100 seancí (bez dneška — kauzální i
        intradenně, dnešní průběžný close nesmí ladit vlastní měřítko);
        < 30 seancí historie → NULL. Deterministická funkce surové řady,
        takže zpětný dopočet je bezpečný a opakovatelný.
        """
        with self._engine.connect() as conn:
            rows = conn.execute(
                select(sentiment_daily.c.date, sentiment_daily.c.close, sentiment_daily.c.sigma)
                .where(sentiment_daily.c.symbol == symbol)
                .order_by(sentiment_daily.c.date)
            ).fetchall()
        if len(rows) < 31:
            return 0
        closes = [float(row.close) for row in rows]
        today = dt.datetime.now(dt.UTC).date()
        updates: list[tuple[dt.date, float, float]] = []
        for i, row in enumerate(rows):
            if row.sigma is not None and row.date != today:
                # Historie je immutabilní — jednou dopočtený řádek se už
                # nepřepočítává (ustálený stav = O(1) práce na běh, ne O(n×100))
                continue
            window = closes[max(0, i - 100) : i]  # bez aktuálního dne
            if len(window) < 30:
                continue
            mean = sum(window) / len(window)
            sigma = (sum((v - mean) ** 2 for v in window) / len(window)) ** 0.5
            if sigma <= 0:
                continue
            updates.append((row.date, sigma, closes[i] / sigma))
        if not updates:
            return 0
        with self._engine.begin() as conn:
            for day, sigma, close_z in updates:
                conn.execute(
                    sentiment_daily.update()
                    .where(sentiment_daily.c.symbol == symbol, sentiment_daily.c.date == day)
                    .values(sigma=sigma, close_z=close_z)
                )
        return len(updates)

    def run(self, now: dt.datetime) -> tuple[int, list[TopicIndex]]:
        """Přepočet dneška pro všechny symboly (ADR-0026).

        Vrací (délka řady primárního symbolu, jeho topic indexy) — kontrakt
        pro retro pass beze změny; hodnoty per symbol nechává v `last_values`.
        """
        day_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
        primary_points = 0
        primary_topics: list[TopicIndex] = []
        self.last_values = {}
        for order, symbol in enumerate(self._symbols):
            events = self.load_events(now, symbol)
            series = sent_index_series(events, day_start, now)
            if series:
                self.write_series(now.date(), series, symbol)
                self.store_daily(now.date(), series, symbol)
                self.refresh_z(symbol)
                self.last_values[symbol] = series[-1][1]
            topics = topic_indexes(events, now)
            if order == 0:
                primary_points = len(series)
                primary_topics = topics
            active = [topic for topic in topics if topic.active]
            logger.info(
                "SentIndex %s %s: %.3f (z %d eventů), aktivních topiců %d%s",
                symbol,
                now.date(),
                series[-1][1] if series else 0.0,
                len(events),
                len(active),
                f" — {', '.join(t.category for t in active[:3])}" if active else "",
            )
        return primary_points, primary_topics

    def current_value(self, now: dt.datetime, symbol: str = "ES") -> float:
        """Aktuální hodnota indexu symbolu — pro WS push bez čtení celé řady."""
        from gexlens_news.sentindex import sent_index

        return sent_index(self.load_events(now, symbol), now)

    @property
    def symbols(self) -> list[str]:
        return list(self._symbols)

    def upcoming_events(self, now: dt.datetime) -> list[dict[str, object]]:
        """Plánované eventy v nejbližších hodinách (podklad pro news.upcoming)."""
        stmt = select(
            news_events.c.id,
            news_events.c.title,
            news_events.c.ts_event,
            news_events.c.importance,
        ).where(
            news_events.c.kind == "scheduled",
            news_events.c.ts_event > now,
            news_events.c.ts_event <= now + dt.timedelta(hours=2),
        )
        with self._engine.connect() as conn:
            rows = conn.execute(stmt).fetchall()
        return [
            {
                "id": int(row.id),
                "title": row.title,
                "ts_event": _as_utc(row.ts_event),
                "importance": row.importance,
            }
            for row in rows
        ]


def _as_utc(value: dt.datetime) -> dt.datetime:
    return value if value.tzinfo else value.replace(tzinfo=dt.UTC)
