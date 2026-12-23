# Snímek teď na serveru z požadavku sync_snapshot (F19b #2067, Rozhodnuto 22. 12. v #1094, 2 A;
# ADR-0063 body 2, 4 a 13) — služba gexlens-sync-snapshot.service na Linux serveru.
#
# Požadavek pošle PC (synchronizace F19c #2068) nebo vlastník: `POST /instance/requests`
# {"kind": "sync_snapshot"} s tokenem API serveru. API ho zapíše do
# data/local/requests/sync_snapshot.json, v roli prohlížení ho odmítne (409); otevřený požadavek
# při opakovaném POST přepíše týmž obsahem. Zápis zachytí gexlens-sync-snapshot.path a spustí
# tuto službu. Systemd druhý běh téže služby nepustí, spuštění během běhu sloučí. Stálý proces
# ops není (dodatek ADR-0063 bod 13):
#   1. bez otevřeného požadavku konec; službu spouští i vlastní zápis stavu přes API;
#   2. počká na API (po startu systému naběhne až po Dockeru), jinak stav nejde zapsat;
#   3. požadavek `running` na startu = předchozí běh skončil bez výsledku (restart serveru,
#      pád služby, zápis výsledku při restartu API): zbylý kontejner pryč, failed s důvodem;
#   4. běží noční záloha (gex-ops-nightly, F7b #1805) nebo jiný snímek → failed, repo beze změny;
#   5. running a krátkodobý ops `python -m gexlens_api.ops snapshot` v revizi image běžícího API
#      (docker inspect, #1939): repo /srv/restic/repo z compose.server.yml, strop cpus 1.0
#      z compose.yml. Roli kontroluje ops sám (snímek jen na aktivním stroji);
#   6. done s id snímku v detail, nebo failed s důvodem (i po vypršení času; kontejner pryč);
#   7. nový požadavek z doby mezi výsledkem a koncem služby (spuštění systemd sloučil) vezme
#      týž běh, nejvýš MaxRounds požadavků.
# Průběh a výsledek jde přes `PUT /instance/requests/sync_snapshot` (requests/ je pro gex jen
# ke čtení, #1850). Rozhodnutí jsou čisté funkce v lib/DockerHost.ps1 (Resolve-SnapshotStart,
# Resolve-SnapshotResult). Log: journalctl -u gexlens-sync-snapshot
#
# Ručně jen přes systemd:  sudo systemctl start gexlens-sync-snapshot.service
#   (přímé spuštění by běžící snímek vzalo jako přerušený, proto bez INVOCATION_ID odmítne)
# Nanečisto (jako gex):    pwsh -NoProfile -File scripts/sync-snapshot.ps1 -WhatIf
#   vypíše rozhodnutí a příkaz ops; stav požadavku nemění a snímek nedělá.
[CmdletBinding(SupportsShouldProcess)]
param(
    [string]$ApiContainer = 'gex-api-1',
    # API na hostiteli (compose.yml: 127.0.0.1:8010); jiné jen pro testy
    [string]$ApiBase = 'http://127.0.0.1:8010',
    # První snímek do prázdného repa: data serveru ~3,6 GB bez ticks, logs a local (23. 12. 2026),
    # další jen přírůstek. TimeoutStartSec jednotky pokryje MaxRounds snímků a čekání na API.
    [int]$RunTimeoutMinutes = 60,
    # Po startu serveru (jednotka běží i při bootu) API naběhne až po Dockeru
    [int]$ApiWaitMinutes = 5,
    [int]$MaxRounds = 2
)
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'lib/OpsAlert.ps1')
. (Join-Path $PSScriptRoot 'lib/DockerHost.ps1')

$kind = 'sync_snapshot'
$opsContainer = 'gex-ops-snapshot'
$repo = Get-RepoRoot
$requestPath = Join-Path $repo "data/local/requests/$kind.json"
# Absolutní cesty: Invoke-Native nemění pracovní adresář spouštěných procesů
$compose = @('compose', '-f', (Join-Path $repo 'compose.yml'), '-f', (Join-Path $repo 'compose.server.yml'))

if (-not $IsLinux) {
    Write-Step 'CHYBA: snímek teď z požadavku patří jen na Linux server (compose.server.yml s repem restic).'
    exit 1
}
if (-not $env:INVOCATION_ID -and -not $WhatIfPreference) {
    Write-Step 'CHYBA: ručně jen sudo systemctl start gexlens-sync-snapshot.service (systemd nepustí dva snímky naráz); nanečisto -WhatIf.'
    exit 1
}

$request = $null
# API se může právě restartovat (nasazení): výsledek až 6× po 10 s
function Send-Result([string]$State, [string]$Detail, [int]$Attempts = 6) {
    if (Test-HostRequestOpen $script:request $kind) {
        Send-HostRequestResult -ApiBase $ApiBase -Kind $kind -Request $script:request -State $State -Detail $Detail -Attempts $Attempts
    }
}
# Požadavek failed s důvodem; vrací $false (výsledek požadavku)
function Stop-Snapshot([string]$Detail) {
    Write-Step "CHYBA: $Detail"
    Send-Result 'failed' $Detail
    $false
}
# Neočekávaná výjimka nesmí nechat požadavek otevřený
trap {
    $why = "neočekávaná chyba služby snímku: $($_.Exception.Message)"
    Write-Step "CHYBA: $why"
    Send-Result 'failed' $why
    exit 1
}
function Get-LastLine($Text) { "$Text".Trim() -split "`r?`n" | Where-Object { $_ } | Select-Object -Last 1 }
function Remove-OpsContainer {
    $removed = Invoke-Docker @('rm', '-f', $opsContainer) 60
    if ($removed.ExitCode -ne 0 -and "$($removed.Err)" -notmatch 'No such container') {
        Write-Step "VAROVÁNÍ: kontejner $opsContainer nejde odstranit: $(Get-LastLine $removed.Err)"
    }
}
# Odpovídá API? Bez něj nejde zapsat stav požadavku; po startu systému naběhne až po Dockeru
function Wait-Api {
    $deadline = (Get-Date).AddMinutes($ApiWaitMinutes)
    while ($true) {
        try { Invoke-RestMethod -Uri "$ApiBase/health" -TimeoutSec 10 | Out-Null; return $true }
        catch {
            if ((Get-Date) -ge $deadline) { return $false }
            Write-Step 'API neodpovídá — čekám...'
            Start-Sleep -Seconds 15
        }
    }
}

# Jeden otevřený požadavek; vrací $true = done (nebo nanečisto), $false = failed
function Invoke-SnapshotRequest {
    Write-Step "Požadavek $kind $($script:request.id) ($($script:request.state))."
    $ps = Invoke-Docker @('ps', '--filter', 'name=^gex-ops-', '--format', '{{.Names}}') 60
    if ($ps.ExitCode -ne 0) { return Stop-Snapshot "Docker neodpovídá (docker ps, kód $($ps.ExitCode)): $(Get-LastLine $ps.Err)" }
    $busy = @("$($ps.Out)" -split "`r?`n" | ForEach-Object { $_.Trim() } | Where-Object { $_ })
    $start = Resolve-SnapshotStart $script:request $busy
    if ($start.Action -eq 'interrupted' -and -not $WhatIfPreference) { Remove-OpsContainer }
    if ($start.Action -ne 'run') { return Stop-Snapshot $start.Detail }

    try { $image = Get-RunningImage $ApiContainer }
    catch { return Stop-Snapshot "$ApiContainer nejde přečíst — snímek nemá z čeho vzít revizi image" }
    $dockerArgs = $compose + @('run', '--rm', '--no-deps', '-T', '--name', $opsContainer, 'ops', 'python', '-m', 'gexlens_api.ops', 'snapshot')
    if ($WhatIfPreference) {
        Write-Step "WhatIf: GEXLENS_OPS_IMAGE=$image docker $($dockerArgs -join ' ')"
        return $true
    }
    # Zbytek přerušeného běhu by `run --name` odmítl (běžící kontejner zachytil Resolve-SnapshotStart)
    Remove-OpsContainer
    Send-Result 'running' 'snímek běží' 3
    Write-Step "Snímek teď do repa serveru, image $image"
    # Revize image běžícího API: compose bere proměnnou prostředí před .env
    $env:GEXLENS_OPS_IMAGE = $image
    $run = Invoke-Native 'docker' $dockerArgs ($RunTimeoutMinutes * 60) -Utf8
    if ("$($run.Err)".Trim()) { Write-Host "$($run.Err)".TrimEnd() }
    if ("$($run.Out)".Trim()) { Write-Host "$($run.Out)".TrimEnd() }
    if ($run.ExitCode -eq -1) { Remove-OpsContainer }

    $final = Resolve-SnapshotResult $run.ExitCode $run.Out $run.Err $RunTimeoutMinutes
    if ($final.State -ne 'done') { return Stop-Snapshot $final.Detail }
    Send-Result 'done' $final.Detail
    Write-Step "Snímek $($final.Detail) hotový."
    $true
}

$handled = @()
$ok = $true
for ($round = 1; $round -le $MaxRounds; $round++) {
    $script:request = Read-HostRequest $requestPath
    if (-not (Test-HostRequestOpen $script:request $kind)) {
        if ($round -eq 1) { Write-Step "Bez otevřeného požadavku $kind — nic k práci." }
        break
    }
    # Požadavek, jehož výsledek se nepodařilo zapsat, týž běh znovu nebere (uzavře ho další start)
    if ("$($script:request.id)" -in $handled) { break }
    $handled += "$($script:request.id)"
    if ($round -eq 1 -and -not $WhatIfPreference -and -not (Wait-Api)) {
        Write-Step "CHYBA: API ($ApiBase) neodpovídá ani po $ApiWaitMinutes min — stav požadavku nejde zapsat; další POST službu spustí znovu."
        exit 1
    }
    $ok = [bool](@(Invoke-SnapshotRequest) | Select-Object -Last 1) -and $ok
    if ($WhatIfPreference) { break }
}
if (-not $ok) { exit 1 }
