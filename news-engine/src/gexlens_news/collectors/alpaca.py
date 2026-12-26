"""Alpaca news WebSocket — real-time headlines pushem (#387).

Benzinga zprávy přes `wss://stream.data.alpaca.markets/v1beta1/news`, zdarma
i s paper účtem. Na rozdíl od ostatních zdrojů nejde o polling (`Collector`
protokol s `fetch()`), ale o trvalé spojení s pushem — proto vlastní asyncio
task s reconnectem, ne položka v `CollectorRunner`.

Chyby spojení nikdy neshodí engine (kap. 10): výpadek → exponenciální backoff
a reconnect; překryv s RSS řeší stávající dedup (`dedup_hash` titulek + čas).

Zpráva bez známého času zveřejnění se neukládá (#2093, ADR-0065): od 21. 10.
2026 posílá Alpaca místo Benzinga tiskové zprávy v dávkách a `created_at` je
čas doručení. Pravidlo je `compute.news_published.publication_time_known`;
zahozené zprávy jdou do logu souhrnně jednou za hodinu, ne řádek na zprávu.
"""

import asyncio
import contextlib
import datetime as dt
import json
import logging
import time
from collections.abc import Sequence
from typing import Any, Protocol

from gexlens_engine.compute.news_published import publication_time_known
from gexlens_engine.compute.newstext import clip_body, strip_html, unescape_entities
from gexlens_news.model import NewsEvent

logger = logging.getLogger(__name__)

ALPACA_NEWS_WS_URL = "wss://stream.data.alpaca.markets/v1beta1/news"
SOURCE_NAME = "alpaca"

# Backoff reconnectu: start 5 s, zdvojnásobování do stropu
RECONNECT_BASE_S = 5.0
RECONNECT_MAX_S = 60.0
# Ticho na pásce (#1101): po tolika sekundách bez rámce se spojení ověří pingem,
# ne pádem — noc a prázdné minuty jsou u zpráv normální stav
RECV_IDLE_S = 90.0
PING_TIMEOUT_S = 20.0
# Session, která vydržela aspoň tolik, resetuje backoff (byla zdravá, ne zacyklená)
HEALTHY_SESSION_S = 60.0
# Souhrn zahozených zpráv bez známého času zveřejnění (#2093): jednou za hodinu
DROP_SUMMARY_EVERY_S = 3600.0


class EventWriter(Protocol):
    """Zápis normalizovaných eventů (DedupingWriter.write je sync)."""

    def write(self, events: Sequence[NewsEvent]) -> int: ...


def normalize_message(payload: dict[str, Any], now: dt.datetime) -> NewsEvent | None:
    """Zpráva `{"T": "n", ...}` → NewsEvent; jiné typy (success, error) → None."""
    if payload.get("T") != "n":
        return None
    # Benzinga posílá titulek a perex HTML-kódované (`Fed&#39;s`, `S&amp;P`,
    # 22 % titulků). Dekóduje se tady u zdroje, ne až v UI: do DB, feedu
    # i na kartu patří text; klíč dedupu entity dekóduje i sám (#1500)
    headline = unescape_entities(str(payload.get("headline") or "")).strip()
    if not headline:
        return None
    created = payload.get("created_at")
    try:
        ts_event = dt.datetime.fromisoformat(str(created)) if created else now
    except ValueError:
        ts_event = now
    if ts_event.tzinfo is None:
        ts_event = ts_event.replace(tzinfo=dt.UTC)
    summary = unescape_entities(str(payload.get("summary") or "")).strip() or None
    # Plné znění (#743): Alpaca ho posílá v `content` jako HTML a dosud se
    # zahazovalo — model tak měl k dispozici jen ~50 znaků titulku. Značky se
    # odstraňují hned, do DB nepatří (a do promptu ani do rysů už vůbec).
    # Ořez na BODY_MAX_CHARS (#744): průměrný článek má ~3,5 kB a dvouletý
    # backfill by tak zabral ~177 MB; model čte stejně jen lead.
    body = clip_body(strip_html(str(payload.get("content") or ""))) or None
    symbols = [str(symbol) for symbol in payload.get("symbols") or []]
    uid = payload.get("id")
    return NewsEvent(
        ts_event=ts_event,
        ts_ingested=now,
        source=SOURCE_NAME,
        kind="headline",
        title=headline,
        summary=summary,
        body=body,
        source_uid=str(uid) if uid is not None else None,
        symbols=symbols,
        raw={"benzinga_url": payload.get("url"), "author": payload.get("author")},
    )


class AlpacaNewsStream:
    """Trvalé WS spojení: auth → subscribe news ["*"] → push eventů do writeru."""

    def __init__(
        self,
        key_id: str,
        secret: str,
        writer: EventWriter,
        *,
        url: str = ALPACA_NEWS_WS_URL,
    ) -> None:
        self._key_id = key_id
        self._secret = secret
        self._writer = writer
        self._url = url
        # Zahozené zprávy bez známého času zveřejnění od posledního souhrnu (#2093)
        self._clock = time.monotonic
        self._dropped = 0
        self._dropped_since = self._clock()

    async def run(self, stop: asyncio.Event) -> None:
        """Smyčka spojení s backoffem; končí až se stop eventem."""
        backoff = RECONNECT_BASE_S
        while not stop.is_set():
            started = time.monotonic()
            try:
                await self._session(stop)
                backoff = RECONNECT_BASE_S  # čisté odpojení → rychlý reconnect
            except Exception as exc:
                # Zdravá session (#1101): pád po hodině provozu není zacyklení,
                # backoff se nesmí držet na stropu z minulých pokusů
                if time.monotonic() - started >= HEALTHY_SESSION_S:
                    backoff = RECONNECT_BASE_S
                # repr + typ: str() je u ConnectionClosed/IncompleteReadError
                # a timeoutů prázdný a v logu zbylo „spadlo ()" (#776)
                logger.warning(
                    "Alpaca WS spadlo (%s: %r) — reconnect za %.0f s",
                    type(exc).__name__,
                    exc,
                    backoff,
                )
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(stop.wait(), timeout=backoff)
                backoff = min(RECONNECT_MAX_S, backoff * 2)

    async def _session(self, stop: asyncio.Event) -> None:
        import websockets

        async with websockets.connect(self._url, ping_interval=20) as ws:
            await ws.send(
                json.dumps({"action": "auth", "key": self._key_id, "secret": self._secret})
            )  # noqa: E501
            await ws.send(json.dumps({"action": "subscribe", "news": ["*"]}))
            logger.info("Alpaca news WS připojeno (subscribe news: *)")
            while not stop.is_set():
                raw = await self._receive(ws)
                if raw is None:
                    continue
                await self._handle(raw)

    async def _receive(self, ws: Any) -> str | bytes | None:
        """Další rámec, nebo None po tichu ověřeném pingem (#1101).

        Dřív každé ticho > 90 s shodilo session a reconnect s backoffem na
        stropu 60 s stál minutu slepoty — 24× za tři hodiny 9. 9. 2026.
        Mrtvý socket pozná pong s timeoutem (ConnectionClosed/TimeoutError
        letí ven a reconnect zůstává správnou reakcí).
        """
        try:
            return await asyncio.wait_for(ws.recv(), timeout=RECV_IDLE_S)
        except TimeoutError:
            pong = await ws.ping()
            await asyncio.wait_for(pong, timeout=PING_TIMEOUT_S)
            return None

    async def _handle(self, raw: str | bytes) -> None:
        try:
            messages = json.loads(raw)
        except json.JSONDecodeError:
            logger.warning("Alpaca WS: nečitelný rámec (%d B)", len(raw))
            return
        if not isinstance(messages, list):
            messages = [messages]
        now = dt.datetime.now(dt.UTC)
        events = []
        for message in messages:
            if isinstance(message, dict) and message.get("T") == "error":
                # Auth/subscribe chyba je fatální pro session — reconnect ji zopakuje,
                # ale musí být vidět v logu (typicky špatné klíče)
                raise RuntimeError(f"Alpaca WS error: {message.get('msg')}")
            if isinstance(message, dict):
                event = normalize_message(message, now)
                if event is None:
                    continue
                if publication_time_known(event.source, event.raw):
                    events.append(event)
                else:
                    self._dropped += 1
        if events:
            written = await asyncio.to_thread(self._writer.write, events)
            if written:
                logger.info("Alpaca WS: +%d headlines", written)
        self._log_dropped()

    def _log_dropped(self) -> None:
        """Souhrn zahozených zpráv za uplynulou hodinu (#2093); bez zahozených nic."""
        elapsed = self._clock() - self._dropped_since
        if elapsed < DROP_SUMMARY_EVERY_S:
            return
        if self._dropped:
            logger.info(
                "Alpaca WS: za %.0f min zahozeno %d zpráv bez známého času zveřejnění "
                "(odkaz mimo benzinga.com, #2093)",
                elapsed / 60,
                self._dropped,
            )
        self._dropped = 0
        self._dropped_since = self._clock()
