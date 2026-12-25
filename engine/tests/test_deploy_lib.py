"""Rozhodovací logika nasazení (#1807, F10a) a aktualizace PC na verzi serveru (#2006, F10c).

`scripts/lib/Deploy.ps1`, `deploy-server.ps1` a `update-pc-to-peer.ps1`. Pester v repu není (viz
test_docker_host_lib), proto pytest volá pwsh nad čistými funkcemi: tag (`latest` | `sha-<7>`), pin
revize včetně `GEXLENS_NEWS_TAG`, brána pauzy Globexu, návrat enginu, ověření služeb z `docker
inspect`, nové spuštění po pullu (#1968), příkaz pro server, cíl ze serveru, role a checkout PC.
`deploy-server.ps1` se pouští celý s falešným `ssh` v PATH: mimo pauzu bez -Force se na server
nepřipojí. `update-pc-to-peer.ps1` se pouští celý s falešným `git` a `docker` v PATH
a falešným API PC i serveru na lokálním portu. Bez pwsh (lokální Linux bez PowerShellu)
se přeskočí; runner CI ho má.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

REPO = Path(__file__).resolve().parents[2]
LIB = REPO / "scripts" / "lib"
DEPLOY_SERVER = REPO / "scripts" / "deploy-server.ps1"
UPDATE_PC = REPO / "scripts" / "update-pc-to-peer.ps1"
PWSH = shutil.which("pwsh")

pytestmark = pytest.mark.skipif(PWSH is None, reason="pwsh není v PATH")

SHA40 = "8e122b7e32972f81bb62851d900702b8848b856d"


def _pwsh(body: str) -> Any:
    """Dot-source knihoven, spustí `body` a vrátí jeho výstup převedený z JSON."""
    script = (
        "$ErrorActionPreference = 'Stop'\n"
        "[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)\n"
        f". '{LIB / 'GlobexClock.ps1'}'\n"
        f". '{LIB / 'DockerHost.ps1'}'\n"
        f". '{LIB / 'Deploy.ps1'}'\n"
        f"ConvertTo-Json -Compress -Depth 4 -InputObject @({body})\n"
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


def _pwsh_error(body: str) -> str:
    """Spustí `body`, které musí skončit výjimkou; vrátí její text."""
    script = (
        "$ErrorActionPreference = 'Stop'\n"
        "[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)\n"
        f". '{LIB / 'Deploy.ps1'}'\n"
        f"try {{ {body} | Out-Null; 'BEZ CHYBY' }} catch {{ \"CHYBA: $($_.Exception.Message)\" }}\n"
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
    return done.stdout.strip()


# ── tag ────────────────────────────────────────────────────────────────────────


def test_tag_latest_and_sha() -> None:
    assert _pwsh("Resolve-DeployTag 'latest'") == [{"Tag": "latest", "Revision": None}]
    assert _pwsh("Resolve-DeployTag 'sha-8e122b7'") == [
        {"Tag": "sha-8e122b7", "Revision": "8e122b7"}
    ]


@pytest.mark.parametrize(
    "tag",
    [
        "",
        "Latest",
        "sha-8E122B7",  # images.yml dává malá písmena
        "sha-8e122b",  # 6 znaků
        "sha-8e122b7e",  # 8 znaků: tag v GHCR je vždy 7 (format=short)
        "8e122b7",
        "v1.0",
        "latest; rm -rf /",  # jde do příkazu vzdáleného shellu
        "sha-8e122b7 && reboot",
    ],
)
def test_invalid_tag_is_refused(tag: str) -> None:
    assert _pwsh_error(f"Resolve-DeployTag '{tag}'").startswith("CHYBA: Neplatný tag")


# ── pin revize (#1393) ─────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("lines", "expected"),
    [
        (["GEXLENS_NEWS_TAG=sha-7d0cf01"], ["GEXLENS_NEWS_TAG"]),  # #1807: dřív prošlo
        (["GEXLENS_IMAGE_TAG=sha-8e122b7"], ["GEXLENS_IMAGE_TAG"]),
        (["export GEXLENS_ENGINE_TAG = sha-8e122b7"], ["GEXLENS_ENGINE_TAG"]),
        (
            ["  GEXLENS_API_TAG=x", "GEXLENS_FRONTEND_TAG=y"],
            ["GEXLENS_API_TAG", "GEXLENS_FRONTEND_TAG"],
        ),
        (["# GEXLENS_IMAGE_TAG=sha-8e122b7"], []),  # zakomentovaný pin
        (["GEXLENS_IMAGE_TAG="], []),  # prázdná hodnota = compose vezme latest
        (["GEXLENS_OPS_IMAGE=sha256:abc", "GEXLENS_PG_PASSWORD=tajne"], []),  # nejsou piny
        ([], []),
    ],
)
def test_pins_from_env_file(lines: list[str], expected: list[str]) -> None:
    array = "@(" + ", ".join(f"'{line}'" for line in lines) + ")"
    assert _pwsh(f"Get-ImagePins -EnvFileLines {array}") == expected


def test_pins_from_process_environment_and_names_only() -> None:
    found = _pwsh(
        "Get-ImagePins -EnvFileLines @('GEXLENS_NEWS_TAG=sha-1111111') "
        "-Environment @{ GEXLENS_ENGINE_TAG = 'sha-2222222'; GEXLENS_API_TAG = ' '; PATH = 'x' }"
    )
    # jen jména, seřazená a bez opakování; hodnota z mezer pin není
    assert found == ["GEXLENS_ENGINE_TAG", "GEXLENS_NEWS_TAG"]
    assert not any("sha-" in name for name in found)


def test_pin_vars_cover_every_tag_variable_in_compose() -> None:
    """Každá proměnná tagu image v compose.yml je v pojistce (DRY: jeden seznam)."""
    compose = (REPO / "compose.yml").read_text(encoding="utf-8")
    in_compose = set(re.findall(r"\$\{(GEXLENS_[A-Z]+_TAG)", compose))
    assert in_compose
    assert in_compose <= set(_pwsh("Get-DeployPinVars"))


# ── služby ─────────────────────────────────────────────────────────────────────


def test_deploy_services_are_app_services_without_gateway_and_postgres() -> None:
    services = _pwsh("Get-DeployServices")
    assert services == ["engine", "api", "news-engine", "frontend"]
    compose = (REPO / "compose.yml").read_text(encoding="utf-8")
    for service in services:
        assert re.search(rf"^  {re.escape(service)}:$", compose, re.MULTILINE), service


def test_service_images() -> None:
    assert _pwsh("Get-ServiceImage 'news-engine' 'sha-8e122b7'") == [
        "ghcr.io/kechicz/gex-python:sha-8e122b7"
    ]
    assert _pwsh("Get-ServiceImage 'frontend' 'latest'") == ["ghcr.io/kechicz/gex-frontend:latest"]


# ── brána pauzy Globexu ────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("utc", "force", "expected"),
    [
        ("2026-12-14 22:30", "$false", "closed"),  # po 16:30 CT, denní pauza
        ("2026-12-14 15:00", "$false", "refused"),  # po 9:00 CT, seance
        ("2026-12-14 15:00", "$true", "forced"),
        ("2026-12-19 12:00", "$false", "closed"),  # sobota
        ("2026-12-20 23:30", "$false", "refused"),  # ne 17:30 CT, Globex otevřený
    ],
)
def test_deploy_window(utc: str, force: str, expected: str) -> None:
    closed = f"(Get-GlobexClock -UtcNow ([datetime]'{utc}')).Closed"
    assert _pwsh(f"Get-DeployWindowDecision -Closed {closed} -Force {force}") == [expected]


# ── návrat enginu ──────────────────────────────────────────────────────────────


def test_rollback_latest_retags_latest() -> None:
    plan = _pwsh("Get-EngineRollbackPlan -Tag 'latest' -BackupTag 'pre-600'")
    assert plan == [{"Retag": "ghcr.io/kechicz/gex-python:latest", "EngineTag": None}]


def test_rollback_sha_keeps_revision_tag_truthful() -> None:
    """`sha-<7>` se nepřeznačí na jinou revizi; engine se vrátí přes jméno zálohy."""
    plan = _pwsh("Get-EngineRollbackPlan -Tag 'sha-8e122b7' -BackupTag 'pre-600'")
    assert plan == [{"Retag": "ghcr.io/kechicz/gex-python:pre-600", "EngineTag": "pre-600"}]


# ── ověření z docker inspect ───────────────────────────────────────────────────


def _row(service: str, **override: str) -> str:
    row = {
        "Service": service,
        "State": "running",
        "RunningImage": "sha256:aaa",
        "TargetImage": "sha256:aaa",
        "RunningRevision": SHA40,
    }
    row.update(override)
    pairs = "; ".join(f"{key} = '{value}'" for key, value in row.items())
    return f"[pscustomobject]@{{ {pairs} }}"


@pytest.mark.parametrize("revision", [SHA40, SHA40[:7]])
def test_compare_all_services_ok(revision: str) -> None:
    rows = ", ".join(_row(s) for s in ("engine", "api", "news-engine", "frontend"))
    result = _pwsh(f"Compare-DeployedService -Rows @({rows}) -Revision '{revision}'")
    assert [r["Ok"] for r in result] == [True, True, True, True]


@pytest.mark.parametrize(
    ("override", "problem"),
    [
        ({"RunningImage": "sha256:old"}, "image kontejneru není image cílového tagu"),
        ({"TargetImage": ""}, "image cílového tagu chybí"),
        ({"State": "exited"}, "kontejner není running (exited)"),
        ({"RunningRevision": "7d0cf0180f47d30ca0287f696a396570ff1b7b04"}, "revize '7d0cf01"),
        ({"RunningRevision": ""}, "revize ''"),
    ],
)
def test_compare_reports_each_problem(override: dict[str, str], problem: str) -> None:
    rows = f"{_row('engine')}, {_row('news-engine', **override)}"
    result = _pwsh(f"Compare-DeployedService -Rows @({rows}) -Revision '{SHA40[:7]}'")
    assert result[0]["Ok"] is True
    assert result[1]["Ok"] is False
    assert problem in result[1]["Problem"]


def test_compare_without_revision_checks_image_only() -> None:
    """-Build (nouzový lokální build) nemá revizi z CI: rozhoduje shoda image."""
    rows = _row("frontend", RunningRevision="")
    assert _pwsh(f"Compare-DeployedService -Rows @({rows}) -Revision ''")[0]["Ok"] is True


# ── nové spuštění po pullu (#1968) ─────────────────────────────────────────────


@pytest.mark.parametrize(
    ("paths", "expected"),
    [
        (["scripts/deploy-engine-offhours.ps1"], True),
        (["docs/x.md", "scripts/lib/Deploy.ps1"], True),
        (["scripts/lib/GlobexClock.ps1"], True),
        (["scripts/deploy-server.ps1", "engine/src/x.py"], False),
        (["scripts/deploy-engine-offhours.ps1.bak"], False),
        ([], False),
    ],
)
def test_script_changed_by_pull(paths: list[str], expected: bool) -> None:
    array = "@(" + ", ".join(f"'{p}'" for p in paths) + ")"
    assert _pwsh(f"Test-DeployScriptChanged {array}") == [expected]


@pytest.mark.parametrize(
    ("paths", "expected"),
    [
        (["scripts/update-pc-to-peer.ps1"], True),
        (["scripts/lib/DockerHost.ps1"], True),
        (["scripts/deploy-engine-offhours.ps1"], False),
        (["scripts/update-pc-to-peer.ps1.bak", "compose.yml"], False),
    ],
)
def test_update_pc_script_changed_by_pull(paths: list[str], expected: bool) -> None:
    array = "@(" + ", ".join(f"'{p}'" for p in paths) + ")"
    body = f"Test-DeployScriptChanged {array} -Script 'update-pc-to-peer.ps1'"
    assert _pwsh(body) == [expected]


def test_restart_arguments_keep_parameters_and_add_skip_pull() -> None:
    args = _pwsh(
        "Get-RestartArguments -ScriptPath '/srv/gexlens/scripts/deploy-engine-offhours.ps1' "
        "-BoundParameters @{ Tag = 'sha-8e122b7'; Server = [switch]$true; Force = [switch]$false; "
        "SettleSeconds = 30; SkipPull = [switch]$true }"
    )
    assert args == [
        "-NoProfile",
        "-ExecutionPolicy",
        "Bypass",
        "-File",
        "/srv/gexlens/scripts/deploy-engine-offhours.ps1",
        "-Server",
        "-SettleSeconds",
        "30",
        "-Tag",
        "sha-8e122b7",
        "-SkipPull",
    ]


# ── proměnné jen po dobu volání compose ─────────────────────────────────────────


def test_compose_environment_only_during_the_call(tmp_path: Path) -> None:
    """-Tag a návrat nesmí nechat pin v okně pwsh: další nasazení by na něm skončilo."""
    seen = tmp_path / "docker-env.txt"
    bindir = tmp_path / "bin"
    bindir.mkdir()
    if sys.platform == "win32":
        cmd = f'@echo %GEXLENS_IMAGE_TAG% %* >> "{seen}"\r\n@exit /b 3\r\n'
        (bindir / "docker.cmd").write_text(cmd, encoding="utf-8")
    else:
        fake = bindir / "docker"
        sh = f'#!/bin/sh\necho "$GEXLENS_IMAGE_TAG $*" >> "{seen}"\nexit 3\n'
        fake.write_text(sh, encoding="utf-8")
        fake.chmod(0o755)
    path = f"{bindir}{os.pathsep}{os.environ.get('PATH', '')}"
    result = _pwsh(
        f"$env:PATH = '{path}'; $env:GEXLENS_IMAGE_TAG = $null\n"
        "Invoke-DeployCompose -ComposeArgs @('-f', 'compose.yml') "
        "-Environment @{ GEXLENS_IMAGE_TAG = 'sha-8e122b7' } "
        "-Arguments @('pull', '--quiet', 'engine') | Out-Null\n"
        "$code = $LASTEXITCODE\n"
        "[pscustomobject]@{ Code = $code; After = [string]$env:GEXLENS_IMAGE_TAG }"
    )
    assert result == [{"Code": 3, "After": ""}]
    call = seen.read_text(encoding="utf-8")
    assert "sha-8e122b7" in call
    assert "compose -f compose.yml pull --quiet engine" in call


# ── příkaz pro server ──────────────────────────────────────────────────────────


def test_server_command_pulls_before_script() -> None:
    assert _pwsh("Get-ServerDeployCommand -Tag 'latest'") == [
        "cd /srv/gexlens && git pull --ff-only && "
        "pwsh -NoProfile -File scripts/deploy-engine-offhours.ps1 -Server -Tag latest"
    ]
    assert _pwsh("Get-ServerDeployCommand -Tag 'sha-8e122b7' -Force")[0].endswith(
        "-Server -Tag sha-8e122b7 -Force"
    )


@pytest.mark.parametrize(
    ("body", "message"),
    [
        ("Get-ServerDeployCommand -Tag 'latest && reboot'", "Neplatný tag"),
        ("Get-ServerDeployCommand -Tag 'latest' -Repo '/srv/gexlens; reboot'", "Neplatná cesta"),
        ("Get-ServerDeployCommand -Tag 'latest' -Repo 'srv/gexlens'", "Neplatná cesta"),
    ],
)
def test_server_command_refuses_injection(body: str, message: str) -> None:
    assert message in _pwsh_error(body)


# ── deploy-server.ps1 celý, s falešným ssh ─────────────────────────────────────


def _fake_ssh(tmp_path: Path) -> tuple[dict[str, str], Path]:
    """Falešné `ssh` na začátku PATH: zapíše své argumenty do souboru a skončí kódem 0."""
    calls = tmp_path / "ssh-calls.txt"
    bindir = tmp_path / "bin"
    bindir.mkdir()
    if sys.platform == "win32":
        (bindir / "ssh.cmd").write_text(
            f'@echo %* >> "{calls}"\r\n@exit /b 0\r\n', encoding="utf-8"
        )
    else:
        script = bindir / "ssh"
        script.write_text(f'#!/bin/sh\necho "$@" >> "{calls}"\nexit 0\n', encoding="utf-8")
        script.chmod(0o755)
    env = {**os.environ, "PATH": f"{bindir}{os.pathsep}{os.environ.get('PATH', '')}"}
    env.pop("GEXLENS_SERVER_SSH", None)
    return env, calls


def _run_deploy_server(env: dict[str, str], *args: str) -> subprocess.CompletedProcess[str]:
    assert PWSH is not None
    return subprocess.run(
        [PWSH, "-NoProfile", "-NonInteractive", "-File", str(DEPLOY_SERVER), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=120,
        check=False,
        env=env,
    )


def test_deploy_server_outside_pause_does_not_touch_server(tmp_path: Path) -> None:
    env, calls = _fake_ssh(tmp_path)
    done = _run_deploy_server(env, "-SshTarget", "gex@server", "-UtcNow", "2026-12-14T15:00:00")
    assert done.returncode != 0
    assert "Trh je otevřený" in done.stderr + done.stdout
    assert not calls.exists()  # ssh se vůbec nespustil


def test_deploy_server_in_pause_runs_pull_then_script(tmp_path: Path) -> None:
    env, calls = _fake_ssh(tmp_path)
    done = _run_deploy_server(
        env, "-SshTarget", "gex@server", "-Tag", "sha-8e122b7", "-UtcNow", "2026-12-14T22:30:00"
    )
    assert done.returncode == 0, done.stderr
    call = calls.read_text(encoding="utf-8")
    assert "gex@server" in call
    assert "cd /srv/gexlens && git pull --ff-only && pwsh -NoProfile -File" in call
    assert "-Server -Tag sha-8e122b7" in call
    assert "-Force" not in call


def test_deploy_server_on_cme_holiday_runs_without_force(tmp_path: Path) -> None:
    """Vánoce 25. 12. 2026 (pá 9:00 CT, #2100).

    Podle hodin Globexu je trh otevřený, podle marketclock zavřený: nasadí se bez -Force.
    """
    env, calls = _fake_ssh(tmp_path)
    done = _run_deploy_server(
        env, "-SshTarget", "gex@server", "-Tag", "sha-8e122b7", "-UtcNow", "2026-12-25T15:00:00"
    )
    assert done.returncode == 0, done.stderr
    assert "Trh zavřený" in done.stdout
    call = calls.read_text(encoding="utf-8")
    assert "-Server -Tag sha-8e122b7" in call
    assert "-Force" not in call


def test_deploy_server_refuses_bad_tag_and_missing_target(tmp_path: Path) -> None:
    env, calls = _fake_ssh(tmp_path)
    bad_tag = _run_deploy_server(
        env, "-SshTarget", "gex@server", "-Tag", "main", "-UtcNow", "2026-12-14T22:30:00"
    )
    assert bad_tag.returncode != 0 and "Neplatný tag" in bad_tag.stderr + bad_tag.stdout
    no_target = _run_deploy_server(env, "-UtcNow", "2026-12-14T22:30:00")
    assert no_target.returncode != 0 and "GEXLENS_SERVER_SSH" in no_target.stderr + no_target.stdout
    # cíl z prostředí, který by ssh přečetl jako volbu
    option = _run_deploy_server(
        {**env, "GEXLENS_SERVER_SSH": "-oProxyCommand=x"}, "-UtcNow", "2026-12-14T22:30:00"
    )
    assert option.returncode != 0 and "Neplatný cíl SSH" in option.stderr + option.stdout
    assert not calls.exists()


# ── aktualizace PC na verzi serveru (#2006, F10c): čisté funkce ─────────────────

SERVICES = ("engine", "api", "news-engine", "frontend")
OLD40 = "17e8d7c8404610691b49b2ad1e0cc197b8290834"


def _ps_json(value: Any) -> str:
    if value is None:
        return "$null"
    quoted = json.dumps(value, ensure_ascii=False).replace("'", "''")
    return f"('{quoted}' | ConvertFrom-Json)"


def _versions(**override: Any) -> dict[str, Any]:
    """`versions` z GET /instance serveru: čtyři služby na SHA40, ops revizi nehlásí."""
    versions: dict[str, Any] = {
        svc: {"build_sha": SHA40, "started_at": "2026-12-14T13:14:52Z"} for svc in SERVICES
    }
    versions["ops"] = None
    for key, value in override.items():
        versions[key.replace("_", "-")] = value
    return versions


def test_peer_target_from_uniform_versions() -> None:
    target = {"Tag": "sha-8e122b7", "Revision": "8e122b7", "Error": None}
    assert _pwsh(f"Resolve-PeerTarget {_ps_json(_versions())}") == [target]
    # krátká revize u jedné služby je táž revize
    short = _versions(engine={"build_sha": SHA40[:7]})
    assert _pwsh(f"Resolve-PeerTarget {_ps_json(short)}") == [target]


@pytest.mark.parametrize(
    ("versions", "error"),
    [
        # frontend před #1807 revizi nehlásí
        (_versions(frontend=None), "server nehlásí revizi gitu služeb frontend"),
        # lokální build hlásí `dev`
        (_versions(api={"build_sha": "dev"}), "server nehlásí revizi gitu služeb api"),
        (
            _versions(news_engine={"build_sha": OLD40}),
            "služby serveru nemají stejnou revizi "
            "(engine 8e122b7, api 8e122b7, news-engine 17e8d7c, frontend 8e122b7)",
        ),
        (None, "server nehlásí revizi gitu služeb engine, api, news-engine, frontend"),
    ],
)
def test_peer_target_refuses_incomplete_or_mixed(versions: Any, error: str) -> None:
    result = _pwsh(f"Resolve-PeerTarget {_ps_json(versions)}")
    assert result == [{"Tag": None, "Revision": None, "Error": error}]


@pytest.mark.parametrize(
    ("role", "error", "expected"),
    [
        ("'viewer'", "''", None),
        (
            "'active'",
            "''",
            "PC je v roli aktivní: na verzi serveru se aktualizuje jen v prohlížení",
        ),
        (
            "$null",
            "'roli stroje nejde přečíst (kód 1): x'",
            "roli stroje nejde přečíst (kód 1): x — ",
        ),
        ("$null", "$null", "roli stroje nejde přečíst — nic se nezměnilo"),
    ],
)
def test_update_only_in_viewer_role(role: str, error: str, expected: str | None) -> None:
    [result] = _pwsh(f"Resolve-UpdatePcRole {role} {error}")
    if expected is None:
        assert result is None
    else:
        assert expected in result and result.endswith("nic se nezměnilo")


@pytest.mark.parametrize(
    ("branch", "status", "expected"),
    [
        ("main", [], None),
        ("main", [""], None),
        ("feat/2006-aktualizace-pc", [], "checkout PC není na main ('feat/2006-aktualizace-pc')"),
        ("HEAD", [], "checkout PC není na main ('HEAD')"),
        ("main", [" M compose.yml", "M  scripts/x.ps1"], "neuložené změny (2 souborů)"),
    ],
)
def test_checkout_pull_only_on_clean_main(
    branch: str, status: list[str], expected: str | None
) -> None:
    lines = "@(" + ", ".join(f"'{line}'" for line in status) + ")"
    [result] = _pwsh(f"Get-CheckoutProblem -Branch '{branch}' -StatusLines {lines}")
    if expected is None:
        assert result is None
    else:
        assert expected in result


def _request(kind: str = "update_pc", state: str = "pending") -> dict[str, Any]:
    return {
        "id": "0123456789abcdef",
        "kind": kind,
        "state": state,
        "requested_at": "2026-12-14T15:00:00Z",
        "updated_at": "2026-12-14T15:00:00Z",
        "detail": None,
    }


@pytest.mark.parametrize(
    ("request_", "expected"),
    [
        (_request(), True),
        (_request(state="running"), True),
        (_request(state="done"), False),
        (_request(state="failed"), False),
        (_request(kind="ibkr_login"), False),
        (None, False),
    ],
)
def test_update_request_open(request_: Any, expected: bool) -> None:
    assert _pwsh(f"Test-HostRequestOpen {_ps_json(request_)} 'update_pc'") == [expected]


# ── update-pc-to-peer.ps1 celý: falešné API, git a docker ─────────────────────────

FAKE_CMD = """
import json, os, sys
name, args = sys.argv[1], sys.argv[2:]
cfg = json.load(open(os.environ["FAKE_CONFIG"], encoding="utf-8"))
calls = os.environ["FAKE_CALLS"]
history = open(calls, encoding="utf-8").read() if os.path.exists(calls) else ""
with open(calls, "a", encoding="utf-8") as log:
    tag = os.environ.get("GEXLENS_IMAGE_TAG", "")
    log.write(f"{name} {' '.join(args)} [GEXLENS_IMAGE_TAG={tag}]\\n")
if name == "git":
    cmd = args[2:]  # -C <repo> ...
    if cmd[:2] == ["rev-parse", "--abbrev-ref"]:
        print(cfg.get("branch", "main"))
    elif cmd[:1] == ["status"]:
        print(cfg.get("status", ""), end="")
    elif cmd[:2] == ["rev-parse", "HEAD"]:
        print("8e122b7e32972f81bb62851d900702b8848b856d")
    elif cmd[:1] == ["pull"]:
        sys.exit(cfg.get("git_pull_code", 0))
    sys.exit(0)
if args[:1] == ["inspect"]:
    after_up = " up -d " in history and "inspect_after_up" in cfg
    print(cfg["inspect_after_up"] if after_up else cfg["inspect"])
elif args[:2] == ["image", "inspect"]:
    if "{{.Id}}" in args[-1]:  # image cílového tagu je lokálně až po pullu
        if not cfg.get("image_present", False) and " pull --quiet " not in history:
            sys.exit(1)
        print("sha256:new")
    else:
        print(cfg.get("image_revision", ""))
elif args[:1] == ["compose"]:
    sys.exit(cfg.get("compose_pull_code", 0) if "pull" in args else 0)
"""


@pytest.fixture
def fake_api() -> Iterator[dict[str, Any]]:
    """API PC (`/instance` s peer_url, PUT požadavku) i serveru (`/api/instance`), jeden port."""
    state: dict[str, Any] = {"versions": _versions(), "puts": []}

    class Handler(BaseHTTPRequestHandler):
        def _json(self, body: Any) -> None:
            data = json.dumps(body).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self) -> None:  # noqa: N802
            if self.path == "/instance":
                peer = state.get("peer_url", f"{state['base']}/")
                self._json({"role": "viewer", "peer_url": peer})
            elif self.path == "/api/instance":
                self._json({"role": "active", "versions": state["versions"]})
            else:
                self.send_error(404)

        def do_PUT(self) -> None:  # noqa: N802
            body = self.rfile.read(int(self.headers["Content-Length"]))
            state["puts"].append(
                {
                    "path": self.path,
                    "token": self.headers.get("X-GEXLens-Token"),
                    **json.loads(body),
                }
            )
            self._json({})

        def log_message(self, *args: Any) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    state["base"] = f"http://127.0.0.1:{server.server_address[1]}"
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield state
    finally:
        server.shutdown()
        server.server_close()


def _run_update_pc(
    tmp_path: Path,
    api: dict[str, Any],
    *,
    role: str | None,
    request_: Any,
    config: dict[str, Any] | None = None,
    args: tuple[str, ...] = (),
) -> tuple[subprocess.CompletedProcess[str], str]:
    """Spustí update-pc-to-peer.ps1 nad dočasným data/ s falešnými `git` a `docker` v PATH."""
    data = tmp_path / "data"
    (data / "local" / "requests").mkdir(parents=True)
    if role is not None:
        instance = {"role": role, "epoch": 2}
        (data / "local" / "instance.json").write_text(json.dumps(instance), encoding="utf-8")
    if request_ is not None:
        path = data / "local" / "requests" / "update_pc.json"
        path.write_text(json.dumps(request_), encoding="utf-8")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    fake = tmp_path / "fake_cmd.py"
    fake.write_text(FAKE_CMD, encoding="utf-8")
    for name in ("git", "docker"):
        if sys.platform == "win32":
            wrapper = f"& '{sys.executable}' '{fake}' {name} @args\nexit $LASTEXITCODE\n"
            (bindir / f"{name}.ps1").write_text(wrapper, encoding="utf-8")
        else:
            script = bindir / name
            script.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{fake}" {name} "$@"\n')
            script.chmod(0o755)
    cfg = tmp_path / "fake.json"
    cfg.write_text(json.dumps(config or {}), encoding="utf-8")
    calls = tmp_path / "calls.txt"
    env = {
        key: value
        for key, value in os.environ.items()
        if not re.fullmatch(r"GEXLENS_\w+_TAG", key)  # pin by skript (správně) zastavil
    }
    env.update(
        PATH=f"{bindir}{os.pathsep}{os.environ.get('PATH', '')}",
        GEXLENS_API_TOKEN="test-token",
        FAKE_CONFIG=str(cfg),
        FAKE_CALLS=str(calls),
    )
    # Výstup do roury v UTF-8 (jinak kódová stránka konzole); log úlohy píše `*>>` v UTF-8 sám
    command = (
        "[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)\n"
        f"& '{UPDATE_PC}' -DataDir '{data}' -ApiBase '{api['base']}' -SettleSeconds 0 "
        f"-EnvFile '{tmp_path / 'no.env'}' "  # pin ve skutečném .env vývojáře test neovlivní
        f"{' '.join(args)}\nexit $LASTEXITCODE\n"
    )
    assert PWSH is not None
    done = subprocess.run(
        [PWSH, "-NoProfile", "-NonInteractive", "-Command", command],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=300,
        check=False,
        env=env,
    )
    return done, calls.read_text(encoding="utf-8") if calls.exists() else ""


def _states(api: dict[str, Any]) -> list[tuple[str, str]]:
    assert {put["path"] for put in api["puts"]} <= {"/instance/requests/update_pc"}
    assert {put["token"] for put in api["puts"]} <= {"test-token"}
    assert {put["id"] for put in api["puts"]} <= {"0123456789abcdef"}
    return [(put["state"], put["detail"]) for put in api["puts"]]


RUNNING = ("running", "aktualizace PC na verzi serveru běží")
OLD_ROW = f"running|sha256:old|{OLD40}|2026-12-12T18:32:27Z"
NEW_ROW = f"running|sha256:new|{SHA40}|2026-12-14T22:30:00Z"


def test_update_pc_without_request_does_nothing(tmp_path: Path, fake_api: dict[str, Any]) -> None:
    """Úloha běží každou minutu: bez otevřeného požadavku žádný výpis, git, docker ani PUT."""
    done, calls = _run_update_pc(tmp_path, fake_api, role="viewer", request_=_request(state="done"))
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == ""
    assert calls == ""
    assert fake_api["puts"] == []


def test_update_pc_in_active_role_fails_and_changes_nothing(
    tmp_path: Path, fake_api: dict[str, Any]
) -> None:
    """Bez instance.json je PC aktivní (#1857): požadavek failed s důvodem, git ani docker."""
    done, calls = _run_update_pc(tmp_path, fake_api, role=None, request_=_request())
    assert done.returncode == 1
    [(state, detail)] = _states(fake_api)
    assert state == "failed"
    assert detail.startswith("PC je v roli aktivní") and detail.endswith("nic se nezměnilo")
    assert calls == ""


def test_update_pc_dirty_checkout_fails_before_pull(
    tmp_path: Path, fake_api: dict[str, Any]
) -> None:
    config = {"status": " M compose.yml"}
    done, calls = _run_update_pc(
        tmp_path, fake_api, role="viewer", request_=_request(), config=config
    )
    assert done.returncode == 1
    states = _states(fake_api)
    assert states[0] == RUNNING
    assert states[1][0] == "failed" and "neuložené změny (1 souborů)" in states[1][1]
    assert " pull" not in calls and "docker" not in calls


def test_update_pc_mixed_server_revisions_fail_without_docker(
    tmp_path: Path, fake_api: dict[str, Any]
) -> None:
    fake_api["versions"] = _versions(frontend={"build_sha": OLD40})
    done, calls = _run_update_pc(tmp_path, fake_api, role="viewer", request_=_request())
    assert done.returncode == 1
    states = _states(fake_api)
    assert states[0] == RUNNING
    assert states[1][0] == "failed" and "nemají stejnou revizi" in states[1][1]
    assert "git -C" in calls and "pull --ff-only --quiet" in calls  # checkout z main napřed
    assert "docker" not in calls


@pytest.mark.parametrize(
    ("peer_url", "reason"),
    [
        (None, "adresa serveru peer_url není nastavená"),
        # port 1 na loopbacku nikdo neposlouchá: server nedostupný
        ("http://127.0.0.1:1", "server (peer_url) neodpovídá"),
    ],
)
def test_update_pc_without_reachable_server_fails_without_docker(
    tmp_path: Path, fake_api: dict[str, Any], peer_url: str | None, reason: str
) -> None:
    fake_api["peer_url"] = peer_url
    done, calls = _run_update_pc(tmp_path, fake_api, role="viewer", request_=_request())
    assert done.returncode == 1
    states = _states(fake_api)
    assert states[-1][0] == "failed" and reason in states[-1][1]
    # adresa serveru do detailu ani logu nepatří
    assert "127.0.0.1:1" not in states[-1][1] and "127.0.0.1:1" not in done.stdout
    assert "docker" not in calls


def test_update_pc_failed_image_pull_keeps_containers(
    tmp_path: Path, fake_api: dict[str, Any]
) -> None:
    config = {"inspect": OLD_ROW, "compose_pull_code": 1, "image_revision": ""}
    done, calls = _run_update_pc(
        tmp_path, fake_api, role="viewer", request_=_request(), config=config
    )
    assert done.returncode == 1
    states = _states(fake_api)
    assert states[-1][0] == "failed"
    assert "stažení image engine (sha-8e122b7) selhalo" in states[-1][1]
    assert "kontejnery beze změny" in states[-1][1]
    assert "pull --quiet engine [GEXLENS_IMAGE_TAG=sha-8e122b7]" in calls
    assert " up " not in calls


def test_update_pc_failed_git_pull_stops_before_docker(
    tmp_path: Path, fake_api: dict[str, Any]
) -> None:
    config = {"git_pull_code": 1}
    done, calls = _run_update_pc(
        tmp_path, fake_api, role="viewer", request_=_request(), config=config
    )
    assert done.returncode == 1
    states = _states(fake_api)
    assert states[-1][0] == "failed" and "git pull --ff-only selhal (kód 1)" in states[-1][1]
    assert states[-1][1].endswith("nic se nezměnilo")
    assert "docker" not in calls


def test_update_pc_verification_mismatch_after_up_fails(
    tmp_path: Path, fake_api: dict[str, Any]
) -> None:
    """Po `up` běží pořád stará revize: failed s důvodem z docker inspect, ne done."""
    config = {"inspect": OLD_ROW, "inspect_after_up": OLD_ROW, "image_revision": SHA40}
    done, calls = _run_update_pc(
        tmp_path, fake_api, role="viewer", request_=_request(), config=config
    )
    assert done.returncode == 1
    states = _states(fake_api)
    assert states[-1][0] == "failed"
    assert states[-1][1].startswith("PC neúplně na revizi serveru 8e122b7: engine: ")
    assert "revize '17e8d7c" in states[-1][1]
    assert " up -d --no-deps frontend" in calls


def test_update_pc_unexpected_error_closes_request() -> None:
    """Výjimka mimo ošetřené kroky nesmí nechat požadavek `running` (úloha by ho opakovala)."""
    script = UPDATE_PC.read_text(encoding="utf-8")
    trap = script.index('trap { Stop-Update "neočekávaná chyba: $($_.Exception.Message)" }')
    assert script.index("function Stop-Update") < trap < script.index("Send-Result 'running'")


def test_update_pc_already_on_server_revision(tmp_path: Path, fake_api: dict[str, Any]) -> None:
    config = {"inspect": NEW_ROW, "image_present": True}
    done, calls = _run_update_pc(
        tmp_path, fake_api, role="viewer", request_=_request(), config=config
    )
    assert done.returncode == 0, done.stdout + done.stderr
    assert "docker compose" not in calls
    done_state = ("done", "PC už běží na revizi serveru 8e122b7, nic se neměnilo")
    assert _states(fake_api) == [RUNNING, done_state]


def test_update_pc_pulls_all_images_then_restarts_and_verifies(
    tmp_path: Path, fake_api: dict[str, Any]
) -> None:
    config = {"inspect": OLD_ROW, "inspect_after_up": NEW_ROW, "image_revision": SHA40}
    done, calls = _run_update_pc(
        tmp_path, fake_api, role="viewer", request_=_request(), config=config
    )
    assert done.returncode == 0, done.stdout + done.stderr
    compose = [line for line in calls.splitlines() if line.startswith("docker compose")]
    # nejdřív všechny image, pak restart; engine první, postgres nikdy, revize jen pro volání
    pattern = r"compose\.yml (pull|up) .*?([\w-]+) \[GEXLENS_IMAGE_TAG="
    order = [re.search(pattern, line).groups() for line in compose]  # type: ignore[union-attr]
    assert order == [("pull", svc) for svc in SERVICES] + [("up", svc) for svc in SERVICES]
    assert all(line.endswith("[GEXLENS_IMAGE_TAG=sha-8e122b7]") for line in compose)
    assert all("--no-deps" in line for line in compose if " up " in line)
    assert "postgres" not in calls
    detail = "PC na revizi serveru 8e122b7: engine, api, news-engine, frontend (docker inspect)"
    assert _states(fake_api) == [RUNNING, ("done", detail)]


def test_update_pc_whatif_in_active_role_shows_plan_and_changes_nothing(
    tmp_path: Path, fake_api: dict[str, Any]
) -> None:
    """Ověření naživo na aktivním PC (Rozhodnuto 14. 12. 4 A): celý postup nanečisto."""
    config = {"inspect": OLD_ROW}
    done, calls = _run_update_pc(
        tmp_path, fake_api, role="active", request_=None, config=config, args=("-WhatIf",)
    )
    assert done.returncode == 0, done.stdout + done.stderr
    assert "naostro by skončil failed: PC je v roli aktivní" in done.stdout
    assert "WhatIf: git pull --ff-only" in done.stdout
    assert "Server: všechny služby na revizi 8e122b7 (sha-8e122b7)" in done.stdout
    assert (
        "WhatIf: stáhl by sha-8e122b7 a spustil znovu engine, api, news-engine, frontend"
        in done.stdout
    )
    assert " pull" not in calls and "docker compose" not in calls
    assert fake_api["puts"] == []
