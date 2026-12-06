# Registrace noční zálohy restic do Task Scheduleru (F7a #1804).
#
# Úloha „GEXLens backup-nightly": jediný spouštěč denně 23:15 místního času, bez
# opakování a bez dohánění zmeškaných startů (bez StartWhenAvailable): T7 bývá
# připojený jen chvíli a záloha po probuzení PC uprostřed dne by běžela v otevřeném
# trhu (Rozhodnuto 19. 11. v #1094, varianta A). V pauze Globexu (23:00–24:00) za
# kompaktací (po, st, pá 23:05) a update-offhours (23:10), na které skript počká.
# V týdnech posunu letního času USA vs. EU vyjde do otevřeného trhu — ops má cpus 1.0
# a pg_dump sběr nezastaví.
#
# Spustit jednou pod účtem, který má docker (bez správce):
#   pwsh -File scripts/register-backup-nightly-task.ps1
# Odregistrace: Unregister-ScheduledTask -TaskName 'GEXLens backup-nightly' -Confirm:$false
# Ruční spuštění: Start-ScheduledTask -TaskName 'GEXLens backup-nightly'
[CmdletBinding()]
param(
    [string]$TaskName = 'GEXLens backup-nightly',
    [string]$At = '23:15'
)
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'lib\LocalTrigger.ps1')
. (Join-Path $PSScriptRoot 'lib\DockerHost.ps1')
$repo = Split-Path -Parent $PSScriptRoot
$script = Join-Path $repo 'scripts\backup-nightly.ps1'
if (-not (Test-Path $script)) { throw "Nenalezen $script" }
# Log mimo repo: D:\Documents chrání Řízený přístup ke složkám (lessons-learned 2026-09-10, #1638)
$log = Join-Path (Get-OpsLogDir) 'backup-nightly.log'

# Plná cesta pwsh přes App Execution Alias — přežije aktualizaci verze (lessons-learned 2026-09-24)
$pwsh = Join-Path $env:LOCALAPPDATA 'Microsoft\WindowsApps\pwsh.exe'
if (-not (Test-Path $pwsh)) { $pwsh = (Get-Command pwsh).Source }
# conhost --headless: bez okna konzole na ploše
$argument = "--headless `"$pwsh`" -NoProfile -ExecutionPolicy Bypass -Command `"& '$script' *>> '$log'`""
$action = New-ScheduledTaskAction -Execute (Join-Path $env:windir 'System32\conhost.exe') -Argument $argument -WorkingDirectory $repo
# Místní čas, ne UTC (#1277/#1278); jeden spouštěč na všech sedm dní
$trigger = New-LocalWeeklyTrigger -DaysOfWeek Monday, Tuesday, Wednesday, Thursday, Friday, Saturday, Sunday -At $At
# 120 min: čekání na údržbu (≤ 30) + běh ops (limit 80; první snapshot ~11 GB, pak minuty)
$settings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit (New-TimeSpan -Minutes 120) `
    -MultipleInstances IgnoreNew -DontStopIfGoingOnBatteries -AllowStartIfOnBatteries
$principal = New-ScheduledTaskPrincipal -UserId "$env:USERDOMAIN\$env:USERNAME" -LogonType Interactive -RunLevel Limited

Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Settings $settings `
    -Principal $principal -Description 'GEXLens: noční záloha restic aktivního stroje do repa na T7, retence a úklid pojistných DB (#1804)' -Force | Out-Null
$task = Get-ScheduledTask -TaskName $TaskName
Write-Host "Registrováno: '$TaskName' — $($task.State); denně $At místního času; log $log"
Write-Host "Zkouška: Start-ScheduledTask -TaskName '$TaskName'; pak Get-Content '$log' -Tail 20"
