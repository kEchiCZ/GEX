"""Stav stroje v API: `/instance`, role, požadavky z UI a jen pro čtení v prohlížení (#1848).

ADR-0063 body 2, 3, 6 a 12. Soubory stavu stroje leží v `data/local/` a čte i zapisuje je
jediný modul `gexlens_engine.instance` (stejný parser jako engine a news-engine). Tady je jen
HTTP vrstva a dvě věci, které patří API:

- **jen pro čtení v roli prohlížení:** middleware odmítne zápisové metody kromě výjimek
  (`viewer_write_allowed`) s 409 a adresou aktivního stroje. Výchozí role bez souboru je
  aktivní, takže API se chová jako dřív;
- **požadavky z UI pro úlohy hostitele** (`data/local/requests/<druh>.json`): aktualizace PC
  (#1807), přihlášení IBKR na serveru (#1850) a snímek teď pro synchronizaci (F19b #2067).
  API nemá docker socket (#542); úloha hostitele si požadavek vyzvedne a výsledek zapíše přes
  `PUT /instance/requests/{druh}`.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import logging
import threading
import time
import uuid
from collections.abc import Callable
from enum import StrEnum
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, Field
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from gexlens_api.ops import SNAPSHOT_ACTIVE_ONLY
from gexlens_engine.instance import (
    GATEWAY_STATE_FILE,
    IDLE_FILE,
    MACHINE_KEYS,
    PEER_URL_KEY,
    SETTINGS_FILE,
    VERSIONS_DIR,
    InstanceError,
    InstanceState,
    Role,
    build_sha,
    local_dir,
    migrate_machine_settings,
    read_ibkr_on_server,
    read_instance,
    read_local_object,
    read_machine_file,
    read_service_versions,
    write_local_object,
    write_machine_settings,
    write_role,
)

logger = logging.getLogger(__name__)

#: Jak dlouho platí role přečtená ze souboru. Middleware ji potřebuje u každého zápisu
#: a `/internal/publish` chodí desítkykrát za minutu; čtení souboru na bind mountu Docker
#: Desktop stojí ~20 ms (AGENTS.md). Změnu přes `PUT /instance/role` API vidí hned, ruční
#: změnu souboru do 5 s (engine ji vidí až na začátku minuty).
ROLE_CACHE_TTL_S = 5.0

VIEWER_DETAIL = "Tento stroj je v režimu prohlížení — zapisuj na aktivním stroji"
WRITE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})

#: Zápisy povolené i v roli prohlížení (#1848). Každý zápisový endpoint API je zařazený
#: v testu `test_instance_api.WRITE_ENDPOINTS`: nový endpoint bez zařazení test shodí.
#: - `/instance*`: stav stroje a požadavky z UI (přepnutí, aktualizace PC, přihlášení IBKR);
#: - `/sync*`, `/switch*`: synchronizace a přepnutí (#1851, #1808) se spouští na prohlížení;
#: - `/backup*`: lístek ke stažení zálohy nic v datech nemění;
#: - `POST /internal/status`: engine v prohlížení dál publikuje stav (#1847);
#: - nastavení stroje (`PUT /settings/{klíč z MACHINE_KEYS}`): patří stroji, ne datům.
VIEWER_ALLOWED_PREFIXES = ("/instance", "/sync", "/switch", "/backup")
VIEWER_ALLOWED_EXACT = frozenset({("POST", "/internal/status")})
VIEWER_ALLOWED_SETTINGS = frozenset(MACHINE_KEYS)

REQUESTS_DIR = "requests"
REQUEST_DETAIL_MAX = 500


def _iso(ts: dt.datetime) -> str:
    return ts.astimezone(dt.UTC).isoformat().replace("+00:00", "Z")


def _utcnow() -> dt.datetime:
    return dt.datetime.now(dt.UTC).replace(microsecond=0)


#: Služby stroje, jejichž revize image nese `GET /instance` (#1807 aktualizace PC, #1851
#: synchronizace odmítne jinou verzi). Rozhodnuto 2. 12. (1 A): služby hlásí revizi samy
#: při startu; frontend od F10a #1807 (skript v image nginx), `ops` revizi nehlásí (`None`):
#: běží krátkodobě v image API (dodatek ADR-0063 bod 13 z 22. 12.).
SERVICES = ("engine", "api", "news-engine", "frontend", "ops")

#: Start procesu API: `started_at` jeho revize (API ji čte z vlastního prostředí)
_API_STARTED_AT = dt.datetime.now(dt.UTC).replace(microsecond=0)


def service_versions(data_dir: Path) -> dict[str, dict[str, str] | None]:
    """Revize image po službách (`build_sha`, `started_at`); `None` = služba ji nehlásí.

    API bere vlastní revizi z prostředí, ostatní z `data/local/versions/` (#1848).
    Neplatný soubor je `InstanceError`.
    """
    versions: dict[str, dict[str, str] | None] = dict.fromkeys(SERVICES)
    for service, version in read_service_versions(data_dir).items():
        versions[service] = {"build_sha": version.build_sha, "started_at": _iso(version.started_at)}
    versions["api"] = {"build_sha": build_sha(), "started_at": _iso(_API_STARTED_AT)}
    return versions


def error_text(exc: InstanceError, data_dir: Path) -> str:
    """Chyba souboru stroje pro klienta: cesta jako `data/…`, ne rozložení kontejneru (#542)."""
    return str(exc).replace(str(data_dir), "data")


def viewer_write_allowed(method: str, path: str) -> bool:
    """Smí zápis `method path` projít i v roli prohlížení?"""
    if (method, path) in VIEWER_ALLOWED_EXACT:
        return True
    if any(path == prefix or path.startswith(prefix + "/") for prefix in VIEWER_ALLOWED_PREFIXES):
        return True
    if method == "PUT" and path.startswith("/settings/"):
        return path.removeprefix("/settings/") in VIEWER_ALLOWED_SETTINGS
    return False


class RoleCache:
    """Role stroje pro middleware a `/status` s krátkou platností (`ROLE_CACHE_TTL_S`).

    Poškozený soubor se nehádá, stejně jako v enginu (`RoleGate.poll`): platí poslední
    přečtená role a chyba je vidět v `GET /instance`. Bez jediného úspěšného čtení je stav
    `None` a middleware zápisy odmítne (503).
    """

    def __init__(
        self,
        data_dir: Path,
        ttl_s: float = ROLE_CACHE_TTL_S,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._data_dir = data_dir
        self._ttl_s = ttl_s
        self._clock = clock
        self._lock = threading.Lock()
        self._state: InstanceState | None = None
        self._error: str | None = None
        self._read_at: float | None = None

    def _fresh(self) -> bool:
        return self._read_at is not None and self._clock() - self._read_at < self._ttl_s

    def get(self) -> tuple[InstanceState | None, str | None]:
        """(stav, chyba posledního čtení); čte soubor, jen když cache prošla."""
        with self._lock:
            if self._fresh():
                return self._state, self._error
        try:
            state: InstanceState | None = read_instance(self._data_dir)
            error = None
        except InstanceError as exc:
            state, error = None, error_text(exc, self._data_dir)
        with self._lock:
            if error is None:
                self._state = state
            elif error != self._error:
                logger.error("Stav stroje nejde přečíst, platí poslední přečtená role: %s", error)
            self._error = error
            self._read_at = self._clock()
            return self._state, self._error

    async def aget(self) -> tuple[InstanceState | None, str | None]:
        """Totéž z event loopu: čerstvá cache bez vlákna, jinak čtení ve vlákně."""
        with self._lock:
            if self._fresh():
                return self._state, self._error
        return await asyncio.to_thread(self.get)

    def set(self, state: InstanceState) -> None:
        """Stav právě zapsaný přes `PUT /instance/role` platí hned."""
        with self._lock:
            self._state, self._error, self._read_at = state, None, self._clock()


def role_fields(cache: RoleCache) -> dict[str, object]:
    """`role` a `epoch` stroje pro `/status` a WS `status` (ze souboru, ne z enginu)."""
    state, _ = cache.get()
    if state is None:
        return {"role": None, "epoch": None}
    return {"role": state.role.value, "epoch": state.epoch}


class ViewerReadOnlyMiddleware:
    """V roli prohlížení odmítne zápisové metody kromě `viewer_write_allowed` (409, #1848).

    Čisté ASGI, ne `BaseHTTPMiddleware`: WebSocket a čtení projdou beze změny a bez režie.
    Přidává se před CORS, aby odpověď 409 nesla hlavičky CORS jako každá jiná.
    """

    def __init__(
        self, app: ASGIApp, *, cache: RoleCache, peer_url: Callable[[], str | None]
    ) -> None:
        self.app = app
        self.cache = cache
        self.peer_url = peer_url

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["method"] not in WRITE_METHODS:
            await self.app(scope, receive, send)
            return
        if viewer_write_allowed(scope["method"], scope["path"]):
            await self.app(scope, receive, send)
            return
        state, error = await self.cache.aget()
        if state is None:
            response = JSONResponse(
                status_code=503,
                content={"detail": f"Stav stroje nejde přečíst, zápis odmítnut: {error}"},
            )
            await response(scope, receive, send)
            return
        if state.role is Role.VIEWER:
            active_url = await asyncio.to_thread(self.peer_url)
            response = JSONResponse(
                status_code=409,
                content={"detail": VIEWER_DETAIL, "role": "viewer", "active_url": active_url},
            )
            await response(scope, receive, send)
            return
        await self.app(scope, receive, send)


class MachineSettingsStore:
    """Nastavení stroje v `data/local/instance_settings.json` (#1848, past #446/#992).

    `PUT /settings/{klíč}` s klíčem z `MACHINE_KEYS` zapisuje sem, ne do PG, a probudí engine
    (stejný NOTIFY jako změna v Settings), takže „po uložení se engine sám přepojí“ platí dál.
    Jednorázová migrace: soubor chybí → přenesou se hodnoty adresy IBKR z PG a vznikne soubor.
    Od té chvíle engine adresu IBKR z PG nebere a obnova DB z druhého stroje ji nezmění.
    """

    def __init__(
        self,
        data_dir: Path,
        read_pg: Callable[[], dict[str, Any]],
        notify_engine: Callable[[], None],
    ) -> None:
        self._data_dir = data_dir
        self._read_pg = read_pg
        self._notify_engine = notify_engine
        self._lock = threading.Lock()
        self._migrated = False

    @property
    def path(self) -> Path:
        return local_dir(self._data_dir) / SETTINGS_FILE

    def ensure_migrated(self) -> None:
        """Přenese adresu IBKR z PG, pokud soubor stroje ještě není. Chyba DB se propustí."""
        if self._migrated:
            return
        with self._lock:
            if self._migrated:
                return
            if not self.path.exists():
                migrated = migrate_machine_settings(self._data_dir, self._read_pg())
                logger.warning(
                    "Nastavení stroje přeneseno z PG do %s: %s",
                    self.path,
                    ", ".join(sorted(migrated)) or "žádná hodnota (adresa IBKR z .env)",
                )
            self._migrated = True

    def read(self) -> dict[str, object] | None:
        return read_machine_file(self._data_dir)

    def error_text(self, exc: InstanceError) -> str:
        return error_text(exc, self._data_dir)

    def ibkr_on_server(self) -> bool | None:
        """Přepínač „IBKR na serveru“ pro `/status`, `GET /instance` a hlídač výpadku (#1977).

        Bez souboru nebo klíče zapnuto (`read_ibkr_on_server`); `None` = soubor nejde přečíst
        (chybu ukáže `GET /instance`), hlídač pak výpadek hlásí jako dřív.
        """
        try:
            return read_ibkr_on_server(self._data_dir)
        except InstanceError:
            return None

    def peer_url(self) -> str | None:
        """Adresa druhého stroje; neplatný soubor = `None` (chybu ukáže `GET /instance`)."""
        try:
            machine = self.read()
        except InstanceError:
            return None
        value = machine.get(PEER_URL_KEY) if machine is not None else None
        return value if isinstance(value, str) else None

    def write(self, key: str, value: object) -> dict[str, object]:
        """Uloží jeden klíč; neplatná hodnota je `InstanceError` a soubor se nezmění."""
        self.ensure_migrated()
        with self._lock:
            saved = write_machine_settings(self._data_dir, {key: value})
        self._notify_engine()
        return saved

    def start_migration(self) -> None:
        """Migrace při startu API na pozadí; selhání jen do logu, zopakuje ji první čtení."""

        def run() -> None:
            try:
                self.ensure_migrated()
            except Exception:
                logger.exception("Migrace nastavení stroje z PG selhala, zkusí se znovu")

        threading.Thread(target=run, name="machine-settings-migration", daemon=True).start()


# ── požadavky z UI pro úlohy hostitele ────────────────────────────────────────────────


class RequestKind(StrEnum):
    #: aktualizace PC na verzi serveru (#1807), úloha hostitele PC
    UPDATE_PC = "update_pc"
    #: nové přihlášení IB Gateway na serveru (#1850), služba Gateway serveru
    IBKR_LOGIN = "ibkr_login"
    #: snímek teď do repa restic serveru pro synchronizaci (F19b #2067), služba snímku
    #: serveru; `done` nese v `detail` id snímku, `failed` důvod
    SYNC_SNAPSHOT = "sync_snapshot"


class RequestState(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    DONE = "done"
    FAILED = "failed"


OPEN_STATES = frozenset({RequestState.PENDING, RequestState.RUNNING})


class RequestIn(BaseModel):
    kind: RequestKind


class RequestResultIn(BaseModel):
    id: str = Field(min_length=1, max_length=64)
    state: RequestState
    detail: str | None = Field(default=None, max_length=REQUEST_DETAIL_MAX)


class RoleIn(BaseModel):
    role: Role
    #: Poslední známá epocha druhého stroje: aktivace nastaví max(vlastní, tato) + 1 (bod 6)
    peer_epoch: int = Field(default=0, ge=0)


def _request_name(kind: RequestKind) -> str:
    return f"{REQUESTS_DIR}/{kind.value}.json"


def read_request(data_dir: Path, kind: RequestKind) -> dict[str, object] | None:
    """Poslední požadavek daného druhu; `None` = žádný. Poškozený soubor je `InstanceError`."""
    data = read_local_object(data_dir, _request_name(kind))
    if data is None:
        return None
    path = local_dir(data_dir) / _request_name(kind)
    if data.get("kind") != kind.value or not isinstance(data.get("id"), str):
        raise InstanceError(f"{path}: neplatný požadavek")
    try:
        RequestState(str(data.get("state")))
    except ValueError as exc:
        raise InstanceError(f"{path}: neplatný stav {data.get('state')!r}") from exc
    return data


def last_request(data_dir: Path) -> dict[str, object] | None:
    """Nejnovější požadavek ze všech druhů (podle `requested_at`)."""
    found = [request for kind in RequestKind if (request := read_request(data_dir, kind))]
    return max(found, key=lambda request: str(request.get("requested_at")), default=None)


def build_instance_router(
    data_dir: Path,
    cache: RoleCache,
    machine: MachineSettingsStore,
    *,
    require_token: Callable[..., None],
    status_snapshot: Callable[[], dict[str, object]],
    on_role_change: Callable[[], None],
    now: Callable[[], dt.datetime] = _utcnow,
) -> APIRouter:
    router = APIRouter(tags=["instance"])
    guard = [Depends(require_token)]
    requests_lock = threading.Lock()
    role_lock = threading.Lock()

    @router.get("/instance")
    def instance_state() -> dict[str, object]:
        """Stav stroje pro blok Stroj (#1852), synchronizaci (#1851) a pojistku (#1808).

        Chybu jednoho souboru vrací v `errors` (soubor → text), ostatní pole platí dál.
        """
        errors: dict[str, str] = {}
        state, role_error = cache.get()
        if role_error is not None:
            errors["instance.json"] = role_error
        try:
            machine.ensure_migrated()
            settings = machine.read() or {}
        except InstanceError as exc:
            errors[SETTINGS_FILE] = error_text(exc, data_dir)
            settings = {}
        except Exception:  # DB nedostupná při migraci: stav stroje se vrátí i tak
            logger.exception("Migrace nastavení stroje z PG selhala")
            errors[SETTINGS_FILE] = "migrace adresy IBKR z PG selhala (detail v logu API)"
            settings = {}
        local: dict[str, object] = {}
        for key, name in (("gateway_state", GATEWAY_STATE_FILE), ("idle", IDLE_FILE)):
            try:
                local[key] = read_local_object(data_dir, name)
            except InstanceError as exc:
                errors[name] = error_text(exc, data_dir)
                local[key] = None
        try:
            request = last_request(data_dir)
        except InstanceError as exc:
            errors[REQUESTS_DIR] = error_text(exc, data_dir)
            request = None
        try:
            versions: dict[str, dict[str, str] | None] | None = service_versions(data_dir)
        except InstanceError as exc:
            errors[VERSIONS_DIR] = error_text(exc, data_dir)
            versions = None
        snapshot = status_snapshot()
        return {
            "role": state.role.value if state is not None else None,
            "epoch": state.epoch if state is not None else None,
            "changed_at": (
                _iso(state.changed_at)
                if state is not None and state.changed_at is not None
                else None
            ),
            #: False = `instance.json` chybí a platí výchozí role aktivní
            "role_file": state.present if state is not None else None,
            "versions": versions,
            "engine": snapshot.get("engine"),
            "last_written_minute": snapshot.get("last_written_minute"),
            "peer_url": settings.get(PEER_URL_KEY),
            "ibkr_on_server": machine.ibkr_on_server(),
            "gateway_state": local["gateway_state"],
            "idle": local["idle"],
            "last_request": request,
            "errors": errors,
        }

    def _write_role(body: RoleIn) -> tuple[InstanceState, bool]:
        # Zámek: dva souběžné požadavky by sdílely dočasný soubor a mohly dát stejnou epochu
        with role_lock:
            return write_role(data_dir, body.role, peer_epoch=body.peer_epoch, now=now)

    @router.put("/instance/role", dependencies=guard)
    async def instance_role(body: RoleIn) -> dict[str, object]:
        """Změní roli stroje (`instance.json`); engine ji převezme na začátku minuty (#1847).

        Aktivace zvedne epochu na max(vlastní, `peer_epoch`) + 1, přechod do prohlížení epochu
        nemění, táž role nic nezapíše. Orchestraci přepnutí (synchronizace, dorovnání) dělá
        #1808, ne tento endpoint. `async def` kvůli `on_role_change`: push do WS sahá na
        `asyncio.Queue`, která thread-safe není (#554 L6); soubor se píše ve vlákně.
        """
        try:
            state, changed = await asyncio.to_thread(_write_role, body)
        except InstanceError as exc:
            raise HTTPException(
                500, f"Stav stroje nejde přečíst, oprav ho ručně: {error_text(exc, data_dir)}"
            ) from exc
        cache.set(state)
        if changed:
            logger.warning("Role stroje změněna přes API: %s (epocha %d)", state.role, state.epoch)
            on_role_change()
        return {
            "role": state.role.value,
            "epoch": state.epoch,
            "changed_at": _iso(state.changed_at) if state.changed_at is not None else None,
            "changed": changed,
        }

    @router.post("/instance/requests", dependencies=guard, status_code=201)
    def instance_request(body: RequestIn, response: Response) -> dict[str, object]:
        """Zapíše požadavek pro úlohu hostitele; čekající požadavek téhož druhu vrátí (200).

        Snímek pro synchronizaci (F19b #2067):
        - v roli prohlížení ho odmítne hned (409) a nic nezapíše; nečitelnou roli nechá na
          `ops snapshot`, který ji kontroluje znovu;
        - otevřený požadavek přepíše týmž obsahem. Službu snímku spouští jen zápis souboru
          (`gexlens-sync-snapshot.path`, bez časovače), takže požadavek, který služba nedokončila
          (pád, vypršení, zápis výsledku při restartu API), by jinak zůstal otevřený navždy.
          Když služba běží, systemd spuštění sloučí; když neběží, `pending` zpracuje
          a `running` uzavře jako přerušený.
        """
        if body.kind is RequestKind.SYNC_SNAPSHOT:
            state, _ = cache.get()
            if state is not None and state.role is Role.VIEWER:
                raise HTTPException(409, SNAPSHOT_ACTIVE_ONLY)
        with requests_lock:
            try:
                current = read_request(data_dir, body.kind)
            except InstanceError as exc:
                logger.error("Poškozený požadavek přepisuje nový požadavek: %s", exc)
                current = None
            if current is not None and current.get("state") in OPEN_STATES:
                if body.kind is RequestKind.SYNC_SNAPSHOT:
                    write_local_object(data_dir, _request_name(body.kind), current)
                response.status_code = 200
                return current
            stamp = _iso(now())
            request: dict[str, object] = {
                "id": uuid.uuid4().hex,
                "kind": body.kind.value,
                "state": RequestState.PENDING.value,
                "requested_at": stamp,
                "updated_at": stamp,
                "detail": None,
            }
            write_local_object(data_dir, _request_name(body.kind), request)
        logger.warning("Požadavek pro úlohu hostitele: %s (%s)", body.kind, request["id"])
        return request

    @router.put("/instance/requests/{kind}", dependencies=guard)
    def instance_request_result(kind: RequestKind, body: RequestResultIn) -> dict[str, object]:
        """Úloha hostitele zapíše průběh nebo výsledek požadavku (pwsh do `data/` nepíše, #1638)."""
        with requests_lock:
            try:
                current = read_request(data_dir, kind)
            except InstanceError as exc:
                raise HTTPException(409, error_text(exc, data_dir)) from exc
            if current is None or current.get("id") != body.id:
                raise HTTPException(404, f"Požadavek {kind.value} s id {body.id!r} neexistuje")
            if current.get("state") not in OPEN_STATES:
                raise HTTPException(409, f"Požadavek {body.id} je už uzavřený ({current['state']})")
            if body.state is RequestState.PENDING:
                raise HTTPException(422, "Úloha hostitele zapisuje running, done nebo failed")
            updated = {
                **current,
                "state": body.state.value,
                "updated_at": _iso(now()),
                "detail": body.detail,
            }
            write_local_object(data_dir, _request_name(kind), updated)
        return updated

    return router
