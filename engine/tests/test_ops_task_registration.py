"""Úlohy Task Scheduleru logují mimo repo (#1638, lessons-learned 2026-09-10).

Repo leží pod Defenderem „Řízený přístup ke složkám" a pwsh ze Store má
povolení jen pro konkrétní verzi: po aktualizaci pwsh přesměrování logu do repa
selže dřív, než skript začne (10. 9., 24. 9. a 19.–24. 10. 2026 — walk-forward
a kompaktace VHDX tak tiše neběžely). Statická kontrola registrací, bez pwsh.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"
REGISTRATIONS = sorted(SCRIPTS.glob("register-*-task.ps1"))


def test_registrace_uloh_se_nasly() -> None:
    assert len(REGISTRATIONS) >= 8


@pytest.mark.parametrize("path", REGISTRATIONS, ids=lambda path: path.name)
def test_uloha_loguje_do_ops_log_dir_ne_do_repa(path: Path) -> None:
    text = path.read_text(encoding="utf-8")
    assert re.search(r"^\$log = Join-Path \(Get-OpsLogDir\) '[\w-]+\.log'$", text, re.MULTILINE)
    assert not re.search(r"Join-Path \$repo '[^']*\.log'", text)


# ── Noční záloha restic (#1804): jediný spouštěč 23:15, bez dohánění ──

NIGHTLY = SCRIPTS / "register-backup-nightly-task.ps1"


def test_nocni_zaloha_ma_jediny_spoustec_2315_bez_dohaneni() -> None:
    # Jen kód, ne komentáře. Registraci schválně nespouštíme ani s podvrženým
    # Register-ScheduledTask: modul ScheduledTasks se při prvním použití načte
    # a podvrh přepíše, takže by test zaregistroval skutečnou úlohu (6. 12. 2026).
    lines = NIGHTLY.read_text(encoding="utf-8").splitlines()
    text = "\n".join(line for line in lines if not line.lstrip().startswith("#"))
    assert re.search(r"^\s*\[string\]\$At = '23:15'$", text, re.MULTILINE)
    assert len(re.findall(r"New-LocalWeeklyTrigger|New-ScheduledTaskTrigger", text)) == 1
    days = re.search(r"New-LocalWeeklyTrigger -DaysOfWeek ([\w, ]+) -At \$At", text)
    assert days is not None
    assert {day.strip() for day in days.group(1).split(",")} == {
        "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday",
    }  # fmt: skip
    # Přeskočené noci se nedohánějí a nic se neopakuje (Rozhodnuto 19. 11. v #1094)
    assert "StartWhenAvailable" not in text
    assert "Repetition" not in text
    assert "-Trigger $trigger " in text


# ── Aktualizace PC na verzi serveru (#2006): každou minutu, bez souběžného běhu ──

UPDATE_PC = SCRIPTS / "register-update-pc-task.ps1"


def test_aktualizace_pc_kazdou_minutu_bez_soubehu() -> None:
    # Jen kód, ne komentáře; registrace se nespouští (viz test noční zálohy)
    lines = UPDATE_PC.read_text(encoding="utf-8").splitlines()
    text = "\n".join(line for line in lines if not line.lstrip().startswith("#"))
    assert re.search(r"^\s*\[int\]\$EveryMinutes = 1$", text, re.MULTILINE)
    assert len(re.findall(r"New-LocalWeeklyTrigger|New-ScheduledTaskTrigger", text)) == 1
    assert "-RepetitionInterval (New-TimeSpan -Minutes $EveryMinutes)" in text
    # stažení image trvá minuty: další běh nezačne, dokud předchozí běží; strop 30 min
    assert "-MultipleInstances IgnoreNew" in text
    assert "-ExecutionTimeLimit (New-TimeSpan -Minutes 30)" in text
    # úloha spouští skript aktualizace bez okna konzole, pwsh plnou cestou (#1638)
    assert "'scripts\\update-pc-to-peer.ps1'" in text
    assert (SCRIPTS / "update-pc-to-peer.ps1").is_file()
    assert "--headless" in text and "'Microsoft\\WindowsApps\\pwsh.exe'" in text
    assert "-Trigger $trigger " in text
