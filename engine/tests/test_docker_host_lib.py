"""Rozhodovací logika provozních skriptů na hostiteli (#1552) — `scripts/lib/*.ps1`.

Pester v repu není (viz test_push_telegram), proto pytest volá pwsh nad čistými
funkcemi: rozhodnutí hlídače Dockeru, brána trhu `Get-GlobexClock` a
`Test-MarketClosed` (víkend, denní pauza, nedělní otevření, svátky CME —
AGENTS.md: hlídač při zavřeném trhu jen loguje), zámek údržby a porovnání
počtů řádků PG před a po aktualizaci Docker Desktopu, role stroje pro úlohy
hostitele (#1857: walk-forward, záloha PG a hlídač Dockeru).
Bez pwsh (lokální Linux bez PowerShellu) se přeskočí; runner CI ho má.
"""

from __future__ import annotations

import datetime as dt
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

REPO = Path(__file__).resolve().parents[2]
LIB = REPO / "scripts" / "lib"
PWSH = shutil.which("pwsh")

pytestmark = pytest.mark.skipif(PWSH is None, reason="pwsh není v PATH")


def _pwsh(body: str) -> Any:
    """Dot-source knihoven, spustí `body` a vrátí jeho výstup převedený z JSON."""
    script = (
        "$ErrorActionPreference = 'Stop'\n"
        # Windows konzole by jinak psala v kódové stránce OEM (→, á…)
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


@pytest.mark.parametrize(
    ("info_ok", "api_ok", "ps_ok", "status", "busy", "minutes", "expected"),
    [
        ("$true", "$true", "$false", "running", "@()", 0, "ok"),
        # #1565, #1834: CLI při nedostatku paměti neodpoví, API běží → jen log, ani
        # s plným incidentem a stavem unknown nebo stopped (17. 11. 2026 5 planých restartů)
        ("$false", "$true", "$false", "unknown", "@()", 30, "cli-slow"),
        ("$false", "$true", "$false", "running", "@()", 0, "cli-slow"),
        ("$false", "$true", "$false", "stopped", "@()", 0, "cli-slow"),
        # 13. 10. 2026: daemon pryč, Docker Desktop „stopped" → restart
        ("$false", "$false", "$false", "stopped", "@()", 0, "restart"),
        ("$false", "$false", "$false", "", "@()", 0, "restart"),
        # #1834: unknown až na druhém průchodu úlohy (po 5 min)
        ("$false", "$false", "$false", "unknown", "@()", 0, "wait"),
        ("$false", "$false", "$false", "unknown", "@()", 4.5, "restart"),
        # deploy / kompaktace / aktualizace Docker zastavují záměrně
        ("$false", "$false", "$false", "stopped", "@('compact-docker-vhdx')", 0, "skip-busy"),
        ("$true", "$false", "$false", "running", "@('deploy-engine-offhours')", 0, "skip-busy"),
        # restart jen při stavu ≠ running (rozhodnutí vlastníka) → jen upozornit
        ("$false", "$false", "$false", "running", "@()", 30, "hung"),
        # přechodový stav: chvíli počkat, po 10 min restart
        ("$false", "$false", "$false", "starting", "@()", 5, "wait"),
        ("$false", "$false", "$false", "starting", "@()", 10, "restart"),
        # #1813, 12. 11. 2026: `docker info` prošel, engine Dockeru stál → restart
        ("$true", "$false", "$false", "running", "@()", 0, "restart"),
        # #1779, 10. 11. 2026: kontejnery běží, porty hostitele ne → jen upozornit
        ("$true", "$false", "$true", "running", "@()", 0, "api-down"),
    ],
)
def test_rozhodnuti_hlidace(
    info_ok: str, api_ok: str, ps_ok: str, status: str, busy: str, minutes: float, expected: str
) -> None:
    action = _pwsh(
        f"Resolve-WatchdogAction -InfoOk {info_ok} -ApiOk {api_ok} -PsOk {ps_ok} "
        f"-Status '{status}' -Busy {busy} -IncidentMinutes {minutes}"
    )
    assert action == expected


GB = 1024**3


@pytest.mark.parametrize(
    ("free_gb", "alerted", "closed", "expected"),
    [
        (5.0, "$false", "$false", "ok"),
        (40.0, "$true", "$false", "ok"),
        # 12. 11. 2026: C: došel a Docker vypnul engine → upozornit při otevřeném trhu
        (4.9, "$false", "$false", "alert"),
        # jedno upozornění na epizodu
        (0.2, "$true", "$false", "wait"),
        # zavřený trh = žádná upozornění, jen log (AGENTS.md); po otevření upozorní
        (0.2, "$false", "$true", "wait"),
    ],
)
def test_misto_na_disku_hostitele(free_gb: float, alerted: str, closed: str, expected: str) -> None:
    action = _pwsh(
        f"Resolve-HostDiskAction -FreeBytes {free_gb * GB} -MinBytes {5 * GB} "
        f"-Alerted {alerted} -MarketClosed {closed}"
    )
    assert action == expected


def test_hlidac_meri_disk_kazdy_pruchod_a_api_pred_rozhodnutim() -> None:
    # Statická kontrola bez Dockeru: místo na disku se měří před prvním `exit` (i když Docker
    # odpovídá) a API se čte před rozhodnutím, ne až po restartu (#1813, Rozhodnuto 12. 12., 1 A)
    script = (REPO / "scripts" / "docker-watchdog.ps1").read_text(encoding="utf-8")
    first_exit = script.index("\n    exit 0")
    assert script.index("\nInvoke-HostDiskCheck\n") < first_exit
    assert script.index("$api = Get-EngineStatus") < first_exit
    assert "-ApiOk $false -PsOk $psOk" in script


@pytest.mark.parametrize(
    ("utc", "closed"),
    [
        # sobota — víkend
        ("2026-10-17 15:00", True),
        # úterý 21:30 UTC = 16:30 CDT — denní pauza
        ("2026-10-13 21:30", True),
        # úterý 20:59 UTC = 15:59 CDT — ještě otevřeno
        ("2026-10-13 20:59", False),
        # neděle 21:59 UTC = 16:59 CDT — před nedělním otevřením
        ("2026-10-18 21:59", True),
        # neděle 22:00 UTC = 17:00 CDT — nedělní otevření
        ("2026-10-18 22:00", False),
        # zima: úterý 22:30 UTC = 16:30 CST — denní pauza
        ("2026-11-10 22:30", True),
        # pátek 21:00 UTC = 16:00 CDT — začátek víkendu
        ("2026-10-16 21:00", True),
    ],
)
def test_brana_trhu(utc: str, closed: bool) -> None:
    clock = _pwsh(
        f"Get-GlobexClock -UtcNow ([datetime]'{utc}') | Select-Object Closed, MinutesToOpen"
    )
    assert clock["Closed"] is closed


def test_brana_trhu_minuty_do_otevreni_v_pauze() -> None:
    clock = _pwsh(
        "Get-GlobexClock -UtcNow ([datetime]'2026-10-13 21:30') | Select-Object MinutesToOpen"
    )
    assert clock["MinutesToOpen"] == pytest.approx(30)


def test_pocty_radku_pg_chybejici_tabulka_a_ztrata_poloviny() -> None:
    # Smazaný datový disk WSL = chybějící nebo vyprázdněné tabulky; malý pokles
    # přepočítávané tabulky (DELETE+INSERT) ztráta není
    lost = _pwsh(
        "Compare-PgRowCounts @{ setups = 1666; track_record = 500; annotations = 18 } "
        "@{ setups = 1660; track_record = 250 }"
    )
    assert lost == ["annotations (chybí)", "track_record (500 → 250)"]


def test_pocty_radku_pg_kazdy_pokles_do_logu() -> None:
    decreased = _pwsh(
        "Compare-PgRowCounts @{ setups = 1666; journal_entries = 25 } "
        "@{ setups = 1660; journal_entries = 25 } -MaxDropShare 0"
    )
    assert decreased == "setups (1666 → 1660)"


def test_pocty_radku_pg_prirustek_a_nova_tabulka_v_poradku() -> None:
    # prázdné pole rourou do ConvertTo-Json nic nepošle → porovnává se počet
    lost = _pwsh(
        "@(Compare-PgRowCounts @{ news_events = 100 } @{ news_events = 140; nova = 0 }).Count"
    )
    assert lost == 0


@pytest.mark.parametrize(
    ("utc", "closed"),
    [
        ("2026-10-17 15:00", True),  # sobota
        ("2026-10-13 21:30", True),  # úterý, denní pauza
        ("2026-10-13 20:59", False),  # úterý, otevřeno
        ("2026-10-18 21:59", True),  # neděle před otevřením
        ("2026-10-18 22:00", False),  # nedělní otevření
        # Svátky CME, které Get-GlobexClock nezná (ověřovatel #1552)
        ("2027-03-26 15:00", True),  # Velký pátek — Globex zavřený celý den
        ("2026-12-25 15:00", True),  # Vánoce
        ("2026-11-26 19:00", True),  # Díkůvzdání po 12:00 CT
        ("2026-11-26 17:00", False),  # Díkůvzdání dopoledne CT — obchoduje se
        # Walk-forward 23:30 místního času v týdnu posunu letního času (#1568):
        # pondělí 23:30 SEČ = 17:30 CDT otevřeno, pátek 23:30 SEČ už víkend
        ("2026-10-26 22:30", False),
        ("2026-10-30 22:30", True),
    ],
)
def test_trh_zavreny_podle_marketclock(utc: str, closed: bool) -> None:
    assert _pwsh(f"Test-MarketClosed -UtcNow ([datetime]'{utc}')") is closed


def _lock_body(tmp_path: Path, body: str) -> str:
    # Zámek leží v %LOCALAPPDATA%\GEXLens — v testu dočasný adresář
    return f"$env:LOCALAPPDATA = '{tmp_path}'\n{body}"


def test_zamek_udrzby_jen_jeden_drzitel(tmp_path: Path) -> None:
    result = _pwsh(
        _lock_body(
            tmp_path,
            "@{ first = Enter-MaintenanceLock 'compact-docker-vhdx'; "
            "second = Enter-MaintenanceLock 'update-wsl-docker-offhours'; "
            "holder = Get-MaintenanceLockHolder; "
            "after = $(Exit-MaintenanceLock; Get-MaintenanceLockHolder) }",
        )
    )
    assert result == {
        "first": True,
        "second": False,
        "holder": "compact-docker-vhdx",
        "after": None,
    }


def test_zamek_mrtveho_drzitele_se_uklidi(tmp_path: Path) -> None:
    # Úlohu zabil Task Scheduler: soubor zůstal, proces ne (PID mimo rozsah)
    result = _pwsh(
        _lock_body(
            tmp_path,
            "$dir = Join-Path $env:LOCALAPPDATA 'GEXLens'\n"
            "New-Item -ItemType Directory -Force $dir | Out-Null\n"
            "$path = Join-Path $dir 'docker-maintenance.lock'\n"
            "@{ name = 'compact-docker-vhdx'; pid = 2147483000; since = (Get-Date).ToString('s') } "
            "| ConvertTo-Json | Set-Content $path\n"
            "@{ holder = (Get-MaintenanceLockHolder 6>$null); exists = (Test-Path $path); "
            "taken = (Enter-MaintenanceLock 'update-wsl-docker-offhours') }",
        )
    )
    assert result == {"holder": None, "exists": False, "taken": True}


def test_zaloha_pg_hlasi_az_starou_zalohu() -> None:
    # #1566: přeskočená noc se hlásí až druhou noc za sebou (dump > 36 h), bez dumpu hned
    result = _pwsh(
        "$now = [datetime]'2026-10-23T23:50:00'\n"
        "@{ none = (Test-PgBackupStale $null 36 $now); "
        "fresh = (Test-PgBackupStale ([datetime]'2026-10-22T23:51:00') 36 $now); "
        "stale = (Test-PgBackupStale ([datetime]'2026-10-21T23:51:00') 36 $now) }"
    )
    assert result == {"none": True, "fresh": False, "stale": True}


def test_zaloha_pro_navrat_je_z_bezici_image() -> None:
    # #1939: 3. 12. běžel engine feee11a, lokální `latest` ukazoval na c0b7c32 — záloha
    # z `latest` by při pádu vrátila starší engine. ID se bere z kontejneru (docker inspect).
    result = _pwsh(
        "function docker { $global:LASTEXITCODE = 0\n"
        "  if ($args[0] -eq 'inspect' -and $args[-1] -eq 'gex-engine-1') { 'sha256:bezici' } }\n"
        "@{ image = (Get-RunningImage 'gex-engine-1') }"
    )
    assert result == {"image": "sha256:bezici"}


def test_zaloha_bez_kontejneru_enginu_skonci_chybou() -> None:
    result = _pwsh(
        "function docker { $global:LASTEXITCODE = 1 }\n"
        "$r = try { Get-RunningImage 'gex-engine-1' | Out-Null; @{ error = $null } }\n"
        "catch { @{ error = $_.Exception.Message } }\n"
        # jinak by pwsh skončil kódem 1 z falešného dockeru
        "$global:LASTEXITCODE = 0\n"
        "$r"
    )
    assert "gex-engine-1 neexistuje" in result["error"]


def test_deploy_zalohuje_bezici_engine_ne_latest() -> None:
    # Kontrola proti návratu chyby #1939: záloha jde přes Get-RunningImage, ne z tagu
    script = (REPO / "scripts" / "deploy-engine-offhours.ps1").read_text(encoding="utf-8")
    assert "docker tag (Get-RunningImage 'gex-engine-1')" in script
    assert 'docker tag $script:Images.engine "gex-python:$BackupTag"' not in script


TASKS = ("walkforward", "backup-postgres", "docker-watchdog")


@pytest.mark.parametrize(
    ("task", "role", "expected"),
    [
        # aktivní (i bez instance.json, kdy parser vrátí active) = jako dřív
        ("walkforward", "'active'", "run"),
        ("backup-postgres", "'active'", "run"),
        ("docker-watchdog", "'active'", "run"),
        # prohlížení: report i dump patří aktivnímu stroji, hlídač jen Docker
        ("walkforward", "'viewer'", "skip"),
        ("backup-postgres", "'viewer'", "skip"),
        ("docker-watchdog", "'viewer'", "docker-only"),
        # roli nejde přečíst: upozornit a jet jako aktivní (Rozhodnuto 3. 12., 2 A)
        ("walkforward", "$null", "run-alert"),
        ("backup-postgres", "$null", "run-alert"),
        ("docker-watchdog", "$null", "run-alert"),
    ],
)
def test_rozhodnuti_podle_role(task: str, role: str, expected: str) -> None:
    assert _pwsh(f"Resolve-RoleAction '{task}' {role}") == expected


def _role_actions(data_dir: Path, python: str = sys.executable) -> Any:
    """Role z `data_dir` přes `python -m gexlens_engine.instance role` a rozhodnutí úloh."""
    tasks = "; ".join(f"'{task}' = (Resolve-RoleAction '{task}' $r.Role)" for task in TASKS)
    return _pwsh(
        f"$r = Get-MachineRole -DataDir '{data_dir}' -Python '{python}'\n"
        f"@{{ role = $r.Role; error = $r.Error; {tasks} }}"
    )


def _instance(tmp_path: Path, content: str) -> Path:
    local = tmp_path / "local"
    local.mkdir()
    (local / "instance.json").write_text(content, encoding="utf-8")
    return tmp_path


def test_role_bez_souboru_je_aktivni(tmp_path: Path) -> None:
    # Bez data/local/instance.json platí role aktivní a úlohy běží jako dřív (#1857)
    assert _role_actions(tmp_path) == {
        "role": "active",
        "error": None,
        "walkforward": "run",
        "backup-postgres": "run",
        "docker-watchdog": "run",
    }


def test_role_aktivni_ze_souboru(tmp_path: Path) -> None:
    data_dir = _instance(tmp_path, '{"role": "active", "epoch": 1}')
    assert _role_actions(data_dir) == {
        "role": "active",
        "error": None,
        "walkforward": "run",
        "backup-postgres": "run",
        "docker-watchdog": "run",
    }


def test_role_prohlizeni_ze_souboru(tmp_path: Path) -> None:
    data_dir = _instance(tmp_path, '{"role": "viewer", "epoch": 2}')
    assert _role_actions(data_dir) == {
        "role": "viewer",
        "error": None,
        "walkforward": "skip",
        "backup-postgres": "skip",
        "docker-watchdog": "docker-only",
    }


def test_poskozena_role_se_ohlasi_a_nehada(tmp_path: Path) -> None:
    # Parser (#1847) vrátí kód 2 a důvod; role se z poškozeného souboru neodvozuje
    data_dir = _instance(tmp_path, '{"role": "prohlizeni"}')
    result = _role_actions(data_dir)
    assert result["role"] is None
    assert "instance.json" in result["error"]
    assert "`role` má být active nebo viewer" in result["error"]
    assert "kód 2" in result["error"]
    assert {result[task] for task in TASKS} == {"run-alert"}


def test_role_bez_pythonu_se_ohlasi(tmp_path: Path) -> None:
    # Python z .venv repa chybí (server před `uv sync`) nebo nejde spustit
    missing = _pwsh(f"Get-MachineRole -DataDir '{tmp_path}' -Python ''")
    assert missing["Role"] is None
    assert "uv sync --all-packages" in missing["Error"]
    broken = _role_actions(tmp_path, python=str(tmp_path / "neni-python.exe"))
    assert broken["role"] is None
    assert broken["error"].startswith("roli stroje nejde přečíst")
    assert {broken[task] for task in TASKS} == {"run-alert"}


def _watchdog_message(kind: str, role_action: str, role_error: str = "") -> str:
    result: str = _pwsh(
        f"Format-WatchdogMessage '{kind}' '{role_action}' -Since '2026-12-03T14:00:00' "
        f"-Status 'stopped' -Summary 'kontejnery 5/5' -RoleError '{role_error}'"
    )
    return result


def test_hlidac_aktivni_texty() -> None:
    # Aktivní stroj dostává tytéž zprávy jako před #1857; hung a api-down podle API (#1813)
    assert _watchdog_message("hung", "run") == (
        "Docker daemon ani API na :8010 neodpovídají od 2026-12-03T14:00:00, Docker Desktop"
        " přitom hlásí running — sběr dat může stát. Hlídač restartuje jen zastavený Docker;"
        " zkontroluj Docker Desktop."
    )
    assert _watchdog_message("api-down", "run") == (
        "API na :8010 neodpovídá od 2026-12-03T14:00:00, Docker přitom běží (kontejnery 5/5)"
        " — sběr dat může běžet dál, restart by ho přerušil. Hlídač nerestartuje; zkontroluj"
        " kontejner API a porty Docker Desktopu."
    )
    assert _watchdog_message("failed", "run") == (
        "Docker nenaběhl ani po restartu hlídačem (výpadek od 2026-12-03T14:00:00)"
        " — sběr dat stojí. Další pokus za 5 min; zkontroluj Docker Desktop."
    )
    assert _watchdog_message("restarted", "run") == (
        "Hlídač restartoval Docker Desktop (výpadek od 2026-12-03T14:00:00, stav byl 'stopped'):"
        " kontejnery 5/5."
    )


@pytest.mark.parametrize("kind", ["hung", "api-down", "failed", "restarted"])
def test_hlidac_v_prohlizeni_nehlasi_sber_dat(kind: str) -> None:
    # Stroj v prohlížení nesbírá: upozornění jen o Dockeru (#1857, ADR-0063 bod 2)
    message = _watchdog_message(kind, "docker-only")
    assert "sběr dat" not in message
    assert "IBKR" not in message
    assert message.endswith("Stroj je v prohlížení, sběr na něm neběží.")


def test_hlidac_chyba_role_v_upozorneni() -> None:
    message = _watchdog_message("failed", "run-alert", "roli stroje nejde přečíst (kód 2): x")
    assert "sběr dat stojí" in message
    assert message.endswith(
        "Pozor: roli stroje nejde přečíst (kód 2): x — hlídám jako aktivní stroj."
    )


HOST_TASKS = (
    ("walkforward-nightly.ps1", "walkforward"),
    ("backup-postgres-nightly.ps1", "backup-postgres"),
    ("docker-watchdog.ps1", "docker-watchdog"),
)


def test_nocni_walkforward_nepredava_url_databaze_argumentem() -> None:
    # Argumenty procesu jsou po dobu běhu čitelné ve výpisu procesů i s heslem (#2105):
    # URL jde Pythonu prostředím a po běhu se proměnná vrací
    script = (REPO / "scripts" / "walkforward-nightly.ps1").read_text(encoding="utf-8")
    code = [line.strip() for line in script.splitlines() if not line.lstrip().startswith("#")]
    start = next(i for i, line in enumerate(code) if "walkforward_setups.py" in line)
    command = " ".join(code[start : start + 2])  # příkaz pokračuje na dalším řádku
    assert "--db" not in command and "$dbUrl" not in command
    assert "$env:GEXLENS_HOST_DATABASE_URL = $dbUrl" in code
    assert "$env:GEXLENS_HOST_DATABASE_URL = $previousDbUrl" in code
    # `$dbUrl` se jinde jen skládá a testuje: žádný výpis ani argument příkazu
    allowed = ("$dbUrl = ", "if (-not $dbUrl) {", "$env:GEXLENS_HOST_DATABASE_URL = $dbUrl")
    assert [line for line in code if "$dbUrl" in line and not line.startswith(allowed)] == []


def test_ulohy_hostitele_ctou_roli() -> None:
    # Všechny tři úlohy se ptají téže rozhodovací funkce (#1857), žádná kopie parseru
    for name, task in HOST_TASKS:
        script = (REPO / "scripts" / name).read_text(encoding="utf-8")
        assert f"Resolve-RoleAction '{task}'" in script, name
        assert "Get-MachineRole" in script, name
    # Druhá kopie parseru v PowerShellu nevzniká: instance.json čte jen Python (#1847)
    for path in [*(REPO / "scripts" / name for name, _ in HOST_TASKS), *LIB.glob("*.ps1")]:
        lines = path.read_text(encoding="utf-8").splitlines()
        code = [line for line in lines if not line.lstrip().startswith("#")]
        assert not [line for line in code if "instance.json" in line], path.name


def test_hlidac_v_prohlizeni_neceka_na_engine() -> None:
    # Mimo -DryRun: v prohlížení engine nesbírá a /status nese connection null, čekání by
    # skončilo planým „nepřipojeno“ a exit 1 (#1857). Statická kontrola bez Dockeru.
    script = (REPO / "scripts" / "docker-watchdog.ps1").read_text(encoding="utf-8")
    assert "$checkEngine = $role.Action -ne 'docker-only'" in script
    calls = [line for line in script.splitlines() if "Wait-EngineConnected" in line]
    assert calls == ["    $engine = Wait-EngineConnected $EngineMinutes"]
    assert "if ($checkEngine) {\n    $engine = Wait-EngineConnected $EngineMinutes" in script
    assert "($checkEngine -and (-not $engine -or $engine.Connection -ne 'connected'))" in script


# ── Noční záloha restic: smí se repo připojit? (#1804) ─────────────────


def _repo_state(repo_dir: str) -> Any:
    return _pwsh(f"Get-BackupRepoState '{repo_dir}'")


def test_repo_zalohy_bez_nastaveni_a_s_neplatnou_cestou(tmp_path: Path) -> None:
    assert _repo_state("") == "nenastaveno"
    assert _repo_state("  ") == "nenastaveno"
    assert _repo_state("relativni/repo") == "neplatná cesta"
    # Kořen disku se do kontejneru nepřipojuje nikdy (Rozhodnuto 19. 11. v #1094)
    assert _repo_state(tmp_path.anchor) == "neplatná cesta"


def test_chybejici_repo_se_nepripoji_ani_nezalozi(tmp_path: Path) -> None:
    # Docker Desktop by chybějící zdroj bind mountu založil (dodatek ADR-0063 bod 13);
    # repo bez souboru `config` proto úloha do compose vůbec nepřidá
    missing = tmp_path / "T7" / "gex-restic"
    assert _repo_state(str(missing)) == "nepřipojeno"
    assert not missing.exists() and not missing.parent.exists()
    missing.mkdir(parents=True)  # prázdný adresář není repo
    assert _repo_state(str(missing)) == "nepřipojeno"


def test_repo_s_configem_se_pripoji_bez_hesla(tmp_path: Path) -> None:
    # Repo na T7 je bez hesla (Rozhodnuto 6. 12. B): stačí soubor `config` od `restic init`
    repo = tmp_path / "gex-restic"
    repo.mkdir()
    (repo / "config").write_bytes(b"restic")
    assert _repo_state(str(repo)) == ""


def _build_needed(config: dict[str, Any], present: list[str]) -> list[str]:
    """`Get-ComposeBuildNeeded` nad configem jako z `docker compose config --format json`.

    Vrací `služba (image) pull|build`: `pull` = služba má `image:`, restore.ps1 ji stáhne.
    """
    images = ", ".join(f"'{ref}'" for ref in present)
    result = _pwsh(
        f"$c = @'\n{json.dumps(config)}\n'@ | ConvertFrom-Json\n"
        f"$r = Get-ComposeBuildNeeded -Config $c -Present @({images})\n"
        "@{ r = @($r | ForEach-Object { '{0} ({1}) {2}' -f $_.Service, $_.Image,"
        " $(if ($_.Pullable) { 'pull' } else { 'build' }) }) }"
    )
    return list(result["r"])


_GHCR = "ghcr.io/kechicz/gex-python"


def test_dev_stack_bez_image_by_buildil() -> None:
    # compose.dev.yml: služby jen s `build:`, compose jim dá jméno <projekt>-<služba> (#1971)
    config = {
        "name": "gexdev",
        "services": {
            "postgres": {"image": "postgres:16"},
            "engine": {"build": {"context": "."}},
            "api": {"build": {"context": "."}},
        },
    }
    assert _build_needed(config, ["postgres:16"]) == [
        "api (gexdev-api) build",
        "engine (gexdev-engine) build",
    ]
    # sestavený image `api` (tag latest) se znovu nebuildí; prázdný seznam a <none> nevadí
    assert _build_needed(config, ["<none>:<none>", "gexdev-api:latest"]) == [
        "engine (gexdev-engine) build"
    ]
    assert len(_build_needed(config, [])) == 2


def test_produkce_s_image_na_stroji_nebuildi() -> None:
    config = {
        "name": "gex",
        "services": {
            "postgres": {"image": "postgres:16"},
            "api": {"image": f"{_GHCR}:latest", "build": {"context": "."}},
            "engine": {"image": f"{_GHCR}:sha-8e122b7", "build": {"context": "."}},
        },
    }
    assert _build_needed(config, [f"{_GHCR}:latest", f"{_GHCR}:sha-8e122b7"]) == []
    # pin na revizi, která na stroji není (nový stroj, GEXLENS_IMAGE_TAG): restore.ps1 ji
    # stáhne, nebuildí; chybějící postgres bez build: se nehlásí
    assert _build_needed(config, [f"{_GHCR}:latest"]) == [f"engine ({_GHCR}:sha-8e122b7) pull"]


def test_image_bez_tagu_je_latest_i_s_portem_registru_a_digestem() -> None:
    config = {
        "name": "gex",
        "services": {"api": {"image": "registr:5000/gex", "build": {"context": "."}}},
    }
    assert _build_needed(config, ["registr:5000/gex:latest"]) == []
    assert _build_needed(config, ["registr:5000/gex:sha-1"]) == ["api (registr:5000/gex) pull"]
    pinned = {"name": "gex", "services": {"api": {"image": f"{_GHCR}@sha256:ab12", "build": {}}}}
    assert _build_needed(pinned, [f"{_GHCR}@sha256:ab12"]) == []


def test_restore_kontroluje_build_pred_prvnim_zasahem() -> None:
    # Kontrola (a případné stažení) musí běžet dřív, než restore.ps1 nastartuje postgres
    # nebo zastaví služby, jinak by odmítnutá obnova nechala stack změněný (#1971)
    script = (REPO / "scripts" / "restore.ps1").read_text(encoding="utf-8")
    check = script.index("$toBuild = Get-ImagesToBuild")
    refuse = script.index("Obnova by sestavila image")
    assert check < refuse < script.index("Invoke-Compose up -d --wait postgres")
    assert refuse < script.index("Invoke-Compose stop @running")


def _vhdx_candidates(settings: str | None) -> list[str]:
    """`Get-DockerVhdxCandidates` nad obsahem settings-store.json (#1567)."""
    arg = "$null" if settings is None else f"@'\n{settings}\n'@"
    local = _LOCAL + "\\"  # koncové lomítko se ořízne
    result = _pwsh(
        f"@{{ r = @(Get-DockerVhdxCandidates -SettingsJson {arg} -LocalAppData '{local}') }}"
    )
    return list(result["r"])


_LOCAL = r"C:\Users\u\AppData\Local"


def test_vhdx_z_nastaveni_docker_desktopu() -> None:
    # Disk image location = CustomWslDistroDir (tak je nastavený PC, 9. 12. 2026); výchozí
    # umístění se pak neprohledává (starý disk by kompaktace zpracovala zbytečně)
    custom = json.dumps({"AutoStart": True, "CustomWslDistroDir": r"E:\Docker\WSL" + "\\"})
    assert _vhdx_candidates(custom) == [r"E:\Docker\WSL\disk\docker_data.vhdx"]


@pytest.mark.parametrize(
    "settings",
    [
        None,  # soubor nastavení chybí
        json.dumps({"AutoStart": True}),  # klíč chybí (výchozí umístění)
        json.dumps({"CustomWslDistroDir": "  "}),
        json.dumps({"dataFolder": r"D:\Jinde"}),  # klíč, který settings-store.json nemá
        "{poškozený",
    ],
)
def test_vhdx_bez_nastaveni_ve_vychozim_umisteni(settings: str | None) -> None:
    assert _vhdx_candidates(settings) == [
        _LOCAL + r"\Docker\wsl\disk\docker_data.vhdx",
        _LOCAL + r"\Docker\wsl\data\ext4.vhdx",
    ]


def test_skripty_nemaji_cestu_vhdx_tohoto_pc() -> None:
    for name in ("compact-docker-vhdx.ps1", "docker-cleanup.ps1"):
        text = (REPO / "scripts" / name).read_text(encoding="utf-8-sig")
        assert "DockerDesktopWSL" not in text, name
        assert "dataFolder" not in text, name
        assert "Find-DockerVhdx" in text, name


def test_kompaktace_bez_vhdx_upozorni_pred_zastavenim_dockeru() -> None:
    # AC 2 (#1567): chybějící disk = upozornění Noční údržba a exit 1 dřív, než se na disk sáhne
    script = (REPO / "scripts" / "compact-docker-vhdx.ps1").read_text(encoding="utf-8-sig")
    find = script.index("Find-DockerVhdx")
    alert = script.index("Send-OpsAlert $problem -Topic 'maintenance'")
    assert find < alert < script.index("$before = (Get-Item -LiteralPath $vhdx)")
    assert alert < script.index("Stop-DockerDesktop")


def test_volne_misto_z_df() -> None:
    result = _pwsh(
        "@{ ok = ConvertFrom-DfAvail @('    Avail', '185758392320', '');"
        ' text = ConvertFrom-DfAvail "Avail`n42`n";'
        " bad = ConvertFrom-DfAvail @('df: /var/lib/docker: No such file or directory');"
        " empty = ConvertFrom-DfAvail @() }"
    )
    assert result == {"ok": 185758392320, "text": 42, "bad": None, "empty": None}


_ROWS = [
    # CreatedAt|repozitář:tag|ID jako `docker images --format` (#1567)
    f"2026-12-09 12:01:40 +0100 CET|{_GHCR}:latest|e00b00cd8cfc",
    "2026-12-03 13:31:56 +0100 CET|gex-python:pre-600|f17e2729a557",
    f"2026-11-29 02:48:06 +0100 CET|{_GHCR}:pre-1919-engine|03302a50e054",
    f"2026-11-29 02:48:06 +0100 CET|{_GHCR}:sha-feee11a|03302a50e054",
    f"2026-11-25 23:36:02 +0100 CET|{_GHCR}:sha-c0b7c32|53a931e09ac4",
    f"2026-11-25 09:49:02 +0100 CET|{_GHCR}:pre-1784-engine|138bde794e94",
    f"2026-11-24 08:59:04 +0100 CET|{_GHCR}:sha-b09ec72|764d29cc5ef1",
    f"2026-11-19 00:24:34 +0100 CET|{_GHCR}:sha-9535297|4cfe0ab66465",
    "2026-11-29 02:44:33 +0100 CET|ghcr.io/kechicz/gex-frontend:sha-e47270c|2a367e39b6db",
    "2026-10-02 14:10:25 +0200 CEST|jina-aplikace:latest|3a9326f03f50",
]


def _stale(rows: list[str], used: list[str], keep: int = 3) -> list[str]:
    quoted = ", ".join(f"'{r}'" for r in rows)
    used_q = ", ".join(f"'{u}'" for u in used)
    result = _pwsh(
        f"@{{ r = @(Select-StaleImageTags -Rows @({quoted}) -Names @('gex-python', 'gex-frontend')"
        f" -Keep {keep} -UsedIds @({used_q})) }}"
    )
    return sorted(result["r"])


def test_uklid_znacek_pre_i_sha_tri_nejnovejsi_image() -> None:
    # 3 A (Rozhodnuto 9. 12.): pre-* i sha-* dohromady, počítají se image (pre-1919-engine
    # a sha-feee11a jsou jeden image); latest a cizí image se nikdy nevybírají
    assert _stale(_ROWS, []) == [
        f"{_GHCR}:pre-1784-engine",
        f"{_GHCR}:sha-9535297",
        f"{_GHCR}:sha-b09ec72",
    ]


def test_uklid_nesmaze_image_kontejneru() -> None:
    # Pin na starší revizi: kontejner (i zastavený) z ní běží → značka zůstane
    used = ["sha256:764d29cc5ef1d7bb94024e8c0def0c5f0e534daf0fb6735a53438c9ad0f8bb8f"]
    assert _stale(_ROWS, used) == [f"{_GHCR}:pre-1784-engine", f"{_GHCR}:sha-9535297"]
    assert _stale(_ROWS, [], keep=10) == []
    assert _stale([], []) == []


def test_parametry_ulohy_do_prikazu() -> None:
    result = _pwsh(
        "@{ empty = Format-TaskScriptArgs @{ BackupTarget = '' };"
        " none = Format-TaskScriptArgs;"
        r""" target = Format-TaskScriptArgs @{ BackupTarget = "E:\Zálohy PG\it's" } }"""
    )
    target = r" -BackupTarget 'E:\Zálohy PG\it''s'"
    assert result == {"empty": "", "none": "", "target": target}


# --- služba Gateway serveru (#1850) -----------------------------------------------------------


# Sobota 12. 12. 2026 21:00 SEČ: trh zavřený, mimo nedělní okno
_NOW = "2026-12-12 20:00"
_NOW_UTC = dt.datetime(2026, 12, 12, 20, 0, tzinfo=dt.UTC)


def _saved(
    reason: str, pushes: int = 0, minutes_ago: int | None = None, **extra: Any
) -> dict[str, Any]:
    """Uložený stav služby v tvaru `saved` z `python -m gexlens_engine.instance gateway`."""
    push_at = None
    if minutes_ago is not None:
        push_at = (
            (dt.datetime(2026, 12, 12, 20, 0, tzinfo=dt.UTC) - dt.timedelta(minutes=minutes_ago))
            .isoformat()
            .replace("+00:00", "Z")
        )
    state = "stopped" if reason in ("viewer", "ibkr_off", "awaiting_login") else "running"
    changed_at = "2026-12-12T19:00:00Z"
    if "changed_seconds_ago" in extra:
        changed_at = _utc_iso(_NOW_UTC - dt.timedelta(seconds=extra["changed_seconds_ago"]))
    return {
        "state": state,
        "reason": reason,
        "detail": extra.get("detail"),
        "pushes": pushes,
        "push_at": push_at,
        "alerted": extra.get("alerted", False),
        "liveness_at": extra.get("liveness_at"),
        "changed_at": changed_at,
    }


def _utc_iso(value: dt.datetime) -> str:
    return value.isoformat().replace("+00:00", "Z")


def _step(
    container: str,
    saved: dict[str, Any] | None,
    *,
    target: str = "running",
    reason: str = "active",
    login_seen: bool = False,
    closed: bool = False,
    weekly: bool = False,
    login: bool = False,
    probe: str = "",
    market_closed: str = "$false",
    now: str = _NOW,
) -> dict[str, Any]:
    saved_ps = "$null"
    if saved is not None:
        # tak jako skript: JSON z Pythonu přes ConvertFrom-Json (push_at se převede na DateTime)
        saved_ps = f"('{json.dumps(saved)}' | ConvertFrom-Json)"
    body = (
        f"$r = Resolve-GatewayStep -Target '{target}' -TargetReason '{reason}' "
        f'-Container "{container}" -Saved {saved_ps} -LoginSeen ${str(login_seen).lower()} '
        f"-TwoFactorClosed ${str(closed).lower()} "
        f"-WeeklyDue ${str(weekly).lower()} -Login:${str(login).lower()} "
        f"-Probe '{probe}' -MarketClosed {market_closed} "
        f"-UtcNow ([datetime]'{now}')\n"
        "if ($r.PushAt) { $r.PushAt = $r.PushAt.ToString('yyyy-MM-dd HH:mm') }\n"
        "if ($r.LivenessAt) { $r.LivenessAt = $r.LivenessAt.ToString('yyyy-MM-dd HH:mm') }\n"
        "$r"
    )
    result: dict[str, Any] = _pwsh(body)
    return result


def _expect(
    action: str, state: str, reason: str, pushes: int, push_at: str | None
) -> dict[str, Any]:
    return {"Action": action, "State": state, "Reason": reason, "Pushes": pushes, "PushAt": push_at}


def _core(result: dict[str, Any]) -> dict[str, Any]:
    return {key: result[key] for key in ("Action", "State", "Reason", "Pushes", "PushAt")}


@pytest.mark.parametrize(
    ("container", "saved", "kwargs", "expected"),
    [
        # --- cíl stopped (#1850): prohlížení nebo vypnutý přepínač, login se nespustí
        (
            "running",
            _saved("active", minutes_ago=60),
            {"target": "stopped", "reason": "viewer"},
            _expect("stop", "stopped", "viewer", 0, "2026-12-12 19:00"),
        ),
        (
            "exited",
            None,
            {"target": "stopped", "reason": "ibkr_off"},
            _expect("none", "stopped", "ibkr_off", 0, None),
        ),
        (
            "",
            None,
            {"target": "stopped", "reason": "viewer", "login": True, "weekly": True},
            _expect("none", "stopped", "viewer", 0, None),
        ),
        (
            "running",
            _saved("login", 2, 20),
            {"target": "stopped", "reason": "ibkr_off"},
            _expect("stop", "stopped", "ibkr_off", 0, "2026-12-12 19:40"),
        ),
        # --- přihlášená běžící Gateway se kvůli zápisu role nebo nastavení nerestartuje
        (
            "running",
            _saved("active", minutes_ago=600),
            {},
            _expect("none", "running", "active", 0, "2026-12-12 10:00"),
        ),
        ("restarting", None, {}, _expect("none", "running", "active", 0, None)),
        ("paused", _saved("error"), {}, _expect("none", "running", "active", 0, None)),
        # --- Gateway stojí (první start, reboot, pád Dockeru, změna role na aktivní) = push 1
        ("", None, {}, _expect("start", "running", "login", 1, "2026-12-12 20:00")),
        (
            "exited",
            _saved("active", minutes_ago=600),
            {},
            _expect("start", "running", "login", 1, "2026-12-12 20:00"),
        ),
        (
            "created",
            _saved("viewer"),
            {},
            _expect("start", "running", "login", 1, "2026-12-12 20:00"),
        ),
        (
            "dead",
            _saved("ibkr_off"),
            {},
            _expect("start", "running", "login", 1, "2026-12-12 20:00"),
        ),
        # --- kolo loginu: push ještě platí (15 min), i když IBC mezitím skončil
        (
            "running",
            _saved("login", 1, 5),
            {},
            _expect("none", "running", "login", 1, "2026-12-12 19:55"),
        ),
        (
            "exited",
            _saved("login", 2, 14),
            {},
            _expect("none", "stopped", "login", 2, "2026-12-12 19:46"),
        ),
        # login hotový: kolo končí, push_at zůstává kvůli nedělnímu loginu
        (
            "running",
            _saved("login", 2, 5),
            {"login_seen": True},
            _expect("none", "running", "active", 0, "2026-12-12 19:55"),
        ),
        # po loginu Gateway skončila: nové kolo
        (
            "exited",
            _saved("login", 2, 5),
            {"login_seen": True},
            _expect("start", "running", "login", 1, "2026-12-12 20:00"),
        ),
        # push vypršel (dialog 2FA zavřený, 15 min): další start (restart = nová JVM = push)
        (
            "running",
            _saved("login", 1, 15),
            {"closed": True},
            _expect("restart", "running", "login", 2, "2026-12-12 20:00"),
        ),
        (
            "exited",
            _saved("login", 2, 16),
            {"closed": True},
            _expect("start", "running", "login", 3, "2026-12-12 20:00"),
        ),
        # #1995: dialog 2FA ještě visí (13. 12. až 17,1 min) — další push nejde
        (
            "running",
            _saved("login", 1, 20),
            {},
            _expect("none", "running", "login", 1, "2026-12-12 19:40"),
        ),
        # zavřený, ale před 15 min (odmítnutý push): odstup platí dál
        (
            "running",
            _saved("login", 1, 10),
            {"closed": True},
            _expect("none", "running", "login", 1, "2026-12-12 19:50"),
        ),
        # pojistka 25 min, když řádek o zavření nepřijde (kontejner zmizel, jiný tvar logu)
        (
            "running",
            _saved("login", 1, 25),
            {},
            _expect("restart", "running", "login", 2, "2026-12-12 20:00"),
        ),
        # po 3. pushi stop a „čeká na přihlášení“ (počítadlo a čas zůstávají), až po zavření
        (
            "running",
            _saved("login", 3, 20),
            {"closed": True},
            _expect("stop", "stopped", "awaiting_login", 3, "2026-12-12 19:40"),
        ),
        (
            "exited",
            _saved("login", 3, 20),
            {"closed": True},
            _expect("none", "stopped", "awaiting_login", 3, "2026-12-12 19:40"),
        ),
        # 13. 12. 16:30: dialog 3. pushe visel ještě 14:52 min, když ho služba zastavila
        (
            "running",
            _saved("login", 3, 15),
            {},
            _expect("none", "running", "login", 3, "2026-12-12 19:45"),
        ),
        (
            "running",
            _saved("login", 3, 25),
            {},
            _expect("stop", "stopped", "awaiting_login", 3, "2026-12-12 19:35"),
        ),
        # chyba Dockeru při startu počítadlo nevynuluje
        (
            "exited",
            _saved("error", 2, 16),
            {"closed": True},
            _expect("start", "running", "login", 3, "2026-12-12 20:00"),
        ),
        (
            "running",
            _saved("error", 3, 30),
            {},
            _expect("stop", "stopped", "awaiting_login", 3, "2026-12-12 19:30"),
        ),
        # --- čeká na přihlášení: žádný další push, ani po rebootu nebo zápisu role
        (
            "exited",
            _saved("awaiting_login", 3, 60),
            {},
            _expect("none", "stopped", "awaiting_login", 3, "2026-12-12 19:00"),
        ),
        (
            "",
            _saved("awaiting_login", 3, 600),
            {},
            _expect("none", "stopped", "awaiting_login", 3, "2026-12-12 10:00"),
        ),
        # --- nedělní login a ruční -Login začnou nové kolo
        (
            "exited",
            _saved("awaiting_login", 3, 600),
            {"weekly": True},
            _expect("start", "running", "login", 1, "2026-12-12 20:00"),
        ),
        (
            "running",
            _saved("active", minutes_ago=600),
            {"weekly": True},
            _expect("restart", "running", "login", 1, "2026-12-12 20:00"),
        ),
        (
            "running",
            _saved("login", 1, 5),
            {"weekly": True},
            _expect("none", "running", "login", 1, "2026-12-12 19:55"),
        ),
        (
            "running",
            _saved("active", minutes_ago=600),
            {"login": True},
            _expect("restart", "running", "login", 1, "2026-12-12 20:00"),
        ),
        (
            "exited",
            _saved("awaiting_login", 3, 60),
            {"login": True},
            _expect("start", "running", "login", 1, "2026-12-12 20:00"),
        ),
    ],
)
def test_gateway_krok_sluzby(
    container: str, saved: dict[str, Any] | None, kwargs: dict[str, Any], expected: dict[str, Any]
) -> None:
    assert _core(_step(container, saved, **kwargs)) == expected


def test_gateway_ceka_na_prihlaseni_drzi_upozorneni_a_detail() -> None:
    saved = _saved("awaiting_login", 3, 60, alerted=True, detail="3 pushe IB Key bez potvrzení")
    result = _step("exited", saved)
    assert (result["Alerted"], result["Detail"]) == (True, "3 pushe IB Key bez potvrzení")
    # přechod do čekání: upozornění teprve půjde
    result = _step("running", _saved("login", 3, 20), closed=True)
    assert (result["Alerted"], result["Detail"]) == (False, "3 pushe IB Key bez potvrzení")
    assert _step("", None)["Detail"] == "push IB Key 1/3"


@pytest.mark.parametrize(
    ("container", "saved", "kwargs", "cold"),
    [
        # plný login (smazat token denního restartu): nedělní login a ruční -Login
        ("running", _saved("active", minutes_ago=600), {"weekly": True}, True),
        ("exited", _saved("awaiting_login", 3, 600), {"weekly": True}, True),
        ("running", _saved("active", minutes_ago=600), {"login": True}, True),
        # ostatní starty token použít smějí: bez pushe je login hotový
        ("exited", _saved("active", minutes_ago=600), {}, False),
        ("running", _saved("login", 1, 15), {"closed": True}, False),
        ("", None, {}, False),
    ],
)
def test_gateway_plny_login_jen_nedelni_a_rucni(
    container: str, saved: dict[str, Any] | None, kwargs: dict[str, Any], cold: bool
) -> None:
    assert _step(container, saved, **kwargs)["Cold"] is cold


def test_gateway_chyba_neposle_upozorneni_znovu() -> None:
    # Nález ověřovatele: čekání → chyba (error s počítadlem) → zpět do čekání bez nového Telegramu
    result = _step("exited", _saved("error", 3, 60, alerted=True))
    assert (result["Reason"], result["Alerted"]) == ("awaiting_login", True)


def test_gateway_neznamy_cil_se_odmitne() -> None:
    assert PWSH is not None
    done = subprocess.run(
        [
            PWSH,
            "-NoProfile",
            "-NonInteractive",
            "-Command",
            f". '{LIB / 'DockerHost.ps1'}'; Resolve-GatewayStep -Target 'waiting' "
            "-TargetReason 'active' -Container '' -UtcNow ([datetime]::UtcNow)",
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=120,
        check=False,
    )
    assert done.returncode != 0


@pytest.mark.parametrize(
    ("saved", "expected"),
    [
        (None, False),
        (_saved("login", 1, 5), True),
        (_saved("error", 2, 5), True),
        (_saved("error"), False),
        (_saved("active", minutes_ago=5), False),
        (_saved("awaiting_login", 3, 5), False),
    ],
)
def test_gateway_kolo_loginu(saved: dict[str, Any] | None, expected: bool) -> None:
    arg = "$null" if saved is None else f"('{json.dumps(saved)}' | ConvertFrom-Json)"
    assert _pwsh(f"Test-GatewayInRound {arg}") is expected


@pytest.mark.parametrize(
    ("utc", "push_at", "expected"),
    [
        # neděle 13. 12. 2026: 22:30–23:00 SEČ = 21:30–22:00 UTC
        ("2026-12-13 21:30:30", None, True),
        ("2026-12-13 21:30:30", "'2026-12-12T01:09:54Z'", True),  # start v sobotu
        ("2026-12-13 21:35:30", "'2026-12-13T21:30:30Z'", False),  # už proběhl
        ("2026-12-13 21:59:00", "([datetime]'2026-12-11 01:10')", True),
        ("2026-12-13 21:29:59", None, False),  # 22:29 SEČ
        ("2026-12-13 22:00:00", None, False),  # 23:00 SEČ — zmeškaný login se nedohání
        ("2026-12-12 21:30:00", None, False),  # sobota
        ("2026-12-14 21:30:00", None, False),  # pondělí
        # léto: 22:30 SELČ = 20:30 UTC
        ("2026-07-12 20:30:30", "'2026-07-10T12:00:00+02:00'", True),
        ("2026-07-12 21:30:30", None, False),
        # neděle posunu času 25. 10. 2026 (SEČ od 3:00): 22:30 SEČ = 21:30 UTC
        ("2026-10-25 21:31:00", None, True),
        ("2026-10-25 20:31:00", None, False),
    ],
)
def test_nedelni_login_okno(utc: str, push_at: str | None, expected: bool) -> None:
    arg = push_at if push_at is not None else "$null"
    assert _pwsh(f"Test-WeeklyLoginDue -UtcNow ([datetime]'{utc}') -PushAt {arg}") is expected


@pytest.mark.parametrize(
    ("log", "expected"),
    [
        # řádky IBC z logu serveru 11. 12. (bez titulků oken s číslem účtu)
        ("2026-12-11 02:10:31:250 IBC: Login has completed", True),
        (
            "2026-12-11 02:10:04:113 IBC: Second Factor Authentication initiated\n"
            "2026-12-11 02:10:21:958 IBC: If login has not completed, IBC will exit in 60 seconds",
            False,
        ),
        ("", False),
    ],
)
def test_login_ibc_dokoncen(log: str, expected: bool) -> None:
    quoted = log.replace("'", "''")
    assert _pwsh(f"Test-IbcLoginCompleted '{quoted}'") is expected


@pytest.mark.parametrize(
    ("log", "expected"),
    [
        # tvar řádků IBC ze serveru 13. 12. (#1995)
        (
            "2026-12-13 09:14:47:120 IBC: detected dialog entitled: Second Factor "
            "Authentication; event=Closed\n"
            "2026-12-13 09:14:47:121 IBC: Duration since login: 1026 seconds",
            True,
        ),
        (
            "2026-12-13 08:57:41:350 IBC: Second Factor Authentication initiated\n"
            "2026-12-13 08:57:41:512 IBC: detected dialog entitled: Second Factor "
            "Authentication; event=Opened",
            False,
        ),
        ("", False),
    ],
)
def test_dialog_2fa_zavreny(log: str, expected: bool) -> None:
    quoted = log.replace("'", "''")
    assert _pwsh(f"Test-IbcTwoFactorClosed '{quoted}'") is expected


# --- živost Gateway (#1992, nález #1985; Rozhodnuto 14. 12., 1 A a 2 C) ------------------------

_STUCK = "API Gateway neodpovídá"


@pytest.mark.parametrize(
    ("container", "saved", "kwargs", "expected", "detail"),
    [
        # API odpovídá: přihlášená Gateway zůstává
        (
            "running",
            _saved("active", minutes_ago=600),
            {"probe": "ok"},
            _expect("none", "running", "active", 0, "2026-12-12 10:00"),
            None,
        ),
        # stav z #1985: kontejner running, API bez odpovědi → neodpovídá (od teď)
        (
            "running",
            _saved("active", minutes_ago=600),
            {"probe": "timeout"},
            _expect("none", "running", "unresponsive", 0, "2026-12-12 10:00"),
            _STUCK,
        ),
        # 5 min (2. krok časovače): pořád jen stav
        (
            "running",
            _saved("unresponsive", minutes_ago=600, changed_seconds_ago=300 - 11),
            {"probe": "timeout"},
            _expect("none", "running", "unresponsive", 0, "2026-12-12 10:00"),
            _STUCK,
        ),
        # krok z .path po 9 min: ještě ne (práh 9,5 min)
        (
            "running",
            _saved("unresponsive", minutes_ago=600, changed_seconds_ago=540),
            {"probe": "timeout"},
            _expect("none", "running", "unresponsive", 0, "2026-12-12 10:00"),
            _STUCK,
        ),
        # 3. krok po sobě (changed_at zapsán po sondě, 10 min − 11 s) a otevřený trh → restart
        (
            "running",
            _saved("unresponsive", minutes_ago=600, changed_seconds_ago=600 - 11),
            {"probe": "refused"},
            _expect("restart", "running", "login", 1, "2026-12-12 20:00"),
            "push IB Key 1/3",
        ),
        # zavřený trh: jen stav, restart po otevření (2 C)
        (
            "running",
            _saved("unresponsive", minutes_ago=600, changed_seconds_ago=3600),
            {"probe": "timeout", "market_closed": "$true"},
            _expect("none", "running", "unresponsive", 0, "2026-12-12 10:00"),
            _STUCK,
        ),
        # API zase odpovídá → přihlášená
        (
            "running",
            _saved("unresponsive", minutes_ago=600, changed_seconds_ago=3600),
            {"probe": "ok"},
            _expect("none", "running", "active", 0, "2026-12-12 10:00"),
            None,
        ),
        # sonda neproběhla (Docker nedal IP): stav ani čas se nemění, nic se nehádá
        (
            "running",
            _saved("unresponsive", minutes_ago=600, changed_seconds_ago=3600),
            {},
            _expect("none", "running", "unresponsive", 0, "2026-12-12 10:00"),
            _STUCK,
        ),
        ("running", _saved("active"), {}, _expect("none", "running", "active", 0, None), None),
        # po chybě (bez počítadla) nebo bez uloženého stavu se měří taky
        (
            "running",
            _saved("error"),
            {"probe": "timeout"},
            _expect("none", "running", "unresponsive", 0, None),
            _STUCK,
        ),
        (
            "running",
            None,
            {"probe": "closed"},
            _expect("none", "running", "unresponsive", 0, None),
            _STUCK,
        ),
        # kontejner mezitím skončil: běžný start = push 1, ne restart kvůli živosti
        (
            "exited",
            _saved("unresponsive", minutes_ago=600, changed_seconds_ago=60),
            {},
            _expect("start", "running", "login", 1, "2026-12-12 20:00"),
            "push IB Key 1/3",
        ),
        # nedělní login má přednost (plný login)
        (
            "running",
            _saved("unresponsive", minutes_ago=600, changed_seconds_ago=60),
            {"weekly": True, "probe": "timeout"},
            _expect("restart", "running", "login", 1, "2026-12-12 20:00"),
            "push IB Key 1/3",
        ),
    ],
)
def test_gateway_zivost(
    container: str,
    saved: dict[str, Any] | None,
    kwargs: dict[str, Any],
    expected: dict[str, Any],
    detail: str | None,
) -> None:
    result = _step(container, saved, **kwargs)
    assert _core(result) == expected
    assert result["Detail"] == detail
    liveness = expected["Action"] == "restart" and not kwargs.get("weekly")
    assert result["Liveness"] is liveness
    assert result["Cold"] is bool(kwargs.get("weekly"))


def test_jeden_restart_kvuli_zivosti_na_vypadek() -> None:
    # Rozhodnuto 14. 12., 5 A: restart kvůli živosti si zapamatuje čas ...
    stuck = _saved("unresponsive", minutes_ago=600, changed_seconds_ago=600)
    restart = _step("running", stuck, probe="timeout")
    assert (restart["Action"], restart["Liveness"]) == ("restart", True)
    assert restart["LivenessAt"] == "2026-12-12 20:00"
    # ... drží ho kolo loginu i přihlášená Gateway po něm ...
    marked = "2026-12-12T19:30:00Z"
    in_round = _step("running", _saved("login", 1, 5, liveness_at=marked))
    assert in_round["LivenessAt"] == "2026-12-12 19:30"
    logged = _step("running", _saved("login", 1, 5, liveness_at=marked), login_seen=True)
    assert (logged["Reason"], logged["LivenessAt"]) == ("active", "2026-12-12 19:30")
    # ... a když API neodpoví ani po něm, další restart nepřijde: jen stav a jedno upozornění
    again = _saved("unresponsive", minutes_ago=30, changed_seconds_ago=600, liveness_at=marked)
    result = _step("running", again, probe="timeout")
    assert _core(result) == _expect("none", "running", "unresponsive", 0, "2026-12-12 19:30")
    assert (result["RestartFailed"], result["Alerted"], result["Liveness"]) == (True, False, False)
    assert result["LivenessAt"] == "2026-12-12 19:30"
    sent = _step("running", {**again, "alerted": True}, probe="timeout")
    assert (sent["RestartFailed"], sent["Alerted"]) == (True, True)
    # před prahem ještě není co hlásit
    early = _saved("unresponsive", minutes_ago=30, changed_seconds_ago=120, liveness_at=marked)
    assert _step("running", early, probe="timeout")["RestartFailed"] is False
    # první odpověď API omezení zruší; další výpadek smí zase restartovat
    ok = _step("running", again, probe="ok")
    assert (ok["Reason"], ok["LivenessAt"]) == ("active", None)
    # jiné starty (nedělní login, požadavek) čas nemažou
    weekly = _step("running", again, probe="timeout", weekly=True)
    assert (weekly["Action"], weekly["LivenessAt"]) == ("restart", "2026-12-12 19:30")


@pytest.mark.parametrize(
    ("utc", "restart"),
    [
        ("2026-12-12 20:00", False),  # sobota
        ("2026-12-15 22:30", False),  # úterý, denní pauza 16:30 CT
        ("2026-12-13 22:35", False),  # neděle 23:35 SEČ, před otevřením
        ("2026-12-13 23:05", True),  # nedělní otevření 17:05 CT
        ("2026-12-15 15:00", True),  # úterý, otevřený trh
    ],
)
def test_restart_zivosti_a_telegram_jen_pri_otevrenem_trhu(utc: str, restart: bool) -> None:
    # Restart kvůli živosti nese Liveness = Telegram; obojí jen při otevřeném trhu (AGENTS.md)
    now = dt.datetime.strptime(utc, "%Y-%m-%d %H:%M").replace(tzinfo=dt.UTC)
    saved = _saved("unresponsive", minutes_ago=600)
    saved["changed_at"] = _utc_iso(now - dt.timedelta(minutes=30))
    result = _step(
        "running",
        saved,
        probe="timeout",
        market_closed=f"(Test-MarketClosed -UtcNow ([datetime]'{utc}'))",
        now=utc,
    )
    assert (result["Action"], result["Liveness"]) == (
        ("restart", True) if restart else ("none", False)
    )


def _listener_probe(server: str, timeout_ms: int = 5000) -> Any:
    """Test-GatewayApi proti lokálnímu TcpListener; `server` = tělo vlákna (param $l)."""
    job = "$null"
    if server:
        job = f"Start-ThreadJob -ArgumentList $l -ScriptBlock {{ param($l) {server} }}"
    body = (
        "& {\n"
        "$l = [Net.Sockets.TcpListener]::new([Net.IPAddress]::Loopback, 0); $l.Start()\n"
        "$port = $l.LocalEndpoint.Port\n"
        f"$job = {job}\n"
        f"try {{ Test-GatewayApi -HostName 127.0.0.1 -Port $port -TimeoutMs {timeout_ms} }}\n"
        "finally { if ($job) { $job | Wait-Job -Timeout 10 | Remove-Job -Force }; $l.Stop() }\n"
        "}"
    )
    return _pwsh(body)


_REPLY = (
    "$c = $l.AcceptTcpClient(); $s = $c.GetStream(); $b = [byte[]]::new(64); "
    "[void]$s.Read($b, 0, 64); "
    '$m = [Text.Encoding]::ASCII.GetBytes("178`020261213 23:55:01 CET`0"); '
    "$r = [byte[]](@(0, 0, 0, $m.Length) + $m); $s.Write($r, 0, $r.Length); "
    "Start-Sleep -Milliseconds 300; $c.Dispose()"
)


def test_sonda_api_odpoved_gateway() -> None:
    assert _listener_probe(_REPLY) == "ok"


def test_sonda_api_zasekla_jvm_1985() -> None:
    # Jádro spojení přijme (backlog listeneru), JVM neodpoví — přesně stav z #1985
    assert _listener_probe("", timeout_ms=700) == "timeout"


def test_sonda_api_spojeni_ukoncene_a_odmitnute() -> None:
    assert _listener_probe("$c = $l.AcceptTcpClient(); $c.Dispose()") == "closed"
    body = (
        "$l = [Net.Sockets.TcpListener]::new([Net.IPAddress]::Loopback, 0); $l.Start()\n"
        "$port = $l.LocalEndpoint.Port; $l.Stop()\n"
        "Test-GatewayApi -HostName 127.0.0.1 -Port $port -TimeoutMs 5000"
    )
    assert _pwsh(body) == "refused"


def test_sonda_api_uvod_a_odpoved() -> None:
    # Úvod jako ib_async: `API\0`, délka 9 big-endian, `v157..178`; žádné přihlašovací údaje
    hello = _pwsh("[Convert]::ToHexString((Get-ApiHandshakeBytes))")
    assert bytes.fromhex(hello) == b"API\x00\x00\x00\x00\x09v157..178"
    parse = 'ConvertFrom-ApiHandshake ([Text.Encoding]::ASCII.GetBytes("{}"))'
    assert _pwsh(parse.format("178`020261213 23:55:01 CET`0")) == 178
    assert _pwsh(f"$null -eq ({parse.format('HTTP/1.1 400')})") is True


# --- požadavek přihlášení z UI (#1992) ----------------------------------------------------------


def _request(state: str = "pending", requested: str = "2026-12-12T19:58:00Z", **extra: Any) -> Any:
    return {
        "id": "0123456789abcdef",
        "kind": "ibkr_login",
        "state": state,
        "requested_at": requested,
        "updated_at": requested,
        "detail": None,
        **extra,
    }


def _ps_json(value: Any) -> str:
    if value is None:
        return "$null"
    quoted = json.dumps(value, ensure_ascii=False).replace("'", "''")
    return f"('{quoted}' | ConvertFrom-Json)"


@pytest.mark.parametrize(
    ("request_", "expected"),
    [
        (None, False),
        (_request("pending"), True),
        (_request("running"), True),
        (_request("done"), False),
        (_request("failed"), False),
        (_request(kind="update_pc"), False),
        (_request(id=""), False),
        (_request(requested_at=None), False),
        (_request(requested_at="včera"), False),
    ],
)
def test_pozadavek_otevreny(request_: Any, expected: bool) -> None:
    assert _pwsh(f"Test-LoginRequestOpen {_ps_json(request_)}") is expected


@pytest.mark.parametrize(
    ("request_", "saved", "expected"),
    [
        # žádné kolo nebo kolo starší než požadavek → nové kolo
        (_request(), None, True),
        (_request(), _saved("active", minutes_ago=600), True),
        (_request(), _saved("awaiting_login", 3, 60), True),
        # 4 A: požadavek během běžícího kola (push 2/3 před 5 min) začne nové
        (_request(), _saved("login", 2, 5), True),
        # kolo začalo po požadavku (i v téže sekundě): splněno, druhé kolo nezačne
        (_request(requested="2026-12-12T19:55:00Z"), _saved("login", 1, 5), False),
        (_request("running", "2026-12-12T19:50:00Z"), _saved("login", 1, 5), False),
        (_request(requested="2026-12-12T19:30:00Z"), _saved("active", minutes_ago=20), False),
        # uzavřený požadavek nic nespouští
        (_request("done"), _saved("active", minutes_ago=600), False),
    ],
)
def test_pozadavek_zacne_kolo(request_: Any, saved: Any, expected: bool) -> None:
    assert _pwsh(f"Test-LoginRequestDue {_ps_json(request_)} {_ps_json(saved)}") is expected


def _result(request_: Any, step: dict[str, Any], target_reason: str = "active") -> Any:
    step_ps = (
        f"[pscustomobject]@{{ Reason = '{step['Reason']}'; Detail = '{step.get('Detail') or ''}'; "
        f"PushAt = {step['PushAt']} }}"
    )
    return _pwsh(f"Resolve-LoginRequestResult {_ps_json(request_)} ({step_ps}) '{target_reason}'")


_AFTER = "([datetime]'2026-12-12 20:00')"
_BEFORE = "([datetime]'2026-12-12 10:00')"


@pytest.mark.parametrize(
    ("request_", "step", "target_reason", "expected"),
    [
        (
            _request(),
            {"Reason": "viewer", "PushAt": _BEFORE},
            "viewer",
            {
                "State": "failed",
                "Detail": "role prohlížení: IBKR drží aktivní stroj, Gateway se nespouští",
            },
        ),
        (
            _request("running"),
            {"Reason": "ibkr_off", "PushAt": _AFTER},
            "ibkr_off",
            {
                "State": "failed",
                "Detail": "přepínač „IBKR na serveru“ je vypnutý, Gateway se nespouští",
            },
        ),
        (
            _request(),
            {"Reason": "login", "Detail": "push IB Key 1/3", "PushAt": _AFTER},
            "active",
            {"State": "running", "Detail": "push IB Key 1/3"},
        ),
        (
            _request("running"),
            {"Reason": "active", "PushAt": _AFTER},
            "active",
            {"State": "done", "Detail": "IBKR na serveru přihlášené"},
        ),
        (
            _request("running"),
            {"Reason": "unresponsive", "Detail": _STUCK, "PushAt": _AFTER},
            "active",
            {"State": "done", "Detail": "IBKR na serveru přihlášené"},
        ),
        (
            _request("running"),
            {
                "Reason": "awaiting_login",
                "Detail": "3 pushe IB Key bez potvrzení",
                "PushAt": _AFTER,
            },
            "active",
            {"State": "failed", "Detail": "3 pushe IB Key bez potvrzení"},
        ),
        # kolo po požadavku ještě nezačalo (např. -WhatIf): beze změny
        (_request(), {"Reason": "active", "PushAt": _BEFORE}, "active", None),
        (_request(), {"Reason": "active", "PushAt": "$null"}, "active", None),
        (_request("done"), {"Reason": "active", "PushAt": _AFTER}, "active", None),
        (None, {"Reason": "login", "PushAt": _AFTER}, "active", None),
    ],
)
def test_vysledek_pozadavku(
    request_: Any, step: dict[str, Any], target_reason: str, expected: Any
) -> None:
    assert _result(request_, step, target_reason) == expected


def test_pozadavek_behem_kola_zacne_nove_s_pushem_1() -> None:
    # 4 A: push 2/3 visí na telefonu, vlastník pošle požadavek → nové kolo 1/3 s plným loginem
    request_ = _request(requested="2026-12-12T19:59:00Z")
    saved = _saved("login", 2, 5)
    due = _pwsh(f"Test-LoginRequestDue {_ps_json(request_)} {_ps_json(saved)}")
    step = _step("running", saved, login=due)
    assert _core(step) == _expect("restart", "running", "login", 1, "2026-12-12 20:00")
    assert step["Cold"] is True
    pushed = {"Reason": "login", "Detail": step["Detail"], "PushAt": _AFTER}
    assert _result(request_, pushed) == {"State": "running", "Detail": "push IB Key 1/3"}
    # další krok: kolo je novější než požadavek, další kolo nezačne
    saved_after = _saved("login", 1, 0)
    assert _pwsh(f"Test-LoginRequestDue {_ps_json(request_)} {_ps_json(saved_after)}") is False


@pytest.mark.parametrize(
    ("utc", "reason", "alerted", "expected"),
    [
        ("2026-12-12 20:00", "awaiting_login", False, False),  # sobota
        ("2026-12-15 22:30", "awaiting_login", False, False),  # úterý, denní pauza 16:30 CT
        ("2026-12-13 22:35", "awaiting_login", False, False),  # neděle 23:35 SEČ, před otevřením
        ("2026-12-13 23:05", "awaiting_login", False, True),  # nedělní otevření 17:05 CT
        ("2026-12-15 15:00", "awaiting_login", False, True),  # úterý, otevřený trh
        ("2026-12-15 15:00", "awaiting_login", True, False),  # už odešlo
        ("2026-12-15 15:00", "login", False, False),
    ],
)
def test_upozorneni_ceka_na_prihlaseni_jen_pri_otevrenem_trhu(
    utc: str, reason: str, alerted: bool, expected: bool
) -> None:
    body = (
        f"Test-GatewayAlertDue '{reason}' ${str(alerted).lower()} "
        f"(Test-MarketClosed -UtcNow ([datetime]'{utc}'))"
    )
    assert _pwsh(body) is expected


def test_sluzba_gateway_cte_parser_enginu_a_kolo_loginu() -> None:
    script = (REPO / "scripts" / "gateway-control.ps1").read_text(encoding="utf-8-sig")
    # Rozhodnuto 10. 12. v #1094, 2 A: role a přepínač z parseru enginu, stav týmž modulem
    assert "@('gateway')" in script
    assert "'gateway-state'" in script
    assert "ConvertFrom-Json" in script
    # #1976: rozhoduje čistá funkce kroku, login z logu IBC, nedělní okno
    assert "Resolve-GatewayStep" in script
    assert "Test-IbcLoginCompleted" in script
    assert "Test-WeeklyLoginDue" in script
    assert "--pushes" in script and "--push-at" in script and "'--alerted'" in script
    # restart = stop + up (nová JVM = push, up po změně compose.server.yml kontejner vytvoří)
    stop = "if ($step.Action -in 'stop', 'restart') { $commands.Add(@('stop', 'ib-gateway')) }"
    up = "if ($step.Action -in 'start', 'restart') { $commands.Add(@('up', '-d', 'ib-gateway')) }"
    assert script.index(stop) < script.index("'autorestart'") < script.index(up)
    assert "docker compose restart" not in script  # `restart` by nepřevzal změnu kontejneru
    # stav kola se zapíše před zásahem do Dockeru (nález ověřovatele: jinak push 1/3 bez konce)
    pre_save = script.index("if ($false -eq (Save-GatewayState $step)) { exit 1 }")
    assert pre_save < script.index("foreach ($verb in $commands)")
    # plný login smaže token denního restartu ve svazku, cesty se nevypisují
    assert "'--entrypoint', 'find', 'ib-gateway-init'" in script
    assert "'-name', 'autorestart', '-print', '-delete'" in script
    # rada v Telegramu jako uživatel gex (skupiny docker a gexlens)
    assert "sudo -u gex pwsh -NoProfile -File $repo/scripts/gateway-control.ps1 -Login" in script
    # upozornění jen při otevřeném trhu, téma IBKR spojení (AGENTS.md)
    assert "Test-GatewayAlertDue" in script
    assert "Test-MarketClosed -UtcNow $now" in script
    assert "-Topic 'ibkr_connection'" in script
    # -WhatIf nic nemění
    assert "SupportsShouldProcess" in script
    assert "ShouldProcess('ib-gateway'" in script
    assert "ShouldProcess('Telegram'" in script
    # #1995: další push až po zavření dialogu 2FA (z téhož logu jako login)
    assert "$twoFactorClosed = Test-IbcTwoFactorClosed $log" in script
    # #1992 požadavek z UI: nové kolo jako -Login, průběh jen přes API (requests/ je pro gex
    # jen ke čtení, #1850), token jménem z .env a nikdy do logu
    assert "Test-LoginRequestDue $request $saved" in script
    assert "-Login:($manual -or $due)" in script
    # PUT je společný s aktualizací PC (Send-HostRequestResult v knihovně, #2006)
    assert "Send-HostRequestResult -ApiBase $apiBase -Kind 'ibkr_login'" in script
    lib = (LIB / "DockerHost.ps1").read_text(encoding="utf-8-sig")
    assert '-Method Put -Uri "$ApiBase/instance/requests/$Kind"' in lib
    assert "Get-OpsAlertSetting 'GEXLENS_API_TOKEN'" in lib
    assert "'X-GEXLens-Token' = $token" in lib
    for text in (script, lib):
        assert not re.search(r"Write-(Step|Host|Warning)[^\n]*\$token", text)
    assert "Set-Content" not in script and "Out-File" not in script
    # výsledek požadavku až po uložení stavu; chyba služby požadavek uzavře
    final_save = script.rindex("if ($false -eq (Save-GatewayState $step)) { exit 1 }")
    assert final_save < script.index("Resolve-LoginRequestResult $request $step")
    assert "Send-LoginRequestResult $request 'failed'" in script
    # živost: sonda jen u přihlášené Gateway, restart s Telegramem až po uložení stavu kola
    assert "Test-GatewayApi -HostName $address" in script
    # 5 A: čas restartu kvůli živosti se ukládá, chyba služby ho drží, „restart nepomohl“ jednou
    # a při zavřeném trhu jen do logu
    assert "@('--liveness-at', (Format-Utc $Step.LivenessAt))" in script
    assert "Alerted = [bool]$alerted; LivenessAt = $liveAt" in script
    assert (
        "if ($step.RestartFailed -and -not $step.Alerted) {\n        if ($marketClosed) {" in script
    )
    assert "-not (Test-GatewayInRound $saved)" in script
    assert "\"$(if ($saved) { $saved.reason })\" -ne 'awaiting_login'" in script
    # start = čas po `up`: log nové JVM a požadavek během zastavení nespustí druhé kolo
    up_loop = script.index("foreach ($verb in $commands)")
    assert up_loop < script.index("{ $step.PushAt = [DateTime]::UtcNow }")
    assert pre_save < script.index("$step.Liveness -and $PSCmdlet.ShouldProcess('Telegram'")


def test_compose_gateway_bez_vlastniho_reloginu_v_case_chicaga() -> None:
    # Rozhodnuto 10. 12. v #1094, 2 A a 3 A: start Gateway řídí jen služba (každý start = push),
    # denní restart 16:05 CT vždy v pauze Globexu, nedělní login časovačem hostitele
    compose = (REPO / "compose.server.yml").read_text(encoding="utf-8")
    gateway = compose[compose.index("  ib-gateway:\n") : compose.index("\n  api:\n")]
    assert 'restart: "no"' in gateway
    assert "restart: unless-stopped" not in gateway
    assert "TWOFA_TIMEOUT_ACTION: exit" in gateway
    assert 'RELOGIN_AFTER_TWOFA_TIMEOUT: "no"' in gateway
    # IBC čte přes DateTimeFormatter "hh:mm a": přesně dvě číslice hodin (nález ověřovatele)
    assert 'AUTO_RESTART_TIME: "04:05 PM"' in gateway
    restart_time = re.search(r'AUTO_RESTART_TIME: "([^"]*)"', gateway)
    assert restart_time is not None
    assert re.fullmatch(r"(0[1-9]|1[0-2]):[0-5]\d [AP]M", restart_time.group(1))
    assert 'TWS_COLD_RESTART: ""' in gateway
    assert "TZ: America/Chicago" in gateway
    assert "TIME_ZONE: America/Chicago" in gateway
    # jts.ini ve svazku drží pásmo Gateway z prvního startu (Europe/Prague) — init ho přepíše
    init = compose[compose.index("  ib-gateway-init:\n") : compose.index("  ib-gateway:\n")]
    assert "TimeZone=America/Chicago" in init
    assert "chown ibgateway:ibgateway" in init


def test_jednotky_gateway_a_bootstrap() -> None:
    systemd = REPO / "scripts" / "systemd"
    path_unit = (systemd / "gexlens-gateway.path").read_text(encoding="utf-8")
    service = (systemd / "gexlens-gateway.service").read_text(encoding="utf-8")
    assert "PathChanged=/srv/gexlens/data/local/instance.json" in path_unit
    assert "PathChanged=/srv/gexlens/data/local/instance_settings.json" in path_unit
    # požadavek přihlášení z UI spustí službu hned (#1992), časovač je záchrana
    assert "PathChanged=/srv/gexlens/data/local/requests/ibkr_login.json" in path_unit
    assert "Also=gexlens-gateway.service" in path_unit
    assert "User=gex" in service
    assert "scripts/gateway-control.ps1" in service
    assert "WantedBy=multi-user.target" in service  # po rebootu se stav řídí souborem
    bootstrap = (REPO / "scripts" / "server" / "bootstrap.sh").read_text(encoding="utf-8")
    # Rozhodnuto 11. 12. v #1094, A (nahrazuje 10. 12. 3 A): entrypoint kontejnerů (#542) vrací
    # data/ na 10001:10001, gex proto zapisuje přes skupinu gexlens s gid 10001
    assert "readonly APP_UID=10001 " in bootstrap
    assert "readonly APP_GROUP=gexlens" in bootstrap
    assert 'groupadd -g "$APP_UID" "$APP_GROUP"' in bootstrap
    assert 'usermod -aG "$APP_GROUP" gex' in bootstrap
    assert 'ensure_dir "$ROOT/data/local" 2775 "$APP_UID:$APP_UID"' in bootstrap
    assert 'ensure_dir "$ROOT/data/reports" 2775 "$APP_UID:$APP_UID"' in bootstrap
    # #1968: log enginu ukládá gex při nasazení; #1807: zdroj mountu frontendu založený předem
    assert 'ensure_dir "$ROOT/data/logs" 2775 "$APP_UID:$APP_UID"' in bootstrap
    assert 'ensure_dir "$ROOT/data/local/versions" 755 "$APP_UID:$APP_UID"' in bootstrap
    assert '"$APP_UID:gex"' not in bootstrap
    entrypoint = (REPO / "docker" / "entrypoint.sh").read_text(encoding="utf-8")
    assert "RUN_UID=10001" in entrypoint
    assert "RUN_GID=10001" in entrypoint
    # 4 A z 10. 12.: zapnutí jednotky; 2 A z 12. 12.: časovač každých 5 min
    assert "gexlens-gateway.path" in bootstrap
    assert "gexlens-gateway.timer" in bootstrap
    timer = (systemd / "gexlens-gateway.timer").read_text(encoding="utf-8")
    assert "OnCalendar=*:0/5:30" in timer
    assert "Unit=gexlens-gateway.service" in timer
    assert "WantedBy=timers.target" in timer
    assert "sync --all-packages --no-dev --frozen" in bootstrap


_SERVE = json.dumps(
    {
        "TCP": {"443": {"HTTPS": True}},
        "Web": {
            "stroj.example.ts.net:443": {"Handlers": {"/": {"Proxy": "http://127.0.0.1:8080"}}}
        },
    }
)


@pytest.mark.parametrize(
    ("status", "target", "expected"),
    [
        (_SERVE, "http://127.0.0.1:8080", True),
        (_SERVE, "http://127.0.0.1:8081", False),
        ("", "http://127.0.0.1:8080", False),  # nic nenastaveno
        ("{}", "http://127.0.0.1:8080", False),
        (
            json.dumps({"Web": {"x:443": {"Handlers": {"/": {"Path": "/srv"}}}}}),
            "http://127.0.0.1:8080",
            False,
        ),
    ],
)
def test_tailscale_serve_proxy(status: str, target: str, expected: bool) -> None:
    quoted = status.replace("'", "''")
    assert _pwsh(f"Test-TailscaleServeProxy '{quoted}' '{target}'") is expected


def test_bootstrap_instaluje_kazdou_zapinanou_jednotku() -> None:
    # Nález ověřovatele #1850: glob kroku jednotek bez *.path by gexlens-gateway.path
    # nenainstaloval a bootstrap by skončil na „jednotka … chybí“
    bootstrap = (REPO / "scripts" / "server" / "bootstrap.sh").read_text(encoding="utf-8")
    loop = next(line for line in bootstrap.splitlines() if "scripts/systemd/*." in line)
    enabled = next(
        line for line in bootstrap.splitlines() if line.startswith("readonly UNITS_ENABLE=")
    )
    units = enabled.split("(", 1)[1].split(")", 1)[0].split()
    assert "gexlens-gateway.path" in units
    assert "gexlens-gateway.timer" in units
    for unit in units:
        assert (REPO / "scripts" / "systemd" / unit).is_file(), unit
        assert f"/scripts/systemd/*.{unit.rsplit('.', 1)[1]}" in loop, unit


def test_obnova_serveru_nespusti_gateway_mimo_sluzbu() -> None:
    # Holé `up -d` by Gateway spustilo i v roli prohlížení (push IB Key); rozhoduje služba
    restore = (REPO / "scripts" / "restore.sh").read_text(encoding="utf-8")
    assert "\ndocker compose up -d\n" not in restore
    assert "grep -vx -e ib-gateway -e ib-gateway-init" in restore
    assert 'docker compose up -d --no-deps "${services[@]}"' in restore
    assert "scripts/gateway-control.ps1" in restore
