"""Vstupní bod news-engine: `python -m gexlens_news [run|status]` (SPEC kap. 10).

`run` nastartuje proces (schéma + collectory), `status` vypíše stav zdrojů a
počet nasbíraných eventů bez spouštění sběru — provozní kontrola z CLI.

Collectory se registrují až v N1 (#271, #272); dokud žádný není, proces korektně
běží naprázdno a `status` to říká nahlas, místo aby předstíral, že sbírá.
"""

import argparse
import asyncio
import contextlib
import datetime as dt
import functools
import logging
import signal
import sys
from collections.abc import Sequence

from sqlalchemy import create_engine

from gexlens_engine.instance import (
    InstanceState,
    Role,
    RoleGate,
    read_instance,
    run_viewer,
    watch_role,
    write_service_version,
)
from gexlens_engine.memwatch import MemoryWatch
from gexlens_engine.storage.sentiment import ensure_sentiment_schema, seed_news_sources
from gexlens_news.anomaly_job import AnomalyJob
from gexlens_news.bars import BarsRepository
from gexlens_news.classification_job import RuleClassificationJob
from gexlens_news.collectors import Collector
from gexlens_news.collectors.alpaca import AlpacaNewsStream
from gexlens_news.collectors.bls import BLS_RSS_URLS, CalendarLookup, bls_release_time
from gexlens_news.collectors.bluesky import BlueskyStream
from gexlens_news.collectors.finnhub import FinnhubCollector
from gexlens_news.collectors.forexfactory import ForexFactoryCollector
from gexlens_news.collectors.rss import RssCollector
from gexlens_news.config import (
    BEA_RSS_URLS,
    ECB_RSS_URLS,
    FED_RSS_URLS,
    NEWS_RSS_URLS,
    REDDIT_RSS_URLS,
    WHITEHOUSE_RSS_URLS,
    NewsSettings,
    load_news_settings,
)
from gexlens_news.contamination import ContaminationJob
from gexlens_news.crowd import (
    CnnFearGreedCollector,
    CrowdRunner,
    CrowdWriter,
    PcrCollector,
    RedditCollector,
)
from gexlens_news.drift import DriftJob
from gexlens_news.feed_watch import FeedWatch
from gexlens_news.ffhistory import FfActualRefreshJob, run_backfill
from gexlens_news.http import Fetcher, contact_user_agent, make_fetcher
from gexlens_news.llm_classifier import GeminiClient, LlmClassificationJob
from gexlens_news.model_stats_job import ModelStatsJob
from gexlens_news.ngram_job import NgramShadowJob
from gexlens_news.pipeline import DedupingWriter
from gexlens_news.prediction_job import PredictionJob
from gexlens_news.preopen_job import PreopenJob
from gexlens_news.publisher import NewsPublisher
from gexlens_news.reaction_job import ReactionJob
from gexlens_news.release_moves_job import BACKFILL_START, ReleaseMovesJob
from gexlens_news.release_preview_job import ReleasePreviewJob
from gexlens_news.retro_pass import RetroPass, store_retro_result
from gexlens_news.review_job import ReviewJob
from gexlens_news.runner import CollectorRunner
from gexlens_news.sentiment_backfill import backfill_sentiment_daily, recompute_sentindex
from gexlens_news.sentindex_job import SentIndexJob
from gexlens_news.signal_job import SignalJob
from gexlens_news.store import NewsWriter, calendar_release_time
from gexlens_news.track_record import TrackRecordJob
from gexlens_news.user_sources import (
    SETTING_BLUESKY_AUTHORS,
    SETTING_REDDIT_SUBREDDITS,
    SETTING_RSS_EXTRA,
    BlueskyAuthorResolver,
    read_list_setting,
    reddit_rss_urls,
    seed_user_source_settings,
    source_enabled_map,
)
from gexlens_news.waves_job import WavesJob

logger = logging.getLogger("gexlens.news")

#: Kadence rychlé pravidlové klasifikace (#1496): dotaz přes PK nad watermarkem
#: je levný, cíl je kategorie a importance do 2 s od příjmu zprávy
FAST_CLASSIFICATION_INTERVAL_S = 1.0
#: Pauza po chybě rychlé klasifikace (výpadek DB nesmí zahltit log)
FAST_CLASSIFICATION_RETRY_S = 30.0


def build_collectors(
    settings: NewsSettings,
    fetcher: Fetcher,
    *,
    enabled: dict[str, bool] | None = None,
    reddit_subreddits: Sequence[str] | None = None,
    extra_rss_urls: Sequence[str] = (),
    calendar: CalendarLookup | None = None,
) -> list[Collector]:
    """Sada aktivních collectorů dle konfigurace.

    Tier A (#271) nepotřebuje klíče — veřejný kalendář a Fed RSS. Zdroje
    s prázdným klíčem se nezakládají vůbec (S10): vypnutý zdroj není porucha.
    Registr `news_sources.enabled` (#578) zdroj vypne úplně — `enabled` mapa
    se čte při startu, zdroj mimo registr je implicitně zapnutý.
    `calendar` = čas releasu z kalendáře FF v DB; potřebuje ho BLS.
    """

    def on(source: str) -> bool:
        return (enabled or {}).get(source, True)

    collectors: list[Collector] = []
    if on("forexfactory"):
        collectors.append(
            ForexFactoryCollector(fetcher, interval_s=settings.forexfactory_interval_s)
        )
    if on("fed_rss"):
        collectors.append(
            RssCollector(
                "fed_rss",
                FED_RSS_URLS,
                fetcher,
                interval_s=settings.fed_rss_interval_s,
                category="FED",
                importance=3,
                symbols=["ES", "NQ"],
                # Testimony nese u části položek rok 1899 (ADR-0059 bod 5)
                verified_time=True,
            )
        )
    # Zdroje tier 1 (ADR-0059 bod 5): kategorii a importance určí klasifikace
    # podle feedu (ECB), podle řady releasu (BEA) nebo pravidla v2 nad titulkem
    # (White House)
    for source, official_urls in (
        ("ecb", ECB_RSS_URLS),
        ("whitehouse", WHITEHOUSE_RSS_URLS),
        ("bea", BEA_RSS_URLS),
    ):
        if on(source):
            collectors.append(
                RssCollector(
                    source,
                    official_urls,
                    fetcher,
                    interval_s=settings.rss_interval_s,
                    verified_time=True,
                )
            )
    if on("bls"):
        user_agent = contact_user_agent(settings.ua_contact)
        if user_agent is None:
            logger.info(
                "BLS nenakonfigurován — chybí GEXLENS_NEWS_UA_CONTACT "
                "(ADR-0059 bod 7, není to porucha)"
            )
        elif calendar is None:
            raise ValueError("BLS potřebuje kalendář FF pro čas releasu (ADR-0059 bod 5)")
        else:
            collectors.append(
                RssCollector(
                    "bls",
                    BLS_RSS_URLS,
                    fetcher,
                    interval_s=settings.rss_interval_s,
                    # Čas položky předbíhá release o 39 min — jen kalendář
                    release_time=bls_release_time(calendar),
                    # Bez kontaktu vrací BLS 403; kontakt nedostane nikdo jiný
                    headers={"User-Agent": user_agent},
                )
            )
    if on("rss_news"):
        # Tier B (#272): redundantní headline zdroje; dedup je slučuje (#273)
        collectors.append(
            RssCollector("rss_news", NEWS_RSS_URLS, fetcher, interval_s=settings.rss_interval_s)
        )
    if settings.reddit_rss_enabled and on("reddit_rss"):
        # Reddit nativně přes RSS (#578) — žádný bridge; tier testovací,
        # audit pokrytí (B) rozhodne, jestli zdroj stojí za váhu.
        # Subreddity edituje uživatel (záložka News); default wsb + stocks.
        urls = (
            reddit_rss_urls(reddit_subreddits) if reddit_subreddits is not None else REDDIT_RSS_URLS
        )
        if urls:
            collectors.append(
                RssCollector(
                    "reddit_rss",
                    urls,
                    fetcher,
                    interval_s=settings.reddit_rss_interval_s,
                    kind="social",
                    # Reddit limituje per IP a chce ~150 s klidu mezi požadavky
                    # (#941) — proto jeden subreddit za cyklus, ne všechny naráz
                    inter_fetch_delay_s=settings.reddit_rss_feed_delay_s,
                    round_robin=True,
                )
            )
    if extra_rss_urls and on("rss_user"):
        # Vlastní feedy uživatele (#578) — vlastní jméno zdroje, ať jsou
        # v auditu pokrytí vidět odděleně od agenturní redundance
        collectors.append(
            RssCollector("rss_user", extra_rss_urls, fetcher, interval_s=settings.rss_interval_s)
        )
    if settings.finnhub_api_key and on("finnhub"):
        collectors.append(
            FinnhubCollector(
                settings.finnhub_api_key, fetcher, interval_s=settings.finnhub_interval_s
            )
        )
    elif not settings.finnhub_api_key:
        logger.info("Finnhub bez klíče — zdroj se nespouští (není to porucha)")
    return collectors


async def run(settings: NewsSettings) -> None:
    """Běh podle role stroje (#1847, ADR-0063 bod 2).

    Aktivní stroj sbírá jako dřív. V prohlížení neběží collectory, klasifikace ani push
    a nic se nezapisuje do PG; role se čte na začátku každé minuty. Bez
    `data/local/instance.json` je role aktivní, takže chování je beze změny.
    """
    shutdown = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        # Windows nemá add_signal_handler pro SIGTERM — KeyboardInterrupt
        # odchytí `main`; proces se tam ukončí korektně
        with contextlib.suppress(NotImplementedError):
            loop.add_signal_handler(sig, shutdown.set)
    # Revize image pro `/instance` (#1848) v obou rolích, i v prohlížení
    write_service_version(settings.data_dir, "news-engine")
    # Neplatný soubor role při startu shodí proces viditelně, role se nehádá
    state = read_instance(settings.data_dir)
    while not shutdown.is_set():
        if state.role is Role.VIEWER:
            activated = await run_viewer(settings.data_dir, state, stop=shutdown)
            if activated is None:
                break
            state = activated
        state = await _run_active(settings, state, shutdown)
    logger.info("news-engine ukončen")


async def _run_active(
    settings: NewsSettings, state: InstanceState, shutdown: asyncio.Event
) -> InstanceState:
    """Aktivní běh: skončí po SIGTERM (`shutdown`) nebo po přechodu role do prohlížení."""
    engine = create_engine(settings.database_url, pool_pre_ping=True)
    ensure_sentiment_schema(engine)
    # Registr zdrojů (#578 A): insert-if-missing — ruční editace se nepřepisují
    seeded = seed_news_sources(engine)
    if seeded:
        logger.info("Registr zdrojů: doplněno %d výchozích řádků (#578)", seeded)
    # Uživatelské seznamy (#578): seed defaultů insert-if-missing; smazané
    # položky (vč. defaultních) se uživateli nikdy nevracejí
    seeded_lists = seed_user_source_settings(engine)
    if seeded_lists:
        logger.info("Seznamy zdrojů: doplněno %d výchozích klíčů (#578)", seeded_lists)
    # `enabled` z registru + seznamy se čtou při STARTU (výjimka: Bluesky
    # kurátoři mají hot-reload v bluesky_loop) — UI to u editace říká
    source_on = source_enabled_map(engine)
    reddit_subreddits = read_list_setting(engine, SETTING_REDDIT_SUBREDDITS)
    extra_rss = read_list_setting(engine, SETTING_RSS_EXTRA)
    # Pořadí dle SPEC 3.1: normalizer → dedup → writer
    writer = DedupingWriter(NewsWriter(engine), window_minutes=settings.dedup_window_minutes)
    writer.prime_from_db(dt.datetime.now(dt.UTC))
    fetcher = make_fetcher()
    collectors = build_collectors(
        settings,
        fetcher,
        enabled=source_on,
        reddit_subreddits=reddit_subreddits,
        extra_rss_urls=tuple(extra_rss),
        calendar=functools.partial(calendar_release_time, engine),
    )
    runner = CollectorRunner(collectors, writer.write)
    # Hlídka jednotlivých RSS feedů (#1451) — zdraví zdroje vidí jen celek
    feed_watch = FeedWatch([c for c in collectors if isinstance(c, RssCollector)])

    # Konec aktivního běhu pro všechny smyčky: SIGTERM nebo role prohlížení (#1847)
    stop = asyncio.Event()
    gate = RoleGate(settings.data_dir, state)

    classification = RuleClassificationJob(engine)
    # Gemini pass (#281): bez klíče se nespouští — pravidlová klasifikace
    # je plnohodnotný fallback, ne porucha.
    #
    # ZAKONZERVOVÁNO 17. 8. 2026 (#740 fáze 0, rozhodnutí uživatele): účet má
    # free tier, takže větev stejně naráží na denní kvótu (#738), a měřením se
    # ukázalo, že hodnotu nepřidává — v `news_weights` neprošla Wilson gate ANI
    # JEDNOU (0 z 20 řádků, průměrný hit rate 0,484 proti 0,516 u pravidel).
    # Kód ani historická data (15 747 klasifikací) se nemažou: až empirický
    # prediktor (#740) projde fází 1, bude se s čím srovnávat.
    llm: LlmClassificationJob | None = None
    if not settings.llm_enabled:
        logger.info("LLM klasifikace zakonzervována (GEXLENS_NEWS_LLM_ENABLED=false, #740)")
    elif settings.gemini_api_key:
        llm = LlmClassificationJob(
            engine,
            GeminiClient(settings.gemini_api_key, model=settings.gemini_model),
            daily_limit=settings.llm_daily_limit,
            batch_limit=settings.llm_batch_limit,
        )
    else:
        logger.info("Gemini bez klíče — LLM klasifikace se nespouští (není to porucha)")
    bars_repo = BarsRepository(settings.data_dir)
    reactions = ReactionJob(engine, bars_repo)
    # Kontaminace K1 pozdě zapsaných eventů (#1522): hodinový přepočet 7 dní
    contamination = ContaminationJob(engine, settings.data_dir)
    # Mimořádná reakce trhu na shluk zpráv (#1291, ADR-0043) → zvonek a Telegram
    anomaly = AnomalyJob(engine, bars_repo)
    # Zprávy za víkend 4 h a 15 min před otevřením Globexu (#1291 Q2, ADR-0043)
    preopen = PreopenJob(engine, bars_repo)
    # Reakce ES/NQ na ohlášené releasy a živé hypotézy (#1296, ADR-0044)
    release_moves = ReleaseMovesJob(engine, bars_repo)
    # Očekávaný pohyb 60 a 15 min před releasem (#1296, ADR-0044) → zvonek a Telegram
    release_preview = ReleasePreviewJob(engine, bars_repo)
    # Hodinové doplňování actual z FF kalendáře (#277) — widget feed ho nenese
    ff_refresh = (
        FfActualRefreshJob(engine, interval_s=settings.ff_actual_refresh_s)
        if settings.ff_actual_refresh_s > 0
        else None
    )
    model_stats = ModelStatsJob(engine)
    # Drift hlídka (#403): noční test, jestli modely ještě platí
    drift = DriftJob(engine)
    # Track record (#298): noční mechanické equity křivky (SPEC 7.3)
    track = TrackRecordJob(engine, BarsRepository(settings.data_dir))
    # Tier C crowd zdroje (#290): CNN F&G + PCR bez klíčů; Reddit jen s creds
    crowd_collectors: list[object] = [
        CnnFearGreedCollector(interval_s=settings.cnn_fg_interval_s),
        PcrCollector(
            settings.data_dir,
            [s.strip().upper() for s in settings.pcr_symbols.split(",") if s.strip()],
            interval_s=settings.pcr_interval_s,
        ),
    ]
    if settings.reddit_client_id and settings.reddit_client_secret:
        crowd_collectors.append(
            RedditCollector(
                settings.reddit_client_id,
                settings.reddit_client_secret,
                interval_s=settings.reddit_interval_s,
            )
        )
    else:
        logger.info("Reddit bez credentials — crowd zdroj se nespouští (není to porucha)")
    crowd = CrowdRunner(crowd_collectors, CrowdWriter(engine))
    review = ReviewJob(engine, symbol="ES")
    symbols = tuple(s.strip().upper() for s in settings.signal_symbols.split(",") if s.strip())
    # Vlny + stav per symbol (ADR-0026) — signály se generují proti stavu
    # SVÉHO symbolu, ne proti globální ES instanci
    waves_jobs = {symbol: WavesJob(engine, symbol=symbol) for symbol in symbols}
    # Signal engine (#294): always-on výpočet obou větví (S9)
    signal_job = SignalJob(engine, settings.data_dir, symbols=symbols)
    sent_index = SentIndexJob(engine, settings.data_dir, symbols=symbols)
    predictions = PredictionJob(engine)
    # Ngram magnitudová hlava ve STÍNU (#740 fáze 2): jen klasifikace
    # source='ngram' + lift do `news_ngram_shadow`; do skóre nic neteče.
    ngram = NgramShadowJob(engine) if settings.ngram_shadow_enabled else None
    if ngram is None:
        logger.info("Ngram shadow vypnut (GEXLENS_NEWS_NGRAM_SHADOW_ENABLED=false)")
    memory_watch = MemoryWatch.from_env("news-engine", logger)
    publisher = (
        NewsPublisher(settings.api_base, api_token=settings.api_token)
        if settings.api_base
        else None
    )
    retro = RetroPass(
        classification,
        reactions,
        sent_index,
        llm_job=llm,
        run_at=dt.time(settings.retro_pass_hour, settings.retro_pass_minute),
    )
    last_stats_day: dt.date | None = None

    async def classification_loop() -> None:
        """Rychlá pravidlová klasifikace nových zpráv à 1 s (#1496, E-6.28a).

        Karta Breaking news vybírá podle importance — v `reaction_loop` à 300 s
        by zpráva přišla až po zafixování 5min dopadu (medián 203 s od příjmu).
        Pojistka (anti-join) zůstává v `reaction_loop`.
        """
        while not stop.is_set():
            wait_s = FAST_CLASSIFICATION_INTERVAL_S
            try:
                batch = await asyncio.to_thread(classification.run_new, dt.datetime.now(dt.UTC))
                if publisher is not None and batch:
                    await publisher.publish_news(batch)
            except Exception:
                # Výpadek DB by à 1 s zahltil log — další pokus až po pauze
                logger.exception(
                    "Rychlá klasifikace selhala — další pokus za %.0f s",
                    FAST_CLASSIFICATION_RETRY_S,
                )
                wait_s = FAST_CLASSIFICATION_RETRY_S
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stop.wait(), timeout=wait_s)

    async def reaction_loop() -> None:
        """Klasifikace, dopočet reakcí a denní přepočet modelu.

        Pád kterékoli fáze nesmí zastavit collectory ani ty ostatní.
        """
        nonlocal last_stats_day
        while not stop.is_set():
            now = dt.datetime.now(dt.UTC)
            memory_watch.sample()  # #1105: RSS do logu à 10 min, tracemalloc za flagem
            # Pravidlová klasifikace první — bez kategorie a importance by
            # event do empirického modelu vůbec nevstoupil (SPEC 2.4). Nové
            # zprávy klasifikuje `classification_loop` do ~1 s; tohle je
            # pojistka pro řádky, které rychlá cesta minula (#1496)
            try:
                await asyncio.to_thread(classification.run, now)
                # Push klasifikovaných řádků (#335): engine už syrový titulek
                # pushnul hned po zápisu, tohle ho v UI doplní o kategorii
                if publisher is not None and classification.last_batch:
                    await publisher.publish_news(classification.last_batch)
            except Exception:
                logger.exception("Pravidlová klasifikace selhala — zkusí se příští cyklus")
            try:
                await asyncio.to_thread(reactions.run, now)
            except Exception:
                logger.exception(
                    "Dopočet reakcí selhal — zkusí se za %.0f s", settings.reaction_interval_s
                )
            # Po reakcích a před model stats, které příznaky čtou (#1522)
            try:
                await asyncio.to_thread(contamination.run, now)
            except Exception:
                logger.exception("Přepočet kontaminace K1 selhal — zkusí se za hodinu")
            # Reakce na shluky zpráv (#1291) po klasifikaci — významnost stojí na
            # importance; bary čte sám, na news_reactions nezávisí
            try:
                anomaly_alerts = await asyncio.to_thread(anomaly.run, now)
                if publisher is not None:
                    for alert in anomaly_alerts:
                        await publisher.publish("alerts", alert)
            except Exception:
                logger.exception("Detekce anomálií selhala — zkusí se příští cyklus")
            # Předobchodní upozornění (#1291 Q2) po klasifikaci — mimo neděli nic nečte
            try:
                preopen_alerts = await asyncio.to_thread(preopen.run, now)
                if publisher is not None:
                    for alert in preopen_alerts:
                        await publisher.publish("alerts", alert)
            except Exception:
                logger.exception("Předobchodní upozornění selhalo — zkusí se příští cyklus")
            # Reakce na ohlášené releasy (#1296) — měří až po uplynutí 60 min okna
            try:
                await asyncio.to_thread(release_moves.run, now)
            except Exception:
                logger.exception("Měření reakcí na releasy selhalo — zkusí se příští cyklus")
            # Review fronta (#293) po reakcích — auto-uzavírání čte uzavřená okna
            try:
                await asyncio.to_thread(review.run, now)
            except Exception:
                logger.exception("Review fronta selhala — zkusí se příští cyklus")
            # Predikce a jejich vyhodnocení musí být před indexem — váhy
            # z nich vstupují do skóre (SPEC 5.3)
            try:
                await asyncio.to_thread(functools.partial(predictions.run, now, symbols=symbols))
            except Exception:
                logger.exception("Vyhodnocení predikcí selhalo — zkusí se příští cyklus")
            # Index se přepočítává každý cyklus — je to živá hodnota pro panel
            try:
                points, topics = await asyncio.to_thread(sent_index.run, now)
                if publisher is not None and points:
                    # Topics jde jednou (nejsou per symbol), hodnota per symbol
                    topic_payload = [
                        {"category": t.category, "value": t.value, "active": t.active}
                        for t in topics
                        if t.active
                    ]
                    for symbol in symbols:
                        value = sent_index.last_values.get(symbol)
                        if value is None:
                            continue
                        await publisher.publish_sentiment(symbol, value, topic_payload, now)
                    upcoming = await asyncio.to_thread(sent_index.upcoming_events, now)
                    await publisher.publish_upcoming(upcoming, now)
            except Exception:
                logger.exception("Přepočet SentIndexu selhal — zkusí se příští cyklus")
            # Vlny + stav (#292) až PO indexu — čtou denní close, který index
            # právě upsertnul; změna stavu jde do WS `sentiment.state`.
            # Per symbol (ADR-0026): stavy se sbírají do mapy pro SignalJob.
            states: dict[str, str] = {}
            for symbol, waves in waves_jobs.items():
                try:
                    payload, changed = await asyncio.to_thread(waves.run, now)
                    states[symbol] = str(payload["state"])
                    if publisher is not None and changed:
                        await publisher.publish("sentiment.state", payload)
                except Exception:
                    logger.exception("Přepočet vln %s selhal — zkusí se příští cyklus", symbol)
            # Signal engine (#294) po vlnách — potřebuje potvrzené stavy.
            # Kanál `signals` běží vždy (S9); UI ho zobrazuje dle režimu.
            if states:
                try:
                    # Čerstvý okamžik až tady (#1583): cyklus trvá minuty a `now`
                    # ze začátku by signálu dalo razítko, ke kterému brána
                    # COMBINED četla kontext z pozdějších minut a zakládala
                    # signály po vlastní expiraci
                    signal_now = dt.datetime.now(dt.UTC)
                    await asyncio.to_thread(signal_job.run, signal_now, states=states)
                    if publisher is not None:
                        for created in signal_job.last_created:
                            await publisher.publish("signals", created)
                except Exception:
                    logger.exception("Signal engine selhal — zkusí se příští cyklus")
            # Ranní retro pass (#284): dožene noční fronty, ať trader ráno
            # otevírá aplikaci se zpracovanou nocí
            if retro.due(now):
                result = await asyncio.to_thread(retro.run, now)
                # Stav do `settings` — záložka Stats ho čte i po restartu UI (9.6)
                try:
                    await asyncio.to_thread(store_retro_result, engine, result)
                except Exception:
                    logger.exception("Uložení stavu retro passu selhalo")
                if publisher is not None:
                    await publisher.publish(
                        "news",
                        {"kind": "retro_pass", "message": result.describe(), "ts": now.isoformat()},
                    )
            # Model se přepočítává jednou denně (SPEC 2.4: noční job); běží po
            # reakcích, aby zahrnul i to, co se právě dopočítalo
            if last_stats_day != now.date():
                try:
                    await asyncio.to_thread(model_stats.run, now)
                    memory_watch.note("model stats")  # #1105: co po jobu zůstalo v RSS
                    # Track record po model stats — čte tytéž noční vstupy
                    try:
                        await asyncio.to_thread(track.run, now)
                        memory_watch.note("track record")
                    except Exception:
                        logger.exception("Track record selhal — zkusí se příští den")
                    # Drift hlídka (#403) po čerstvých agregátech
                    try:
                        drift_alerts = await asyncio.to_thread(drift.run, now)
                        if publisher is not None:
                            for alert in drift_alerts:
                                await publisher.publish("alerts", alert)
                    except Exception:
                        logger.exception("Drift hlídka selhala — zkusí se příští den")
                    # Noční průchod vyhodnocení predikcí celou historií (#1996 A):
                    # dožene okna, která denní cesta (posledních 21 dní) minula
                    try:
                        await asyncio.to_thread(
                            functools.partial(predictions.evaluate, now, full=True)
                        )
                        memory_watch.note("vyhodnocení predikcí")
                    except Exception:
                        logger.exception("Noční vyhodnocení predikcí selhalo — zkusí se příští den")
                    last_stats_day = now.date()
                except Exception:
                    logger.exception("Přepočet model stats selhal — zkusí se příští cyklus")
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stop.wait(), timeout=settings.reaction_interval_s)

    async def ngram_loop() -> None:
        """Stínová ngram hlava (#740 fáze 2) ve vlastní smyčce.

        Denní retrénink (nad ~100 tis. reakcí) trvá minuty — v reaction_loop
        by jednou denně zdržel celou pipeline, tady zdrží jen sám sebe.
        """
        if ngram is None:
            return
        ngram_noted_day: dt.date | None = None
        while not stop.is_set():
            try:
                ngram_now = dt.datetime.now(dt.UTC)
                await asyncio.to_thread(ngram.run, ngram_now)
                if ngram_noted_day != ngram_now.date():
                    ngram_noted_day = ngram_now.date()
                    memory_watch.note("ngram")  # #1105: denní trénink drží největší matice
            except Exception:
                logger.exception("Ngram shadow selhal — zkusí se příští cyklus")
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stop.wait(), timeout=settings.ngram_interval_s)

    async def llm_loop() -> None:
        """Gemini dávka à `llm_interval_s` — jen při neprázdné frontě (#281).

        Vlastní smyčka, ne součást reaction_loop: SPEC kap. 4 chce 60s kadenci,
        reakce jedou à 300 s. Prázdná fronta nestojí žádný request.
        """
        if llm is None:
            return
        while not stop.is_set():
            try:
                await asyncio.to_thread(llm.run, dt.datetime.now(dt.UTC))
                # Push nové verze do UI (#335) — doplní kategorii/směr k řádku
                if publisher is not None and llm.last_batch:
                    await publisher.publish_news(llm.last_batch)
            except Exception:
                logger.exception("LLM klasifikace selhala — zkusí se příští cyklus")
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stop.wait(), timeout=settings.llm_interval_s)

    async def bluesky_loop() -> None:
        """Bluesky Jetstream (#578) — veřejný firehose, filtr klientsky.

        Kurátoři jsou uživatelský seznam (settings, editace v záložce News):
        handly se resolvují na DID a seznam se za běhu obnovuje à 10 min —
        jediná uživatelská editace zdrojů, která NEčeká na restart.
        """
        if not settings.bluesky_enabled:
            logger.info("Bluesky vypnuto (GEXLENS_NEWS_BLUESKY_ENABLED=false)")
            return
        if not source_on.get("bluesky", True):
            logger.info("Bluesky vypnuto v registru zdrojů (#578) — stream se nespouští")
            return
        resolver = BlueskyAuthorResolver(fetcher)

        async def load_curated() -> frozenset[str]:
            # Env seznam (DIDs) zůstává podporovaný a přičítá se k uživatelskému
            env_authors = [
                d.strip() for d in settings.bluesky_curated_authors.split(",") if d.strip()
            ]
            stored = await asyncio.to_thread(read_list_setting, engine, SETTING_BLUESKY_AUTHORS)
            return await resolver.resolve([*env_authors, *stored])

        stream = BlueskyStream(writer, curated_authors=await load_curated())
        task = asyncio.create_task(stream.run(stop))
        last_seen = -1
        try:
            while not stop.is_set():
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(stop.wait(), timeout=600.0)
                if stop.is_set():
                    break
                try:
                    stream.set_curated(await load_curated())
                except Exception:
                    logger.exception("Bluesky: reload kurátorů selhal — zkusí se příště")
                if stream.seen != last_seen:
                    last_seen = stream.seen
                    logger.info(
                        "Bluesky: %d postů viděno, %d kurzotvorných, %d nad povodňový strop",
                        stream.seen,
                        stream.matched,
                        stream.flood_dropped,
                    )
        finally:
            await task

    async def alpaca_loop() -> None:
        """Alpaca news WS (#387) — push stream s reconnectem; bez klíčů nic."""
        if not settings.alpaca_key_id or not settings.alpaca_secret:
            logger.info("Alpaca bez klíčů — WS stream se nespouští (není to porucha)")
            return
        if not source_on.get("alpaca", True):
            logger.info("Alpaca vypnuta v registru zdrojů (#578) — stream se nespouští")
            return
        stream = AlpacaNewsStream(settings.alpaca_key_id, settings.alpaca_secret, writer)
        await stream.run(stop)

    async def ff_actual_loop() -> None:
        """Refresh actual z FF kalendáře — vlastní 60s tikot (#386).

        V reaction_loop (à 300 s) by burst po release neměl jak tikat po
        minutě; `due()` sám rozhoduje mezi hodinovou kadencí a burstem.
        """
        if ff_refresh is None:
            return
        while not stop.is_set():
            now = dt.datetime.now(dt.UTC)
            if ff_refresh.due(now):
                try:
                    await asyncio.to_thread(ff_refresh.run, now)
                except Exception:
                    logger.exception("Refresh actual selhal — zkusí se příště")
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stop.wait(), timeout=60.0)

    async def feed_watch_loop() -> None:
        """Hlídka RSS feedů (#1451) à 60 s — jen čte stav collectorů, nic nestahuje."""
        while not stop.is_set():
            try:
                feed_alerts = feed_watch.run(dt.datetime.now(dt.UTC))
                if publisher is not None:
                    for alert in feed_alerts:
                        await publisher.publish("alerts", alert)
            except Exception:
                logger.exception("Hlídka feedů selhala — zkusí se za minutu")
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stop.wait(), timeout=60.0)

    async def release_preview_loop() -> None:
        """Upozornění před releasem (#1296) — vlastní 60s tikot.

        T−15 musí odejít do minuty; v reaction_loop (à 300 s + délka cyklu) by
        chodilo až o 5 min a víc později. Mimo okno releasu je tik jeden SELECT.
        """
        while not stop.is_set():
            try:
                preview_alerts = await asyncio.to_thread(
                    release_preview.run, dt.datetime.now(dt.UTC)
                )
                if publisher is not None:
                    for alert in preview_alerts:
                        await publisher.publish("alerts", alert)
            except Exception:
                logger.exception("Upozornění před releasem selhalo — zkusí se za minutu")
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stop.wait(), timeout=60.0)

    async def crowd_loop() -> None:
        """Crowd zdroje (#290) — intervaly per zdroj drží CrowdRunner."""
        while not stop.is_set():
            try:
                await asyncio.to_thread(crowd.run_due, dt.datetime.now(dt.UTC))
            except Exception:
                logger.exception("Crowd cyklus selhal — zkusí se za minutu")
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stop.wait(), timeout=60.0)

    async def shutdown_watch() -> None:
        """SIGTERM ukončí aktivní běh; po konci běhu z jiného důvodu úloha skončí taky."""
        waiters = [asyncio.create_task(shutdown.wait()), asyncio.create_task(stop.wait())]
        try:
            await asyncio.wait(waiters, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for waiter in waiters:
                waiter.cancel()
        stop.set()

    # Skutečně založené collectory, ne klíče v konfiguraci: klíč bez collectoru
    # (BLS, BEA) tvrdil, že zdroj běží (audit #1473, oddíl 4)
    logger.info(
        "news-engine běží: %d collectorů: %s",
        len(collectors),
        ", ".join(sorted(collector.name for collector in collectors)) or "žádné",
    )
    try:
        await asyncio.gather(
            runner.run(stop=stop),
            classification_loop(),
            reaction_loop(),
            llm_loop(),
            ngram_loop(),
            crowd_loop(),
            ff_actual_loop(),
            release_preview_loop(),
            feed_watch_loop(),
            alpaca_loop(),
            bluesky_loop(),
            shutdown_watch(),
            # Role na začátku každé minuty; prohlížení zastaví všechny smyčky (#1847)
            watch_role(gate, stop),
        )
    finally:
        # Po přechodu do prohlížení proces běží dál: spojení do PG a HTTP klienti
        # aktivního běhu se zavřou, další aktivní běh si založí vlastní
        await fetcher.client.aclose()
        if publisher is not None:
            await publisher.close()
        engine.dispose()
    return gate.state


def status(settings: NewsSettings) -> int:
    """Vypíše provozní stav; návratový kód 1, když je některý zdroj degraded."""
    engine = create_engine(settings.database_url, pool_pre_ping=True)
    try:
        ensure_sentiment_schema(engine)
        total = NewsWriter(engine).count()
        db_state = "ok"
    except Exception as error:  # noqa: BLE001 — status nesmí spadnout na výjimce
        total = 0
        db_state = f"nedostupná ({type(error).__name__})"

    collectors = build_collectors(
        settings, make_fetcher(), calendar=functools.partial(calendar_release_time, engine)
    )
    runner = CollectorRunner(collectors, lambda _events: 0)
    print(f"DB: {db_state}")
    print(f"Eventů v news_events: {total}")
    configured = [name for name, on in settings.enabled_sources.items() if on]
    missing = [name for name, on in settings.enabled_sources.items() if not on]
    print(f"Zdroje s konfigurací: {', '.join(sorted(configured)) or '—'}")
    if missing:
        print(f"Nenakonfigurované (vypnuté): {', '.join(sorted(missing))}")
    print(f"Collectory: {len(collectors)} aktivních")
    degraded = 0
    for health in runner.status():
        print(f"  {health.name}: {health.state} (chyb v řadě: {health.consecutive_failures})")
        degraded += health.state == "degraded"
    return 1 if degraded else 0


def backfill_sentiment(settings: NewsSettings) -> int:
    """Denní svíčky SentIndexu z historických eventů (#375, CLI příkaz)."""
    engine = create_engine(settings.database_url, pool_pre_ping=True)
    ensure_sentiment_schema(engine)
    symbols = tuple(s.strip().upper() for s in settings.signal_symbols.split(",") if s.strip())
    stats = backfill_sentiment_daily(engine, symbols=symbols)
    print(f"Backfill sentiment_daily: {stats.describe()}")
    # Vlny se přepočtou hned — ať CLI rovnou ukáže výsledný stav (#292)
    for symbol in symbols:
        payload, _changed = WavesJob(engine, symbol=symbol).run(dt.datetime.now(dt.UTC))
        print(
            f"Stav {symbol}: {payload['state']} (unconfirmed={payload['unconfirmed']}), "
            f"close={payload['last_close']}, MA5={payload['ma5']}, MA10={payload['ma10']}"
        )
    return 0


def recompute_sentindex_cli(settings: NewsSettings, start: str | None, end: str | None) -> int:
    """Retro přepočet SentIndexu za interval dnů (#1150, CLI příkaz).

    Partice `derived/sentiment/{SYMBOL}/{den}.parquet` i svíčky `sentiment_daily`
    se přepíšou z eventů s aktuálními vahami; σ/close_z od `--from` dál znovu.
    """
    if not start:
        print("recompute-sentindex vyžaduje --from YYYY-MM-DD", file=sys.stderr)
        return 2
    first = dt.date.fromisoformat(start)
    last = dt.date.fromisoformat(end) if end else dt.datetime.now(dt.UTC).date()
    engine = create_engine(settings.database_url, pool_pre_ping=True)
    ensure_sentiment_schema(engine)
    symbols = tuple(s.strip().upper() for s in settings.signal_symbols.split(",") if s.strip())
    stats = recompute_sentindex(engine, settings.data_dir, start=first, end=last, symbols=symbols)
    print(f"Retro SentIndex {first} – {last} ({', '.join(symbols)}): {stats.describe()}")
    for symbol in symbols:
        payload, _changed = WavesJob(engine, symbol=symbol).run(dt.datetime.now(dt.UTC))
        print(
            f"Stav {symbol}: {payload['state']} (unconfirmed={payload['unconfirmed']}), "
            f"close={payload['last_close']}, MA5={payload['ma5']}, MA10={payload['ma10']}"
        )
    return 0


def backfill_ff(settings: NewsSettings, weeks: int | None) -> int:
    """Jednorázový backfill historického FF kalendáře (#277, CLI příkaz)."""
    engine = create_engine(settings.database_url, pool_pre_ping=True)
    ensure_sentiment_schema(engine)
    stats = run_backfill(engine, weeks=weeks or settings.ff_backfill_weeks)
    print(f"Backfill FF: {stats.describe()}")
    return 1 if stats.weeks_fetched == 0 else 0


def backfill_release_moves(settings: NewsSettings, start: str | None, include_live: bool) -> int:
    """Dopočet reakcí na ohlášené releasy od `--from` (#1296, CLI příkaz).

    Tatáž cesta jako živý běh (`ReleaseMovesJob.run`): přeměří shluky v rozsahu
    **před registrací hypotéz** (idempotentně), živé jen s `--include-live` —
    i pak zůstane vyhodnocený úsek hypotéz zmrazený (ADR-0044). Po opravě
    kalendáře (#1298) nebo barů (#1299, #1300) se spustí znovu.
    """
    since = (
        dt.datetime.combine(dt.date.fromisoformat(start), dt.time(), dt.UTC)
        if start
        else BACKFILL_START
    )
    engine = create_engine(settings.database_url, pool_pre_ping=True)
    ensure_sentiment_schema(engine)
    job = ReleaseMovesJob(engine, BarsRepository(settings.data_dir))
    summary = job.run(dt.datetime.now(dt.UTC), since=since, refresh=True, include_live=include_live)
    print(f"Reakce na releasy od {since.date()}: {summary.describe()}")
    return 1 if summary.failed else 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="gexlens_news", description="SentimentLens news-engine")
    parser.add_argument(
        "command",
        choices=(
            "run",
            "status",
            "backfill-ff",
            "backfill-sentiment-daily",
            "recompute-sentindex",
            "backfill-release-moves",
        ),
        nargs="?",
        default="run",
    )
    parser.add_argument(
        "--weeks",
        type=int,
        default=None,
        help="backfill-ff: kolik týdnů historie stáhnout (default z konfigurace)",
    )
    parser.add_argument(
        "--from",
        dest="start",
        default=None,
        help=(
            "recompute-sentindex: první den (YYYY-MM-DD, UTC); backfill-release-moves: "
            "od kdy (default začátek archivu barů 2024-07-28)"
        ),
    )
    parser.add_argument(
        "--to",
        dest="end",
        default=None,
        help="recompute-sentindex: poslední den (default dnešek)",
    )
    parser.add_argument(
        "--include-live",
        action="store_true",
        help=(
            "backfill-release-moves: přeměřit i živé releasy od registrace hypotéz "
            "(vyhodnocený úsek hypotéz se nepřepíše)"
        ),
    )
    args = parser.parse_args(argv)

    settings = load_news_settings()
    logging.basicConfig(
        level=settings.log_level.upper(),
        format="%(asctime)s %(name)s %(message)s",
    )
    # S10 (#362): httpx na INFO vypisuje plná URL — u zdrojů s tokenem v query
    # (Finnhub) by klíč skončil v logu kontejneru při každém fetchi
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    if args.command == "status":
        return status(settings)
    if args.command == "backfill-ff":
        return backfill_ff(settings, args.weeks)
    if args.command == "backfill-sentiment-daily":
        return backfill_sentiment(settings)
    if args.command == "recompute-sentindex":
        return recompute_sentindex_cli(settings, args.start, args.end)
    if args.command == "backfill-release-moves":
        return backfill_release_moves(settings, args.start, args.include_live)
    try:
        asyncio.run(run(settings))
    except KeyboardInterrupt:
        logger.info("Přerušeno uživatelem")
    return 0


if __name__ == "__main__":
    sys.exit(main())
