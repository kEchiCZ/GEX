"""Rozhodovací logika nasazení (#1807, F10a) — `scripts/lib/Deploy.ps1` a `deploy-server.ps1`.

Pester v repu není (viz test_docker_host_lib), proto pytest volá pwsh nad čistými funkcemi:
tag (`latest` | `sha-<7>`), pin revize včetně `GEXLENS_NEWS_TAG`, brána pauzy Globexu, návrat
enginu, ověření služeb z `docker inspect`, nové spuštění po pullu (#1968) a příkaz pro server.
`deploy-server.ps1` se pouští celý s falešným `ssh` v PATH: mimo pauzu bez -Force se na server
nepřipojí. Bez pwsh (lokální Linux bez PowerShellu) se přeskočí; runner CI ho má.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

REPO = Path(__file__).resolve().parents[2]
LIB = REPO / "scripts" / "lib"
DEPLOY_SERVER = REPO / "scripts" / "deploy-server.ps1"
PWSH = shutil.which("pwsh")

pytestmark = pytest.mark.skipif(PWSH is None, reason="pwsh není v PATH")

SHA40 = "8e122b7e32972f81bb62851d900702b8848b856d"


def _pwsh(body: str) -> Any:
    """Dot-source knihoven, spustí `body` a vrátí jeho výstup převedený z JSON."""
    script = (
        "$ErrorActionPreference = 'Stop'\n"
        "[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)\n"
        f". '{LIB / 'GlobexClock.ps1'}'\n"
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
