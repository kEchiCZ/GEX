# Noční záloha restic aktivního stroje (F7a #1804, ADR-0063 bod 7) — úloha
# „GEXLens backup-nightly" v Task Scheduleru (registrace scripts/register-backup-nightly-task.ps1),
# denně 23:15; přeskočené noci se nedohánějí (Rozhodnuto 19. 11. v #1094).
#
# Rozhoduje Python v krátkodobém kontejneru ops (gexlens_api.ops): role stroje,
# 72 h bez snapshotu, chyby, stav v data/local/backup_status.json. Tahle úloha jen:
# 1. počká na údržbu Dockeru (kompaktace, aktualizace, deploy) jako backup-postgres;
# 2. rozhodne, smí-li připojit repo (Get-BackupRepoState): Docker Desktop chybějící
#    zdroj bind mountu založí, proto jen s hotovým repem (soubor `config`) a heslem;
# 3. spustí ops v revizi image běžícího API (docker inspect, ne lokální latest, #1939);
# 4. řádky `ALERT:` z ops a nečekané selhání pošle Send-OpsAlert tématem Noční údržba.
# Aplikace vypnutá = není z čeho vzít image a od poslední noci se nic nezměnilo; jen log
# (výpadek Dockeru a kontejnerů hlásí hlídač Dockeru).
#
# Ručně:      pwsh -NoProfile -File scripts/backup-nightly.ps1
# Bez běhu:   pwsh -NoProfile -File scripts/backup-nightly.ps1 -DryRun
[CmdletBinding()]
param(
    [string]$ApiContainer = 'gex-api-1',
    [string]$OpsContainer = 'gex-ops-nightly',
    # Rozpočet úlohy 120 min: čekání na údržbu + záloha (první snapshot ~11 GB, pak minuty)
    [int]$BusyWaitMinutes = 30,
    [int]$RunTimeoutMinutes = 80,
    [switch]$DryRun
)
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'lib\DockerHost.ps1')
. (Join-Path $PSScriptRoot 'lib\OpsAlert.ps1')
$repo = Get-RepoRoot

# Na ruční běh téže zálohy a na deploy se čeká; údržba Dockeru drží zámek
$deadline = (Get-Date).AddMinutes($BusyWaitMinutes)
while ($true) {
    $busy = @(Get-BusyJobs 'deploy-engine-offhours|backup-nightly\.ps1') + @(Get-MaintenanceLockHolder | Where-Object { $_ })
    if ($busy.Count -eq 0) { break }
    if ((Get-Date) -gt $deadline) {
        Send-OpsAlert "Noční záloha restic neproběhla: ani po $BusyWaitMinutes min nedoběhlo $($busy -join ', ')." -Topic 'maintenance'
        exit 1
    }
    Write-Step "Běží $($busy -join ', ') — noční záloha čeká..."
    Start-Sleep -Seconds 30
}

try { $image = Get-RunningImage $ApiContainer }
catch {
    Write-Step "$ApiContainer neběží nebo Docker neodpovídá — noční záloha se přeskakuje (není z čeho vzít image)."
    exit 0
}

$password = Join-Path $repo 'secrets\restic_password'
$state = Get-BackupRepoState (Get-OpsAlertSetting 'GEXLENS_BACKUP_REPO') $password
$files = @('-f', (Join-Path $repo 'compose.yml'))
if (-not $state) { $files += @('-f', (Join-Path $repo 'compose.backup-repo.yml')) }
# -T: bez pseudo-TTY, stdout (řádky ALERT) a stderr (log ops) zůstanou oddělené
$dockerArgs = @('compose') + $files + @('run', '--rm', '--no-deps', '-T', '--name', $OpsContainer,
    '-e', "GEXLENS_BACKUP_SKIP_REASON=$state", 'ops')
$shown = if ($state) { "repo nepřipojeno ($state)" } else { 'repo připojeno' }
Write-Step "Noční záloha: $shown, image $image"
if ($DryRun) { Write-Step "DryRun: docker $($dockerArgs -join ' ')"; exit 0 }

# Zbytek přerušeného běhu by `run --name` odmítl
$left = Invoke-Docker @('ps', '-a', '--filter', "name=^$OpsContainer$", '--format', '{{.Names}}')
if ("$($left.Out)".Trim()) {
    Write-Step "Odstraňuji zbylý kontejner $OpsContainer z přerušeného běhu"
    Invoke-Docker @('rm', '-f', $OpsContainer) | Out-Null
}

# Revize image běžícího API: compose bere proměnnou prostředí před .env
$env:GEXLENS_OPS_IMAGE = $image
$result = Invoke-Native 'docker' $dockerArgs ($RunTimeoutMinutes * 60) -Utf8
if ("$($result.Err)".Trim()) { Write-Host "$($result.Err)".TrimEnd() }
if ("$($result.Out)".Trim()) { Write-Host "$($result.Out)".TrimEnd() }

$alerts = @("$($result.Out)" -split "`r?`n" | Where-Object { $_ -like 'ALERT: *' } | ForEach-Object { $_.Substring(7).Trim() })
foreach ($alert in $alerts) { Send-OpsAlert $alert -Topic 'maintenance' }
if ($result.ExitCode -eq -1) {
    Invoke-Docker @('rm', '-f', $OpsContainer) | Out-Null
    Send-OpsAlert "Noční záloha restic nedoběhla do $RunTimeoutMinutes min; kontejner $OpsContainer odstraněn." -Topic 'maintenance'
    exit 1
}
if ($result.ExitCode -ne 0 -and $alerts.Count -eq 0) {
    $err = ("$($result.Err)".Trim() -split "`r?`n" | Where-Object { $_ } | Select-Object -Last 3) -join ' '
    Send-OpsAlert "Noční záloha restic selhala (kód $($result.ExitCode)): $err" -Topic 'maintenance'
    exit 1
}
if ($result.ExitCode -ne 0 -or $alerts.Count -gt 0) { exit 1 }
Write-Step 'Noční záloha restic hotová (stav: GET /backup/status).'
