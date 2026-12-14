"""Role stroje aktivní / prohlížení a nastavení stroje (ADR-0063 body 2, 3 a 12; #1847).

Stav stroje žije v `data/local/` a patří jen tomuto stroji. Záloha ani obnova ho nepřenáší
(`full_backup.py`, `restore.py`, #1799 a #1800):
- `instance.json`: role (`active` | `viewer`), epocha a čas poslední změny (`changed_at`, UTC).
  Zapisuje ho API (F16 #1848) a bootstrap serveru (#1802), engine a news-engine ho jen čtou.
  **Bez souboru je role aktivní**, takže PC se chová přesně jako před #1847.
- `instance_settings.json`: nastavení stroje (`MACHINE_KEYS`). Engine z něj čte adresu IBKR,
  která přebíjí hodnoty z PG, aby ji obnova ani synchronizace DB nepřepsala (past #446/#992).
  Zapisuje ho API (`PUT /settings/{klíč}`, #1848) a při prvním startu do něj přenese hodnoty
  z PG (`migrate_machine_settings`).
- `engine_stopped.json`: potvrzení řádného zastavení: engine po přechodu do prohlížení nebo
  po SIGTERM (`docker stop`, nasazení, #1849) dopsal minutu a recordery a odpojil se od zdrojů.
  Čeká na ně orchestrace přepnutí (#1808), se změnou role ho páruje `role_changed_at`.
- `gateway_state.json` (#1850) a `idle.json` (F9b #2011) zapisují služby hostitele, API je jen
  přeposílá v `GET /instance`. Služba Gateway serveru (`scripts/gateway-control.ps1`) píše
  přes CLI níže (`gateway-state`), tvar souboru tak drží jen tento modul.
- `versions/<služba>.json`: revize image, kterou služba zapsala při startu (#1848).

Role se čte na začátku každé minuty. Poškozený soubor je chyba, role se z něj nehádá: při
startu shodí proces, za běhu platí poslední přečtená role a chyba jde do logu.

Úlohy hostitele (#1857) se ptají příkazem `python -m gexlens_engine.instance role`.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import datetime as dt
import json
import logging
import os
import signal
import sys
from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import NoReturn, Protocol

from gexlens_engine.runtime_settings import connection_values

logger = logging.getLogger(__name__)

LOCAL_DIR = "local"
INSTANCE_FILE = "instance.json"
SETTINGS_FILE = "instance_settings.json"
STOPPED_FILE = "engine_stopped.json"
GATEWAY_STATE_FILE = "gateway_state.json"
IDLE_FILE = "idle.json"
#: Revize image po službách (`write_service_version`, #1848)
VERSIONS_DIR = "versions"
BUILD_SHA_ENV = "GEXLENS_BUILD_SHA"

#: Adresa IBKR stroje. Je-li soubor stroje, engine tyto klíče z PG nebere vůbec (#1848):
#: klíč, který v souboru chybí, má hodnotu z `.env`, ne z DB, kterou mohla přepsat obnova
IBKR_KEYS = ("ibkr_host", "ibkr_port", "ibkr_client_id")
#: Přepínač „IBKR na serveru“ (ADR-0063 bod 8): čte ho služba Gateway na serveru (#1850)
IBKR_ON_SERVER_KEY = "ibkr_on_server"
#: Bez klíče v souboru stroje je přepínač zapnutý (výchozí podle #1850)
IBKR_ON_SERVER_DEFAULT = True
#: Adresa druhého stroje (`https://…`, jediný zdroj, #1848): `GET /instance` a 409 v prohlížení
PEER_URL_KEY = "peer_url"
MACHINE_KEYS = (*IBKR_KEYS, IBKR_ON_SERVER_KEY, PEER_URL_KEY)

#: Kolik sekund smí trvat dopsání recorderů při přechodu do prohlížení. Compose dává
#: kontejneru při `docker stop` 10 s, tady proces běží dál, takže stačí strop proti zaseknutí.
STOP_FLUSH_TIMEOUT_S = 30.0

#: Pole /status enginu v roli prohlížení. Přepisují hodnoty posledního aktivního běhu, které
#: API drží (`StatusStore.update` slučuje): UI nesmí ukazovat „● Live“ ze staré minuty.
#: `connection` je `None`, ne text: API každou hodnotu kromě `connected` bere jako výpadek IBKR
#: a při otevřeném trhu by poslalo upozornění i na Telegram (`AlertEngine.observe_connection`).
#: Stroj v prohlížení spojení nemá a hlídač výpadku na něm neběží (ADR-0063 bod 2).
VIEWER_STATUS: dict[str, object] = {
    "engine": "viewer",
    "connection": None,
    "last_tick_ts": None,
}


class Role(StrEnum):
    ACTIVE = "active"
    VIEWER = "viewer"


class InstanceError(ValueError):
    """Soubor v `data/local/` existuje, ale nejde přečíst nebo má neplatný obsah."""


@dataclass(frozen=True)
class InstanceState:
    role: Role
    epoch: int
    changed_at: dt.datetime | None
    #: False = `instance.json` chybí a platí výchozí role aktivní
    present: bool


DEFAULT_STATE = InstanceState(Role.ACTIVE, 0, None, present=False)


def local_dir(data_dir: Path) -> Path:
    return data_dir / LOCAL_DIR


def _utcnow() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


def _iso(ts: dt.datetime) -> str:
    """UTC ISO 8601 se `Z`, stejný tvar jako `changed_at` z bootstrapu (#1802)."""
    return ts.astimezone(dt.UTC).isoformat().replace("+00:00", "Z")


def _read_json_object(path: Path) -> dict[str, object] | None:
    """Objekt JSON ze souboru; `None` = soubor chybí."""
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise InstanceError(f"{path}: nejde přečíst ({exc})") from exc
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise InstanceError(f"{path}: neplatný JSON ({exc})") from exc
    if not isinstance(data, dict):
        raise InstanceError(f"{path}: čeká se objekt JSON, je {type(data).__name__}")
    return data


def _write_json_atomic(path: Path, payload: Mapping[str, object]) -> None:
    """Zápis přes dočasný soubor a `os.replace`: čtenář nikdy neuvidí půlku souboru."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def _parse_utc(value: object, path: Path, key: str) -> dt.datetime | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise InstanceError(f"{path}: `{key}` má být řetězec ISO 8601, je {value!r}")
    try:
        parsed = dt.datetime.fromisoformat(value)
    except ValueError as exc:
        raise InstanceError(f"{path}: `{key}` není čas ISO 8601 ({value!r})") from exc
    if parsed.tzinfo is None:
        raise InstanceError(f"{path}: `{key}` je bez časové zóny ({value!r})")
    return parsed.astimezone(dt.UTC)


def _non_negative_int(value: object, path: Path, key: str) -> int:
    # bool je v Pythonu podtyp int: `true` by jinak prošlo jako 1
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise InstanceError(f"{path}: `{key}` má být celé číslo ≥ 0, je {value!r}")
    return value


def parse_instance(data: Mapping[str, object], path: Path) -> InstanceState:
    raw_role = data.get("role")
    try:
        role = Role(raw_role) if isinstance(raw_role, str) else None
    except ValueError:
        role = None
    if role is None:
        raise InstanceError(f"{path}: `role` má být active nebo viewer, je {raw_role!r}")
    epoch = _non_negative_int(data.get("epoch", 0), path, "epoch")
    changed_at = _parse_utc(data.get("changed_at"), path, "changed_at")
    return InstanceState(role, epoch, changed_at, present=True)


def read_instance(data_dir: Path) -> InstanceState:
    """Stav stroje z `data/local/instance.json`; bez souboru role aktivní."""
    path = local_dir(data_dir) / INSTANCE_FILE
    data = _read_json_object(path)
    if data is None:
        return DEFAULT_STATE
    return parse_instance(data, path)


def _machine_value(key: str, value: object, path: Path) -> object:
    """Ověřená hodnota jednoho klíče nastavení stroje; neplatná je `InstanceError`."""
    if key == "ibkr_host":
        if not isinstance(value, str) or not value.strip():
            raise InstanceError(f"{path}: `ibkr_host` má být neprázdný řetězec, je {value!r}")
        return value.strip()
    if key in ("ibkr_port", "ibkr_client_id"):
        low, high = (1, 65535) if key == "ibkr_port" else (0, 999)
        if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
            raise InstanceError(f"{path}: `{key}` má být celé číslo {low}–{high}, je {value!r}")
        return value
    if key == IBKR_ON_SERVER_KEY:
        if not isinstance(value, bool):
            raise InstanceError(f"{path}: `{key}` má být true nebo false, je {value!r}")
        return value
    if key == PEER_URL_KEY:
        url = value.strip().rstrip("/") if isinstance(value, str) else ""
        if not url.startswith(("http://", "https://")) or len(url) > 300 or " " in url:
            raise InstanceError(f"{path}: `{key}` má být adresa http(s)://…, je {value!r}")
        return url
    raise InstanceError(f"{path}: `{key}` není nastavení stroje")


def _parse_machine(
    data: Mapping[str, object], path: Path, keys: Iterable[str]
) -> dict[str, object]:
    return {key: _machine_value(key, data[key], path) for key in keys if key in data}


def read_machine_settings(data_dir: Path) -> dict[str, object] | None:
    """Adresa IBKR z `data/local/instance_settings.json`; `None` = soubor chybí.

    Vrací jen přítomné klíče `IBKR_KEYS` s ověřenou hodnotou. Neplatná hodnota je chyba:
    tiše ignorovaná by engine poslala na adresu z PG, tedy přesně do pasti, kterou soubor
    řeší. Ostatní klíče engine nečte, takže jejich chyba sběr nezastaví.
    """
    path = local_dir(data_dir) / SETTINGS_FILE
    data = _read_json_object(path)
    if data is None:
        return None
    return _parse_machine(data, path, IBKR_KEYS)


def read_machine_file(data_dir: Path) -> dict[str, object] | None:
    """Všechna nastavení stroje (`MACHINE_KEYS`) ověřená; `None` = soubor chybí (API, #1848)."""
    path = local_dir(data_dir) / SETTINGS_FILE
    data = _read_json_object(path)
    if data is None:
        return None
    return _parse_machine(data, path, MACHINE_KEYS)


def overlay_machine_settings(
    stored: Mapping[str, object], machine: Mapping[str, object] | None
) -> dict[str, object]:
    """Nastavení z PG přebité nastavením stroje (past #446/#992).

    Bez souboru (`machine` je `None`) je výsledek totožný se `stored`. Se souborem se adresa
    IBKR z PG nebere vůbec (#1848): obnova DB z druhého stroje by jinak doplnila klíč, který
    v souboru chybí, cizí hodnotou.
    """
    if machine is None:
        return dict(stored)
    own = {key: value for key, value in stored.items() if key not in IBKR_KEYS}
    return {**own, **machine}


def write_machine_settings(data_dir: Path, updates: Mapping[str, object]) -> dict[str, object]:
    """Změní nastavení stroje v `instance_settings.json` a vrátí jeho ověřený obsah (#1848).

    `None` klíč odebere (adresa IBKR pak platí z `.env`). Klíče mimo `MACHINE_KEYS`, které
    v souboru už jsou, zůstanou. Neplatná hodnota je `InstanceError` a soubor se nezmění.
    Zápis je celý soubor najednou: engine ho čte při každém pollu nastavení.
    """
    path = local_dir(data_dir) / SETTINGS_FILE
    merged = dict(_read_json_object(path) or {})
    for key, value in updates.items():
        if key not in MACHINE_KEYS:
            raise InstanceError(f"{path}: `{key}` není nastavení stroje")
        if value is None:
            merged.pop(key, None)
        else:
            merged[key] = _machine_value(key, value, path)
    validated = _parse_machine(merged, path, MACHINE_KEYS)
    _write_json_atomic(path, {**merged, **validated})
    return validated


def migrate_machine_settings(data_dir: Path, stored: Mapping[str, object]) -> dict[str, object]:
    """Jednorázový přenos adresy IBKR z PG do souboru stroje (#1848).

    Volá se jen bez souboru: jeho vznik je značka, že přenos proběhl, a od té chvíle engine
    adresu IBKR z PG nebere. Hodnoty se převedou stejně, jak je engine z PG používal
    (`runtime_settings.connection_values`: text a desetinné číslo převede, port a clientId
    sevře do mezí, prázdný host vynechá), takže se po migraci nezmění, kam se engine připojuje.
    Prázdné `stored` založí prázdný soubor: adresa IBKR pak platí z `.env`.
    """
    path = local_dir(data_dir) / SETTINGS_FILE
    migrated = _parse_machine(connection_values(stored), path, IBKR_KEYS)
    _write_json_atomic(path, migrated)
    return migrated


def write_role(
    data_dir: Path,
    role: Role,
    *,
    peer_epoch: int = 0,
    now: Callable[[], dt.datetime] = _utcnow,
) -> tuple[InstanceState, bool]:
    """Nastaví roli v `instance.json`; vrací (nový stav, změnil se?) (#1848, ADR-0063 bod 6).

    - Aktivace (z prohlížení) nastaví epochu na max(vlastní, `peer_epoch`) + 1, takže stroj
      aktivovaný později má vždy vyšší epochu než druhý stroj.
    - Přechod do prohlížení epochu nemění.
    - Táž role nic nezapíše (idempotence): bez souboru je role aktivní, takže aktivace stroje
      bez souboru soubor nezaloží.
    Poškozený soubor je `InstanceError`: epochu z něj nejde odvodit.
    """
    current = read_instance(data_dir)
    if role is current.role:
        return current, False
    epoch = max(current.epoch, peer_epoch) + 1 if role is Role.ACTIVE else current.epoch
    changed_at = now().astimezone(dt.UTC).replace(microsecond=0)
    _write_json_atomic(
        local_dir(data_dir) / INSTANCE_FILE,
        {"role": role.value, "epoch": epoch, "changed_at": _iso(changed_at)},
    )
    return InstanceState(role, epoch, changed_at, present=True), True


class GatewayState(StrEnum):
    """Stav kontejneru IB Gateway na serveru v `gateway_state.json` (#1850)."""

    RUNNING = "running"
    STOPPED = "stopped"


class GatewayReason(StrEnum):
    """Proč Gateway běží nebo stojí (#1850, #1976)."""

    #: role aktivní a přepínač „IBKR na serveru“ zapnutý
    ACTIVE = "active"
    #: role prohlížení: IBKR drží aktivní stroj (ADR-0063 bod 2)
    VIEWER = "viewer"
    #: přepínač „IBKR na serveru“ vypnutý: server jede jen přes tasty (ADR-0063 bod 8)
    IBKR_OFF = "ibkr_off"
    #: stav stroje nejde přečíst nebo zásah do kontejneru selhal; Gateway zůstala, jak byla
    ERROR = "error"
    #: služba Gateway spustila login a čeká na potvrzení pushe IB Key (#1976): `pushes`
    #: je počet startů v kole, `push_at` čas posledního
    LOGIN = "login"
    #: po `GATEWAY_MAX_PUSHES` nepotvrzených pushích Gateway stojí a čeká na přihlášení (#1976,
    #: ADR-0063 bod 11); server jede přes tasty
    AWAITING_LOGIN = "awaiting_login"
    #: kontejner běží, ale API Gateway neodpovídá na úvod připojení (#1992, nález #1985 zaseklá
    #: JVM); od kdy, říká `changed_at` (služba stav beze změny nepřepisuje). Po 10 min při
    #: otevřeném trhu služba Gateway restartuje.
    UNRESPONSIVE = "unresponsive"


#: Délka `detail` v `gateway_state.json`, stejný strop jako u požadavků z UI
GATEWAY_DETAIL_MAX = 500

#: Výchozí hodnoty polí kola loginu (#1976) a živosti (#1992); soubor ze služby před F18b
#: a F18b-2 je nemá
_GATEWAY_LOGIN_DEFAULTS: dict[str, object] = {
    "pushes": 0,
    "push_at": None,
    "alerted": False,
    "liveness_at": None,
}


def read_ibkr_on_server(data_dir: Path) -> bool:
    """Přepínač „IBKR na serveru“ z `instance_settings.json`; bez souboru nebo klíče zapnuto.

    Čte jen tento klíč: chyba jiného nastavení stroje (např. `peer_url`) Gateway neřídí.
    Neplatná hodnota je `InstanceError`, přepínač se z ní nehádá.
    """
    path = local_dir(data_dir) / SETTINGS_FILE
    data = _read_json_object(path)
    if data is None:
        return IBKR_ON_SERVER_DEFAULT
    parsed = _parse_machine(data, path, (IBKR_ON_SERVER_KEY,))
    return bool(parsed.get(IBKR_ON_SERVER_KEY, IBKR_ON_SERVER_DEFAULT))


def gateway_target(role: Role, ibkr_on_server: bool) -> tuple[GatewayState, GatewayReason]:
    """Má Gateway na serveru běžet? (#1850, ADR-0063 body 2 a 8)

    Běží jen na aktivním stroji se zapnutým přepínačem; prohlížení má přednost před přepínačem.
    """
    if role is Role.VIEWER:
        return GatewayState.STOPPED, GatewayReason.VIEWER
    if not ibkr_on_server:
        return GatewayState.STOPPED, GatewayReason.IBKR_OFF
    return GatewayState.RUNNING, GatewayReason.ACTIVE


def write_gateway_state(
    data_dir: Path,
    state: GatewayState,
    reason: GatewayReason,
    detail: str | None = None,
    *,
    pushes: int = 0,
    push_at: dt.datetime | None = None,
    alerted: bool = False,
    liveness_at: dt.datetime | None = None,
    now: Callable[[], dt.datetime] = _utcnow,
) -> bool:
    """Zapíše `gateway_state.json`, jen když se něco změnilo; vrací, zda psal.

    `changed_at` je čas poslední změny: služba Gateway běží při každém zápisu role nebo
    nastavení stroje, po startu systému a z časovače každých 5 min (#1976) a beze změny soubor
    nepřepisuje. Pole kola loginu (#1976): `pushes` = počet startů Gateway v kole, `push_at` =
    čas posledního startu (po úspěšném loginu zůstává kvůli nedělnímu loginu), `alerted` =
    upozornění „čeká na přihlášení“ (u `unresponsive` „restart nepomohl“) odešlo. `liveness_at`
    (#1992, Rozhodnuto 14. 12., 5 A) = čas restartu kvůli živosti, po kterém API ještě neodpovědělo:
    další restart kvůli živosti nepřijde, první odpověď API pole vymaže. Chybějící pole (soubor ze
    služby před #1976 a #1992) mají výchozí hodnoty, takže se kvůli nim soubor nepřepíše. Poškozený
    soubor se přepíše novým stavem.
    """
    if pushes < 0:
        raise ValueError(f"pushes má být ≥ 0, je {pushes}")
    text = detail.strip()[:GATEWAY_DETAIL_MAX] if detail and detail.strip() else None
    record: dict[str, object] = {
        "state": state.value,
        "reason": reason.value,
        "detail": text,
        "pushes": pushes,
        "push_at": _iso(push_at.replace(microsecond=0)) if push_at is not None else None,
        "alerted": alerted,
        "liveness_at": (
            _iso(liveness_at.replace(microsecond=0)) if liveness_at is not None else None
        ),
    }
    try:
        current = read_local_object(data_dir, GATEWAY_STATE_FILE)
    except InstanceError as exc:
        logger.error("Poškozený stav Gateway se přepíše: %s", exc)
        current = None
    if current is not None and all(
        current.get(key, _GATEWAY_LOGIN_DEFAULTS.get(key)) == value for key, value in record.items()
    ):
        return False
    changed_at = now().astimezone(dt.UTC).replace(microsecond=0)
    write_local_object(data_dir, GATEWAY_STATE_FILE, {**record, "changed_at": _iso(changed_at)})
    return True


def read_gateway_state(data_dir: Path) -> dict[str, object] | None:
    """`gateway_state.json` s doplněnými výchozími poli kola loginu; `None` = soubor chybí.

    Neplatný soubor (neznámý stav nebo důvod, záporné `pushes`, `push_at` bez zóny) je
    `InstanceError`, nic se z něj nehádá.
    """
    path = local_dir(data_dir) / GATEWAY_STATE_FILE
    data = _read_json_object(path)
    if data is None:
        return None
    try:
        state = GatewayState(str(data.get("state")))
        reason = GatewayReason(str(data.get("reason")))
    except ValueError as exc:
        raise InstanceError(f"{path}: neznámý stav nebo důvod ({exc})") from exc
    alerted = data.get("alerted", False)
    if not isinstance(alerted, bool):
        raise InstanceError(f"{path}: `alerted` má být true nebo false, je {alerted!r}")
    detail = data.get("detail")
    push_at = _parse_utc(data.get("push_at"), path, "push_at")
    liveness_at = _parse_utc(data.get("liveness_at"), path, "liveness_at")
    changed_at = _parse_utc(data.get("changed_at"), path, "changed_at")
    return {
        "state": state.value,
        "reason": reason.value,
        "detail": detail if isinstance(detail, str) else None,
        "pushes": _non_negative_int(data.get("pushes", 0), path, "pushes"),
        "push_at": _iso(push_at) if push_at is not None else None,
        "alerted": alerted,
        "liveness_at": _iso(liveness_at) if liveness_at is not None else None,
        "changed_at": _iso(changed_at) if changed_at is not None else None,
    }


def read_local_object(data_dir: Path, name: str) -> dict[str, object] | None:
    """Objekt JSON ze souboru v `data/local/` (stav služeb hostitele, požadavky z UI);
    `None` = soubor chybí."""
    return _read_json_object(local_dir(data_dir) / name)


def write_local_object(data_dir: Path, name: str, payload: Mapping[str, object]) -> None:
    """Zápis souboru v `data/local/` celého najednou (požadavky z UI, #1848)."""
    _write_json_atomic(local_dir(data_dir) / name, payload)


@dataclass(frozen=True)
class ServiceVersion:
    """Revize image služby, jak ji služba nahlásila při startu (#1848, Rozhodnuto 2. 12. 1 A)."""

    #: commit image (`GEXLENS_BUILD_SHA`, týž jako label revize, který kontroluje deploy
    #: skript); `dev` = lokální build
    build_sha: str
    #: start procesu: soubor po zastavené službě nese revizi jejího posledního startu
    started_at: dt.datetime


def build_sha(environ: Mapping[str, str] = os.environ) -> str:
    return environ.get(BUILD_SHA_ENV, "").strip() or "dev"


def write_service_version(
    data_dir: Path,
    service: str,
    *,
    environ: Mapping[str, str] = os.environ,
    now: Callable[[], dt.datetime] = _utcnow,
) -> None:
    """Zapíše revizi služby do `data/local/versions/<služba>.json` při startu procesu.

    Zapisuje se v obou rolích: `/instance` ji potřebuje hlavně na stroji v prohlížení
    (aktualizace PC #1807, synchronizace #1851). Selhání zápisu start nezastaví, jen ho
    zapíše do logu: verze je pak v `/instance` neznámá, sběr jede dál.
    """
    try:
        write_local_object(
            data_dir,
            f"{VERSIONS_DIR}/{service}.json",
            {"service": service, "build_sha": build_sha(environ), "started_at": _iso(now())},
        )
    except OSError:
        logger.exception("Revizi služby %s nejde zapsat do data/local/%s", service, VERSIONS_DIR)


def read_service_versions(data_dir: Path) -> dict[str, ServiceVersion]:
    """Revize služeb z `data/local/versions/`; neplatný soubor je `InstanceError`."""
    directory = local_dir(data_dir) / VERSIONS_DIR
    versions: dict[str, ServiceVersion] = {}
    for path in sorted(directory.glob("*.json")):
        data = _read_json_object(path)
        if data is None:  # smazaný mezi výpisem a čtením
            continue
        sha = data.get("build_sha")
        started_at = _parse_utc(data.get("started_at"), path, "started_at")
        if not isinstance(sha, str) or not sha or started_at is None:
            raise InstanceError(f"{path}: čeká se `build_sha` a `started_at`")
        versions[path.stem] = ServiceVersion(sha, started_at)
    return versions


@dataclass(frozen=True)
class EngineStopped:
    """Obsah `engine_stopped.json`. `epoch` a `role_changed_at` párují potvrzení se změnou
    role, takže starý soubor z dřívějšího zastavení nejde splést s novým (#1808)."""

    stopped_at: dt.datetime
    epoch: int
    role_changed_at: dt.datetime | None
    #: Symbol → poslední minuta, jejíž cyklus doběhl (`run_minute` bez výjimky). Při zavřeném
    #: trhu nebo bez dat nemusí mít řádek v partici; dorovnání (#1808) bere celé dnešní partice
    last_written_minute: dict[str, dt.datetime]
    #: False = dopsání recorderů selhalo nebo nedoběhlo (detail v logu enginu)
    flushed: bool


def write_engine_stopped(data_dir: Path, stopped: EngineStopped) -> Path:
    path = local_dir(data_dir) / STOPPED_FILE
    _write_json_atomic(
        path,
        {
            "stopped_at": _iso(stopped.stopped_at),
            "epoch": stopped.epoch,
            "role_changed_at": (
                _iso(stopped.role_changed_at) if stopped.role_changed_at is not None else None
            ),
            "last_written_minute": {
                symbol: _iso(minute)
                for symbol, minute in sorted(stopped.last_written_minute.items())
            },
            "flushed": stopped.flushed,
        },
    )
    return path


def read_engine_stopped(data_dir: Path) -> EngineStopped | None:
    path = local_dir(data_dir) / STOPPED_FILE
    data = _read_json_object(path)
    if data is None:
        return None
    stopped_at = _parse_utc(data.get("stopped_at"), path, "stopped_at")
    if stopped_at is None:
        raise InstanceError(f"{path}: chybí `stopped_at`")
    raw_minutes = data.get("last_written_minute", {})
    if not isinstance(raw_minutes, dict):
        raise InstanceError(f"{path}: `last_written_minute` má být objekt")
    minutes: dict[str, dt.datetime] = {}
    for symbol, raw in raw_minutes.items():
        minute = _parse_utc(raw, path, f"last_written_minute.{symbol}")
        if minute is not None:
            minutes[str(symbol)] = minute
    flushed = data.get("flushed")
    if not isinstance(flushed, bool):
        raise InstanceError(f"{path}: `flushed` má být true nebo false, je {flushed!r}")
    return EngineStopped(
        stopped_at=stopped_at,
        epoch=_non_negative_int(data.get("epoch", 0), path, "epoch"),
        role_changed_at=_parse_utc(data.get("role_changed_at"), path, "role_changed_at"),
        last_written_minute=minutes,
        flushed=flushed,
    )


@dataclass
class RoleGate:
    """Role čtená na začátku každé minuty a poslední zapsané minuty pro /status (#1847)."""

    data_dir: Path
    state: InstanceState
    last_written: dict[str, dt.datetime] = field(default_factory=dict)

    def poll(self) -> InstanceState:
        """Přečte roli znovu. Neplatný soubor nechá poslední roli a zapíše chybu do logu.

        Za běhu se role nehádá ani nepadá: aktivní stroj s rozbitým souborem sbírá dál
        a chyba je vidět v logu každou minutu, dokud ji někdo neopraví.
        """
        try:
            state = read_instance(self.data_dir)
        except InstanceError as exc:
            logger.error("Stav stroje nejde přečíst, role zůstává %s: %s", self.state.role, exc)
            return self.state
        if state.role is not self.state.role or state.epoch != self.state.epoch:
            logger.warning(
                "Role stroje: %s (epocha %d) → %s (epocha %d)",
                self.state.role,
                self.state.epoch,
                state.role,
                state.epoch,
            )
        self.state = state
        return state

    def record_cycle(
        self, results: Iterable[tuple[str, object | None]], minute: dt.datetime
    ) -> None:
        """Zapamatuje minutu u symbolů, jejichž cyklus doběhl (`gather_metrics` vrátil metriky)."""
        for symbol, metrics in results:
            if metrics is not None:
                self.last_written[symbol] = minute

    def status_fields(self) -> dict[str, object]:
        return {
            "role": self.state.role.value,
            "epoch": self.state.epoch,
            "last_written_minute": {
                symbol: _iso(minute) for symbol, minute in sorted(self.last_written.items())
            },
        }


def seconds_to_next_minute(now: dt.datetime) -> float:
    """Čekání do začátku další minuty nástěnných hodin (nejméně 0,5 s)."""
    elapsed = now.second + now.microsecond / 1e6
    return max(0.5, 60.0 - elapsed)


async def stop_active(
    gate: RoleGate,
    *,
    flush: Callable[[], Awaitable[None]],
    disconnect: Callable[[], object],
    now: Callable[[], dt.datetime] = _utcnow,
    flush_timeout_s: float = STOP_FLUSH_TIMEOUT_S,
    reason: str = "pro roli prohlížení",
) -> EngineStopped:
    """Řádné zastavení aktivního běhu: přechod do prohlížení (#1847) nebo SIGTERM (#1849).

    Rozběhnutá minuta je v tu chvíli už dopsaná: brána se ptá na začátku minuty, tedy až po
    zápisu předchozí. Tady se dopíšou recordery s vlastní periodou (tisky tasty, stín CumΔ),
    odpojí se zdroje a zapíše se `engine_stopped.json`. Selhání dopsání stop nezastaví, jen ho
    potvrzení nese (`flushed: false`) a log ho hlásí.
    """
    flushed = True
    try:
        await asyncio.wait_for(flush(), timeout=flush_timeout_s)
    except TimeoutError:
        flushed = False
        logger.error(
            "Dopsání recorderů nedoběhlo do %g s, potvrzení nese flushed=false", flush_timeout_s
        )
    except Exception:
        flushed = False
        logger.exception("Dopsání recorderů selhalo, potvrzení nese flushed=false")
    try:
        disconnect()
    except Exception:
        logger.exception("Odpojení zdrojů při přechodu do prohlížení selhalo")
    stopped = EngineStopped(
        stopped_at=now(),
        epoch=gate.state.epoch,
        role_changed_at=gate.state.changed_at,
        last_written_minute=dict(gate.last_written),
        flushed=flushed,
    )
    path = write_engine_stopped(gate.data_dir, stopped)
    logger.warning(
        "Engine zastaven %s (epocha %d), potvrzení %s; poslední minuty: %s",
        reason,
        stopped.epoch,
        path,
        {symbol: _iso(minute) for symbol, minute in sorted(stopped.last_written_minute.items())},
    )
    return stopped


def restart_process() -> NoReturn:
    """Nahradí proces enginu novým během téhož příkazu (`os.execv`, PID zůstává).

    Aktivní běh má desítky úloh a vláken (supervisor IBKR, který se sám znovu připojí,
    hlídače výpadku, tasty, NOTIFY, joby na pozadí) a žádný úklid. Nový proces je jediná
    cesta, po které z aktivního běhu nic nezůstane. Docker restart nepočítá a restart policy
    se nepoužije.
    """
    logger.warning("Nový proces enginu: start v roli podle data/local/instance.json")
    logging.shutdown()
    sys.stdout.flush()
    sys.stderr.flush()
    os.execv(sys.executable, [sys.executable, "-m", "gexlens_engine"])


async def stop_point(
    gate: RoleGate,
    stop: asyncio.Event,
    *,
    flush: Callable[[], Awaitable[None]],
    disconnect: Callable[[], object],
) -> None:
    """Začátek minuty aktivního běhu: řádné zastavení, je-li o ně požádáno (#1847, #1849).

    Předchozí minuta je tu celá zapsaná, takže `stop_active` dopíše jen recordery, odpojí zdroje
    a zapíše `engine_stopped.json`. SIGTERM (`stop`) pak proces ukončí (`exit_process`),
    přechod do prohlížení ho nahradí novým, který naběhne v prohlížení (`restart_process`, nic
    z aktivního běhu nepřežije). Jinak se vrátí a minuta běží.
    """
    if stop.is_set():
        await stop_active(gate, flush=flush, disconnect=disconnect, reason="po SIGTERM")
        exit_process()
    if gate.poll().role is Role.VIEWER:
        await stop_active(gate, flush=flush, disconnect=disconnect)
        restart_process()


def install_stop_signal(
    loop: asyncio.AbstractEventLoop, stop: asyncio.Event, wake: Callable[[], None]
) -> bool:
    """SIGTERM (`docker stop`, nasazení) = řádné zastavení aktivního běhu (#1849).

    Signál jen nastaví `stop` a probudí čekání smyčky (`wake`). Rozběhnutá minuta doběhne,
    smyčka se zeptá na `stop` na začátku další iterace, stejně jako na roli, a zastaví se
    týmž `stop_active` jako přechod do prohlížení (dopsání recorderů, `engine_stopped.json`,
    odpojení). Proces pak skončí `exit_process`. Denní stav se neukládá zvlášť: další start ho
    naváže z dnešních partic (Rozhodnuto 3. 12. v #1094, dodatek ADR-0024). False = smyčka
    událostí signály neobsluhuje (Windows); v kontejneru (Linux) obsluha je vždy.
    """

    def _on_sigterm() -> None:
        if not stop.is_set():
            logger.warning("SIGTERM: engine dopíše minutu a recordery a skončí (#1849)")
        stop.set()
        wake()

    try:
        loop.add_signal_handler(signal.SIGTERM, _on_sigterm)
    except NotImplementedError:
        return False
    return True


def exit_process(code: int = 0) -> NoReturn:
    """Konec procesu po řádném zastavení (#1849) bez teardownu asyncio.

    Teardown čeká na vlákna executoru (blokující LISTEN, ib_async) a uměl viset minuty (#779).
    Všechno podstatné je v tu chvíli dopsané (`stop_active`), zápisy jsou atomické.
    """
    logger.warning("Engine ukončen po SIGTERM (kód %d)", code)
    logging.shutdown()
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(code)


class StatusPublisher(Protocol):
    async def status(self, **fields: object) -> None: ...


async def run_viewer(
    data_dir: Path,
    state: InstanceState,
    *,
    publisher: StatusPublisher | None = None,
    stop: asyncio.Event | None = None,
    now: Callable[[], dt.datetime] = _utcnow,
    wait: Callable[[float], Awaitable[None]] | None = None,
) -> InstanceState | None:
    """Stroj v roli prohlížení: jen čte roli a publikuje /status, dokud není aktivní.

    Nepřipojuje IBKR ani tasty, nespouští sweep ani joby, nic nezapisuje do `data/` ani PG
    a neposílá alerty (#1847). Vrátí nový stav, jakmile je role aktivní. `None` vrátí, když
    se mezitím nastavil `stop` (news-engine při SIGTERM).
    """

    async def _default_wait(seconds: float) -> None:
        if stop is None:
            await asyncio.sleep(seconds)
            return
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(stop.wait(), timeout=seconds)

    pause = wait or _default_wait
    gate = RoleGate(data_dir, state)
    logger.warning(
        "Role stroje: prohlížení (epocha %d): nesbírá, nezapisuje, neposílá upozornění (#1847)",
        state.epoch,
    )
    while True:
        if publisher is not None:
            await publisher.status(**_viewer_status(gate))
        await pause(seconds_to_next_minute(now()))
        if stop is not None and stop.is_set():
            return None
        current = gate.poll()
        if current.role is Role.ACTIVE:
            logger.warning("Role stroje: aktivní (epocha %d), start sběru", current.epoch)
            return current


async def watch_role(
    gate: RoleGate,
    stop: asyncio.Event,
    *,
    now: Callable[[], dt.datetime] = _utcnow,
) -> None:
    """Hlídá roli aktivního běhu, který se ukončuje událostí `stop` (news-engine, #1847).

    Na začátku každé minuty přečte roli; prohlížení nastaví `stop`, takže všechny smyčky
    běhu doběhnou. Skončí taky, když `stop` nastaví někdo jiný (SIGTERM).
    """
    while not stop.is_set():
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(stop.wait(), timeout=seconds_to_next_minute(now()))
        if stop.is_set():
            return
        if gate.poll().role is Role.VIEWER:
            logger.warning("Role stroje: prohlížení, aktivní běh končí (#1847)")
            stop.set()


def _viewer_status(gate: RoleGate) -> dict[str, object]:
    fields: dict[str, object] = {**VIEWER_STATUS, **gate.status_fields()}
    try:
        stopped = read_engine_stopped(gate.data_dir)
    except InstanceError as exc:
        logger.error("Potvrzení zastavení nejde přečíst: %s", exc)
        stopped = None
    fields["last_written_minute"] = (
        {symbol: _iso(minute) for symbol, minute in sorted(stopped.last_written_minute.items())}
        if stopped is not None
        else {}
    )
    fields["stopped_at"] = _iso(stopped.stopped_at) if stopped is not None else None
    return fields


def main(argv: list[str] | None = None) -> int:
    """CLI pro úlohy hostitele (#1857) a službu Gateway serveru (#1850).

    - `role`: vypíše `active` nebo `viewer`;
    - `gateway`: JSON s rolí, přepínačem IBKR, cílovým stavem Gateway (`gateway_target`)
      a uloženým stavem služby `saved` (`read_gateway_state`, #1976); poškozený
      `gateway_state.json` dá `saved: null` a text chyby v `saved_error`, cíl platí dál;
    - `gateway-state STAV DŮVOD [--detail TEXT] [--pushes N] [--push-at ISO] [--alerted]
      [--liveness-at ISO]`:
      zapíše `gateway_state.json` (jen při změně) a vypíše `changed` nebo `unchanged`.
    Neplatný soubor role nebo nastavení stroje = text chyby na stderr a kód 2.
    """
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument(
        "--data-dir",
        type=Path,
        default=Path(os.environ.get("GEXLENS_DATA_DIR", "data")),
        help="datový adresář (výchozí GEXLENS_DATA_DIR, jinak ./data)",
    )
    parser = argparse.ArgumentParser(
        prog="python -m gexlens_engine.instance",
        description="Stav stroje v data/local/ (#1847, #1850)",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("role", parents=[common], help="vypíše active nebo viewer")
    commands.add_parser(
        "gateway", parents=[common], help="JSON: role, ibkr_on_server, state, reason (#1850)"
    )
    state_cmd = commands.add_parser(
        "gateway-state", parents=[common], help="zapíše gateway_state.json (#1850)"
    )
    state_cmd.add_argument("state", choices=[item.value for item in GatewayState])
    state_cmd.add_argument("reason", choices=[item.value for item in GatewayReason])
    state_cmd.add_argument("--detail", default=None)
    state_cmd.add_argument("--pushes", type=int, default=0, help="počet startů v kole loginu")
    state_cmd.add_argument("--push-at", default=None, help="čas posledního startu, ISO 8601")
    state_cmd.add_argument("--alerted", action="store_true", help="upozornění odešlo")
    state_cmd.add_argument(
        "--liveness-at", default=None, help="čas restartu kvůli živosti (#1992), ISO 8601"
    )
    args = parser.parse_args(argv)
    data_dir: Path = args.data_dir
    try:
        if args.command == "role":
            print(read_instance(data_dir).role.value)
        elif args.command == "gateway":
            role = read_instance(data_dir).role
            ibkr_on_server = read_ibkr_on_server(data_dir)
            state, reason = gateway_target(role, ibkr_on_server)
            payload: dict[str, object] = {
                "role": role.value,
                "ibkr_on_server": ibkr_on_server,
                "state": state.value,
                "reason": reason.value,
                "saved": None,
                "saved_error": None,
            }
            try:
                payload["saved"] = read_gateway_state(data_dir)
            except InstanceError as exc:
                payload["saved_error"] = str(exc)
            print(json.dumps(payload, ensure_ascii=False))
        else:
            if args.pushes < 0:
                raise InstanceError(f"--pushes má být ≥ 0, je {args.pushes}")
            push_at = _parse_utc(args.push_at, Path("--push-at"), "push_at")
            liveness_at = _parse_utc(args.liveness_at, Path("--liveness-at"), "liveness_at")
            changed = write_gateway_state(
                data_dir,
                GatewayState(args.state),
                GatewayReason(args.reason),
                args.detail,
                pushes=args.pushes,
                push_at=push_at,
                alerted=args.alerted,
                liveness_at=liveness_at,
            )
            print("changed" if changed else "unchanged")
    except InstanceError as exc:
        print(f"chyba: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
