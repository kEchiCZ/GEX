# Aktualizace PC na verzi serveru (#2006, F10c; Rozhodnuto 14. 12. 1–4 A v #1094) — úloha hostitele PC.
#
# Požadavek zapíše UI (tlačítko „Aktualizovat PC na verzi serveru“, F20 #1852) nebo
# `POST /instance/requests` {"kind": "update_pc"} do data/local/requests/update_pc.json. Kontejnery
# docker socket nemají (#542), proto ho vyzvedne tato úloha na hostiteli (úloha „GEXLens update-pc“,
# register-update-pc-task.ps1, každou minutu):
#   1. bez otevřeného požadavku hned konec bez výpisu (start pwsh ~0,9 s CPU, měřeno 14. 12. 2026);
#   2. jen v roli prohlížení (#1857, Resolve-UpdatePcRole): aktivní PC sbírá a nasazuje se v pauze
#      po dotazu (deploy-engine-offhours.ps1); aktivní nebo nečitelná role = failed, nic se nemění;
#   3. `git pull --ff-only` hlavního checkoutu, jen na main a bez změn sledovaných souborů
#      (Get-CheckoutProblem): compose.yml a skripty hostitele z main jako na serveru
#      (deploy-server.ps1). Změní-li pull tento skript nebo scripts/lib/, spustí se znovu (#1968);
#   4. cíl = revize, kterou hlásí všechny služby serveru v `{peer_url}/api/instance`; peer_url je
#      nastavení stroje PC (#1848, PUT /settings/peer_url). Neúplné nebo nejednotné revize = failed;
#   5. pin revize v .env (#1393) by aktualizaci obešel = failed;
#   6. PC už na revizi serveru (docker inspect) = done beze změny;
#   7. nejdřív stáhne image `sha-<7>` všech služeb (Get-DeployServices); selhání = failed
#      a kontejnery beze změny. Pak `up -d --no-deps` (engine první, postgres nikdy) s revizí jen
#      po dobu volání compose (Invoke-DeployCompose), bez pinu v .env;
#   8. ověří image a revizi z `docker inspect` (Compare-DeployedService), ne HTTP 200.
# Brána pauzy Globexu, záloha logu a návrat enginu (deploy-engine-offhours.ps1) se tu neuplatní:
# v prohlížení engine nesbírá (run_viewer, #1847). Průběh a výsledek jde přes
# `PUT /instance/requests/update_pc` (pwsh do data/ nezapisuje, #1638) a do logu úlohy
# %LOCALAPPDATA%\GEXLens\logs\update-pc.log. Rozhodnutí jsou čisté funkce v lib/Deploy.ps1.
#
#   pwsh -File scripts/update-pc-to-peer.ps1           jeden průchod (to dělá úloha)
#   pwsh -File scripts/update-pc-to-peer.ps1 -WhatIf   nanečisto i bez požadavku a v roli aktivní:
#        role, checkout, cíl ze serveru, co by stáhl a spustil znovu; nic nemění ani nezapisuje
[CmdletBinding(SupportsShouldProcess)]
param(
    # Datový adresář s local/ (role, požadavek); jiný jen pro testy
    [string]$DataDir = (Join-Path (Split-Path -Parent $PSScriptRoot) 'data'),
    # API PC na hostiteli (compose.yml: 127.0.0.1:8010)
    [string]$ApiBase = 'http://127.0.0.1:8010',
    # Jak dlouho po startu služeb čekat, než se ověří z docker inspect (s)
    [int]$SettleSeconds = 20,
    # .env s piny revize (#1393); jiný jen pro testy
    [string]$EnvFile = (Join-Path (Split-Path -Parent $PSScriptRoot) '.env'),
    # Interní: nové spuštění po pullu, který změnil skript (#1968) — podruhé se nepulluje
    [switch]$SkipPull
)
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'lib/OpsAlert.ps1')
. (Join-Path $PSScriptRoot 'lib/DockerHost.ps1')
. (Join-Path $PSScriptRoot 'lib/Deploy.ps1')

$kind = 'update_pc'
$repo = Get-RepoRoot
$dryRun = [bool]$WhatIfPreference
$request = Read-HostRequest (Join-Path $DataDir "local/requests/$kind.json")
$open = Test-HostRequestOpen $request $kind
# 1) Úloha běží každou minutu: bez požadavku nic, ani řádek v logu
if (-not $open -and -not $dryRun) { exit 0 }

function Get-Short([string]$Value) { if ($Value) { $Value.Substring(0, [Math]::Min(7, $Value.Length)) } else { '-' } }
function Get-LastLine($Text) { "$Text".Trim() -split "`r?`n" | Where-Object { $_ } | Select-Object -Last 1 }
# API se může právě restartovat (aktualizace nasazuje i API): výsledek až 6× po 10 s
function Send-Result([string]$State, [string]$Detail, [int]$Attempts = 6) {
    if ($open) { Send-HostRequestResult -ApiBase $ApiBase -Kind $kind -Request $request -State $State -Detail $Detail -Attempts $Attempts }
}
# Konec s chybou: požadavek failed s důvodem; kontejnery mění až krok 7
function Stop-Update([string]$Detail) {
    Write-Step "CHYBA: $Detail"
    Send-Result 'failed' $Detail
    exit 1
}
# Neočekávaná výjimka (git nebo docker chybí v PATH…) nesmí nechat požadavek `running`: úloha by
# ho každou minutu zkoušela znovu a nikdy neuzavřela
trap { Stop-Update "neočekávaná chyba: $($_.Exception.Message)" }
# Co zůstalo beze změny: po `git pull` (krok 3) už jen kontejnery
$unchanged = 'nic se nezměnilo'
function Invoke-Git([string[]]$Arguments) {
    $out = git -C $repo @Arguments 2>&1
    [pscustomobject]@{ ExitCode = $LASTEXITCODE; Out = ($out | Out-String).Trim() }
}

# ConvertFrom-Json převede čas na DateTime, který by se vypsal americky (#1565) — zpět na ISO
$requestedAt = if ($open) { (ConvertTo-UtcDateTime $request.requested_at).ToString("yyyy-MM-dd'T'HH:mm:ss'Z'") }
if ($open) { Write-Step "Požadavek $kind $($request.id) ($($request.state), zadaný $requestedAt)." }
else { Write-Step 'WhatIf: žádný otevřený požadavek update_pc — nanečisto celý postup.' }

# ── 2) Role stroje: jen prohlížení ────────────────────────────────────
$role = Get-MachineRole -DataDir $DataDir
$why = Resolve-UpdatePcRole $role.Role $role.Error
if ($why -and -not $dryRun) { Stop-Update $why }
if ($why) {
    Write-Step "WhatIf: naostro by skončil failed: $why"
} else {
    Write-Step 'Role prohlížení — aktualizuji na verzi serveru.'
    Send-Result 'running' 'aktualizace PC na verzi serveru běží' 1
}

# ── 3) Checkout z main (Rozhodnuto 14. 12. 3 A) ───────────────────────
$branch = Invoke-Git @('rev-parse', '--abbrev-ref', 'HEAD')
$status = Invoke-Git @('status', '--porcelain', '--untracked-files=no')
$head = Invoke-Git @('rev-parse', 'HEAD')
if ($branch.ExitCode -ne 0 -or $status.ExitCode -ne 0 -or $head.ExitCode -ne 0) {
    Stop-Update "git v $repo nejde přečíst: $(Get-LastLine "$($branch.Out)`n$($status.Out)`n$($head.Out)") — nic se nezměnilo"
}
$problem = Get-CheckoutProblem -Branch $branch.Out -StatusLines ($status.Out -split "`r?`n")
if ($problem) { Stop-Update $problem }
if ($SkipPull) {
    Write-Step "Checkout main na $(Get-Short $head.Out) (po pullu, nové spuštění)."
} elseif ($dryRun) {
    Write-Step "WhatIf: git pull --ff-only (main na $(Get-Short $head.Out))."
} else {
    $pull = Invoke-Git @('pull', '--ff-only', '--quiet')
    if ($pull.ExitCode -ne 0) { Stop-Update "git pull --ff-only selhal (kód $($pull.ExitCode)): $(Get-LastLine $pull.Out) — nic se nezměnilo" }
    $after = (Invoke-Git @('rev-parse', 'HEAD')).Out
    $unchanged = "kontejnery beze změny (checkout main na $(Get-Short $after))"
    if ($after -eq $head.Out) {
        Write-Step "git pull: main beze změny ($(Get-Short $after))."
    } else {
        $changed = @((Invoke-Git @('diff', '--name-only', $head.Out, $after)).Out -split "`r?`n" | Where-Object { $_ })
        Write-Step "git pull: main $(Get-Short $head.Out) → $(Get-Short $after) ($($changed.Count) souborů)."
        # #1968: v paměti běží stará verze skriptu nebo knihoven
        if (Test-DeployScriptChanged $changed -Script 'update-pc-to-peer.ps1') {
            Write-Step 'Pull změnil skript aktualizace — spouštím znovu jeho novou verzi.'
            $pwshPath = (Get-Process -Id $PID).Path
            & $pwshPath @(Get-RestartArguments -ScriptPath $PSCommandPath -BoundParameters $PSBoundParameters)
            exit $LASTEXITCODE
        }
    }
}

# ── 4) Cíl ze serveru (Rozhodnuto 14. 12. 1 A) ────────────────────────
try { $local = Invoke-RestMethod -Uri "$ApiBase/instance" -TimeoutSec 10 }
catch { Stop-Update "API PC ($ApiBase) neodpovídá: $($_.Exception.Message) — $unchanged" }
$peer = "$($local.peer_url)".TrimEnd('/')
if (-not $peer) { Stop-Update "adresa serveru peer_url není nastavená (PUT /settings/peer_url, ADMIN-MANUAL kap. 5) — $unchanged" }
try { $server = Invoke-RestMethod -Uri "$peer/api/instance" -TimeoutSec 15 }
catch {
    # Adresa serveru do detailu ani logu nepatří (ukazuje ji UI i GET /instance)
    $message = $_.Exception.Message
    try { $message = $message -replace [regex]::Escape(([uri]$peer).Host), 'peer_url' } catch { }
    Stop-Update "server (peer_url) neodpovídá: $message — $unchanged"
}
$target = Resolve-PeerTarget $server.versions
if ($target.Error) { Stop-Update "$($target.Error) — $unchanged" }
Write-Step "Server: všechny služby na revizi $($target.Revision) ($($target.Tag))."

# ── 5) Pin revize (#1393) by aktualizaci obešel ───────────────────────
$envLines = if (Test-Path -LiteralPath $EnvFile) { @(Get-Content -LiteralPath $EnvFile) } else { @() }
$pinned = @(Get-ImagePins -EnvFileLines $envLines -Environment ([Environment]::GetEnvironmentVariables()))
if ($pinned.Count -gt 0) {
    Stop-Update "pin image ($($pinned -join ', ')) by aktualizaci obešel — zruš ho v .env (ADMIN-MANUAL kap. 3), $unchanged"
}

# ── 6) Co běží na PC (docker inspect, #1939) ──────────────────────────
function Show-Rows($Rows, $Checks) {
    foreach ($row in $Rows) {
        $check = $Checks | Where-Object Service -EQ $row.Service
        $verdict = if ($check.Ok) { 'OK' } else { $check.Problem }
        Write-Step "  $($row.Service.PadRight(11)) $($row.State), revize $(Get-Short $row.RunningRevision), start $($row.StartedAt) — $verdict"
    }
}
$rows = @(Get-DeployedRows -Tag $target.Tag)
$checks = @(Compare-DeployedService -Rows $rows -Revision $target.Revision)
Show-Rows $rows $checks
if (@($checks | Where-Object { -not $_.Ok }).Count -eq 0) {
    Write-Step "PC už běží na revizi serveru $($target.Revision)."
    Send-Result 'done' "PC už běží na revizi serveru $($target.Revision), nic se neměnilo"
    exit 0
}
$services = @(Get-DeployServices)
if ($dryRun) {
    Write-Step "WhatIf: stáhl by $($target.Tag) a spustil znovu $($services -join ', ') (--no-deps, postgres ne); naostro jen v roli prohlížení."
    exit 0
}

# ── 7) Nejdřív všechny image, pak restart ──────────────────────────────
$compose = @('-f', (Join-Path $repo 'compose.yml'))
$composeEnv = @{ GEXLENS_IMAGE_TAG = $target.Tag }
foreach ($svc in $services) {
    Invoke-DeployCompose -ComposeArgs $compose -Environment $composeEnv -Arguments @('pull', '--quiet', $svc)
    $code = $LASTEXITCODE
    $rev = Get-ImageRevision (Get-ServiceImage $svc $target.Tag)
    if ($code -ne 0 -or -not "$rev".StartsWith($target.Revision)) {
        Stop-Update "stažení image $svc ($($target.Tag)) selhalo (kód $code, revize '$(Get-Short $rev)') — kontejnery beze změny"
    }
}
Write-Step "Image $($target.Tag) stažené pro $($services -join ', ')."
$started = @()
foreach ($svc in $services) {
    Invoke-DeployCompose -ComposeArgs $compose -Environment $composeEnv -Arguments @('up', '-d', '--no-deps', $svc)
    if ($LASTEXITCODE -ne 0) { Write-Step "VAROVÁNÍ: start $svc skončil kódem $LASTEXITCODE." } else { $started += $svc }
}
Write-Step "Spuštěno $($started -join ', '); čekám $SettleSeconds s, pak ověření z docker inspect."
Start-Sleep -Seconds $SettleSeconds

# ── 8) Ověření z docker inspect: image cílového tagu a revize serveru ──
$rows = @(Get-DeployedRows -Tag $target.Tag)
$checks = @(Compare-DeployedService -Rows $rows -Revision $target.Revision)
Show-Rows $rows $checks
$failed = @($checks | Where-Object { -not $_.Ok } | ForEach-Object { "$($_.Service): $($_.Problem)" })
if ($failed.Count -gt 0) { Stop-Update "PC neúplně na revizi serveru $($target.Revision): $($failed -join '; ')" }
Write-Step "Hotovo: PC na revizi serveru $($target.Revision)."
Send-Result 'done' "PC na revizi serveru $($target.Revision): $($services -join ', ') (docker inspect)"
exit 0
