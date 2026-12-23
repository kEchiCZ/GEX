"""Noční záloha a snímek aktivního stroje do repa restic (F7a #1804, ADR-0063 bod 7).

Běží jako krátkodobý kontejner `ops` (compose profil `ops`, Rozhodnuto 6. 12. 1 A
v #1094): na PC ho spouští úloha hostitele `scripts/backup-nightly.ps1` ve 23:15,
na serveru časovač (F7b #1805). Stálý proces není ani pro synchronizaci: snímek teď
spustí požadavek `sync_snapshot` (F19b #2067, Rozhodnuto 22. 12. v #1094, 2 A) přes
jednotku `gexlens-sync-snapshot.path` a skript `scripts/sync-snapshot.ps1`.

    python -m gexlens_api.ops nightly     záloha, retence, úklid pojistných DB, stav
    python -m gexlens_api.ops snapshot    snímek teď (kroky 1–2) pro synchronizaci #1851;
                                          stdout `{"snapshot_id": …}`, chyba „Snímek selhal: …“
    python -m gexlens_api.ops peer-check  z PC přečte repo serveru přes sftp (F19a #1851)
    python -m gexlens_api.ops peer-restic <příkaz restic>  ruční správa repa serveru z PC

Snímek restic má kořen v rodiči `GEXLENS_DATA_DIR` (`/snapshot`) s rozložením
balíčku F2: meta (dump, config, RESTORE.md, manifest) nahoře a `data/` pod ním.
`restic restore --insecure-no-password latest:/snapshot --path /snapshot --target <adresář>`
tak dá přímo vstup obnovy F3 (repo je bez hesla, `--path` vynechá pojistné dumpy).

Kdy se nezálohuje, rozhoduje tento modul, ne úloha hostitele (testovatelné):
- stroj v prohlížení → „přeskočeno — prohlížení“ (ADR-0063 bod 2), bez upozornění;
- repo nepřipojené → důvod od úlohy hostitele v `GEXLENS_BACKUP_SKIP_REASON`. Úloha
  repo připojí, jen když v něm už je soubor `config` repa restic: Docker Desktop
  chybějící zdroj bind mountu založí i s `create_host_path: false` (dodatek ADR-0063
  bod 13). Bez `GEXLENS_BACKUP_REPO` je stav „nenastaveno“ bez upozornění, jinak
  upozornění až po 72 h bez snapshotu;
- selhání → upozornění a chyba ve stavu.

Stav patří stroji (`data/local/backup_status.json`) a čte ho `GET /backup/status`.
Upozornění jdou na stdout jako řádky `ALERT: …`; úloha hostitele je pošle na Telegram
tématem Noční údržba. Kód 1 = chyba, 0 = hotovo nebo přeskočeno.
"""

from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import json
import logging
import os
import shlex
import socket
import subprocess
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any, Protocol
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from fastapi import APIRouter, HTTPException
from sqlalchemy import text
from sqlalchemy.engine import URL, make_url
from sqlalchemy.exc import SQLAlchemyError

from gexlens_api.backup import dump_command, dump_env
from gexlens_api.full_backup import EXCLUDED_DIRS, TMP_SUFFIX, write_meta_dir
from gexlens_api.restore import MAINTENANCE_DB, _database_names, _engine, _quote
from gexlens_engine.instance import (
    PEER_URL_KEY,
    InstanceError,
    Role,
    read_instance,
    read_local_object,
    read_machine_file,
    write_local_object,
)

logger = logging.getLogger(__name__)

STATUS_FILE = "backup_status.json"
SKIP_REASON_ENV = "GEXLENS_BACKUP_SKIP_REASON"
REPOSITORY_ENV = "RESTIC_REPOSITORY"
ALERT_PREFIX = "ALERT: "
STALE_AFTER = dt.timedelta(hours=72)
LOCAL_TZ = ZoneInfo("Europe/Prague")

NIGHTLY_TAG = "nightly"
SNAPSHOT_TAG = "snapshot"
# Důvod odmítnutí snímku v roli prohlížení: `ops snapshot` i `POST /instance/requests` (F19b)
SNAPSHOT_ACTIVE_ONLY = "snímek pro synchronizaci dělá jen aktivní stroj (ADR-0063 bod 2)"
# Pojistné dumpy (obnova F3 a úklid níž) retence nemaže (#1800)
PRED_TAG = "pred-obnovou"
RETENTION = ("--keep-daily", "14", "--keep-weekly", "8", "--keep-monthly", "12")
CHECK_SUBSET = "5%"
# Pojistné DB `<db>_pred_*` z výměny DB, které zůstanou vždy (nejnovější)
KEEP_PRED_DATABASES = 2

RESULT_OK = "ok"
RESULT_SKIPPED = "skipped"
RESULT_ERROR = "error"
REASON_VIEWER = "prohlížení"
REASON_UNSET = "nenastaveno"
# Důvody od úlohy hostitele, které upozorní až po 72 h bez snapshotu; jiný důvod
# (třeba neplatná cesta repa) je chyba nastavení a hlásí se hned
WAITING_REASONS = frozenset({"nepřipojeno"})

# Kódy restic ≥ 0.17 (dokumentace „Exit codes“)
RESTIC_EXIT_CODES = {
    10: "repo restic neexistuje",
    11: "repo restic je zamčené jiným během",
    12: "repo restic je založené s heslem (záloha běží bez hesla)",
}


class OpsError(RuntimeError):
    """Krok zálohy selhal; text jde do stavu a do upozornění."""


# ── restic ───────────────────────────────────────────────────────────


def _restic_failure(command: str, returncode: int, stderr: bytes) -> OpsError:
    known = RESTIC_EXIT_CODES.get(returncode)
    lines = [line for line in stderr.decode(errors="replace").splitlines() if line.strip()]
    detail = lines[-1].strip()[:300] if lines else ""
    head = known or f"restic {command} skončil s kódem {returncode}"
    return OpsError(f"{head}: {detail}" if detail else head)


def _summary(stdout: str) -> dict[str, Any]:
    """Souhrn `restic backup --json` (poslední zpráva `summary`)."""
    for line in reversed(stdout.splitlines()):
        try:
            message = json.loads(line)
        except ValueError:
            continue
        if isinstance(message, dict) and message.get("message_type") == "summary":
            return message
    raise OpsError("restic backup nevrátil souhrn zálohy")


def exclude_args(root: PurePosixPath) -> list[str]:
    """Totéž, co úplná záloha F2 vynechává z data/ (`EXCLUDED_DIRS`, `*.tmp`)."""
    args: list[str] = []
    for rel in sorted(EXCLUDED_DIRS):
        args += ["--exclude", str(root / "data" / rel)]
    return [*args, "--exclude", f"*{TMP_SUFFIX}"]


class Repository(Protocol):
    def backup(self, root: PurePosixPath, tag: str) -> dict[str, Any]: ...

    def backup_command(
        self, filename: str, tag: str, command: Sequence[str], env: Mapping[str, str]
    ) -> str: ...

    def verify_dump(self, snapshot_id: str, filename: str) -> None: ...

    def forget(self, *, prune: bool) -> None: ...

    def check(self) -> None: ...


@dataclass(frozen=True)
class Restic:
    """Repo z `RESTIC_REPOSITORY` (prostředí kontejneru), bez hesla.

    Repo na T7 je bez hesla (Rozhodnuto 6. 12. B, dodatek ADR-0063 bod 13). Restic 0.20
    na to nemá proměnnou prostředí, jen přepínač, který musí nést každé volání; s heslem
    z prostředí skončí chybou, repo založené s heslem kódem 12.
    """

    environ: Mapping[str, str]
    binary: str = "restic"
    # Rozšířené volby restic (`-o klíč=hodnota`) pro každé volání; repo serveru přes sftp
    # nese `sftp.args` (`peer_restic`)
    options: tuple[str, ...] = ()

    def _argv(self, args: Sequence[str]) -> list[str]:
        return [self.binary, "--insecure-no-password", *self.options, *args]

    def _run(self, args: Sequence[str], extra_env: Mapping[str, str] | None = None) -> str:
        result = subprocess.run(
            self._argv(args),
            env={**self.environ, **(extra_env or {})},
            capture_output=True,
            check=False,
        )
        if result.returncode != 0:
            raise _restic_failure(args[0], result.returncode, result.stderr)
        return result.stdout.decode(errors="replace")

    def backup(self, root: PurePosixPath, tag: str) -> dict[str, Any]:
        # --ignore-inode: bind mount Docker Desktop nedrží inode mezi kontejnery a restic
        # by jinak každou noc četl celé data/ znovu; změnu pozná z velikosti a mtime
        args = ["backup", str(root), "--json", "--ignore-inode", "--tag", tag]
        return _summary(self._run([*args, *exclude_args(root)]))

    def backup_command(
        self, filename: str, tag: str, command: Sequence[str], env: Mapping[str, str]
    ) -> str:
        """Výstup příkazu jako soubor `/<filename>` v novém snapshotu; vrací jeho id."""
        args = ["backup", "--json", "--tag", tag, "--stdin-filename", filename]
        summary = _summary(self._run([*args, "--stdin-from-command", "--", *command], env))
        return str(summary["snapshot_id"])

    def verify_dump(self, snapshot_id: str, filename: str) -> None:
        """Celé čtení dumpu ze snapshotu (`pg_restore` do /dev/null jako F3, #1566)."""
        dump = subprocess.Popen(
            self._argv(["dump", snapshot_id, f"/{filename}"]),
            env=dict(self.environ),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        assert dump.stdout is not None and dump.stderr is not None
        check = subprocess.run(
            ["pg_restore", f"--file={os.devnull}"],
            stdin=dump.stdout,
            capture_output=True,
            check=False,
        )
        dump.stdout.close()
        dump_stderr = dump.stderr.read()
        dump.wait()
        if dump.returncode != 0:
            raise _restic_failure("dump", dump.returncode, dump_stderr)
        if check.returncode != 0:
            detail = check.stderr.decode(errors="replace").strip()[-300:]
            raise OpsError(f"pg_restore nepřečetl dump {filename} ze snapshotu: {detail}")

    def forget(self, *, prune: bool) -> None:
        args = ["forget", *RETENTION, "--keep-tag", PRED_TAG]
        self._run([*args, "--prune"] if prune else args)

    def check(self) -> None:
        self._run(["check", f"--read-data-subset={CHECK_SUBSET}"])

    def interactive(self, args: Sequence[str]) -> int:
        """Ruční příkaz restic s výstupem do konzole (`peer-restic`); vrací kód restic."""
        return subprocess.run(self._argv(args), env=dict(self.environ), check=False).returncode

    def describe(self) -> dict[str, object]:
        """Id repa, polynom chunkeru a počet snímků; jen čtení bez zámku (F19a #1851)."""
        config = json.loads(self._run(["cat", "config", "--no-lock"]))
        snapshots = json.loads(self._run(["snapshots", "--json", "--no-lock"]))
        return {
            "id": config["id"],
            "chunker_polynomial": config["chunker_polynomial"],
            "snapshots": len(snapshots),
        }


# ── Repo serveru přes sftp z PC (F19a #1851) ──────────────────────────

# compose.peer-sftp.yml připojí z secrets/ jen adresář peer-sftp/ s těmito dvěma soubory
PEER_SFTP_DIR = Path("/run/peer-sftp")
PEER_SFTP_KEY = "id_ed25519"
PEER_SFTP_KNOWN_HOSTS = "known_hosts"
# Uživatel, port a repo v chrootu /srv/restic podle scripts/server/bootstrap.sh (stage_sshd)
PEER_SFTP_USER = "restic"
PEER_SFTP_PORT = 2222
PEER_REPO_PATH = "/repo"


def peer_restic(
    data_dir: Path, environ: Mapping[str, str], *, sftp_dir: Path = PEER_SFTP_DIR
) -> Restic:
    """Repo serveru přes sftp v tailnetu, bez hesla (Rozhodnuto 22. 12. v #1094, 1 A).

    Host je z `peer_url` nastavení stroje, takže adresa serveru má jediný zdroj. `ssh`
    dostane jen klíč a known_hosts z `compose.peer-sftp.yml`: neznámý klíč hostitele
    i dotaz na heslo skončí chybou místo čekání (BatchMode) a ServerAlive ukončí spojení
    do ~1 min po výpadku sítě.
    """
    try:
        settings = read_machine_file(data_dir) or {}
    except InstanceError as exc:
        raise OpsError(f"nastavení stroje nejde přečíst: {exc}") from exc
    peer_url = settings.get(PEER_URL_KEY)
    host = urlsplit(peer_url).hostname if isinstance(peer_url, str) else None
    if not host:
        raise OpsError(
            "chybí peer_url: adresa serveru v nastavení stroje"
            " (PUT /settings/peer_url, ADMIN-MANUAL kap. 14)"
        )
    key = sftp_dir / PEER_SFTP_KEY
    known_hosts = sftp_dir / PEER_SFTP_KNOWN_HOSTS
    for path in (key, known_hosts):
        if not path.is_file() or path.stat().st_size == 0:
            raise OpsError(
                f"chybí {path}: klíč a known_hosts pro sftp na server zakládá vlastník"
                " do secrets/peer-sftp/ (ADMIN-MANUAL kap. 14)"
            )
    ssh_args = [
        "-i",
        str(key),
        "-o",
        "IdentitiesOnly=yes",
        "-o",
        f"UserKnownHostsFile={known_hosts}",
        "-o",
        "StrictHostKeyChecking=yes",
        "-o",
        "BatchMode=yes",
        "-o",
        "ServerAliveInterval=15",
        "-o",
        "ServerAliveCountMax=4",
    ]
    # Dvě lomítka: absolutní cesta v chrootu (dokumentace restic, „SFTP“)
    repository = f"sftp://{PEER_SFTP_USER}@{host}:{PEER_SFTP_PORT}/{PEER_REPO_PATH}"
    return Restic(
        {**environ, REPOSITORY_ENV: repository},
        options=("-o", f"sftp.args={shlex.join(ssh_args)}"),
    )


# ── Pojistné DB z výměny DB (#1800) ───────────────────────────────────


class Databases(Protocol):
    def pred_names(self) -> list[str]: ...

    def dump_command(self, name: str) -> tuple[list[str], dict[str, str]]: ...

    def drop(self, name: str) -> None: ...


@dataclass(frozen=True)
class PostgresDatabases:
    database_url: str

    def _admin_url(self) -> URL:
        return make_url(self.database_url).set(database=MAINTENANCE_DB)

    def pred_names(self) -> list[str]:
        prefix = f"{make_url(self.database_url).database}_pred_"
        engine = _engine(self._admin_url())
        try:
            with engine.connect() as connection:
                return _database_names(connection, prefix)
        finally:
            engine.dispose()

    def dump_command(self, name: str) -> tuple[list[str], dict[str, str]]:
        url = make_url(self.database_url).set(database=name)
        rendered = url.render_as_string(hide_password=False)
        return dump_command(rendered), dump_env(rendered)

    def drop(self, name: str) -> None:
        # Bez FORCE: pojistnou DB nikdo nepoužívá; když ano, ať to skončí chybou
        engine = _engine(self._admin_url(), autocommit=True)
        try:
            with engine.connect() as connection:
                connection.execute(text(f"DROP DATABASE {_quote(name)}"))
        finally:
            engine.dispose()


@dataclass(frozen=True)
class Cleanup:
    dropped: list[str]
    kept: list[str]
    errors: list[str]


def cleanup_pred_databases(
    databases: Databases, repository: Repository, keep: int = KEEP_PRED_DATABASES
) -> Cleanup:
    """Pojistné DB starší než `keep` nejnovějších: dump do repa, ověření, teprve pak DROP.

    Jména nesou čas výměny (`<db>_pred_YYYYMMDD_HHMMSS`), řadí se tedy podle stáří.
    Bez ověřeného dumpu v repu DB zůstane a chyba jde do upozornění.
    """
    names = sorted(databases.pred_names())
    old, kept = (names[:-keep], names[-keep:]) if keep > 0 else (names, [])
    dropped: list[str] = []
    errors: list[str] = []
    for name in old:
        filename = f"{name}.dump"
        try:
            command, env = databases.dump_command(name)
            snapshot_id = repository.backup_command(filename, PRED_TAG, command, env)
            repository.verify_dump(snapshot_id, filename)
            databases.drop(name)
        except (OpsError, SQLAlchemyError, OSError, ValueError) as exc:
            logger.error("Pojistná DB %s zůstává: %s", name, exc)
            errors.append(f"{name}: {exc}")
            continue
        logger.info("Pojistná DB %s uložena do repa (snapshot %s) a odstraněna", name, snapshot_id)
        dropped.append(name)
    return Cleanup(dropped, kept, errors)


# ── Stav ─────────────────────────────────────────────────────────────


def _iso(moment: dt.datetime) -> str:
    return moment.astimezone(dt.UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def _parse(value: object) -> dt.datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=dt.UTC)


def is_stale(status: Mapping[str, object], now: dt.datetime) -> bool:
    """Víc než 72 h bez snapshotu od chvíle, kdy se zálohovat mělo.

    `since` = první běh, který zálohovat měl (aktivní stroj s nastaveným repem);
    přechod z prohlížení nebo z „nenastaveno“ tak nehlásí starý snapshot hned.
    """
    since = _parse(status.get("since"))
    if since is None:
        return False
    last = _parse(status.get("last_success"))
    baseline = max(since, last) if last is not None else since
    return now - baseline > STALE_AFTER


def _last_snapshot_text(status: Mapping[str, object], now: dt.datetime) -> str:
    last = _parse(status.get("last_success"))
    if last is None:
        return "zatím žádný snapshot"
    hours = (now - last).total_seconds() / 3600
    local = last.astimezone(LOCAL_TZ)
    return f"poslední snapshot {local:%d. %m. %H:%M} ({hours:.0f} h)"


def read_status(data_dir: Path) -> dict[str, object]:
    return read_local_object(data_dir, STATUS_FILE) or {}


def _next_status(
    previous: Mapping[str, object],
    *,
    now: dt.datetime,
    result: str,
    reason: str | None,
    duration_s: float,
    summary: Mapping[str, Any] | None = None,
    warning: str | None = None,
) -> dict[str, object]:
    expected = reason not in (REASON_VIEWER, REASON_UNSET)
    status: dict[str, object] = {
        "machine": socket.gethostname(),
        "result": result,
        "reason": reason,
        "last_run": _iso(now),
        "duration_s": round(duration_s, 1),
        "since": (previous.get("since") or _iso(now)) if expected else None,
        # Údaje posledního úspěšného snapshotu přežijí přeskočené a chybné noci
        "last_success": previous.get("last_success"),
        "snapshot_id": previous.get("snapshot_id"),
        "added_bytes": previous.get("added_bytes"),
        "total_bytes": previous.get("total_bytes"),
        "warning": warning,
    }
    if summary is not None:
        status.update(
            last_success=_iso(now),
            snapshot_id=summary.get("snapshot_id"),
            added_bytes=summary.get("data_added"),
            total_bytes=summary.get("total_bytes_processed"),
        )
    return status


# ── Noční záloha ─────────────────────────────────────────────────────


@dataclass(frozen=True)
class Outcome:
    status: dict[str, object]
    alerts: list[str]

    @property
    def exit_code(self) -> int:
        return 1 if self.status["result"] == RESULT_ERROR else 0


def snapshot_root(data_dir: Path) -> PurePosixPath:
    """Kořen snímku = rodič datového adresáře (`/snapshot/data` → `/snapshot`)."""
    if data_dir.name != "data" or data_dir.parent == data_dir.parent.parent:
        raise OpsError(
            f"GEXLENS_DATA_DIR {data_dir} není `<kořen snímku>/data` — služba ops v compose.yml"
        )
    return PurePosixPath(data_dir.parent.as_posix())


def run_nightly(
    data_dir: Path,
    environ: Mapping[str, str],
    *,
    now: dt.datetime,
    repository: Repository,
    databases: Databases,
    make_meta: Callable[[PurePosixPath], None],
    clock: Callable[[], float] = time.monotonic,
) -> Outcome:
    started = clock()
    alerts: list[str] = []
    try:
        previous = read_status(data_dir)
    except InstanceError as exc:
        # Poškozený stav nesmí zálohu zastavit; přepíše ho tento běh
        alerts.append(f"Noční záloha: stav {STATUS_FILE} nejde přečíst ({exc}); zapisuje se znovu.")
        previous = {}

    def finish(result: str, reason: str | None, **extra: Any) -> Outcome:
        status = _next_status(
            previous, now=now, result=result, reason=reason, duration_s=clock() - started, **extra
        )
        write_local_object(data_dir, STATUS_FILE, status)
        return Outcome(status, alerts)

    try:
        role = read_instance(data_dir).role
    except InstanceError as exc:
        # Jako úlohy hostitele F25 (Rozhodnuto 3. 12., 2 A): upozornit a zálohovat
        alerts.append(f"Noční záloha: roli stroje nejde přečíst ({exc}); zálohuje jako aktivní.")
        role = Role.ACTIVE
    if role is Role.VIEWER:
        logger.info("Stroj je v prohlížení — noční záloha se přeskakuje (ADR-0063 bod 2)")
        return finish(RESULT_SKIPPED, REASON_VIEWER)

    reason = environ.get(SKIP_REASON_ENV, "").strip()
    if reason == REASON_UNSET:
        logger.info("GEXLENS_BACKUP_REPO není nastavené — noční záloha se přeskakuje")
        return finish(RESULT_SKIPPED, reason)
    if reason in WAITING_REASONS:
        outcome = finish(RESULT_SKIPPED, reason)
        logger.info("Repo restic: %s — noční záloha se přeskakuje", reason)
        if is_stale(outcome.status, now):
            alerts.append(
                f"Noční záloha restic neproběhla ({reason}); "
                f"{_last_snapshot_text(outcome.status, now)}."
            )
        return outcome
    if reason:
        alerts.append(f"Noční záloha restic: {reason}.")
        return finish(RESULT_ERROR, reason)

    def failed(exc: Exception, summary: Mapping[str, Any] | None = None) -> Outcome:
        if isinstance(exc, OpsError):
            text = str(exc)
        else:
            logger.exception("Noční záloha selhala")
            text = f"{type(exc).__name__}: {exc}"
        alerts.append(f"Noční záloha restic selhala: {text}")
        # Snapshot, který už vznikl, platí dál i při chybě retence nebo kontroly
        return finish(RESULT_ERROR, text, summary=summary)

    try:
        if not environ.get(REPOSITORY_ENV):
            raise OpsError(f"{REPOSITORY_ENV} chybí — repo připojuje compose.backup-repo.yml")
        root = snapshot_root(data_dir)
        logger.info("Noční záloha: dump PG, konfigurace a manifest do %s", root)
        make_meta(root)
        logger.info("Noční záloha: restic backup %s", root)
        summary = repository.backup(root, NIGHTLY_TAG)
    except (OSError, ValueError, RuntimeError, SQLAlchemyError) as exc:
        return failed(exc)
    try:
        sunday = now.astimezone(LOCAL_TZ).weekday() == 6
        repository.forget(prune=sunday)
        if sunday:
            repository.check()
    except (OSError, ValueError, RuntimeError) as exc:
        return failed(exc, summary)

    warning = None
    try:
        cleanup = cleanup_pred_databases(databases, repository)
    except (SQLAlchemyError, OSError) as exc:
        warning = f"úklid pojistných DB selhal: {exc}"
    else:
        if cleanup.errors:
            warning = "pojistné DB zůstaly: " + "; ".join(cleanup.errors)
    if warning is not None:
        alerts.append(f"Noční záloha: {warning}")
    logger.info(
        "Noční záloha hotová: snapshot %s, přidáno %s B, celkem %s B",
        summary.get("snapshot_id"),
        summary.get("data_added"),
        summary.get("total_bytes_processed"),
    )
    return finish(RESULT_OK, None, summary=summary, warning=warning)


def run_snapshot(
    data_dir: Path,
    environ: Mapping[str, str],
    *,
    repository: Repository,
    make_meta: Callable[[PurePosixPath], None],
) -> str:
    """Snímek teď (#1851): kroky 1–2 noční zálohy s tagem `snapshot`; vrací id."""
    if read_instance(data_dir).role is not Role.ACTIVE:
        raise OpsError(SNAPSHOT_ACTIVE_ONLY)
    if not environ.get(REPOSITORY_ENV):
        raise OpsError(f"{REPOSITORY_ENV} chybí — snímek nemá kam zapsat")
    root = snapshot_root(data_dir)
    make_meta(root)
    return str(repository.backup(root, SNAPSHOT_TAG)["snapshot_id"])


# ── API ──────────────────────────────────────────────────────────────


def build_backup_status_router(data_dir: Path) -> APIRouter:
    """`GET /backup/status` bez tokenu: jen časy, velikosti a výsledek, žádná data."""
    router = APIRouter(prefix="/backup", tags=["backup"])

    @router.get("/status")
    def backup_status() -> dict[str, object]:
        """Stav noční zálohy tohoto stroje (#1804); zobrazení v UI je #1852."""
        try:
            status = read_status(data_dir)
        except InstanceError as exc:
            raise HTTPException(503, "Stav zálohy nejde přečíst — viz log ops") from exc
        if not status:
            return {"machine": socket.gethostname(), "result": None, "stale": False}
        return {**status, "stale": is_stale(status, dt.datetime.now(dt.UTC))}

    return router


# ── CLI ──────────────────────────────────────────────────────────────


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m gexlens_api.ops",
        description="Noční záloha a snímek do repa restic (F7a #1804), repo serveru (F19a #1851).",
    )
    parser.add_argument("job", choices=["nightly", "snapshot", "peer-check", "peer-restic"])
    parser.add_argument(
        "restic_args",
        nargs=argparse.REMAINDER,
        help="jen u peer-restic: příkaz restic nad repem serveru (init, snapshots, unlock…)",
    )
    args = parser.parse_args(argv)
    if bool(args.restic_args) != (args.job == "peer-restic"):
        parser.error("argumenty restic patří jen k peer-restic a ten je potřebuje")
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")

    from gexlens_engine.config import load_settings

    settings = load_settings()
    data_dir = Path(settings.data_dir)
    repository = Restic(os.environ)

    def make_meta(root: PurePosixPath) -> None:
        asyncio.run(write_meta_dir(settings.database_url, data_dir, Path(str(root)), os.environ))

    if args.job in ("peer-check", "peer-restic"):
        try:
            peer = peer_restic(data_dir, os.environ)
            if args.job == "peer-restic":
                # Ruční správa repa serveru (založení `init`, `unlock`) s volbami ssh
                # z jednoho místa; ADMIN-MANUAL kap. 14 „Repo serveru a sftp z PC“
                return peer.interactive(args.restic_args)
            print(json.dumps(peer.describe()))
        except (OpsError, ValueError, KeyError) as exc:
            print(f"Repo serveru nejde přečíst: {exc}", file=sys.stderr)
            return 1
        return 0

    if args.job == "snapshot":
        try:
            snapshot_id = run_snapshot(
                data_dir, os.environ, repository=repository, make_meta=make_meta
            )
        except (OpsError, OSError, ValueError, RuntimeError) as exc:
            print(f"Snímek selhal: {exc}", file=sys.stderr)
            return 1
        print(json.dumps({"snapshot_id": snapshot_id}))
        return 0

    outcome = run_nightly(
        data_dir,
        os.environ,
        now=dt.datetime.now(dt.UTC),
        repository=repository,
        databases=PostgresDatabases(settings.database_url),
        make_meta=make_meta,
    )
    for alert in outcome.alerts:
        print(ALERT_PREFIX + " ".join(alert.split()), flush=True)
    return outcome.exit_code


if __name__ == "__main__":
    sys.exit(main())
