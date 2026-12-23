"""Snímek teď na serveru z požadavku sync_snapshot (F19b #2067) — `scripts/sync-snapshot.ps1`.

Pester v repu není (viz test_docker_host_lib), proto pytest volá pwsh nad čistými funkcemi
rozhodnutí (`Resolve-SnapshotStart`, `Resolve-SnapshotResult` v `scripts/lib/DockerHost.ps1`),
kontroluje jednotky systemd a bootstrap a na Linuxu (CI) projde celý skript s náhradním
`docker` v PATH a náhradním API, které zaznamená zápisy stavu požadavku.
Bez pwsh se přeskočí; runner CI ho má.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any

import pytest

REPO = Path(__file__).resolve().parents[2]
LIB = REPO / "scripts" / "lib"
SCRIPT = REPO / "scripts" / "sync-snapshot.ps1"
SYSTEMD = REPO / "scripts" / "systemd"
PWSH = shutil.which("pwsh")
SNAPSHOT_ID = "4f" * 32

needs_pwsh = pytest.mark.skipif(PWSH is None, reason="pwsh není v PATH")


def _pwsh(body: str) -> Any:
    """Dot-source knihoven, spustí `body` a vrátí jeho výstup převedený z JSON."""
    script = (
        "$ErrorActionPreference = 'Stop'\n"
        "[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)\n"
        f". '{LIB / 'GlobexClock.ps1'}'\n"
        f". '{LIB / 'DockerHost.ps1'}'\n"
        f"{body} | ConvertTo-Json -Compress -Depth 4\n"
    )
    assert PWSH is not None
    done = subprocess.run(
        [PWSH, "-NoProfile", "-NonInteractive", "-Command", script],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=120,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


def _request(state: str = "pending", **extra: Any) -> dict[str, Any]:
    return {
        "id": "abc123",
        "kind": "sync_snapshot",
        "state": state,
        "requested_at": "2026-12-23T18:00:00Z",
        "updated_at": "2026-12-23T18:00:00Z",
        "detail": None,
        **extra,
    }


def _ps_value(value: Any) -> str:
    if value is None:
        return "$null"
    quoted = json.dumps(value, ensure_ascii=False).replace("'", "''")
    return f"('{quoted}' | ConvertFrom-Json)"


def _ps_strings(values: list[str]) -> str:
    return "@(" + ", ".join("'" + v.replace("'", "''") + "'" for v in values) + ")"


# ── Rozhodnutí na startu služby ─────────────────────────────────────────


@needs_pwsh
@pytest.mark.parametrize(
    ("request_", "busy", "action", "detail_part"),
    [
        (None, [], "none", None),
        (_request("done", detail=SNAPSHOT_ID), [], "none", None),
        (_request("failed"), [], "none", None),
        (_request(kind="ibkr_login"), [], "none", None),
        (_request(id=""), [], "none", None),
        # systemd druhý běh téže služby nepustí: running na startu = přerušený běh
        (_request("running"), [], "interrupted", "přerušen"),
        (_request("running"), ["gex-ops-snapshot"], "interrupted", "přerušen"),
        (_request(), ["gex-ops-nightly"], "busy", "noční záloha"),
        (_request(), ["gex-ops-snapshot"], "busy", "jiný snímek"),
        (_request(), [], "run", None),
        (_request(), ["gex-ops-jiny"], "run", None),
    ],
)
def test_start_sluzby_snimku(
    request_: Any, busy: list[str], action: str, detail_part: str | None
) -> None:
    result = _pwsh(f"Resolve-SnapshotStart {_ps_value(request_)} {_ps_strings(busy)}")
    assert result["Action"] == action
    if detail_part is None:
        assert result["Detail"] is None
    else:
        assert detail_part in result["Detail"]


# ── Výsledek ops snapshot → stav požadavku ──────────────────────────────

_LOG = "INFO gexlens_api.full_backup: dump PG\n"
_VIEWER = "snímek pro synchronizaci dělá jen aktivní stroj (ADR-0063 bod 2)"


@needs_pwsh
@pytest.mark.parametrize(
    ("exit_code", "out", "err", "expected"),
    [
        (0, json.dumps({"snapshot_id": SNAPSHOT_ID}) + "\n", _LOG, ("done", SNAPSHOT_ID)),
        # id ze stdout bez okolního textu; jiný tvar je chyba, ne done s nesmyslem
        (0, "", _LOG, ("failed", "ops snapshot nevrátil id snímku: ")),
        (0, '{"snapshot_id": "zkraceny"}', "", ("failed", 'nevrátil id snímku: {"snapshot_id"')),
        (
            1,
            "",
            f"{_LOG}Snímek selhal: {_VIEWER}\n",
            ("failed", _VIEWER),
        ),
        (
            1,
            "",
            "Snímek selhal: repo restic je zamčené jiným během: unable to create lock\n",
            ("failed", "repo restic je zamčené jiným během: unable to create lock"),
        ),
        (
            125,
            "",
            "Error response from daemon: Conflict. The container name is already in use\n",
            ("failed", "ops snapshot skončil s kódem 125: Error response from daemon"),
        ),
        (-1, "", "docker run: bez odpovědi do 3600 s", ("failed", "nedoběhl do 60 min")),
        (-1, "", "An error occurred trying to start process 'docker'", ("failed", "docker nejde")),
    ],
)
def test_vysledek_snimku(exit_code: int, out: str, err: str, expected: tuple[str, str]) -> None:
    out_ps = out.replace("'", "''")
    err_ps = err.replace("'", "''")
    result = _pwsh(f"Resolve-SnapshotResult {exit_code} '{out_ps}' '{err_ps}' 60")
    assert result["State"] == expected[0]
    assert expected[1] in result["Detail"]


# ── Jednotky systemd a bootstrap ────────────────────────────────────────


def test_jednotky_snimku_a_bootstrap() -> None:
    path_unit = (SYSTEMD / "gexlens-sync-snapshot.path").read_text(encoding="utf-8")
    service = (SYSTEMD / "gexlens-sync-snapshot.service").read_text(encoding="utf-8")
    assert "PathChanged=/srv/gexlens/data/local/requests/sync_snapshot.json" in path_unit
    assert "Unit=gexlens-sync-snapshot.service" in path_unit
    # enable zapne i start služby po startu systému: uzavře požadavek přerušený restartem
    assert "Also=gexlens-sync-snapshot.service" in path_unit
    assert "WantedBy=multi-user.target" in service
    assert "Type=oneshot" in service
    assert "User=gex" in service
    assert "Requires=docker.service" in service
    assert "ExecStart=/usr/bin/pwsh -NoProfile -File /srv/gexlens/scripts/sync-snapshot.ps1" in (
        service
    )
    # systemd nesmí skript zabít dřív, než zapíše výsledek po vlastních limitech
    script = SCRIPT.read_text(encoding="utf-8")
    assert "[int]$RunTimeoutMinutes = 60," in script
    assert "[int]$ApiWaitMinutes = 5," in script
    assert "[int]$MaxRounds = 2" in script
    assert "TimeoutStartSec=140min" in service
    assert 140 >= 2 * 60 + 5 + 10
    # vlastní zápisy stavu a opakovaný POST nesmí .path vyřadit limitem startů
    assert "StartLimitIntervalSec=0" in service
    bootstrap = (REPO / "scripts" / "server" / "bootstrap.sh").read_text(encoding="utf-8")
    enabled = next(
        line for line in bootstrap.splitlines() if line.startswith("readonly UNITS_ENABLE=")
    )
    assert "gexlens-sync-snapshot.path" in enabled.split("(", 1)[1].split(")", 1)[0].split()


def test_skript_snimku_spousti_jen_ops_a_gateway_nechava() -> None:
    script = SCRIPT.read_text(encoding="utf-8")
    code = [line for line in script.splitlines() if not line.lstrip().startswith("#")]
    # Na Gateway a ostatní služby skript nesahá (pravidlo Gateway, AGENTS.md)
    assert not [line for line in code if "ib-gateway" in line]
    assert not [line for line in code if "'up'" in line or "'restart'" in line or "'stop'" in line]
    joined = "\n".join(code)
    assert (
        "@('run', '--rm', '--no-deps', '-T', '--name', $opsContainer, 'ops', 'python', '-m', "
        "'gexlens_api.ops', 'snapshot')" in joined
    )
    assert "$opsContainer = 'gex-ops-snapshot'" in joined
    assert "(Join-Path $repo 'compose.server.yml')" in joined
    # revize image běžícího API, ne lokální latest (#1939)
    assert "$image = Get-RunningImage $ApiContainer" in joined
    assert "$env:GEXLENS_OPS_IMAGE = $image" in joined


# ── Celý průchod skriptu (jen Linux, CI) ────────────────────────────────
# Kopie skriptu a knihoven v dočasném „repu“ s náhradním `docker` v PATH. Náhradní API na
# náhodném portu zaznamená každý `PUT /instance/requests/sync_snapshot` (token z prostředí).

FAKE_DOCKER = r"""#!/bin/sh
echo "$*" >> "$FAKE_DIR/docker.log"
case "$1" in
  ps) [ -f "$FAKE_DIR/busy" ] && cat "$FAKE_DIR/busy"; exit 0 ;;
  inspect) echo "sha256:obraz-api" ;;
  rm) exit 0 ;;
  compose)
    echo "image=$GEXLENS_OPS_IMAGE" >> "$FAKE_DIR/docker.log"
    if [ -f "$FAKE_DIR/fail" ]; then
      echo "INFO gexlens_api.ops: start" >&2
      cat "$FAKE_DIR/fail" >&2
      exit 1
    fi
    echo "INFO gexlens_api.full_backup: dump PG" >&2
    printf '{"snapshot_id": "%s"}\n' "$FAKE_SNAPSHOT_ID"
    exit 0 ;;
  *) echo "neočekávané volání docker $*" >&2; exit 3 ;;
esac
"""


class _Api(BaseHTTPRequestHandler):
    calls: list[dict[str, Any]] = []
    #: Po `done` zapíše nový čekající požadavek: POST mezi výsledkem a koncem služby
    after_done: list[tuple[Path, dict[str, Any]]] = []

    def do_GET(self) -> None:  # noqa: N802 — jméno metody dává http.server
        self.send_response(200 if self.path == "/health" else 404)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_PUT(self) -> None:  # noqa: N802
        length = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(length).decode("utf-8"))
        type(self).calls.append(
            {"path": self.path, "token": self.headers.get("X-GEXLens-Token"), **body}
        )
        if body.get("state") == "done" and type(self).after_done:
            target, request_ = type(self).after_done.pop()
            target.write_text(json.dumps(request_), encoding="utf-8")
        payload = json.dumps(body).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return


FakeApi = tuple[str, list[dict[str, Any]], list[tuple[Path, dict[str, Any]]]]


@pytest.fixture
def fake_api() -> Iterator[FakeApi]:
    calls: list[dict[str, Any]] = []
    after_done: list[tuple[Path, dict[str, Any]]] = []
    handler = type("Api", (_Api,), {"calls": calls, "after_done": after_done})
    server = HTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}", calls, after_done
    finally:
        server.shutdown()
        server.server_close()


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="služba snímku je jen pro Linux")
@needs_pwsh
def test_pruchody_skriptu_snimku(tmp_path: Path, fake_api: FakeApi) -> None:
    api_base, calls, after_done = fake_api
    repo = tmp_path / "repo"
    (repo / "scripts").mkdir(parents=True)
    shutil.copy2(SCRIPT, repo / "scripts" / SCRIPT.name)
    shutil.copytree(LIB, repo / "scripts" / "lib")
    requests_dir = repo / "data" / "local" / "requests"
    requests_dir.mkdir(parents=True)
    fake = tmp_path / "fake"
    fake.mkdir()
    docker = fake / "docker"
    docker.write_text(FAKE_DOCKER, encoding="utf-8")
    docker.chmod(0o755)
    env = {key: value for key, value in os.environ.items() if not key.startswith("GEXLENS_")}
    env.update(
        PATH=f"{fake}{os.pathsep}{os.environ['PATH']}",
        FAKE_DIR=str(fake),
        FAKE_SNAPSHOT_ID=SNAPSHOT_ID,
        GEXLENS_API_TOKEN="tok",
        # spuštění přes systemd (ručně skript bez INVOCATION_ID odmítne)
        INVOCATION_ID="test",
    )
    target = requests_dir / "sync_snapshot.json"

    def run(
        request_: dict[str, Any] | None, *extra: str, systemd: bool = True
    ) -> subprocess.CompletedProcess[str]:
        calls.clear()
        (fake / "docker.log").unlink(missing_ok=True)
        if request_ is None:
            target.unlink(missing_ok=True)
        else:
            target.write_text(json.dumps(request_), encoding="utf-8")
        assert PWSH is not None
        return subprocess.run(
            [PWSH, "-NoProfile", "-File", str(repo / "scripts" / SCRIPT.name)]
            + ["-ApiBase", api_base, "-ApiWaitMinutes", "0", *extra],
            capture_output=True,
            text=True,
            encoding="utf-8",
            env=env if systemd else {k: v for k, v in env.items() if k != "INVOCATION_ID"},
            timeout=180,
            check=False,
        )

    def docker_log() -> list[str]:
        log = fake / "docker.log"
        return log.read_text(encoding="utf-8").splitlines() if log.exists() else []

    def states(ids: frozenset[str] = frozenset({"abc123"})) -> list[tuple[str, str | None]]:
        assert {call["path"] for call in calls} <= {"/instance/requests/sync_snapshot"}
        assert {call["token"] for call in calls} <= {"tok"}
        assert {call["id"] for call in calls} <= ids
        return [(call["state"], call["detail"]) for call in calls]

    def composes() -> list[str]:
        return [line for line in docker_log() if line.startswith("compose ")]

    # Bez požadavku a s uzavřeným požadavkem (spustí ho i vlastní zápis stavu): nic
    for idle in (None, _request("done", detail=SNAPSHOT_ID)):
        quiet = run(idle)
        assert quiet.returncode == 0, quiet.stdout + quiet.stderr
        assert calls == []
        assert docker_log() == []

    # Čekající požadavek: running, ops v revizi image běžícího API, done s id snímku
    ok = run(_request())
    assert ok.returncode == 0, ok.stdout + ok.stderr
    assert states() == [("running", "snímek běží"), ("done", SNAPSHOT_ID)]
    log = docker_log()
    compose = next(line for line in log if line.startswith("compose "))
    assert compose.endswith(
        "run --rm --no-deps -T --name gex-ops-snapshot ops python -m gexlens_api.ops snapshot"
    )
    assert "/compose.server.yml" in compose
    assert "image=sha256:obraz-api" in log
    assert "rm -f gex-ops-snapshot" in log  # zbytek přerušeného běhu by run --name odmítl

    # ops odmítne (role prohlížení, zamčené repo): failed s důvodem z ops
    (fake / "fail").write_text(
        "Snímek selhal: snímek pro synchronizaci dělá jen aktivní stroj (ADR-0063 bod 2)\n",
        encoding="utf-8",
    )
    refused = run(_request())
    assert refused.returncode == 1
    assert states() == [
        ("running", "snímek běží"),
        ("failed", "snímek pro synchronizaci dělá jen aktivní stroj (ADR-0063 bod 2)"),
    ]
    (fake / "fail").unlink()

    # Běží noční záloha: failed hned, ops se nespustí a repo zůstane beze změny
    (fake / "busy").write_text("gex-ops-nightly\n", encoding="utf-8")
    busy = run(_request())
    assert busy.returncode == 1
    assert [state for state, _ in states()] == ["failed"]
    assert "noční záloha" in str(states()[0][1])
    assert composes() == []
    (fake / "busy").unlink()

    # Požadavek running na startu = přerušený běh: zbylý kontejner pryč, failed, žádný snímek
    interrupted = run(_request("running"))
    assert interrupted.returncode == 1
    assert [state for state, _ in states()] == ["failed"]
    assert "přerušen" in str(states()[0][1])
    assert docker_log()[-1] == "rm -f gex-ops-snapshot"
    assert composes() == []

    # Nový požadavek mezi výsledkem a koncem služby (systemd spuštění sloučil): týž běh ho vezme
    after_done.append((target, _request(id="def456", requested_at="2026-12-23T18:05:00Z")))
    rounds = run(_request())
    assert rounds.returncode == 0, rounds.stdout + rounds.stderr
    assert [(call["id"], call["state"]) for call in calls] == [
        ("abc123", "running"),
        ("abc123", "done"),
        ("def456", "running"),
        ("def456", "done"),
    ]
    assert len(composes()) == 2

    # Ručně bez systemd odmítne: běžící snímek by vzal jako přerušený a zabil ho
    manual = run(_request("running"), systemd=False)
    assert manual.returncode == 1
    assert "systemctl start gexlens-sync-snapshot.service" in manual.stdout
    assert calls == []
    assert docker_log() == []

    # Nanečisto (i ručně): rozhodnutí a příkaz ops, stav požadavku ani snímek beze změny
    dry = run(_request(), "-WhatIf", systemd=False)
    assert dry.returncode == 0, dry.stdout + dry.stderr
    assert "WhatIf: GEXLENS_OPS_IMAGE=sha256:obraz-api docker compose" in dry.stdout
    assert calls == []
    assert composes() == []
    assert json.loads(target.read_text(encoding="utf-8"))["state"] == "pending"
