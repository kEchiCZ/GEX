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

import json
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
    ("info_ok", "status", "busy", "minutes", "expected"),
    [
        ("$true", "stopped", "@()", 0, "ok"),
        # 13. 10. 2026: daemon pryč, Docker Desktop „stopped" → restart
        ("$false", "stopped", "@()", 0, "restart"),
        ("$false", "unknown", "@()", 0, "restart"),
        ("$false", "", "@()", 0, "restart"),
        # deploy / kompaktace / aktualizace Docker zastavují záměrně
        ("$false", "stopped", "@('compact-docker-vhdx')", 0, "skip-busy"),
        # restart jen při stavu ≠ running (rozhodnutí vlastníka) → jen upozornit
        ("$false", "running", "@()", 30, "hung"),
        # přechodový stav: chvíli počkat, po 10 min restart
        ("$false", "starting", "@()", 5, "wait"),
        ("$false", "starting", "@()", 10, "restart"),
    ],
)
def test_rozhodnuti_hlidace(
    info_ok: str, status: str, busy: str, minutes: int, expected: str
) -> None:
    action = _pwsh(
        f"Resolve-WatchdogAction -InfoOk {info_ok} -Status '{status}' -Busy {busy} "
        f"-IncidentMinutes {minutes}"
    )
    assert action == expected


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


def test_hlidac_aktivni_texty_beze_zmeny() -> None:
    # Aktivní stroj dostává tytéž zprávy jako před #1857
    assert _watchdog_message("hung", "run") == (
        "Docker daemon neodpovídá od 2026-12-03T14:00:00, Docker Desktop přitom hlásí running"
        " — sběr dat může stát. Hlídač restartuje jen zastavený Docker; zkontroluj Docker Desktop."
    )
    assert _watchdog_message("failed", "run") == (
        "Docker nenaběhl ani po restartu hlídačem (výpadek od 2026-12-03T14:00:00)"
        " — sběr dat stojí. Další pokus za 5 min; zkontroluj Docker Desktop."
    )
    assert _watchdog_message("restarted", "run") == (
        "Hlídač restartoval Docker Desktop (výpadek od 2026-12-03T14:00:00, stav byl 'stopped'):"
        " kontejnery 5/5."
    )


@pytest.mark.parametrize("kind", ["hung", "failed", "restarted"])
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


@pytest.mark.parametrize(
    ("target", "container", "expected"),
    [
        ("running", "running", "none"),  # běžící Gateway se nerestartuje (push IB Key)
        ("running", "restarting", "none"),
        ("running", "paused", "none"),
        ("running", "exited", "start"),
        ("running", "created", "start"),
        ("running", "dead", "start"),
        ("running", "", "start"),  # kontejner není (první start, po `compose down`)
        ("stopped", "running", "stop"),
        ("stopped", "restarting", "stop"),
        ("stopped", " paused\n", "stop"),
        ("stopped", "exited", "none"),
        ("stopped", "", "none"),
    ],
)
def test_gateway_akce_podle_cile_a_kontejneru(target: str, container: str, expected: str) -> None:
    assert _pwsh(f"Resolve-GatewayAction -Target '{target}' -Container \"{container}\"") == expected


def test_gateway_neznamy_cil_se_odmitne() -> None:
    assert PWSH is not None
    done = subprocess.run(
        [
            PWSH,
            "-NoProfile",
            "-NonInteractive",
            "-Command",
            f". '{LIB / 'DockerHost.ps1'}'; Resolve-GatewayAction -Target 'waiting' -Container ''",
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=120,
        check=False,
    )
    assert done.returncode != 0


def test_sluzba_gateway_cte_parser_enginu_a_nerestartuje() -> None:
    script = (REPO / "scripts" / "gateway-control.ps1").read_text(encoding="utf-8-sig")
    # Rozhodnuto 10. 12. v #1094, 2 A: role a přepínač z parseru enginu, stav týmž modulem
    assert "@('gateway')" in script
    assert "'gateway-state'" in script
    assert "Resolve-GatewayAction" in script
    assert "ConvertFrom-Json" in script
    # běžící Gateway se nikdy nerestartuje (nový login = push IB Key)
    assert "restart" not in script.replace("nerestartuje", "")
    assert "@('up', '-d', 'ib-gateway')" in script
    assert "@('stop', 'ib-gateway')" in script
    # -WhatIf nic nemění
    assert "SupportsShouldProcess" in script
    assert "ShouldProcess('ib-gateway'" in script


def test_jednotky_gateway_a_bootstrap() -> None:
    systemd = REPO / "scripts" / "systemd"
    path_unit = (systemd / "gexlens-gateway.path").read_text(encoding="utf-8")
    service = (systemd / "gexlens-gateway.service").read_text(encoding="utf-8")
    assert "PathChanged=/srv/gexlens/data/local/instance.json" in path_unit
    assert "PathChanged=/srv/gexlens/data/local/instance_settings.json" in path_unit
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
    assert '"$APP_UID:gex"' not in bootstrap
    entrypoint = (REPO / "docker" / "entrypoint.sh").read_text(encoding="utf-8")
    assert "RUN_UID=10001" in entrypoint
    assert "RUN_GID=10001" in entrypoint
    # 4 A z 10. 12.: zapnutí jednotky
    assert "gexlens-gateway.path" in bootstrap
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
