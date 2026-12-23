# Snímek teď na serveru z požadavku sync_snapshot (F19b #2067, Rozhodnuto 22. 12. v #1094, 2 A;
# ADR-0063 body 2, 4 a 13) — služba gexlens-sync-snapshot.service na Linux serveru.
#
# Požadavek pošle PC (synchronizace F19c #2068) nebo vlastník: `POST /instance/requests`
# {"kind": "sync_snapshot"} s tokenem API serveru. API ho zapíše do
# data/local/requests/sync_snapshot.json, v roli prohlížení ho odmítne (409). Zápis zachytí
# gexlens-sync-snapshot.path a spustí tuto službu. Systemd druhý běh téže služby nepustí,
# spuštění během běhu sloučí. Stálý proces ops není (dodatek ADR-0063 bod 13):
#   1. bez otevřeného požadavku konec; službu spouští i vlastní zápis stavu přes API;
#   2. požadavek `running` na startu = předchozí běh skončil bez výsledku (restart serveru,
#      pád služby): zbylý kontejner pryč, failed s důvodem;
#   3. běží noční záloha (gex-ops-nightly, F7b #1805) nebo jiný snímek → failed, repo beze změny;
#   4. running a krátkodobý ops `python -m gexlens_api.ops snapshot` v revizi image běžícího API
#      (docker inspect, #1939): repo /srv/restic/repo z compose.server.yml, strop cpus 1.0
#      z compose.yml. Roli kontroluje ops sám (snímek jen na aktivním stroji);
#   5. done s id snímku v detail, nebo failed s důvodem (i po vypršení času; kontejner pryč).
# Průběh a výsledek jde přes `PUT /instance/requests/sync_snapshot` (requests/ je pro gex jen
# ke čtení, #1850). Rozhodnutí jsou čisté funkce v lib/DockerHost.ps1 (Resolve-SnapshotStart,
# Resolve-SnapshotResult). Log: journalctl -u gexlens-sync-snapshot
#
# Ručně (jako gex na serveru):  pwsh -NoProfile -File scripts/sync-snapshot.ps1 [-WhatIf]
#   -WhatIf  vypíše rozhodnutí a příkaz ops; stav požadavku nemění a snímek nedělá.
[CmdletBinding(SupportsShouldProcess)]
param(
    [string]$ApiContainer = 'gex-api-1',
    # API na hostiteli (compose.yml: 127.0.0.1:8010); jiné jen pro testy
    [string]$ApiBase = 'http://127.0.0.1:8010',
    # První snímek do prázdného repa: data serveru ~3,6 GB bez ticks, logs a local (23. 12. 2026),
    # další jen přírůstek. TimeoutStartSec jednotky je delší, aby výsledek zapsal skript.
    [int]$RunTimeoutMinutes = 60,
    # Po startu serveru (jednotka běží i při bootu) API naběhne až po Dockeru
    [int]$ApiWaitMinutes = 5
)
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'lib/OpsAlert.ps1')
. (Join-Path $PSScriptRoot 'lib/DockerHost.ps1')

$kind = 'sync_snapshot'
$opsContainer = 'gex-ops-snapshot'
$repo = Get-RepoRoot
# Absolutní cesty: Invoke-Native nemění pracovní adresář spouštěných procesů
$compose = @('compose', '-f', (Join-Path $repo 'compose.yml'), '-f', (Join-Path $repo 'compose.server.yml'))

if (-not $IsLinux) {
    Write-Step 'CHYBA: snímek teď z požadavku patří jen na Linux server (compose.server.yml s repem restic).'
    exit 1
}

$request = Read-HostRequest (Join-Path $repo "data/local/requests/$kind.json")
$open = Test-HostRequestOpen $request $kind
# API se může právě restartovat (nasazení): výsledek až 6× po 10 s
function Send-Result([string]$State, [string]$Detail, [int]$Attempts = 6) {
    if ($open) { Send-HostRequestResult -ApiBase $ApiBase -Kind $kind -Request $request -State $State -Detail $Detail -Attempts $Attempts }
}
function Stop-Snapshot([string]$Detail) {
    Write-Step "CHYBA: $Detail"
    Send-Result 'failed' $Detail
    exit 1
}
# Neočekávaná výjimka nesmí nechat požadavek otevřený: nový požadavek by vracel tento
trap { Stop-Snapshot "neočekávaná chyba služby snímku: $($_.Exception.Message)" }
function Get-LastLine($Text) { "$Text".Trim() -split "`r?`n" | Where-Object { $_ } | Select-Object -Last 1 }
function Remove-OpsContainer {
    $removed = Invoke-Docker @('rm', '-f', $opsContainer) 60
    if ($removed.ExitCode -ne 0 -and "$($removed.Err)" -notmatch 'No such container') {
        Write-Step "VAROVÁNÍ: kontejner $opsContainer nejde odstranit: $(Get-LastLine $removed.Err)"
    }
}

if (-not $open) { Write-Step "Bez otevřeného požadavku $kind — nic k práci."; exit 0 }
Write-Step "Požadavek $kind $($request.id) ($($request.state))."

# ── 2–3) Přerušený běh, noční záloha, jiný snímek ─────────────────────
$ps = Invoke-Docker @('ps', '--filter', 'name=^gex-ops-', '--format', '{{.Names}}') 60
if ($ps.ExitCode -ne 0) { Stop-Snapshot "Docker neodpovídá (docker ps, kód $($ps.ExitCode)): $(Get-LastLine $ps.Err)" }
$busy = @("$($ps.Out)" -split "`r?`n" | ForEach-Object { $_.Trim() } | Where-Object { $_ })
$start = Resolve-SnapshotStart $request $busy
switch ($start.Action) {
    'interrupted' {
        if (-not $WhatIfPreference) { Remove-OpsContainer }
        Stop-Snapshot $start.Detail
    }
    'busy' { Stop-Snapshot $start.Detail }
}

# ── 4) ops v revizi image běžícího API ────────────────────────────────
$deadline = (Get-Date).AddMinutes($ApiWaitMinutes)
while ($true) {
    try { $image = Get-RunningImage $ApiContainer; break }
    catch {
        if ((Get-Date) -gt $deadline) { Stop-Snapshot "$ApiContainer neběží ani po $ApiWaitMinutes min — snímek nemá z čeho vzít revizi image" }
        Write-Step "$ApiContainer neběží — čekám na API..."
        Start-Sleep -Seconds 15
    }
}
$dockerArgs = $compose + @('run', '--rm', '--no-deps', '-T', '--name', $opsContainer, 'ops', 'python', '-m', 'gexlens_api.ops', 'snapshot')
if ($WhatIfPreference) {
    Write-Step "WhatIf: GEXLENS_OPS_IMAGE=$image docker $($dockerArgs -join ' ')"
    exit 0
}
# Zbytek přerušeného běhu by `run --name` odmítl (běžící kontejner zachytil krok 3)
Remove-OpsContainer
Send-Result 'running' 'snímek běží' 1
Write-Step "Snímek teď do repa serveru, image $image"
# Revize image běžícího API: compose bere proměnnou prostředí před .env
$env:GEXLENS_OPS_IMAGE = $image
$run = Invoke-Native 'docker' $dockerArgs ($RunTimeoutMinutes * 60) -Utf8
if ("$($run.Err)".Trim()) { Write-Host "$($run.Err)".TrimEnd() }
if ("$($run.Out)".Trim()) { Write-Host "$($run.Out)".TrimEnd() }
if ($run.ExitCode -eq -1) { Remove-OpsContainer }

# ── 5) Výsledek ───────────────────────────────────────────────────────
$final = Resolve-SnapshotResult $run.ExitCode $run.Out $run.Err $RunTimeoutMinutes
if ($final.State -ne 'done') { Stop-Snapshot $final.Detail }
Send-Result 'done' $final.Detail
Write-Step "Snímek $($final.Detail) hotový."
