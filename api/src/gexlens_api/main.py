"""API server GEXLens (SPEC kap. 6): REST endpoints nad uloženými particemi.

Server jen čte, co engine zapsal; /status vrací poslední stav pushnutý enginem
do StatusStore. Bind na localhost řeší uvicorn konfigurace (SPEC kap. 8).
"""

import asyncio
import base64
import contextlib
import datetime as dt
import logging
import math
import threading
from collections.abc import AsyncIterator, Callable, Sequence
from dataclasses import asdict, replace
from typing import Annotated, Any, Literal

import numpy as np
import pandas as pd
from fastapi import (
    Depends,
    FastAPI,
    Header,
    HTTPException,
    Query,
    Response,
    WebSocket,
    WebSocketDisconnect,
)
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import delete, select, text
from sqlalchemy.exc import SQLAlchemyError

from gexlens_api.alerts import AlertEngine
from gexlens_api.backup import build_backup_router
from gexlens_api.briefing_routes import build_briefing_router
from gexlens_api.candles import (
    TIMEFRAMES,
    build_candles,
    build_daily_candles,
    calendar_days_needed,
)
from gexlens_api.coach_routes import build_coach_router
from gexlens_api.crud import build_router
from gexlens_api.daily_setup_routes import build_daily_setup_router
from gexlens_api.data import DataRepository, PartitionNotFoundError, session_bounds
from gexlens_api.full_backup import build_full_backup_router
from gexlens_api.heatmap import (
    ARROW_MEDIA_TYPE,
    MissingSpotSeriesError,
    apply_scale_matrix,
    frame_to_arrow_bytes,
    mode_matrices,
    normalization_denominator,
    to_arrow_bytes,
)
from gexlens_api.instance_routes import (
    MachineSettingsStore,
    RoleCache,
    ViewerReadOnlyMiddleware,
    build_instance_router,
    role_fields,
)
from gexlens_api.live import LiveHub, TooManyChannels, TooManySubscribers, parse_channels
from gexlens_api.meta_repo import MetaRepository
from gexlens_api.news_explain import ExplainOptions
from gexlens_api.ops import build_backup_status_router
from gexlens_api.option_plan_routes import PlanImages, build_option_plan_router
from gexlens_api.paper_routes import build_paper_router
from gexlens_api.push_photos import AlertPhotos
from gexlens_api.push_telegram import PushOptions, TelegramPush
from gexlens_api.scenario_routes import ImageDiskWatch, build_scenario_router
from gexlens_api.security import (
    build_token_guard,
    load_allowed_origins,
    load_api_token,
    origin_allowed,
)
from gexlens_api.sentiment_routes import build_sentiment_router
from gexlens_api.status import StatusStore
from gexlens_engine.compute.cumdelta import SOURCE_MIDPOINT
from gexlens_engine.compute.expiry_calendar import expiry_calendar
from gexlens_engine.compute.facalibration import FA_MIN_DAYS
from gexlens_engine.compute.gammacliff import build_cliff
from gexlens_engine.compute.heatmap import HeatmapMode, HeatmapScale
from gexlens_engine.compute.paper import POINT_VALUES
from gexlens_engine.compute.profile import ProfileInput, ProfileVariant, compute_profile
from gexlens_engine.compute.risk import week_start
from gexlens_engine.compute.settle import trading_session_date
from gexlens_engine.compute.setup_library import (
    configured_tickers,
    library_brakes,
    library_cells,
)
from gexlens_engine.compute.setup_summary import SimulationInput, summarize_setups
from gexlens_engine.compute.setups import (
    NET_R_GATE,
    SETUP_MECHANICS_VERSION,
    SetupParams,
    UserStage,
    params_from_dict,
    params_to_dict,
    with_stage,
)
from gexlens_engine.config import Settings, load_settings
from gexlens_engine.gammacliff import read_expiries_at
from gexlens_engine.instance import write_service_version
from gexlens_engine.storage.emrespect_store import EmRespectRepository
from gexlens_engine.storage.fa_calibration import FaAlphaRepository
from gexlens_engine.storage.gammacliff_store import gamma_cliff_table
from gexlens_engine.storage.ivrank_store import IvRankRepository
from gexlens_engine.storage.meta import ADHOC_CHANNEL
from gexlens_engine.storage.oi_archive import OIEodRepository
from gexlens_engine.storage.option_plans_store import OptionPlansRepository
from gexlens_engine.storage.paper_store import PaperRepository
from gexlens_engine.storage.scenarios_store import ScenariosRepository
from gexlens_engine.storage.sentiment import ensure_sentiment_schema
from gexlens_engine.storage.setup_params_store import SetupParamsRepository
from gexlens_engine.storage.setups_store import SetupsRepository
from gexlens_engine.storage.tendency_store import TendencyRepository
from gexlens_engine.storage.volregime_store import VolRegimeRepository
from gexlens_engine.ticker import contract_multiplier, is_futures, parse_ticker

logger = logging.getLogger(__name__)


def volume_increments(volume: pd.DataFrame) -> pd.DataFrame:
    """Přírůstky denního kumulativního volume per kontrakt a minuta (#1602).

    `volume`: řádky = kontrakty (strike, right), sloupce = minuty vzestupně,
    NaN = kontrakt v minutě objem nenese (chybějící řádek, NULL z tasty
    fallbacku). Denní kumulativ v seanci jen roste, IBKR ho ale kmitá
    (862 ↔ 863) a propadá (pauza Globexu) — reference přírůstku je proto
    PRŮBĚŽNÉ MAXIMUM seance, ne poslední hodnota: pokles i návrat k maximu
    dají 0, započte se jen objem nad maximem. NaN referenci nemění a první
    výskyt kontraktu jen založí stav (přírůstek 0). Tentýž vzorec počítá
    frontend `ensureDerived` (`frontend/src/replay/loader.ts`) — jen první
    minutu po mezeře v objemu (kontrakt bez objemu v předchozí minutě) a minuty
    po časové díře do první změny objemu (#1774) panel kreslí jako 0, Daily je
    počítá (#1632, rozhodnutí B 21. 10.). `/flow` pravidlo mezery nezná (#1785).
    """
    reference = volume.ffill(axis=1).cummax(axis=1)
    return reference.diff(axis=1).clip(lower=0.0).fillna(0.0)


def window_volumes(
    frame: pd.DataFrame, after: pd.Timestamp | None
) -> dict[tuple[float, str], float]:
    """Objem okna (`after`, konec `frame`] per kontrakt (strike, right) (#1631).

    Σ přírůstků proti průběžnému maximu (`volume_increments`, #1602) přes minuty
    okna — tentýž vzorec jako panel Opt Vol a Daily: kmitání ani propad IBKR
    v t1 nebo t2 okno nezkreslí, NULL (tasty fallback) ani chybějící řádek nejsou
    0 a kontrakt bez měření do t1 první hodnotou v okně jen založí stav. `after`
    None = okno od začátku seance, nese celý kumulativ do t2 (průběžné maximum).
    """
    contracts = _contract_frame(frame[["ts_min", "strike", "right", "volume"]])
    if contracts.empty:
        return {}
    volume = contracts.pivot(index=["strike", "right"], columns="ts_min", values="volume")
    if after is None:
        totals = volume.ffill(axis=1).cummax(axis=1).iloc[:, -1].fillna(0.0)
    else:
        increments = volume_increments(volume)
        totals = increments.loc[:, increments.columns > after].sum(axis=1)
    return {(float(strike), str(right)): float(value) for (strike, right), value in totals.items()}


def measured_bounds(
    measured: Sequence[pd.Timestamp], baseline: pd.Timestamp | None, end: pd.Timestamp
) -> tuple[pd.Timestamp | None, pd.Timestamp | None]:
    """Měřená část okna (`baseline`, `end`] (#1631, rozhodnutí B 27. 10.).

    `measured` = vzestupně minuty, ve kterých nese objem aspoň jeden kontrakt.
    Báze v minutě bez měřeného objemu (tasty fallback, díra ve sběru) se posune
    na první měřenou minutu okna: její kumulativ nese objem mezery, který se nedá
    rozdělit na před a po hranici. Vrací (báze, poslední měřená minuta okna);
    konec None = okno nemá měřenou minutu. Báze None = od začátku seance.
    """
    if baseline is not None and baseline not in set(measured):
        later = [stamp for stamp in measured if baseline < stamp <= end]
        baseline = later[0] if later else end
    within = [
        stamp for stamp in measured if stamp <= end and (baseline is None or stamp > baseline)
    ]
    return baseline, (within[-1] if within else None)


def _contract_frame(snapshots: pd.DataFrame) -> pd.DataFrame:
    """Snapshoty s jedním řádkem na (ts_min, strike, right).

    Klíč je unikátní per partice; sešití D−1 + D může minutu nést dvakrát
    (viz bars_session) — vyhrává první výskyt.
    """
    return snapshots.drop_duplicates(subset=["ts_min", "strike", "right"], keep="first")


def daily_totals(snapshots: pd.DataFrame) -> tuple[dict[str, object], object | None]:
    """Denní součty pro Daily pohled (#1206) — stejné vzorce jako frontend
    `ensureDerived` (kromě minuty po mezeře v objemu, kterou panel kreslí jako 0
    a Daily počítá, #1632): OptVol / Δ Flow = přírůstky kumulativního volume proti
    průběžnému maximu kontraktu (`volume_increments`, #1602; NULL ani
    chybějící strike nejsou 0, první výskyt kontraktu jen založí stav),
    Δ Flow vážené |delta| minuty; Evo OI = Σ OI přes striky v poslední minutě.
    Vrací (součty, poslední ts_min).

    Jediný rozdíl proti Σ minutového panelu: catch-up minuta (#518) se v Daily
    počítá — nese objem dne z doby výpadku enginu; panel ji kreslí jako 0,
    protože není minutový obchod (ES 7. 10.: 3 344 z 305 961).

    Při změně vzorce zvedni `DAILY_BUNDLE_VERSION` (tady i ve frontendu).
    """
    if snapshots.empty:
        return {}, None
    # `pivot` (bez agregace), NE `pivot_table`: na řídkých prod datech (striky
    # přibývají/mizí, NaN volume) dával pivot_table o 13 % nižší OptVol než
    # referenční smyčka po minutách (ověřeno 17. 9. 2026 nad ES 20260916).
    frame = _contract_frame(snapshots[["ts_min", "strike", "right", "volume", "delta", "oi"]])
    last_ts = frame["ts_min"].max()
    volume = frame.pivot(index=["strike", "right"], columns="ts_min", values="volume")
    delta = (
        frame.pivot(index=["strike", "right"], columns="ts_min", values="delta")
        .reindex(index=volume.index, columns=volume.columns)
        .fillna(0.0)
    )
    increments = volume_increments(volume)
    weighted = increments * delta.abs()
    rights = volume.index.get_level_values("right")
    last_rows = frame[frame["ts_min"] == last_ts]
    totals: dict[str, object] = {
        "ts_min": last_ts.isoformat(),
        "opt_vol_call": float(increments[rights == "C"].to_numpy().sum()),
        "opt_vol_put": float(increments[rights == "P"].to_numpy().sum()),
        "delta_flow_call": float(weighted[rights == "C"].to_numpy().sum()),
        "delta_flow_put": float(weighted[rights == "P"].to_numpy().sum()),
        "evo_oi_call": float(last_rows.loc[last_rows["right"] == "C", "oi"].fillna(0.0).sum()),
        "evo_oi_put": float(last_rows.loc[last_rows["right"] == "P", "oi"].fillna(0.0).sum()),
    }
    return totals, last_ts


#: Cache zredukovaných Daily balíků uzavřených seancí (#1206): den je immutable,
#: skládání z partic stojí ~2–7 s a Daily jich žádá 14 naráz — bez cache každé
#: přepnutí na Daily čte stovky souborů z bind mountu znovu
_DAILY_BUNDLE_CACHE: dict[tuple[str, str, str], dict[str, object]] = {}
_DAILY_BUNDLE_CACHE_MAX = 64

#: Verze obsahu `?resolution=daily` (#1602) — totéž číslo jako
#: `DAILY_BUNDLE_VERSION` ve `frontend/src/replay/loader.ts` (hlídá test).
#: Uzavřený den drží prohlížeč `immutable` rok podle URL, takže každá změna
#: obsahu Daily balíku (součty, `cum_delta`, řady) verzi zvedá. Dotaz s jinou
#: verzí (otevřený starý frontend, návrat jen jedné služby) dostane `no-cache`
#: a do `_DAILY_BUNDLE_CACHE` se neuloží. 2 = přírůstky proti průběžnému maximu,
#: 3 = `daily.futures_cvd`, tok seance = úroveň z konce obchodování (#1633).
DAILY_BUNDLE_VERSION = 3


def _last_state(frame: pd.DataFrame) -> pd.DataFrame:
    """Poslední stav řady pro Daily (#1206): per sloupec poslední ne-null hodnota
    (frontend bere `lastNonNull` každé linky), jako jeden řádek."""
    if frame.empty:
        return frame
    return frame.ffill().tail(1).reset_index(drop=True)


def daily_futures_cvd(flow: pd.DataFrame) -> float | None:
    """CVD podkladu dne pro Daily (#1633): součet minutových přírůstků
    `futures_cvd_delta` seance = úroveň z konce obchodování.

    Ne poslední stav seance: ten leží v pauze Globexu a restart enginu do #1603
    v ní i uprostřed obchodování nuloval kumulativ (ES od 23. 9. 19× uprostřed
    seance) — součet přírůstků restart neposune, pauza přidává nuly. Na dnech
    bez restartu se rovná poslední úrovni (ES 15. 10. −268, NQ 4 064); tisky
    z doby výpadku enginu chybí v obou. None = den bez CVD (bez tasty větve).
    """
    if flow.empty or "futures_cvd_delta" not in flow:
        return None
    measured = flow["futures_cvd_delta"].dropna()
    return float(measured.sum()) if not measured.empty else None


def _records(frame: pd.DataFrame) -> list[dict[str, object]]:
    """DataFrame → JSON-friendly records (NaN → None, timestamps → ISO)."""
    records: list[dict[str, object]] = []
    for row in frame.to_dict(orient="records"):
        clean: dict[str, object] = {}
        for key, value in row.items():
            if isinstance(value, float) and math.isnan(value):
                clean[key] = None
            elif isinstance(value, pd.Timestamp):
                clean[key] = value.isoformat()
            elif isinstance(value, np.ndarray):
                # List sloupce (gexprofile.values, ADR-0009) čte pandas jako ndarray
                clean[key] = value.tolist()
            else:
                clean[key] = value
        records.append(clean)
    return records


def _parse_enum[E](enum_cls: type[E], value: str, label: str) -> E:
    try:
        return enum_cls(value)  # type: ignore[call-arg]
    except ValueError as exc:
        valid = ", ".join(item.value for item in enum_cls)  # type: ignore[attr-defined]
        raise HTTPException(422, f"Neplatný {label}: {value!r} (platné: {valid})") from exc


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings if settings is not None else load_settings()
    repository = DataRepository(settings)
    status_store = StatusStore()

    live_hub = LiveHub()
    meta_repository = MetaRepository(settings)
    alert_engine = AlertEngine(live_hub)
    # OI archiv (PG, lazy) — ΔOI vs. předchozí den v /replay balíku
    oi_repository_ref: list[OIEodRepository] = []

    def oi_repository() -> OIEodRepository:
        if not oi_repository_ref:
            oi_repository_ref.append(OIEodRepository(meta_repository.engine()))
        return oi_repository_ref[0]

    setups_repository_ref: list[SetupsRepository] = []

    def setups_repository() -> SetupsRepository:
        if not setups_repository_ref:
            repo = SetupsRepository(meta_repository.engine())
            repo.ensure_schema()
            setups_repository_ref.append(repo)
        return setups_repository_ref[0]

    setup_params_repository_ref: list[SetupParamsRepository] = []

    def setup_params_repository() -> SetupParamsRepository:
        if not setup_params_repository_ref:
            repo = SetupParamsRepository(meta_repository.engine())
            repo.ensure_schema()
            setup_params_repository_ref.append(repo)
        return setup_params_repository_ref[0]

    tendency_repository_ref: list[TendencyRepository] = []

    def tendency_repository() -> TendencyRepository:
        if not tendency_repository_ref:
            repo = TendencyRepository(meta_repository.engine())
            repo.ensure_schema()
            tendency_repository_ref.append(repo)
        return tendency_repository_ref[0]

    # Stav stroje (#1848, ADR-0063 bod 3): role z `data/local/instance.json`, nastavení stroje
    # z `data/local/instance_settings.json`. Bez souborů je role aktivní a API jako dřív
    role_cache = RoleCache(settings.data_dir)
    machine_settings = MachineSettingsStore(
        settings.data_dir, meta_repository.settings_all, meta_repository.notify_engine
    )

    @contextlib.asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        # Jednorázová migrace adresy IBKR z PG na pozadí (start nečeká na DB); selhání
        # zopakuje první čtení nastavení nebo `/instance`
        machine_settings.start_migration()
        # Revize API v `data/local/versions/` pro toho, kdo je čte přímo (ops #1804);
        # `/instance` bere revizi API z vlastního prostředí (Rozhodnuto 2. 12., 1 A)
        await asyncio.to_thread(write_service_version, settings.data_dir, "api")
        yield

    app = FastAPI(title="GEXLens API", lifespan=lifespan)
    api_token = load_api_token()
    allowed_origins = load_allowed_origins()
    require_token = build_token_guard(api_token)
    # Jen pro čtení v roli prohlížení (#1848). Přidává se před CORS, takže CORS je vnější
    # vrstva a 409 nese jeho hlavičky jako každá jiná odpověď
    app.add_middleware(
        ViewerReadOnlyMiddleware, cache=role_cache, peer_url=machine_settings.peer_url
    )
    # V produkci je frontend same-origin (nginx proxuje /api, #542) a CORS se
    # neuplatní. Regex zůstává kvůli Vite dev serveru na jiném portu; vzdálené
    # origins se přidávají výhradně přes GEXLENS_ALLOWED_ORIGINS.
    app.add_middleware(
        CORSMiddleware,
        allow_origins=allowed_origins,
        allow_origin_regex=r"http://(localhost|127\.0\.0\.1)(:\d+)?",
        allow_methods=["*"],
        allow_headers=["*"],
    )
    # Komprese odpovědí (#247): /replay bundle 12,4 MB → ~2 MB; klíčové pro
    # LAN/budoucí vzdálené nasazení (změřeno: komprese 184 ms, dekomprese
    # v prohlížeči 20 ms nativně — přenos je úzké hrdlo, ne CPU)
    app.add_middleware(GZipMiddleware, minimum_size=1024, compresslevel=6)
    app.state.status_store = status_store
    app.state.live_hub = live_hub
    app.state.meta_repository = meta_repository
    app.state.alert_engine = alert_engine
    # Svíčky D/W (#1089): denní agregáty ~2 let partic se zahřejí na pozadí,
    # ať první otevření Briefingu nečeká na 500 souborů
    threading.Thread(
        target=repository.warm_daily_partials, name="candles-warmup", daemon=True
    ).start()
    app.include_router(build_router(meta_repository, machine_settings))
    app.include_router(build_briefing_router(meta_repository))
    # Blok „Denní setupy“ (#2057, ADR-0064 bod 1): jen čtení záznamu úlohy enginu
    app.include_router(build_daily_setup_router(meta_repository.engine))

    # Scénář dne (#1173): tabulka sdílená s enginem (vyhodnocení), snímky na disku.
    # Snímky scénářů a PNG plánů QQQ (F4b #1744) leží v data/scenarios a mají jedno
    # hlídání místa.
    def scenarios_repository() -> ScenariosRepository:
        return ScenariosRepository(meta_repository.engine())

    def option_plans_repository() -> OptionPlansRepository:
        return OptionPlansRepository(meta_repository.engine())

    def publish_alert(payload: dict[str, Any]) -> None:
        live_hub.publish("alerts", payload)

    image_disk = ImageDiskWatch([scenarios_repository, option_plans_repository], publish_alert)
    app.include_router(
        build_scenario_router(
            scenarios_repository, settings.data_dir, publish_alert, disk_watch=image_disk
        )
    )
    # Plán opce QQQ ke scénáři dne (ADR-0062, #1743): tabulku plní engine, API ji čte
    # a ukládá jen PNG plánu (F4b #1744)
    plan_images = PlanImages(
        option_plans_repository, settings.data_dir, settings.derived_dir, image_disk
    )
    app.include_router(build_option_plan_router(plan_images))
    # Push na Telegram (#1175, #1284): posluchač kanálu alerts, hlavní vypínač
    # a přepínače per druh ze serverových nastavení; bez údajů bota v .env jen loguje.
    # Fotky scénáře NQ a plánu QQQ (F4c #1745) jdou přes PNG plánu sdílené s endpointem.
    # httpx na INFO vypisuje plnou URL Bot API i s tokenem; API dnes INFO nevypisuje
    # (#1818), ale token nesmí do logu ani po změně úrovně (vzor news-engine, S10 #362)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    telegram_push = TelegramPush(
        PushOptions.from_settings(settings),
        meta_repository.settings_all,
        photos=AlertPhotos(
            scenarios_repository, plan_images, settings.data_dir, settings.derived_dir
        ),
    )
    live_hub.alert_listeners.append(telegram_push.handle)
    app_push = telegram_push

    # Paper účet (#1187 fáze 1): ordery + risk vrstva (blokuje), fily dělá engine
    def paper_repository() -> PaperRepository:
        repo = PaperRepository(meta_repository.engine())
        repo.ensure_schema()
        return repo

    def current_setup_params() -> SetupParams:
        stored = setup_params_repository().latest()
        return stored.params if stored is not None else SetupParams()

    app.include_router(
        build_paper_router(
            paper_repository,
            current_setup_params,
            lambda payload: live_hub.publish("alerts", payload),
        )
    )

    # Kouč v1 (#1187 fáze 3, #933): review obchodů deníku, týdenní report
    def coach_setups_reader(
        since: dt.datetime, until: dt.datetime, symbol: str | None
    ) -> list[dict[str, object]]:
        return setups_repository().closed_between(
            since, until, mechanics_version=SETUP_MECHANICS_VERSION, symbol=symbol
        )

    app.include_router(
        build_coach_router(
            meta_repository.journal_between,
            repository.bars_session,
            current_setup_params,
            coach_setups_reader,
        )
    )
    # SentimentLens (#285) — vlastní router, ať main.py nenaroste o dalších
    # 200 řádků; schéma se zakládá lazy při prvním dotazu
    sentiment_ready: list[bool] = []

    def sentiment_engine() -> Any:
        engine = meta_repository.engine()
        if not sentiment_ready:
            ensure_sentiment_schema(engine)
            sentiment_ready.append(True)
        return engine

    app.include_router(
        build_sentiment_router(
            sentiment_engine, settings.data_dir, ExplainOptions.from_settings(settings)
        )
    )
    # Záloha PostgreSQL (#438): parquety má uživatel na disku, DB je ve volume.
    # Dump nese celý archiv, takže jen s tokenem (#542 C3).
    app.include_router(build_backup_router(settings.database_url, require_token))
    # Úplná záloha jedním balíčkem (#1799): celá PG + data/ + konfigurace bez tajemství
    app.include_router(
        build_full_backup_router(settings.database_url, settings.data_dir, require_token)
    )
    # Stav noční zálohy restic (#1804): zapisuje ho krátkodobá služba ops
    app.include_router(build_backup_status_router(settings.data_dir))

    @app.exception_handler(PartitionNotFoundError)
    async def partition_not_found(_request: object, exc: PartitionNotFoundError) -> JSONResponse:
        # Bez cesty na disku (#542 M6) — hláška prozrazovala rozložení kontejneru
        return JSONResponse(status_code=404, content={"detail": "Denní partice neexistuje"})

    @app.get("/health")
    def health() -> dict[str, str]:
        """Liveness check pro monitoring a smoke testy."""
        return {"status": "ok"}

    @app.get("/push/status")
    def push_status() -> dict[str, object]:
        """Stav push notifikací (#1175, #1284): bot, odesláno dnes, poslední chyba,
        hlavní vypínač a přepínače per druh s popisky a efektivní hodnotou (po dědění).

        Bez tokenu i chat id; čte ho Settings → Notifikace a `scripts/lib/OpsAlert.ps1`.
        """
        return app_push.status()

    def status_snapshot() -> dict[str, object]:
        """Snímek enginu s rolí, epochou a přepínačem „IBKR na serveru“ ze souborů stroje
        (#1848, #1977): platí i bez enginu. Stavová lišta podle přepínače ukáže „IBKR: vypnuto“."""
        return {
            **status_store.snapshot(),
            **role_fields(role_cache),
            "ibkr_on_server": machine_settings.ibkr_on_server(),
        }

    def publish_status() -> None:
        live_hub.publish("status", status_snapshot())

    @app.get("/status")
    def status() -> dict[str, object]:
        """Agregovaný stav pipeline (SPEC 3.7): greeks progress, repair, lines, disk."""
        return status_snapshot()

    app.include_router(
        build_instance_router(
            settings.data_dir,
            role_cache,
            machine_settings,
            require_token=require_token,
            status_snapshot=status_store.snapshot,
            on_role_change=publish_status,
        )
    )

    @app.get("/calendar/expiry")
    def calendar_expiry(date: dt.date | None = None) -> dict[str, object]:
        """Kalendář expirací a rollu (#1189, ADR-0039): fáze kvartálního týdne,
        roll date, SOQ, VIX expirace a značky do grafu. Čistá kalendářní
        matematika — bez DB; `date` = obchodní den (default dnešní seance)."""
        day = date or trading_session_date(dt.datetime.now(dt.UTC))
        return expiry_calendar(day).as_dict()

    # Interní ingest z enginu. Chráněno sdíleným tajemstvím (#542 C5) — kdokoli
    # s přístupem na port by jinak podvrhl UI libovolné ceny, úrovně i alerty.
    # `async def` je nutné (#554 L6): sync def by FastAPI pustil ve worker
    # threadu a `LiveHub.publish` sahá na asyncio.Queue, která thread-safe není.
    @app.post("/internal/status", dependencies=[Depends(require_token)])
    async def internal_status(fields: dict[str, object]) -> dict[str, str]:
        # Engine v prohlížení posílá celý svůj stav (#1847); sloučený by v /status nechal
        # čísla posledního aktivního běhu (greeks, tasty, lines…) do restartu API (#1848)
        if fields.get("role") == "viewer":
            status_store.replace(**fields)
        else:
            status_store.update(**fields)
        # Soubory stroje (role, přepínač IBKR) se čtou ve vlákně: bind mount ~20 ms (AGENTS.md)
        snapshot = await asyncio.to_thread(status_snapshot)
        # Provozní alerty (#949 varianta B): status z enginu je jediné místo,
        # kde se o výpadku spojení a o došlém disku dozvíme. AlertEngine se
        # do #949 nikdy nevolal, takže obojí bylo neviditelné. Vyhodnocuje se
        # nad SNÍMKEM, ne nad `fields` — engine posílá jen změněné klíče.
        # Vypnutý přepínač „IBKR na serveru“ zastavil Gateway záměrně (#1977); nečitelný
        # soubor stroje (`None`) výpadek neskrývá.
        connection = snapshot.get("connection")
        alert_engine.observe_connection(
            connection if isinstance(connection, str) else None,
            ibkr_on_server=snapshot.get("ibkr_on_server") is not False,
        )
        alert_engine.observe_disk(
            snapshot.get("disk_usage_bytes"), snapshot.get("disk_limit_bytes")
        )
        live_hub.publish("status", snapshot)
        return {"status": "ok"}

    @app.post("/internal/publish", dependencies=[Depends(require_token)])
    async def internal_publish(message: dict[str, object]) -> dict[str, int]:
        channel = message.get("channel")
        data = message.get("data")
        if not isinstance(channel, str) or not isinstance(data, dict):
            raise HTTPException(422, "Očekávám {channel: str, data: object}")
        return {"delivered": live_hub.publish(channel, data)}

    @app.get("/instruments")
    def instruments() -> dict[str, list[str]]:
        return {"instruments": repository.list_symbols()}

    # Kalibrovaná FA α (#232 fáze 2) — lazy repo jako OI archiv výše
    alpha_repository_ref: list[FaAlphaRepository] = []

    def alpha_repository() -> FaAlphaRepository:
        if not alpha_repository_ref:
            repo = FaAlphaRepository(meta_repository.engine())
            repo.ensure_schema()
            alpha_repository_ref.append(repo)
        return alpha_repository_ref[0]

    @app.get("/fa/alpha")
    def fa_alpha() -> dict[str, object]:
        """Aktuální kalibrovaná α per symbol + počet validačních dnů (#232).

        Frontend z toho kreslí badge „FA α=0.34 · 5 dní". Před prvním
        kalibračním bodem je seznam prázdný — engine jede na defaultu
        z konfigurace a UI to přizná („FA α default").

        `source` = zdroj kalibrace (ADR-0057 bod 8, NULL ve stavu před #1460
        = midpoint α z netu; `volume` = ρ z objemu seance, ADR-0061). Pod tisky
        (v6, `/status.cumdelta_source` = aggressor) FA jede až od `min_days` dnů
        kalibrace zdroje `volume` (ADR-0061 bod 4) — frontend z toho ukáže
        „nekalibrováno n/5" (#1588, texty ρ #1666).
        """
        try:
            states = alpha_repository().list_all()
        except Exception:
            states = []  # DB nedostupná — UI drží tvar
        return {
            "min_days": FA_MIN_DAYS,
            "alphas": [
                {
                    "symbol": state.symbol,
                    "alpha": state.alpha,
                    "days": state.days,
                    "source": state.source or SOURCE_MIDPOINT,
                    "updated_at": state.updated_at.isoformat(),
                }
                for state in states
            ],
        }

    # Katalog CME produktů pro vyhledávání (#521): roots + lidské názvy.
    # Validaci „chain opravdu existuje" dělá engine při stavbě pohledu.
    CME_PRODUCTS: list[tuple[str, str]] = [
        ("ES", "E-mini S&P 500"),
        ("NQ", "E-mini Nasdaq-100"),
        ("RTY", "E-mini Russell 2000"),
        ("YM", "E-mini Dow"),
        ("MES", "Micro E-mini S&P 500"),
        ("MNQ", "Micro E-mini Nasdaq-100"),
        ("CL", "Crude Oil"),
        ("NG", "Natural Gas"),
        ("GC", "Gold"),
        ("SI", "Silver"),
        ("HG", "Copper"),
        ("ZB", "30Y T-Bond"),
        ("ZN", "10Y T-Note"),
        ("ZF", "5Y T-Note"),
        ("6E", "Euro FX"),
        ("6J", "Japanese Yen"),
        ("ZC", "Corn"),
        ("ZS", "Soybeans"),
        ("ZW", "Wheat"),
    ]

    # Akcie / ETF / indexy pro našeptávač (#206): opce přes tastytrade (OPRA),
    # bez IBKR lines. Cokoli mimo katalog jde zadat volně — validaci „řetěz
    # existuje" dělá engine (chain endpoint tasty).
    EQUITY_CATALOG: list[tuple[str, str]] = [
        ("SPY", "SPDR S&P 500 ETF"),
        ("QQQ", "Invesco Nasdaq-100 ETF"),
        ("IWM", "iShares Russell 2000 ETF"),
        ("DIA", "SPDR Dow Jones ETF"),
        ("SPX", "S&P 500 index (SPXW)"),
        ("NDX", "Nasdaq-100 index"),
        ("RUT", "Russell 2000 index"),
        ("VIX", "Cboe Volatility Index"),
        ("AAPL", "Apple"),
        ("MSFT", "Microsoft"),
        ("NVDA", "NVIDIA"),
        ("AMZN", "Amazon"),
        ("META", "Meta Platforms"),
        ("GOOGL", "Alphabet"),
        ("TSLA", "Tesla"),
        ("AMD", "AMD"),
        ("KO", "Coca-Cola"),
    ]

    @app.get("/search")
    def search(q: str = Query("", max_length=16)) -> dict[str, object]:
        """Našeptávač produktů pro ad-hoc pohled (#521 C; akcie/ETF/indexy #206)."""
        needle = q.strip().upper()
        matches: list[dict[str, object]] = [
            {"symbol": root, "name": name, "kind": "futures"}
            for root, name in CME_PRODUCTS
            if not needle or needle in root or needle in name.upper()
        ]
        matches += [
            {"symbol": root, "name": name, "kind": "equity"}
            for root, name in EQUITY_CATALOG
            if not needle or needle in root or needle in name.upper()
        ]
        # Volný ticker mimo katalog (#206): jakákoli akcie s opcemi u tastytrade
        if needle and all(m["symbol"] != needle for m in matches):
            try:
                ticker = parse_ticker(needle)
            except ValueError:
                ticker = None
            if ticker is not None and not ticker.pinned and not is_futures(ticker.root):
                matches.append(
                    {"symbol": ticker.root, "name": "akcie / ETF (tastytrade)", "kind": "equity"}
                )
        return {"matches": matches[:12]}

    @app.post("/adhoc/{symbol}")
    def adhoc_request(symbol: str) -> dict[str, object]:
        """Založí/prodlouží ad-hoc pohled — frontend pinguje à 1 min (#521).

        Engine požadavek vyzvedne à 30 s a bez prodloužení ho po ~3 min
        uklidí (subskripce vypadnou diffem — AC uvolnění kapacity).
        """
        # Kořen CME produktu nebo akcie/ETF/index (#206) — gramatika tickeru
        # (ADR-0041); zda řetěz existuje, řekne engine (tasty chain endpoint)
        try:
            root = parse_ticker(symbol).symbol
        except ValueError as exc:
            raise HTTPException(404, f"Neplatný ticker: {symbol!r}") from exc
        from gexlens_engine.storage.meta import adhoc_view_table, ensure_meta_schema

        engine = meta_repository.engine()
        ensure_meta_schema(engine)
        now = dt.datetime.now(dt.UTC)
        with engine.begin() as conn:
            conn.execute(delete(adhoc_view_table).where(adhoc_view_table.c.symbol == root))
            conn.execute(adhoc_view_table.insert().values(symbol=root, requested_ts=now))
            # Probuzení enginu hned (#206): NOTIFY se doručí s commitem
            if conn.dialect.name == "postgresql":
                conn.execute(
                    text("select pg_notify(:channel, :payload)"),
                    {"channel": ADHOC_CHANNEL, "payload": root},
                )
        return {"symbol": root, "requested_ts": now.isoformat()}

    @app.get("/instruments/{symbol}/expiries")
    def expiries(symbol: str) -> dict[str, Any]:
        found = repository.list_expiries(symbol)
        if not found:
            raise HTTPException(404, f"Instrument {symbol!r} nemá žádná data")
        # Trading classes per expirace (#513, SPEC 3.2) — z OI archivu (#736).
        # PG nedostupná/tabulka chybí = kalendář se obejde bez jmen sérií.
        try:
            classes = oi_repository().trading_classes_by_expiry(symbol)
        except Exception:
            classes = {}
        detail = [{"date": expiry, "trading_classes": classes.get(expiry, [])} for expiry in found]
        # Multiplikátor opčního kontraktu (#1400): frontend z něj počítá prémie
        # v $ (P/C, profil Prémie, deník); null = neznámý futures kořen, ne odhad
        return {"expiries": found, "detail": detail, "multiplier": contract_multiplier(symbol)}

    @app.get("/instruments/{symbol}/days")
    def days(symbol: str) -> dict[str, list[dict[str, str]]]:
        """Uložené dny (Daily pohled) — každý den se svou expirací (0DTE řetěz)."""
        found = repository.list_days(symbol)
        if not found:
            raise HTTPException(404, f"Instrument {symbol!r} nemá žádná data")
        return {"days": found}

    @app.get("/snapshots/{symbol}/{expiry}")
    def snapshots(
        symbol: str,
        expiry: str,
        date: dt.date,
        mode: str = "oi",
        scale: str = "linear",
        norm: str = "p99",
        raw: bool = False,
        from_ts: Annotated[dt.datetime | None, Query(alias="from")] = None,
        to_ts: Annotated[dt.datetime | None, Query(alias="to")] = None,
    ) -> Response:
        """Heatmap matice dne v Arrow IPC streamu (binárně pro výkon, SPEC kap. 6)."""
        # Osa dne = Globex seance (#512): večer D−1 patří dni D
        frame = repository.session_frame(lambda d: repository.snapshots(symbol, expiry, d), date)
        if from_ts is not None:
            frame = frame[frame["ts_min"] >= from_ts]
        if to_ts is not None:
            frame = frame[frame["ts_min"] <= to_ts]
        if frame.empty:
            raise HTTPException(404, "Zvolené okno neobsahuje žádné snapshoty")
        if raw:
            return Response(frame_to_arrow_bytes(frame), media_type=ARROW_MEDIA_TYPE)

        heatmap_mode = _parse_enum(HeatmapMode, mode, "mode")
        heatmap_scale = _parse_enum(HeatmapScale, scale, "scale")
        spot_series = _spot_series(repository, symbol, date)
        try:
            layers = mode_matrices(frame, heatmap_mode, spot_series)
        except MissingSpotSeriesError as exc:
            raise HTTPException(422, str(exc)) from exc
        layers = {
            name: apply_scale_matrix(matrix, heatmap_scale) for name, matrix in layers.items()
        }
        denominator = normalization_denominator(layers, norm)
        if denominator > 0:
            layers = {name: matrix / denominator for name, matrix in layers.items()}
        return Response(to_arrow_bytes(layers), media_type=ARROW_MEDIA_TYPE)

    @app.get("/levels/{symbol}/{expiry}")
    def levels(symbol: str, expiry: str, date: dt.date) -> dict[str, object]:
        """Časové řady flip/walls/centroid (SPEC 4.2) + dominance zdí (#1241).

        Dominance (ADR-0010) žije ve vlastní řadě `walldom`; Briefing ji potřebuje
        k poslední minutě, aby poznal slabou zeď (21. 9. 2026: call 30 300 · 18 %).
        """
        frame = repository.session_frame(lambda d: repository.levels(symbol, expiry, d), date)
        try:
            dom = repository.session_frame(lambda d: repository.walldom(symbol, expiry, d), date)
        except Exception:  # noqa: BLE001 — řada je volitelná, levels bez ní drží tvar
            dom = pd.DataFrame()
        if not frame.empty and not dom.empty and "ts_min" in dom.columns:
            keep = [c for c in ("ts_min", "call_wall_dom", "put_wall_dom") if c in dom.columns]
            frame = frame.merge(dom[keep].drop_duplicates("ts_min"), on="ts_min", how="left")
        return {"levels": _records(frame)}

    @app.get("/bars/{symbol}")
    def bars(symbol: str, date: dt.date) -> dict[str, object]:
        """1min OHLCV bary podkladu za obchodní seanci (#674, #678).

        Lehká JSON alternativa k /replay pro pohledy, které potřebují jen cenu
        (briefing: overnight rozsah + včerejší settle; referenční úrovně:
        PDH/PDL, VWAP). Osa dne = Globex seance (session_frame, #512).
        """
        return {
            "symbol": symbol,
            "date": date.isoformat(),
            "bars": _records(repository.bars_session(symbol, date)),
        }

    @app.get("/candles/{symbol}")
    def candles(
        symbol: str,
        tf: str = Query("D"),
        limit: int = Query(120, ge=1, le=600),
    ) -> dict[str, object]:
        """Svíčky vyšších timeframů složené z 1min barů (#1089, karta Trend).

        `tf` = W | D | 240 | 60 | 15. Denní svíčka = Globex seance, intradenní
        koše zarovnané na její otevření, týden z denních podle ISO týdne.
        Vrací posledních `limit` svíček vzestupně; rozdělaná má `partial: true`.
        """
        if tf not in TIMEFRAMES:
            raise HTTPException(422, f"tf musí být jedno z {', '.join(TIMEFRAMES)}")
        days = calendar_days_needed(tf, limit)
        if tf in ("D", "W"):
            rows = build_daily_candles(repository.daily_partials(symbol, days), tf, limit)
        else:
            rows = build_candles(repository.bars_recent(symbol, days), tf, limit)
        return {"symbol": symbol, "tf": tf, "candles": rows}

    @app.get("/oidelta/{symbol}/{expiry}")
    def oi_delta(symbol: str, expiry: str, movers: int = 10) -> dict[str, object]:
        """ΔOI přes noc (#674): souhrn změny OI vs. předchozí archivovaný obchodní den.

        Porovnává poslední dva archivované OBCHODNÍ dny věčného OI archivu dané
        expirace (ranní archiv ~po otevření CME nese včerejší settlement OI).
        Víkendové klíče archivu se přeskakují (#1309): pondělí proti neděli
        dávalo ΔOI = 0 a o víkendu se ukazoval rozdíl kopie pátku proti pátku.
        Změna se počítá jen na stranách, které nesou OBA archivy — obálka se
        mezi dny liší (sekundární řetěz 160 striků, aktivní ~560), strana bez
        předchozího archivu není „nové OI", ale neměřená. Součty OI jsou
        z aktuálního archivu celé. Před prvním archivem expirace vrací prázdný
        tvar — briefing sekci skryje.
        """
        empty: dict[str, object] = {"symbol": symbol, "expiry": expiry, "days": None}
        try:
            repo = oi_repository()
            today_utc = dt.datetime.now(dt.UTC).date()
            current = repo.latest_trading_day_before(
                symbol, expiry, today_utc + dt.timedelta(days=1)
            )
            if current is None:
                return empty
            previous = repo.latest_trading_day_before(symbol, expiry, current)
            latest = {(r.strike, r.right): r.oi for r in repo.values_for(symbol, expiry, current)}
            prior: dict[tuple[float, str], float] = {}
            if previous is not None:
                prior = {
                    (r.strike, r.right): r.oi for r in repo.values_for(symbol, expiry, previous)
                }
        except Exception:
            return empty  # OI archiv nedostupný — briefing drží tvar bez ΔOI
        totals = {"C": 0.0, "P": 0.0}
        deltas = {"C": 0.0, "P": 0.0}
        rows: list[dict[str, object]] = []
        for (strike, right), oi in latest.items():
            totals[right] = totals.get(right, 0.0) + oi
            before = prior.get((strike, right))
            if before is None:
                continue  # strana mimo předchozí obálku — změna neznámá
            delta = oi - before
            deltas[right] = deltas.get(right, 0.0) + delta
            rows.append({"strike": strike, "right": right, "oi": oi, "delta": delta})
        rows.sort(key=lambda row: -abs(float(row["delta"])))  # type: ignore[arg-type]
        return {
            "symbol": symbol,
            "expiry": expiry,
            "days": {
                "current": current.isoformat(),
                "previous": previous.isoformat() if previous is not None else None,
            },
            "call_total": totals.get("C", 0.0),
            "put_total": totals.get("P", 0.0),
            "call_delta": deltas.get("C", 0.0),
            "put_delta": deltas.get("P", 0.0),
            "movers": rows[: max(0, movers)],
        }

    @app.get("/setups/params")
    def setup_params_get(limit: int = 20) -> dict[str, object]:
        """Parametry setupů (#794 fáze 2, ADR-0033): platná verze + historie + defaulty.

        `defaults` = hodnoty zapsané v kódu (ADR-0004) pro srovnání s platnou
        verzí; `current` je None jen před prvním startem enginu (seed dělá on).
        `net_r_gate` = brána a Knihovna nad čistým R po nákladech mikra (#1402,
        mechanika v6) — popisky UI se ptají serveru, ne prahu mechaniky.
        """
        repo = setup_params_repository()
        history = repo.history(limit=max(1, min(limit, 200)))
        return {
            "current": history[0].as_dict() if history else None,
            "history": [row.as_dict() for row in history],
            "defaults": params_to_dict(SetupParams()),
            "mechanics_version": SETUP_MECHANICS_VERSION,
            "net_r_gate": NET_R_GATE,
        }

    class SetupParamsIn(BaseModel):
        # Důvod z mezer = prázdný důvod → 422, ne 500 ze store (#1323)
        model_config = ConfigDict(str_strip_whitespace=True)

        params: dict[str, object]
        note: str = Field(min_length=3, max_length=500)
        created_by: str = Field(default="ui", min_length=1, max_length=32)

    #: Pole stádií buněk (#1323) — mění je jen `POST /setups/stage`
    stage_fields = ("shadow_cells", "trial_cells")

    @app.post("/setups/params", status_code=201)
    def setup_params_post(body: SetupParamsIn) -> dict[str, object]:
        """Nová verze prahů šablon — append-only, s povinným důvodem (audit).

        Neznámý klíč nebo špatný typ = 422 (validace `params_from_dict`);
        chybějící klíče berou defaulty. Engine přepne do sekund (NOTIFY).
        Autonomie stupeň 1 (#794): tohle je ruční/schválený zápis, smyčka
        sama sem nezapisuje.

        Stádia buněk (`shadow_cells`, `trial_cells`, #1323) se tudy měnit
        nedají: chybějící klíč převezme platnou verzi, jiná hodnota = 422.
        Začátek zkoušky by jinak volil klient (budoucí `started_at` = zkouška
        bez stropu) a starý snímek parametrů (Settings otevřené před změnou
        stádia, report walk-forwardu) by stádia tiše vrátil.
        """
        try:
            params = params_from_dict(body.params)
        except ValueError as error:
            raise HTTPException(422, str(error)) from error
        repo = setup_params_repository()
        latest = repo.latest()
        current = latest.params if latest is not None else SetupParams()
        for name in stage_fields:
            if name in body.params and getattr(params, name) != getattr(current, name):
                raise HTTPException(
                    422,
                    f"{name}: stádia buněk se mění přes POST /setups/stage — "
                    "pošli platnou hodnotu nebo klíč vynech (načti parametry znovu)",
                )
        params = replace(params, shadow_cells=current.shadow_cells, trial_cells=current.trial_cells)
        stored = repo.save(params, note=body.note, created_by=body.created_by)
        meta_repository.notify_engine("setup_params")
        return stored.as_dict()

    class SetupStageIn(BaseModel):
        model_config = ConfigDict(str_strip_whitespace=True)

        #: Buňka `TICKER:šablona` (ticker instance, ADR-0041)
        cell: str = Field(min_length=3, max_length=64)
        stage: UserStage
        #: Jen pro zkoušku; chybí = výchozí rozpočet z parametrů
        budget_setups: int | None = Field(default=None, strict=True)
        budget_r: float | None = None
        note: str = Field(min_length=3, max_length=500)
        created_by: str = Field(default="ui", min_length=1, max_length=32)

    @app.post("/setups/stage", status_code=201)
    def setup_stage_post(body: SetupStageIn) -> dict[str, object]:
        """Změna stádia jedné buňky ticker × šablona (#1323) → nová verze parametrů.

        Úzký endpoint místo celé sady parametrů: server čte platnou verzi
        a mění jen tuto buňku (starý snímek v klientovi nic nepřepíše) a začátek
        zkoušky nastaví sám — nová i obnovená zkouška začíná teď s rozpočtem
        od nuly. 422: špatný formát buňky, neznámá šablona, rozpočet mimo meze
        nebo u jiného stádia než zkoušky, prázdný důvod. 409: stádium se
        nemění (Auto → Auto, Stín → Stín) nebo store ještě nemá verzi (seed
        dělá engine při startu). Engine přepne do sekund (NOTIFY).
        """
        if body.stage != "trial" and (body.budget_setups is not None or body.budget_r is not None):
            raise HTTPException(422, "Rozpočet patří jen ke zkoušce (stage=trial)")
        repo = setup_params_repository()
        latest = repo.latest()
        if latest is None:
            raise HTTPException(
                409, "Parametry setupů zatím nemají verzi — engine ji založí při startu"
            )
        try:
            params = with_stage(
                latest.params,
                body.cell,
                body.stage,
                now=dt.datetime.now(dt.UTC),
                budget_setups=body.budget_setups,
                budget_r=body.budget_r,
            )
        except ValueError as error:
            raise HTTPException(422, str(error)) from error
        if body.stage != "trial" and params == latest.params:
            raise HTTPException(409, f"Buňka {body.cell} už je ve stádiu {body.stage}")
        stored = repo.save(params, note=body.note, created_by=body.created_by)
        meta_repository.notify_engine("setup_params")
        return stored.as_dict()

    @app.get("/setups/summary")
    def setups_summary(
        symbols: str,
        all_versions: bool = False,
        sim_account_usd: float | None = None,
        sim_risk_pct: float | None = None,
    ) -> dict[str, object]:
        """Souhrn setupů z CELÉ historie (#1319, `compute/setup_summary.py`).

        `symbols` = čárkou oddělené symboly (jeden = obrazovka Setupy, víc =
        portfolio Stats → Výkon). Výchozí jen aktuální mechanika; `all_versions`
        přidá starší. `sim_account_usd` + `sim_risk_pct` (kalkulačka #679)
        zapnou USD simulaci mikro kontrakty. Registrováno před `/setups/{symbol}`,
        jinak by „summary" padlo do výpisu jako symbol. DB nedostupná = 503
        (souhrn se nevydává za prázdný).
        """
        wanted = sorted({item.strip() for item in symbols.split(",") if item.strip()})
        if not wanted:
            raise HTTPException(422, "symbols: zadej aspoň jeden symbol")
        simulation = (
            SimulationInput(account_usd=sim_account_usd, risk_pct=sim_risk_pct)
            if sim_account_usd is not None and sim_risk_pct is not None
            else None
        )
        now = dt.datetime.now(dt.UTC)
        session_day = trading_session_date(now)
        try:
            params = current_setup_params()
            repo = setups_repository()
            # Knihovna ukazuje buňky s nastaveným stádiem vždy, i mimo `symbols`
            # (zkouška pinovaného kontraktu mimo watchlist) — jejich řádky navíc
            extra = sorted(configured_tickers(params) - set(wanted))
            facts = repo.summary_facts([*wanted, *extra])
            # Brzdy účtu (#1323, hlavička Knihovny): napříč symboly, totéž
            # čtení a tatáž funkce jako engine — nezávisí na `symbols`
            realized_week = repo.realized_since(
                week_start(session_day), mechanics_version=SETUP_MECHANICS_VERSION
            )
        except SQLAlchemyError as error:
            logger.warning("Souhrn setupů: DB nedostupná (%s)", error)
            raise HTTPException(503, "Databáze setupů je nedostupná") from error
        summary = summarize_setups(
            [fact for fact in facts if fact.symbol not in extra],
            mechanics_version=SETUP_MECHANICS_VERSION,
            all_versions=all_versions,
            point_values=POINT_VALUES,
            fee_per_contract_usd=params.fee_per_contract_usd,
            fee_per_micro_contract_usd=params.fee_per_micro_contract_usd,
            account_usd=params.account_equity_usd,
            session_day=session_day,
            simulation=simulation,
        )
        # Knihovna (#1323): buňky ticker × šablona se stádiem a verdiktem brány
        # teď — vždy aktuální mechanika, nezávisle na `all_versions` (jako brána)
        cells = library_cells(
            facts,
            params,
            symbols=wanted,
            now=now,
            mechanics_version=SETUP_MECHANICS_VERSION,
            point_values=POINT_VALUES,
        )
        brakes = library_brakes(realized_week, params, now=now)
        return {
            "symbols": wanted,
            **asdict(summary),
            "cells": [asdict(cell) for cell in cells],
            "brakes": asdict(brakes),
        }

    @app.get("/setups/{symbol}")
    def setups_list(
        symbol: str, date: dt.date | None = None, status: str | None = None
    ) -> dict[str, object]:
        """Historie setupů (ADR-0004): posledních 200 pro tabulku + `total_count`.

        Stránka je jen pro tabulku — souhrn počítá `/setups/summary` z celé
        historie (#1319). `total_count` = všechny řádky se stejnými filtry.
        """
        try:
            repo = setups_repository()
            rows = repo.list_for(symbol, date=date, status=status)
            total: int | None = repo.count_for(symbol, date=date, status=status)
        except Exception:
            rows, total = [], None  # DB nedostupná — UI drží tvar
        return {"symbol": symbol, "setups": rows, "total_count": total}

    @app.get("/gexforward/{symbol}")
    def gex_forward(symbol: str, date: dt.date | None = None) -> dict[str, object]:
        """Forward GEX (#519): modelové Dyn pole per budoucí obchodní den.

        Bloky z partice dne (přepočet po ranním OI archivu). Prázdné `days`
        = pole se ještě nespočítalo (např. před prvním archivem dne).
        `math.isnan` u dropped_share prvního dne → None v JSON.
        """
        day = date or trading_session_date(dt.datetime.now(dt.UTC))
        try:
            frame = repository.gexforward(symbol, day)
        except PartitionNotFoundError:
            return {"symbol": symbol, "date": day.isoformat(), "days": []}
        days: list[dict[str, object]] = []
        for row in frame.to_dict("records"):
            share = row.get("dropped_share")
            days.append(
                {
                    "day": row["day"],
                    "grid_start": float(row["grid_start"]),
                    "grid_step": float(row["grid_step"]),
                    "values": [float(v) for v in row["values"]],
                    "dropped_expiries": [str(e) for e in row["dropped_expiries"]],
                    "dropped_share": float(share) if share is not None and share == share else None,
                    "iv_fallback_share": float(row["iv_fallback_share"]),
                    "computed_ts": row["computed_ts"].isoformat(),
                }
            )
        days.sort(key=lambda block: str(block["day"]))
        return {"symbol": symbol, "date": day.isoformat(), "days": days}

    @app.get("/gammacliff/{symbol}")
    def gamma_cliff(symbol: str, limit: int = 30) -> dict[str, object]:
        """Gamma útes (#576): živý podíl dnes odpadající gammy + uložená historie.

        `today` se počítá z posledních levels řádků sledovaných expirací —
        chip „dnes odpadá X %" má smysl PŘED settle, kdy tabulka řádek ještě
        nemá. Historie z `gamma_cliff` (fáze 1 jen měří, nic nezapíná).
        """
        now = dt.datetime.now(dt.UTC)
        session = trading_session_date(now)
        today: dict[str, object] | None = None
        record = build_cliff(
            session, symbol, read_expiries_at(settings.data_dir, symbol, session, now)
        )
        if record is not None:
            today = {
                "session_date": record.session_date.isoformat(),
                "cliff_share": record.cliff_share,
                "gex_before": record.gex_before,
                "gex_expiring": record.gex_expiring,
                "is_opex": record.is_opex,
            }
        rows: list[dict[str, object]] = []
        try:
            stmt = (
                select(gamma_cliff_table)
                .where(gamma_cliff_table.c.symbol == symbol)
                .order_by(gamma_cliff_table.c.session_date.desc())
                .limit(max(1, min(limit, 365)))
            )
            with meta_repository.engine().connect() as conn:
                for row in conn.execute(stmt):
                    payload = dict(row._mapping)
                    payload["session_date"] = row.session_date.isoformat()
                    payload["computed_at"] = row.computed_at.isoformat()
                    rows.append(payload)
        except Exception:
            rows = []  # tabulka ještě neexistuje (engine neběžel) — UI drží tvar
        return {"symbol": symbol, "today": today, "rows": rows}

    @app.get("/ivrank/{symbol}")
    def iv_rank(symbol: str, limit: int = 400) -> dict[str, object]:
        """IV Rank (#871): tři denní řady IV (ibkr_index/tasty/own_atm) vedle sebe.

        `latest` = poslední řádek každého zdroje. Řady se nemíchají (jiné
        konstrukce IV); rank/percentil NULL = málo vzorků (ADR-0028 — žádný
        default). Zdroj hodnoty je vždy součástí řádku.
        """
        try:
            repository = IvRankRepository(meta_repository.engine())
            latest = repository.latest(symbol)
            rows = repository.list_for(symbol, limit=max(1, min(limit, 2000)))
        except Exception:
            latest, rows = [], []  # tabulka ještě neexistuje (engine neběžel)
        return {"symbol": symbol, "latest": latest, "rows": rows}

    @app.get("/emrespect/{symbol}")
    def em_respect(symbol: str, limit: int = 365, window_days: int = 90) -> dict[str, object]:
        """Respektování pásma expected move per seance (#872, D3).

        `summary` = podíl close uvnitř pásma + četnost dotyků v okně; None
        bez dat — nikdy se nedosazuje default (zásada ADR-0028). Řádky nesou
        zdroj EM (straddle × close prémie) i podíl minut v negativní gammě
        pro měření #876.
        """
        try:
            repository = EmRespectRepository(meta_repository.engine())
            rows = repository.list_for(symbol, limit=max(1, min(limit, 1000)))
            summary = repository.summary(symbol, window_days=max(7, min(window_days, 365)))
        except Exception:
            rows, summary = [], None  # tabulka ještě neexistuje (engine neběžel)
        return {"symbol": symbol, "summary": summary, "rows": rows}

    @app.get("/volregime/{symbol}")
    def vol_regime(symbol: str, limit: int = 365) -> dict[str, object]:
        """Volatilitní režim per seance (ADR-0028, #713).

        Percentil denního rozsahu v klouzavém okně vlastní historie. Chybí-li
        vzorek (nový instrument), řádek prostě není — nikdy se nedosazuje
        `normal` jako „bezpečný default", to by byl tichý výpadek vydávaný
        za měření.
        """
        try:
            rows = VolRegimeRepository(meta_repository.engine()).list_for(
                symbol, limit=max(1, min(limit, 1000))
            )
        except Exception:
            rows = []  # tabulka ještě neexistuje (engine neběžel) — UI drží tvar
        return {"symbol": symbol, "rows": rows}

    @app.get("/tendency/{symbol}")
    def tendency_series(symbol: str, date: dt.date | None = None) -> dict[str, object]:
        """Minutová řada indikátoru tendence (#350) — rozpad hlasů v každém bodě."""
        day = date or dt.datetime.now(dt.UTC).date()
        try:
            rows = tendency_repository().series_for(symbol, day)
        except Exception:
            rows = []  # DB nedostupná — UI drží tvar
        for row in rows:
            ts_min = row.get("ts_min")
            if isinstance(ts_min, dt.datetime):
                row["ts_min"] = ts_min.isoformat()
        return {"symbol": symbol, "date": day.isoformat(), "tendency": rows}

    @app.patch("/setups/{symbol}/{setup_id}/review")
    def setups_review(symbol: str, setup_id: int, payload: dict[str, object]) -> dict[str, str]:
        """Ruční hodnocení setupu (jediná povolená mutace; predikce je neměnná)."""
        rating = payload.get("rating")
        note = payload.get("note")
        if rating is not None and rating not in (1, -1):
            raise HTTPException(422, "rating musí být 1, -1 nebo null")
        if note is not None and not isinstance(note, str):
            raise HTTPException(422, "note musí být text")
        if not setups_repository().review(
            setup_id, rating if isinstance(rating, int) else None, note
        ):
            raise HTTPException(404, f"Setup {setup_id} neexistuje")
        return {"status": "ok"}

    @app.get("/profile/{symbol}/aggregate")
    def profile_aggregate(symbol: str, date: dt.date) -> dict[str, object]:
        """Souhrnný strike profil přes všechny expirace dne (Σ pohled v UI).

        Z poslední zapsané minuty každé expirace se sečtou OI/volume (a jejich
        delta-vážené komponenty) per strike a strana — celkové zdi bez ohledu
        na to, ve kterém řetězu pozice sedí.
        """
        totals: dict[tuple[float, str], dict[str, float]] = {}
        expiries_used: list[str] = []
        for expiry in repository.list_expiries(symbol):
            try:
                frame = repository.session_frame(
                    lambda d: repository.snapshots(symbol, expiry, d),  # noqa: B023
                    date,
                )
            except PartitionNotFoundError:
                continue
            if frame.empty:
                continue
            last = frame[frame["ts_min"] == frame["ts_min"].max()]
            expiries_used.append(expiry)
            for row in last.itertuples():
                key = (float(row.strike), str(row.right))
                bucket = totals.setdefault(
                    key, {"volume": 0.0, "oi": 0.0, "vol_component": 0.0, "oi_component": 0.0}
                )
                delta = abs(float(row.delta)) if row.delta == row.delta else 0.0
                volume = float(row.volume) if row.volume == row.volume else 0.0
                oi = float(row.oi) if row.oi == row.oi else 0.0
                bucket["volume"] += volume
                bucket["oi"] += oi
                bucket["vol_component"] += volume * delta
                bucket["oi_component"] += oi * delta
        strikes = sorted({strike for strike, _ in totals})
        rows = []
        for strike in strikes:
            call = totals.get((strike, "C"), {})
            put = totals.get((strike, "P"), {})
            rows.append(
                {
                    "strike": strike,
                    "callVolComponent": call.get("vol_component", 0.0),
                    "callOiComponent": call.get("oi_component", 0.0),
                    "putVolComponent": put.get("vol_component", 0.0),
                    "putOiComponent": put.get("oi_component", 0.0),
                    "callVolume": call.get("volume", 0.0),
                    "putVolume": put.get("volume", 0.0),
                    "callOi": call.get("oi", 0.0),
                    "putOi": put.get("oi", 0.0),
                }
            )
        return {"symbol": symbol, "date": date.isoformat(), "expiries": expiries_used, "rows": rows}

    @app.get("/profile/{symbol}/{expiry}")
    def profile(
        symbol: str,
        expiry: str,
        date: dt.date,
        ts: dt.datetime | None = None,
        from_ts: Annotated[dt.datetime | None, Query(alias="from")] = None,
        to_ts: Annotated[dt.datetime | None, Query(alias="to")] = None,
        variant: str = "combined",
        oi_weight: float = 1.0,
        spot: float | None = None,
    ) -> dict[str, object]:
        """Strike profil k okamžiku ts, nebo za okno [from, to] (SPEC 4.6, #483).

        Volume ve snapshotech je kumulativní denní (SPEC 4.3) — objem okna je
        Σ přírůstků proti průběžnému maximu kontraktu přes minuty okna
        (`window_volumes`, #1631), ne rozdíl dvou snímků. OI v okenním módu
        zůstává statické k `to` (`oi_static: true`) — otevřené pozice nejsou tok.
        """
        window = from_ts is not None or to_ts is not None
        if window and (ts is not None or from_ts is None or to_ts is None):
            raise HTTPException(422, "Okenní mód vyžaduje from i to a vylučuje ts")
        if not window and ts is None:
            raise HTTPException(422, "Chybí ts= (point-in-time), nebo from=&to= (okno)")
        if window and from_ts is not None and to_ts is not None and from_ts > to_ts:
            raise HTTPException(422, "from musí být ≤ to")
        profile_variant = _parse_enum(ProfileVariant, variant, "variant")
        frame = repository.session_frame(lambda d: repository.snapshots(symbol, expiry, d), date)
        # Konec okna (t2 v budoucnosti se clampne na poslední snapshot)
        reference = ts if ts is not None else to_ts
        assert reference is not None  # guardy výše: buď ts, nebo from+to
        eligible = frame[frame["ts_min"] <= reference]
        if eligible.empty:
            raise HTTPException(404, f"Před {reference.isoformat()} není žádný snapshot")
        minute = eligible["ts_min"].max()
        rows = eligible[eligible["ts_min"] == minute].dropna(subset=["delta"])

        # Začátek okna: minuta from; nic před from = okno „od začátku seance".
        # Objem okna per kontrakt z přírůstků (#1631)
        window_volume: dict[tuple[float, str], float] = {}
        baseline_minute: pd.Timestamp | None = None
        measured_end: pd.Timestamp | None = None
        if window:
            if not frame[frame["ts_min"] <= from_ts].empty:
                # Minuta from, ne poslední snapshot ≤ from: minuta bez řádku (díra
                # ve sběru, #1646) se tak posune stejně jako minuta s NULL (B)
                baseline_minute = pd.Timestamp(from_ts).floor("min")
            # Hranice v minutě bez měřeného objemu (B): okno jen přes měřenou část
            measured = sorted(eligible.loc[eligible["volume"].notna(), "ts_min"].unique())
            baseline_minute, measured_end = measured_bounds(measured, baseline_minute, minute)
            if measured_end is not None:
                window_volume = window_volumes(
                    eligible[eligible["ts_min"] <= measured_end], baseline_minute
                )

        if spot is None:
            spot = _spot_at(repository, symbol, date, reference)
        if spot is None:
            raise HTTPException(
                422, "Chybí spot: dodej ?spot= nebo ulož bary podkladu (derived/bars)"
            )

        def row_volume(row: Any) -> float:
            if window:
                return window_volume.get((float(row.strike), str(row.right)), 0.0)
            return 0.0 if math.isnan(row.volume) else float(row.volume)

        inputs = [
            ProfileInput(
                strike=float(row.strike),
                right=str(row.right),
                volume=row_volume(row),
                oi=float(row.oi) if not math.isnan(row.oi) else 0.0,
                delta=float(row.delta),
            )
            for row in rows.itertuples()
        ]
        result = compute_profile(inputs, profile_variant, spot, oi_weight=oi_weight)
        payload: dict[str, object] = {
            "ts": minute.isoformat(),
            "spot": spot,
            "variant": profile_variant.value,
            "profile": [vars(item) for item in result],
        }
        if window:
            payload["from_ts"] = baseline_minute.isoformat() if baseline_minute is not None else None  # noqa: E501 # fmt: skip
            # Konec měřené části okna (#1631 = B); okno bez měřeného objemu má
            # `volume_measured: false` a objem 0 nečíst jako klid
            payload["to_ts"] = (measured_end if measured_end is not None else minute).isoformat()
            payload["volume_measured"] = measured_end is not None
            payload["oi_static"] = True
            # Stale buňky k t2 — diff stale buňky lže nulou (posudek #483)
            payload["stale_count"] = int((rows["stale_age"] > 0).sum())
            # P/C souhrn okna (#486): premium v BODECH (Σ vol_okna × mid k t2) —
            # multiplikátor instrumentu API nezná, aplikuje ho klient (#185).
            # Aproximace (nález 18): neváží ceny v okamžicích obchodů, ale mid
            # posledního snapshotu okna. Mid jen z živých bid>0 ∧ ask>0.
            totals = {"C": {"volume": 0.0, "premium": 0.0}, "P": {"volume": 0.0, "premium": 0.0}}
            for row in rows.itertuples():
                side = totals.get(str(row.right))
                if side is None:
                    continue
                vol = row_volume(row)
                side["volume"] += vol
                bid = float(row.bid)
                ask = float(row.ask)
                if not math.isnan(bid) and not math.isnan(ask) and bid > 0 and ask > 0:
                    side["premium"] += vol * (bid + ask) / 2
            call, put = totals["C"], totals["P"]
            payload["window_summary"] = {
                "call_volume": call["volume"],
                "put_volume": put["volume"],
                "call_premium_points": call["premium"],
                "put_premium_points": put["premium"],
                "ratio_volume": put["volume"] / call["volume"] if call["volume"] > 0 else None,
                "ratio_premium": put["premium"] / call["premium"] if call["premium"] > 0 else None,
            }
        return payload

    @app.get("/chain/{symbol}/{expiry}")
    def chain(symbol: str, expiry: str, date: dt.date) -> dict[str, object]:
        """Greeks & OI tabulka (#202): per-strike řetěz z poslední minuty snapshotů.

        Řádek na strike se stranami C/P (bid/ask/last/vol/IV/Δ/Γ/Θ/V/OI + stale)
        a ΔOI vs. poslední archivovaný obchodní den (věčný OI archiv, R4; víkend
        se přeskakuje — #1309).
        """
        frame = repository.session_frame(lambda d: repository.snapshots(symbol, expiry, d), date)
        minute = frame["ts_min"].max()
        rows = frame[frame["ts_min"] == minute]

        oi_prev: dict[tuple[float, str], float] = {}
        try:
            repo = oi_repository()
            previous = repo.latest_trading_day_before(symbol, expiry, date)
            if previous is not None:
                oi_prev = {
                    (record.strike, record.right): record.oi
                    for record in repo.values_for(symbol, expiry, previous)
                }
        except Exception:
            oi_prev = {}  # OI archiv nedostupný — tabulka drží tvar bez ΔOI

        def clean(value: object) -> float | None:
            number = float(value)  # type: ignore[arg-type]
            return None if math.isnan(number) else number

        by_strike: dict[float, dict[str, object]] = {}
        for row in rows.itertuples():
            strike = float(row.strike)
            side = {
                "bid": clean(row.bid),
                "ask": clean(row.ask),
                "last": clean(row.last),
                "volume": clean(row.volume) or 0.0,
                "iv": clean(row.iv),
                "delta": clean(row.delta),
                "gamma": clean(row.gamma),
                "theta": clean(row.theta),
                "vega": clean(row.vega),
                "oi": clean(row.oi) or 0.0,
                "stale": bool(row.stale_age > 0),
            }
            prev = oi_prev.get((strike, str(row.right)))
            side["oi_change"] = None if prev is None else (side["oi"] or 0.0) - prev
            entry = by_strike.setdefault(strike, {"strike": strike})
            entry["call" if row.right == "C" else "put"] = side

        # Striky z OI archivu mimo snapshoty (#849): široký OI z tasty (#828)
        # pokrývá i křídla, kam IBKR obálka nedosáhne — bez nich čte P/C i
        # profil jen useknutý řetěz a put strana vychází podhodnocená.
        # Minutová data (kotace, greeks, volume) tyhle řádky NEMAJÍ a mít
        # nemůžou: denní OI opravdu známe, minutový vývoj ne. `archive_only`
        # to říká nahlas, ať je UI odliší místo aby vypadaly jako měřené.
        try:
            for record in oi_repository().values_for(symbol, expiry, date):
                entry = by_strike.setdefault(float(record.strike), {"strike": float(record.strike)})
                key = "call" if record.right == "C" else "put"
                if key in entry:
                    continue  # snapshot má přednost — nese i kotace a greeks
                prev = oi_prev.get((record.strike, record.right))
                entry[key] = {
                    "bid": None,
                    "ask": None,
                    "last": None,
                    "volume": None,
                    "iv": None,
                    "delta": None,
                    "gamma": None,
                    "theta": None,
                    "vega": None,
                    "oi": record.oi,
                    "stale": False,
                    "oi_change": None if prev is None else record.oi - prev,
                    "archive_only": True,
                }
        except Exception:
            pass  # archiv nedostupný — tabulka drží tvar jen ze snapshotů

        return {
            "ts": minute.isoformat(),
            "symbol": symbol,
            "expiry": expiry,
            "rows": [by_strike[strike] for strike in sorted(by_strike)],
        }

    @app.get("/flow/{symbol}")
    def flow(
        symbol: str,
        date: dt.date,
        from_ts: Annotated[dt.datetime | None, Query(alias="from")] = None,
        to_ts: Annotated[dt.datetime | None, Query(alias="to")] = None,
    ) -> dict[str, object]:
        """Řady Vol (podklad), OptVol (opce) a CumΔ pro spodní panely (SPEC kap. 6).

        S from=&to= (#483) navíc okenní souhrn: CumΔ_okno = CumΔ(t2) − CumΔ(t1)
        (kotva na open seance se rozdílem odečte), Vol podkladu a OptVol jako
        součty přes minuty okna (t1, t2]. Minuta bez tisků v (t1, t2] dá
        CumΔ_okno null — rozdíl přes mezeru je neúplný (ADR-0057 bod 4, #1588).
        OptVol okna nepočítá catch-up minuty (#518, ADR-0024, #1631) — nesou objem
        výpadku enginu, ne minutový obchod, stejně jako panel Opt Vol.
        """
        flow_frame = repository.session_frame(lambda d: repository.flow(symbol, d), date)
        flow_records = _records(flow_frame)
        window = from_ts is not None or to_ts is not None
        opt_vol, counted = _opt_vol_series(repository, symbol, date, with_counted=window)
        vol = _underlying_vol_series(repository, symbol, date)
        payload: dict[str, object] = {"flow": flow_records, "opt_vol": opt_vol, "vol": vol}
        if window:
            if from_ts is None or to_ts is None or from_ts > to_ts:
                raise HTTPException(422, "Okenní mód vyžaduje from ≤ to")

            def cum_at(limit: dt.datetime) -> float:
                # Poslední měřená úroveň ≤ limit: po mezeře CumΔ pokračuje od ní
                # (ADR-0057 bod 3), NULL není 0
                measured = flow_frame.loc[flow_frame["ts_min"] <= limit, "cum_delta"].dropna()
                if measured.empty:
                    return 0.0  # před prvním měřením = od začátku seance
                return float(measured.iloc[-1])

            stamps = flow_frame["ts_min"]
            in_window = flow_frame[(stamps > from_ts) & (stamps <= to_ts)]
            window_gap = bool(in_window["cum_delta"].isna().any())

            def series_sum(
                records: list[dict[str, object]],
                key: str,
                lo: dt.datetime | None,
                hi: dt.datetime,
            ) -> float:
                total = 0.0
                for record in records:
                    ts_min = record.get("ts_min")
                    if not isinstance(ts_min, str):
                        continue
                    stamp = dt.datetime.fromisoformat(ts_min)
                    if (lo is None or lo < stamp) and stamp <= hi:
                        value = record.get(key)
                        if isinstance(value, (int, float)):
                            total += float(value)
                return total

            # OptVol okna jen přes měřenou část (#1631 = B): řada nese jen minuty
            # s objemem, hranice v mezeře se posune na nejbližší měřenou minutu
            measured = [pd.Timestamp(str(record["ts_min"])) for record in opt_vol]
            first = measured[0] if measured else None
            # Báze = minuta from: from uvnitř minuty ji nevynechá
            base = pd.Timestamp(from_ts).floor("min") if first is not None and first <= from_ts else None  # noqa: E501 # fmt: skip
            opt_base, opt_end = measured_bounds(measured, base, pd.Timestamp(to_ts))
            opt_vol_window = (
                series_sum(counted, "opt_vol", opt_base, opt_end) if opt_end is not None else 0.0
            )
            payload["window"] = {
                "from_ts": from_ts.isoformat(),
                "to_ts": to_ts.isoformat(),
                "cum_delta": None if window_gap else cum_at(to_ts) - cum_at(from_ts),
                "vol": series_sum(vol, "vol", from_ts, to_ts),
                "opt_vol": opt_vol_window,
                "opt_vol_from_ts": opt_base.isoformat() if opt_base is not None else None,
                "opt_vol_to_ts": opt_end.isoformat() if opt_end is not None else None,
            }
        return payload

    @app.get("/replay/{symbol}/{expiry}/{date}")
    def replay(
        symbol: str,
        expiry: str,
        date: dt.date,
        if_none_match: Annotated[str | None, Header(alias="If-None-Match")] = None,
        resolution: Literal["full", "daily"] = "full",
        v: int | None = None,
    ) -> Response:
        """Kompletní denní balík pro playback (SPEC kap. 6).

        `resolution=daily` (#1206): Daily pohled potřebuje z každého dne jen
        stav poslední minuty (matice, profil, úrovně) a denní součty panelů —
        balík nese snapshoty jen poslední minuty, řady zredukované na poslední
        stav a pole `daily` (součty + denní OHLC). Stovky kB místo 20–40 MB.

        Snapshot matice jde surová (base64 Arrow) — klient přepíná módy/škály
        lokálně bez dalších requestů (latence < 100 ms, SPEC kap. 8).

        HTTP cache (#514): uzavřená seance (konec seance < teď) je immutable —
        prohlížeč historické dny drží a nestahuje 12MB balík znovu. Živý den
        dostává ETag z poslední minuty snapshotů → 304 při shodě. Daily balík
        je immutable jen s `v` = `DAILY_BUNDLE_VERSION` (#1602).
        """
        # Osa obchodního dne = Globex seance (#512, ADR-0023 bod 3): každá
        # řada se sešívá z partice D−1 (večer) + D; gexfield/gexfieldfa drží
        # jen poslední stav pole, sešití nemá smysl — čtou se beze změny.
        session = repository.session_frame
        snapshots_frame = session(lambda d: repository.snapshots(symbol, expiry, d), date)
        _, session_end = session_bounds(date)
        immutable = dt.datetime.now(dt.UTC) >= session_end
        if resolution == "daily" and v != DAILY_BUNDLE_VERSION:
            immutable = False  # cizí verze obsahu se nesmí zapéct do cache prohlížeče
        cache_key = (symbol, expiry, date.isoformat())
        if immutable:
            cache_headers = {"Cache-Control": "public, max-age=31536000, immutable"}
            if resolution == "daily" and cache_key in _DAILY_BUNDLE_CACHE:
                return JSONResponse(_DAILY_BUNDLE_CACHE[cache_key], headers=cache_headers)
        else:
            last_ts = (
                snapshots_frame["ts_min"].max().isoformat() if not snapshots_frame.empty else "0"
            )
            etag = (
                f'W/"{symbol}-{expiry}-{date.isoformat()}-{len(snapshots_frame)}-{last_ts}'
                f'-{resolution}-v{DAILY_BUNDLE_VERSION}"'
            )
            if if_none_match == etag:
                return Response(status_code=304, headers={"ETag": etag})
            cache_headers = {"Cache-Control": "no-cache", "ETag": etag}
        daily: dict[str, object] | None = None
        daily_last_ts: object | None = None
        if resolution == "daily":
            daily, daily_last_ts = daily_totals(snapshots_frame)
            if daily_last_ts is not None:
                snapshots_frame = snapshots_frame[
                    snapshots_frame["ts_min"] == daily_last_ts
                ].reset_index(drop=True)
        bundle: dict[str, object] = {
            "symbol": symbol,
            "expiry": expiry,
            "date": date.isoformat(),
            "snapshots_arrow_base64": base64.b64encode(
                frame_to_arrow_bytes(snapshots_frame)
            ).decode("ascii"),
        }
        readers: list[tuple[str, Callable[[], pd.DataFrame]]] = [
            ("levels", lambda: session(lambda d: repository.levels(symbol, expiry, d), date)),
            ("levels2", lambda: session(lambda d: repository.levels2(symbol, expiry, d), date)),
            ("walldom", lambda: session(lambda d: repository.walldom(symbol, expiry, d), date)),
            # Obálka striků (#1940) — UI podle ní značí zeď a flip u okraje
            (
                "levelsband",
                lambda: session(lambda d: repository.levelsband(symbol, expiry, d), date),
            ),
            # OI zdi (#851) — vlastní řada, kreslí se odlišeně od gamma zdí
            ("oiwalls", lambda: session(lambda d: repository.oiwalls(symbol, expiry, d), date)),
            ("levelsfa", lambda: session(lambda d: repository.levelsfa(symbol, expiry, d), date)),
            ("ladder", lambda: session(lambda d: repository.ladder(symbol, expiry, d), date)),
            (
                "oimissing",
                lambda: session(lambda d: repository.oi_missing(symbol, expiry, d), date),
            ),
            # OI doplněné z tasty Summary (#664) — frontend jím značí původ hodnoty
            (
                "oifilled",
                lambda: session(lambda d: repository.oi_filled(symbol, expiry, d), date),
            ),
            # Catch-up minuty (#518, ADR-0024): první sweep po startu uprostřed dne
            ("catchup", lambda: session(lambda d: repository.catch_up(symbol, expiry, d), date)),
            (
                "gexprofile",
                lambda: session(lambda d: repository.gexprofile(symbol, expiry, d), date),
            ),
            ("gexfield", lambda: repository.gexfield(symbol, expiry, date)),
            # Flow-adjusted zdroj (#232): OI odhad + FA varianta Dyn GEX vrstev
            ("oiest", lambda: session(lambda d: repository.oiest(symbol, expiry, d), date)),
            (
                "gexprofilefa",
                lambda: session(
                    lambda d: repository.gexprofile(symbol, expiry, d, subdir="gexprofilefa"),
                    date,
                ),
            ),
            (
                "gexfieldfa",
                lambda: repository.gexfield(symbol, expiry, date, subdir="gexfieldfa"),
            ),
            ("flow", lambda: session(lambda d: repository.flow(symbol, d), date)),
            ("bars", lambda: repository.bars_session(symbol, date)),
            # Podíl objemu mimo tisk (#1007): profil Vol+OI Δ dělí sloupec na
            # outright (tisky) a strukturovaný objem
            ("printvol", lambda: session(lambda d: repository.printvol(symbol, expiry, d), date)),
        ]
        for key, reader in readers:
            try:
                frame = reader()
            except PartitionNotFoundError:
                bundle[key] = []  # část dne může chybět (např. bez flow) — balík drží tvar
                continue
            if daily is not None and key not in ("gexfield", "gexfieldfa"):
                if key == "bars":
                    # Denní OHLC + Σ objemu z celé seance; do matice jen bar
                    # poslední měřené minuty, jinak by osa dne měla 1380 sloupců
                    if not frame.empty:
                        daily["bar"] = {
                            "open": float(frame["open"].iloc[0]),
                            "high": float(frame["high"].max()),
                            "low": float(frame["low"].min()),
                            "close": float(frame["close"].iloc[-1]),
                        }
                        daily["vol"] = float(frame["volume"].fillna(0.0).sum())
                    frame = (
                        frame[frame["ts_min"] == daily_last_ts]
                        if daily_last_ts is not None
                        else frame.iloc[0:0]
                    )
                elif key == "flow":
                    if not frame.empty:
                        # Minuta bez tisků je NULL (ADR-0057 bod 3): CumΔ dne je
                        # poslední měřená úroveň, mezera se jen spočítá — NaN by
                        # JSON shodil na 500 uložené v cache až do restartu (#1588)
                        cum = frame["cum_delta"]
                        measured = cum.dropna()
                        daily["cum_delta"] = (
                            float(measured.iloc[-1]) if not measured.empty else None
                        )
                        daily["cum_delta_gap_minutes"] = int(cum.isna().sum())
                        daily["futures_cvd"] = daily_futures_cvd(frame)
                    frame = _last_state(frame)
                else:
                    frame = _last_state(frame)
            bundle[key] = _records(frame)
        if daily is not None:
            daily.setdefault("bar", None)
            daily.setdefault("vol", 0.0)
            daily.setdefault("cum_delta", None)
            daily.setdefault("cum_delta_gap_minutes", 0)
            daily.setdefault("futures_cvd", None)
            bundle["daily"] = daily
            if immutable:
                if len(_DAILY_BUNDLE_CACHE) >= _DAILY_BUNDLE_CACHE_MAX:
                    _DAILY_BUNDLE_CACHE.pop(next(iter(_DAILY_BUNDLE_CACHE)))
                _DAILY_BUNDLE_CACHE[cache_key] = bundle
        # ΔOI vs. předchozí den: poslední archivovaný OBCHODNÍ den téže expirace
        # před `date` (víkendový klíč archivu je kopie pátku nebo pondělí, #1309)
        bundle["oi_prev"] = []
        try:
            repo = oi_repository()
            previous = repo.latest_trading_day_before(symbol, expiry, date)
            if previous is not None:
                bundle["oi_prev"] = [
                    {"strike": record.strike, "right": record.right, "oi": record.oi}
                    for record in repo.values_for(symbol, expiry, previous)
                ]
                bundle["oi_prev_date"] = previous.isoformat()
        except Exception:
            # OI archiv nedostupný (např. čerstvá DB) — balík drží tvar bez ΔOI
            bundle["oi_prev"] = []

        # Denní OI dneška vč. striků mimo snapshoty (#849): široký archiv
        # z tasty (#828) pokrývá i křídla, kam IBKR obálka nedosáhne. Posílá
        # se jako samostatné pole, NE jako řádky do minutové matice — ty by
        # pro každou minutu nesly NaN kotace a nafoukly balík (dnes 33–35 MB).
        bundle["oi_today"] = []
        try:
            bundle["oi_today"] = [
                {"strike": record.strike, "right": record.right, "oi": record.oi}
                for record in oi_repository().values_for(symbol, expiry, date)
            ]
        except Exception:
            bundle["oi_today"] = []
        return JSONResponse(bundle, headers=cache_headers)

    @app.get("/gexplane/{symbol}/{expiry}")
    def gexplane(
        symbol: str, expiry: str, greek: str, date: dt.date | None = None
    ) -> dict[str, object]:
        """Charm/vanna plocha pro Dyn dropdown (#204) — načítá se až při volbě.

        Gamma jede v /replay balíku a WS jako dřív; charm/vanna se přenáší jen
        když je zobrazená („only the displayed greek is transferred").
        """
        if greek not in ("charm", "vanna"):
            raise HTTPException(422, "greek musí být charm nebo vanna")
        day = date or dt.datetime.now(dt.UTC).date()
        out: dict[str, object] = {
            "symbol": symbol,
            "expiry": expiry,
            "date": day.isoformat(),
            "greek": greek,
        }
        try:
            out["profiles"] = _records(
                repository.session_frame(
                    lambda d: repository.gexprofile(symbol, expiry, d, subdir=f"{greek}profile"),
                    day,
                )
            )
        except PartitionNotFoundError:
            out["profiles"] = []
        try:
            out["field"] = _records(
                repository.gexfield(symbol, expiry, day, subdir=f"{greek}field")
            )
        except PartitionNotFoundError:
            out["field"] = []
        return out

    @app.websocket("/ws/live")
    async def ws_live(websocket: WebSocket) -> None:
        """Live push kanálů (SPEC kap. 6): subscribe/unsubscribe protokol zprávami."""
        # CORS se na WS handshake nevztahuje — bez téhle kontroly by živý
        # positioning četla libovolná stránka otevřená v prohlížeči (#542 H1)
        if not origin_allowed(
            websocket.headers.get("origin"),
            websocket.headers.get("host"),
            allowed_origins,
        ):
            await websocket.close(code=1008, reason="Nepovolený Origin")
            return
        try:
            subscriber_id, queue = live_hub.register()
        except TooManySubscribers:
            await websocket.close(code=1013, reason="Příliš mnoho spojení")
            return
        await websocket.accept()

        async def sender() -> None:
            while True:
                await websocket.send_json(await queue.get())

        sender_task = asyncio.create_task(sender())
        try:
            while True:
                request = await websocket.receive_json()
                action = request.get("action")
                try:
                    parsed = parse_channels(request.get("channels", []))
                except ValueError as exc:
                    await websocket.send_json({"type": "error", "detail": str(exc)})
                    continue
                # Odmítnuté položky rámec neshazují (#948) — ale nesmí zapadnout:
                # tichý výpadek `alerts` trval 24 dní právě proto, že se nikde neozval
                if parsed.rejected:
                    logger.warning(
                        "WS %s: zahozeny neplatné kanály %s (platné subskribovány)",
                        action,
                        parsed.rejected,
                    )
                if action == "subscribe":
                    try:
                        subscribed = live_hub.subscribe(subscriber_id, parsed.valid)
                    except TooManyChannels as exc:
                        await websocket.send_json({"type": "error", "detail": str(exc)})
                        continue
                    await websocket.send_json(
                        {
                            "type": "ack",
                            "action": "subscribe",
                            "channels": sorted(subscribed),
                            "rejected": parsed.rejected,
                        }
                    )
                elif action == "unsubscribe":
                    subscribed = live_hub.unsubscribe(subscriber_id, parsed.valid)
                    await websocket.send_json(
                        {
                            "type": "ack",
                            "action": "unsubscribe",
                            "channels": sorted(subscribed),
                            "rejected": parsed.rejected,
                        }
                    )
                else:
                    await websocket.send_json(
                        {"type": "error", "detail": f"Neznámá akce: {action!r}"}
                    )
        except WebSocketDisconnect:
            pass
        finally:
            sender_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await sender_task
            live_hub.unregister(subscriber_id)

    return app


def _spot_series(repository: DataRepository, symbol: str, day: dt.date) -> pd.Series | None:
    try:
        bars = repository.bars_session(symbol, day)
    except PartitionNotFoundError:
        return None
    return bars.set_index("ts_min")["close"]


def _spot_at(
    repository: DataRepository, symbol: str, day: dt.date, ts: dt.datetime
) -> float | None:
    series = _spot_series(repository, symbol, day)
    if series is None:
        return None
    eligible = series[series.index <= ts]
    if eligible.empty:
        return None
    return float(eligible.iloc[-1])


def _opt_vol_series(
    repository: DataRepository, symbol: str, day: dt.date, *, with_counted: bool = False
) -> tuple[list[dict[str, object]], list[dict[str, object]]]:
    """OptVol per minuta: součet minutových přírůstků kumulativního volume přes
    expirace; přírůstek proti průběžnému maximu kontraktu (`volume_increments`, #1602).

    `with_counted` vrátí z téhož čtení partic i řadu bez catch-up minut expirace
    (#518, ADR-0024): přírůstek referenci posune, ale do součtu nejde — okno `/flow`
    (#1631), shodně s panelem. Bez něj je druhá řada prázdná.
    """
    total: pd.Series | None = None
    counted: pd.Series | None = None
    for expiry in repository.list_expiries(symbol):
        try:
            frame = repository.session_frame(
                lambda d: repository.snapshots(symbol, expiry, d),  # noqa: B023
                day,
            )
        except PartitionNotFoundError:
            continue
        # Extended expirace (#616) zapisují volume=None (flows jsou výhradně
        # IBKR) — řada bez jediného objemu do OptVol nepatří a nesmí přidat
        # minuty, které IBKR expirace nemají (#827)
        frame = _contract_frame(frame[["ts_min", "strike", "right", "volume"]]).dropna(
            subset=["volume"]
        )
        if frame.empty:
            continue
        volume = frame.pivot(index=["strike", "right"], columns="ts_min", values="volume")
        series = volume_increments(volume).sum(axis=0)
        total = series if total is None else total.add(series, fill_value=0.0)
        if with_counted:
            try:
                catch_up = repository.session_frame(
                    lambda d: repository.catch_up(symbol, expiry, d),  # noqa: B023
                    day,
                )
            except PartitionNotFoundError:
                catch_up = pd.DataFrame(columns=["ts_min"])
            kept = series[~series.index.isin(set(catch_up["ts_min"]))]
            counted = kept if counted is None else counted.add(kept, fill_value=0.0)

    def records(values: pd.Series | None) -> list[dict[str, object]]:
        if values is None:
            return []
        return [{"ts_min": ts.isoformat(), "opt_vol": float(v)} for ts, v in values.items()]

    return records(total), records(counted)


def _underlying_vol_series(
    repository: DataRepository, symbol: str, day: dt.date
) -> list[dict[str, object]]:
    try:
        bars = repository.bars_session(symbol, day)
    except PartitionNotFoundError:
        return []
    return [
        {"ts_min": row["ts_min"], "vol": row["volume"]}
        for row in _records(bars[["ts_min", "volume"]])
    ]


app = create_app()
