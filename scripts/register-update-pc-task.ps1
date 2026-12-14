# Registrace úlohy „GEXLens update-pc" do Task Scheduleru (#2006, F10c).
#
# Každou minutu spustí update-pc-to-peer.ps1: bez otevřeného požadavku update_pc hned skončí
# (start pwsh ~0,9 s CPU, měřeno 14. 12. 2026), s požadavkem v roli prohlížení aktualizuje PC
# na verzi serveru (ADMIN-MANUAL kap. 13.6). Registruje se až při prvním přechodu PC do prohlížení
# (nácvik F11 #1808 nebo migrace F12 #1809, Rozhodnuto 14. 12. 2 A v #1094): na aktivním PC by
# běžela naprázdno. Běží pod tvým účtem v přihlášené relaci (docker, git), bez elevace a bez okna
# konzole (conhost --headless). Další běh nezačne, dokud předchozí běží (stažení image trvá minuty).
#
# Před registrací: Get-ScheduledTask -TaskName 'GEXLens*'; peer_url nastavené (GET /instance PC).
# SPUSTIT JEDNOU:  pwsh -File scripts/register-update-pc-task.ps1
# Odregistrace:    Unregister-ScheduledTask -TaskName 'GEXLens update-pc' -Confirm:$false
[CmdletBinding()]
param(
    [string]$TaskName = 'GEXLens update-pc',
    [int]$EveryMinutes = 1
)
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'lib\DockerHost.ps1')
$repo = Split-Path -Parent $PSScriptRoot
$script = Join-Path $repo 'scripts\update-pc-to-peer.ps1'
if (-not (Test-Path $script)) { throw "Nenalezen $script" }
# Log mimo repo: D:\Documents chrání Řízený přístup ke složkám (#1638). Úloha píše jen
# s otevřeným požadavkem, takže log neroste.
$log = Join-Path (Get-OpsLogDir) 'update-pc.log'

# Plná cesta pwsh přes App Execution Alias — přežije aktualizaci verze (lessons-learned 2026-09-24)
$pwsh = Join-Path $env:LOCALAPPDATA 'Microsoft\WindowsApps\pwsh.exe'
if (-not (Test-Path $pwsh)) { $pwsh = (Get-Command pwsh).Source }
# conhost --headless: běh každou minutu by jinak bliknul oknem konzole
$argument = "--headless `"$pwsh`" -NoProfile -ExecutionPolicy Bypass -Command `"& '$script' *>> '$log'`""
$action = New-ScheduledTaskAction -Execute (Join-Path $env:windir 'System32\conhost.exe') -Argument $argument -WorkingDirectory $repo
# Opakování bez konce od dnešní půlnoci; interval je relativní, posun DST nevadí
$trigger = New-ScheduledTaskTrigger -Once -At (Get-Date).Date -RepetitionInterval (New-TimeSpan -Minutes $EveryMinutes)
# 30 min: git pull + stažení čtyř image + restart + ověření; IgnoreNew = žádný souběžný běh
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -ExecutionTimeLimit (New-TimeSpan -Minutes 30) `
    -MultipleInstances IgnoreNew -DontStopIfGoingOnBatteries -AllowStartIfOnBatteries
$principal = New-ScheduledTaskPrincipal -UserId "$env:USERDOMAIN\$env:USERNAME" -LogonType Interactive -RunLevel Limited

Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Settings $settings `
    -Principal $principal -Description 'GEXLens: aktualizace PC na verzi serveru z požadavku update_pc, jen v roli prohlížení (#2006)' -Force | Out-Null
$task = Get-ScheduledTask -TaskName $TaskName
Write-Host "Registrováno: '$TaskName' — $($task.State); každých $EveryMinutes min; log $log"
Write-Host "Zkouška nanečisto: pwsh -File `"$script`" -WhatIf"
