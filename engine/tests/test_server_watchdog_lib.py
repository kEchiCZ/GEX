"""Hlídač Linux serveru (#1806): `scripts/server-watchdog.ps1` a čisté funkce `lib/DockerHost.ps1`.

Rozhodnuto 14. 12. v #1094: Telegram ze serveru až s tokenem v F12 (1 A), restart zaseknutého
Dockeru jen po 2 selháních `docker info` i API za sebou a nejvýš jednou za 30 min (2 A), hlídání
zvenku alarmem Oracle bez kódu (3 B), hlídač v pwsh (4 A). Brána trhu: při zavřeném trhu žádné
upozornění, jen log (AGENTS.md). Pytest volá pwsh jako test_docker_host_lib; bez pwsh se přeskočí.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from test_docker_host_lib import PWSH, REPO, _pwsh

pytestmark = pytest.mark.skipif(PWSH is None, reason="pwsh není v PATH")

SCRIPT = REPO / "scripts" / "server-watchdog.ps1"
SYSTEMD = REPO / "scripts" / "systemd"
ALL_RUNNING = {
    "postgres": "running",
    "api": "running",
    "engine": "running",
    "news-engine": "running",
    "frontend": "running",
    "ib-gateway": "running",
    "ib-gateway-init": "exited",
}


def _ps_hashtable(states: dict[str, str] | None) -> str:
    if states is None:
        return "$null"
    return "@{" + "; ".join(f"'{key}' = '{value}'" for key, value in states.items()) + "}"


def _ps_bool(value: bool) -> str:
    return "$true" if value else "$false"


# ── Restart Dockeru (2 A) ──────────────────────────────────────────────


@pytest.mark.parametrize(
    ("info_ok", "api_ok", "streak", "last_restart", "expected"),
    [
        (True, True, 0, None, "ok"),
        # #1565, #1834: CLI při nedostatku paměti neodpoví, API běží → jen log
        (False, True, 0, None, "cli-slow"),
        # API bez odpovědi při živém Dockeru = problém kontejneru, ne Dockeru
        (True, False, 0, None, "ok"),
        # 2 A: restart až na druhém průchodu za sebou
        (False, False, 1, None, "wait"),
        (False, False, 2, None, "restart"),
        (False, False, 5, "2026-12-15T14:00:00Z", "restart"),  # restart před 60 min
        # nejvýš jednou za 30 min
        (False, False, 3, "2026-12-15T14:40:00Z", "held"),
        (False, False, 8, "2026-12-15T14:31:00Z", "held"),
        (False, False, 8, "2026-12-15T14:30:00Z", "restart"),
    ],
)
def test_restart_dockeru_po_dvou_selhanich_a_jednou_za_30_min(
    info_ok: bool, api_ok: bool, streak: int, last_restart: str | None, expected: str
) -> None:
    last = f"'{last_restart}'" if last_restart else "$null"
    action = _pwsh(
        f"Resolve-ServerDockerAction -InfoOk {_ps_bool(info_ok)} -ApiOk {_ps_bool(api_ok)} "
        f"-Streak {streak} -LastRestart {last} -UtcNow ([datetime]'2026-12-15 15:00')"
    )
    assert action == expected


# ── Kontejnery a stav enginu ───────────────────────────────────────────


def test_stav_kontejneru_z_docker_inspect() -> None:
    text = "postgres running 0\napi running 2\nengine exited 0\r\nib-gateway restarting 7\n\nx y\n"
    assert _pwsh(f"ConvertFrom-ServiceStates '{text}'") == {
        "States": {
            "postgres": "running",
            "api": "running",
            "engine": "exited",
            "ib-gateway": "restarting",
        },
        "Restarts": {"postgres": 0, "api": 2, "engine": 0, "ib-gateway": 7},
    }
    assert _pwsh("ConvertFrom-ServiceStates ''") == {"States": {}, "Restarts": {}}


@pytest.mark.parametrize(
    ("saved", "expected"),
    [
        ("@{ state = 'running'; reason = 'active' }", True),
        ("@{ state = 'running'; reason = 'login' }", True),
        ("@{ state = 'stopped'; reason = 'awaiting_login' }", False),
        ("@{ state = 'stopped'; reason = 'viewer' }", False),
        ("$null", False),  # nic uloženého nebo poškozený gateway_state.json
    ],
)
def test_gateway_drzena_sluzbou(saved: str, expected: bool) -> None:
    assert _pwsh(f"Test-GatewayHeld ([pscustomobject]{saved})") is expected


def _problems(
    states: dict[str, str] | None = None,
    *,
    info_ok: bool = True,
    api_ok: bool = True,
    gateway: bool = True,
    age: str = "$null",
    restarts: str = "$null",
    previous: str = "$null",
) -> list[str]:
    containers = _ps_hashtable(ALL_RUNNING if states is None else states)
    result: list[str] = _pwsh(
        f", @(Get-ServerProblems -InfoOk {_ps_bool(info_ok)} -ApiOk {_ps_bool(api_ok)} "
        f"-Containers {containers} -Restarts {restarts} -PreviousRestarts {previous} "
        f"-GatewayExpected {_ps_bool(gateway)} -EngineAgeMinutes {age})"
    )
    return result


def test_vse_bezi_bez_problemu() -> None:
    assert _problems() == []
    assert _problems(age="2.5") == []
    # ops běží jen jako úloha (`docker compose run`) a mezi hlídanými není (#1804, revize #1806)
    assert _problems({**ALL_RUNNING, "ops": "exited"}) == []


def test_pad_s_restartem_od_minule_kontroly() -> None:
    # Smyčku restartů stav `restarting` skoro neukáže (prodleva se po ≥ 10 s běhu nuluje)
    assert _problems(restarts="@{ engine = 3; api = 0 }", previous="@{ engine = 1; api = 0 }") == [
        "kontejner engine od minulé kontroly 2× restartoval (pád)"
    ]
    # beze změny, nový kontejner po nasazení (pokles na 0) a první průchod nejsou výpadek
    assert _problems(restarts="@{ engine = 3 }", previous="@{ engine = 3 }") == []
    assert _problems(restarts="@{ engine = 0 }", previous="@{ engine = 5 }") == []
    assert _problems(restarts="@{ engine = 4 }", previous="$null") == []
    assert _problems(restarts="@{ engine = 4 }", previous="@{ api = 0 }") == []
    # stojící kontejner se hlásí stavem, ne ještě počtem restartů
    assert _problems(
        {**ALL_RUNNING, "engine": "restarting"},
        restarts="@{ engine = 9 }",
        previous="@{ engine = 1 }",
    ) == ["kontejner engine: restarting"]


def test_zastaveny_engine_a_chybejici_postgres() -> None:
    states = {**ALL_RUNNING, "engine": "exited"}
    del states["postgres"]
    assert _problems(states) == ["kontejner postgres chybí", "kontejner engine: exited"]


def test_smycka_restartu_je_vypadek() -> None:
    assert _problems({**ALL_RUNNING, "news-engine": "restarting"}) == [
        "kontejner news-engine: restarting"
    ]


def test_gateway_zastavena_podle_stavu_sluzby_neni_vypadek() -> None:
    # #1850: prohlížení, vypnuté IBKR a čekání na přihlášení Gateway zastavují úmyslně
    stopped = {**ALL_RUNNING, "ib-gateway": "exited"}
    assert _problems(stopped, gateway=False) == []
    gone = dict(ALL_RUNNING)
    del gone["ib-gateway"]
    assert _problems(gone, gateway=False) == []
    # služba Gateway ji drží v běhu a kontejner stojí = výpadek
    assert _problems(stopped, gateway=True) == ["kontejner ib-gateway: exited"]


def test_docker_a_api_bez_odpovedi() -> None:
    assert _problems(info_ok=False, api_ok=False) == [
        "Docker neodpovídá (docker info ani API :8010)"
    ]
    # #1565: CLI zdržuje paměť, API běží → bez problému (stav kontejnerů teď nejde zjistit)
    assert _problems(None, info_ok=False, api_ok=True) == []
    # #1813: `docker info` odpoví, `docker ps` ne
    assert _pwsh(", @(Get-ServerProblems -InfoOk $true -ApiOk $false -Containers $null)") == [
        "Docker: docker ps neodpovídá (engine Dockeru stojí?)"
    ]
    # #1779: kontejnery běží, API ne
    assert _problems(api_ok=False) == ["API :8010 neodpovídá, kontejner api přitom běží"]


def test_engine_bez_stavu_v_api() -> None:
    assert _problems(age="7.4") == ["engine běží, ale stav do API neposlal 7 min"]
    assert _problems(age="([double]::PositiveInfinity)") == [
        "engine běží, ale API od něj stav nemá"
    ]
    # stojící kontejner enginu se hlásí jednou, ne i jako starý stav
    assert _problems({**ALL_RUNNING, "engine": "exited"}, age="12") == ["kontejner engine: exited"]
    # bez API se stav enginu nečte
    assert _problems(api_ok=False, age="12") == ["API :8010 neodpovídá, kontejner api přitom běží"]


# ── Incident a brána trhu ──────────────────────────────────────────────


def _incident(saved: str, problems: list[str], closed: bool, utc: str = "2026-12-15 15:00") -> Any:
    items = ", ".join(f"'{item}'" for item in problems)
    return _pwsh(
        f"Resolve-ServerIncident -Saved {saved} -Problems @({items}) "
        f"-MarketClosed {_ps_bool(closed)} -UtcNow ([datetime]'{utc}')"
    )


def _saved(streak: int, alerted: bool, since: str = "2026-12-15T14:50:00Z") -> str:
    return (
        f"([pscustomobject]@{{ since = '{since}'; streak = {streak}; "
        f"alerted = {_ps_bool(alerted)}; problems = @('x') }})"
    )


def test_incident_upozorni_az_na_druhem_pruchodu() -> None:
    assert _incident("$null", [], closed=False) == {
        "Action": "ok",
        "Notify": False,
        "Incident": None,
    }
    first = _incident("$null", ["kontejner engine: exited"], closed=False)
    assert first["Action"] == "start"
    assert first["Notify"] is False
    assert first["Incident"]["streak"] == 1
    assert first["Incident"]["alerted"] is False
    assert first["Incident"]["since"].startswith("2026-12-15T15:00:00")
    second = _incident(_saved(1, False), ["kontejner engine: exited"], closed=False)
    assert second["Action"] == "alert"
    assert second["Notify"] is True
    assert second["Incident"]["alerted"] is True
    assert second["Incident"]["since"].startswith("2026-12-15T14:50:00")
    third = _incident(_saved(2, True), ["kontejner engine: exited"], closed=False)
    assert third["Action"] == "ongoing"
    assert third["Notify"] is False


def test_konec_incidentu_ohlasi_jen_kdo_dostal_upozorneni() -> None:
    assert _incident(_saved(3, True), [], closed=False) == {
        "Action": "resolved",
        "Notify": True,
        "Incident": None,
    }
    assert _incident(_saved(1, False), [], closed=False)["Notify"] is False
    # Konec dostane, kdo dostal začátek, i při zavřeném trhu (není to upozornění na chybějící
    # data; výpadek ohlášený před zavírkou by jinak zůstal bez konce celý víkend)
    assert _incident(_saved(3, True), [], closed=True)["Notify"] is True
    assert _incident(_saved(3, False), [], closed=True)["Notify"] is False


def test_vypadek_pres_otevreni_trhu_se_ohlasi_po_otevreni() -> None:
    closed = _incident(_saved(1, False), ["kontejner engine: exited"], closed=True)
    assert closed["Action"] == "closed"
    assert closed["Notify"] is False
    assert closed["Incident"]["alerted"] is False
    opened = _incident(_saved(30, False), ["kontejner engine: exited"], closed=False)
    assert opened["Action"] == "alert"
    assert opened["Notify"] is True


@pytest.mark.parametrize(
    ("utc", "notify"),
    [
        ("2026-12-19 15:00", False),  # sobota
        ("2026-12-20 22:30", False),  # neděle 23:30 SEČ, před otevřením
        ("2026-12-20 23:05", True),  # nedělní otevření 17:05 CT
        ("2026-12-15 22:30", False),  # úterý, denní pauza 16:30 CT
        ("2026-12-25 15:00", False),  # Vánoce (svátek CME)
        ("2027-03-26 15:00", False),  # Velký pátek
        ("2026-12-15 15:00", True),  # úterý, otevřený trh
    ],
)
def test_brana_trhu_zavreny_trh_bez_upozorneni(utc: str, notify: bool) -> None:
    # Zavřený trh = žádné upozornění (AGENTS.md); brána compute/marketclock přes Test-MarketClosed
    result = _pwsh(
        f"Resolve-ServerIncident -Saved {_saved(1, False)} -Problems @('kontejner engine: exited') "
        f"-MarketClosed (Test-MarketClosed -UtcNow ([datetime]'{utc}')) -UtcNow ([datetime]'{utc}')"
    )
    assert result["Notify"] is notify
    assert result["Action"] == ("alert" if notify else "closed")


# ── Texty upozornění ───────────────────────────────────────────────────


def _message(kind: str, role_action: str = "run", **extra: str) -> str:
    args = " ".join(f"-{key} {value}" for key, value in extra.items())
    result: str = _pwsh(
        f"Format-ServerWatchdogMessage '{kind}' '{role_action}' -Since '15. 12. 16:00' {args}"
    )
    return result


def test_texty_upozorneni() -> None:
    assert _message("down", Problems="@('kontejner engine: exited', 'kontejner api chybí')") == (
        "Server: výpadek od 15. 12. 16:00 — kontejner engine: exited; kontejner api chybí."
    )
    assert _message("up") == "Server: výpadek od 15. 12. 16:00 skončil, kontejnery a API běží."
    assert _message("restarted", GatewayExpected="$true") == (
        "Server: hlídač restartoval Docker, daemon ani API neodpovídaly od 15. 12. 16:00."
        " Po restartu: kontejnery a API běží. IB Gateway spustí služba Gateway do 5 min,"
        " přijde push IB Key."
    )
    assert _message("restarted", Summary="'kontejner engine: exited'") == (
        "Server: hlídač restartoval Docker, daemon ani API neodpovídaly od 15. 12. 16:00."
        " Po restartu: kontejner engine: exited."
    )
    assert _message("failed") == (
        "Server: Docker nenaběhl ani po restartu hlídačem (výpadek od 15. 12. 16:00)."
        " Další restart nejdřív za 30 min; zkontroluj server přes SSH."
    )
    # sudo -n selhal: restart neproběhl a text to říká (ne „nenaběhl ani po restartu“)
    assert _message("restart-error", Summary="'sudo -n … skončil kódem 1: heslo'") == (
        "Server: Docker ani API neodpovídají od 15. 12. 16:00 a restart Dockeru se nepodařilo"
        " spustit (sudo -n … skončil kódem 1: heslo). Zkontroluj server přes SSH"
        " a pravidlo sudo z bootstrap.sh; další pokus nejdřív za 30 min."
    )
    assert _message("up", "docker-only").endswith(" Server je v prohlížení, sběr na něm neběží.")
    assert _message("down", "run-alert", RoleError="'roli nejde přečíst'").endswith(
        " Pozor: roli nejde přečíst — hlídám jako aktivní stroj."
    )


# ── Skript, jednotky a bootstrap (statické kontroly) ───────────────────


def test_skript_pouziva_sdilene_brany_a_nesaha_na_gateway() -> None:
    script = SCRIPT.read_text(encoding="utf-8")
    # 4 A: role, brána trhu a upozornění ze sdílených funkcí, žádná kopie
    assert "Resolve-RoleAction 'docker-watchdog' $instance.Role" in script
    assert "Test-MarketClosed -UtcNow $nowUtc" in script
    assert "Send-OpsAlert $Message -Topic 'maintenance'" in script
    assert "'gexlens_engine.instance', 'gateway'" in script
    # Restart přesně příkazem, který povoluje pravidlo sudo z bootstrapu
    assert "Invoke-Native 'sudo' @('-n', '/usr/bin/systemctl', 'restart', 'docker') 300" in script
    # Na Gateway a postgres hlídač nesahá (pravidlo Gateway, AGENTS.md)
    code = [line for line in script.splitlines() if not line.lstrip().startswith("#")]
    docker_calls = [line.strip() for line in code if "Invoke-Docker" in line]
    assert docker_calls == [
        "$ids = Invoke-Docker @('ps', '-aq', '--filter', 'label=com.docker.compose.project=gex',",
        "$result = Invoke-Docker (@('inspect', '--format',",
    ]
    assert not [line for line in code if "ib-gateway" in line or "compose'" in line]
    assert [line.strip() for line in code if "Invoke-Native 'sudo'" in line] == [
        "$result = Invoke-Native 'sudo' @('-n', '/usr/bin/systemctl', 'restart', 'docker') 300"
    ]


def test_jednotky_hlidace() -> None:
    service = (SYSTEMD / "gexlens-watchdog.service").read_text(encoding="utf-8")
    timer = (SYSTEMD / "gexlens-watchdog.timer").read_text(encoding="utf-8")
    assert "User=gex" in service
    assert "StateDirectory=gexlens-watchdog" in service
    assert "ExecStart=/usr/bin/pwsh -NoProfile -File /srv/gexlens/scripts/server-watchdog.ps1" in (
        service
    )
    # Hlídač musí běžet i se stojícím nebo selhaným Dockerem
    code = [line for line in service.splitlines() if not line.startswith("#")]
    assert not [line for line in code if line.startswith(("Requires=", "BindsTo=", "Requisite="))]
    assert "OnCalendar=*:2/5:30" in timer
    assert "Unit=gexlens-watchdog.service" in timer
    assert "WantedBy=timers.target" in timer


def test_bootstrap_zapina_hlidac_a_pravidlo_sudo() -> None:
    bootstrap = (REPO / "scripts" / "server" / "bootstrap.sh").read_text(encoding="utf-8")
    enabled = next(
        line for line in bootstrap.splitlines() if line.startswith("readonly UNITS_ENABLE=")
    )
    assert "gexlens-watchdog.timer" in enabled
    assert "readonly WATCHDOG_SUDOERS=/etc/sudoers.d/gexlens-watchdog" in bootstrap
    rules = [line for line in bootstrap.splitlines() if "NOPASSWD" in line]
    assert rules == ["gex ALL=(root) NOPASSWD: /usr/bin/systemctl restart docker'"]
    assert 'visudo -cqf "$tmp"' in bootstrap
    assert 'put_file "$WATCHDOG_SUDOERS" 440 root:root' in bootstrap
    main = bootstrap[bootstrap.index("\nmain() {") :]
    assert main.index("stage_units") < main.index("stage_watchdog_sudo")


# ── Celý průchod skriptu v izolovaném repu (jen Linux, CI) ─────────────
# Kopie skriptu a knihoven v dočasném „repu“ bez `.env` (Telegram tak poslat nejde) s náhradním
# `docker` a `sudo` v PATH; `.venv` se připojí odkazem, aby šla brána trhu a role přes Python.

FAKE_DOCKER = r"""#!/bin/sh
[ -e "$FAKE_DIR/docker-down" ] && { echo "Cannot connect to the Docker daemon" >&2; exit 1; }
case "$1" in
  info) echo 29.0.0 ;;
  ps) printf 'a1\nb2\nc3\nd4\ne5\n' ;;
  inspect)
    printf 'postgres running 0\napi running 0\nengine exited 0\n'
    printf 'news-engine running %s\nfrontend running 0\n' "$(cat "$FAKE_DIR/news-restarts")" ;;
  *) echo "neočekávané volání docker $*" >&2; exit 3 ;;
esac
"""

FAKE_SUDO = r"""#!/bin/sh
echo "$*" >> "$FAKE_DIR/sudo.log"
"""


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="hlídač serveru je jen pro Linux")
def test_pruchody_skriptu_incident_restart_a_stav(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    (repo / "scripts").mkdir(parents=True)
    shutil.copy2(SCRIPT, repo / "scripts" / SCRIPT.name)
    shutil.copytree(REPO / "scripts" / "lib", repo / "scripts" / "lib")
    if (REPO / ".venv").exists():
        (repo / ".venv").symlink_to(REPO / ".venv")
    fake = tmp_path / "fake"
    fake.mkdir()
    for name, body in (("docker", FAKE_DOCKER), ("sudo", FAKE_SUDO)):
        path = fake / name
        path.write_text(body, encoding="utf-8")
        path.chmod(0o755)
    (fake / "news-restarts").write_text("0", encoding="utf-8")
    state = tmp_path / "state.json"
    env = {key: value for key, value in os.environ.items() if not key.startswith("GEXLENS_")}
    env.update(PATH=f"{fake}{os.pathsep}{os.environ['PATH']}", FAKE_DIR=str(fake))

    def run(*extra: str) -> subprocess.CompletedProcess[str]:
        assert PWSH is not None
        return subprocess.run(
            [PWSH, "-NoProfile", "-File", str(repo / "scripts" / SCRIPT.name)]
            + ["-StatePath", str(state), "-ReadyMinutes", "0", *extra],
            capture_output=True,
            text=True,
            encoding="utf-8",
            env=env,
            timeout=180,
            check=False,
        )

    def saved() -> Any:
        return json.loads(state.read_text(encoding="utf-8-sig"))

    first = run()
    assert first.returncode == 0, first.stdout + first.stderr
    assert "Možný výpadek" in first.stdout
    # API na :8010 v testu neběží: hlásí se vedle stojícího enginu
    assert saved()["incident"]["problems"] == [
        "kontejner engine: exited",
        "API :8010 neodpovídá, kontejner api přitom běží",
    ]
    assert saved()["incident"]["streak"] == 1
    assert saved()["restarts"]["news-engine"] == 0
    # druhý průchod potvrdí výpadek (upozornění, nebo při zavřeném trhu jen log): exit 1
    (fake / "news-restarts").write_text("2", encoding="utf-8")
    second = run()
    assert second.returncode == 1, second.stdout + second.stderr
    assert saved()["incident"]["streak"] == 2
    assert (
        "kontejner news-engine od minulé kontroly 2× restartoval (pád)"
        in (saved()["incident"]["problems"])
    )
    # -DryRun nic neukládá
    dry = run("-DryRun")
    assert "DryRun:" in dry.stdout
    assert saved()["incident"]["streak"] == 2

    # Docker ani API neodpovídají: restart až na druhém průchodu, pak nejvýš jednou za 30 min
    (fake / "docker-down").write_text("", encoding="utf-8")
    run()
    assert saved()["docker_streak"] == 1
    assert not (fake / "sudo.log").exists()
    restart = run()
    assert restart.returncode == 1, restart.stdout + restart.stderr
    assert (fake / "sudo.log").read_text(encoding="utf-8").splitlines() == [
        "-n /usr/bin/systemctl restart docker"
    ]
    assert saved()["last_restart"] is not None
    held = run()
    assert "další restart nejdřív po 30 min" in held.stdout
    assert len((fake / "sudo.log").read_text(encoding="utf-8").splitlines()) == 1
    # Docker je zpět: incident skončí, počítadlo se vynuluje, čas restartu zůstane
    (fake / "docker-down").unlink()
    (fake / "news-restarts").write_text("2", encoding="utf-8")
    run()
    after = saved()
    assert after["docker_streak"] == 0
    assert after["last_restart"] is not None
