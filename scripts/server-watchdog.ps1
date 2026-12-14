# Hlídač serveru (#1806, F9 z #1094; Rozhodnuto 14. 12. v #1094: 1 A, 2 A, 3 B, 4 A) — protějšek
# docker-watchdog.ps1 z PC na Linux serveru. Spouští ho gexlens-watchdog.timer každých 5 min
# (scripts/systemd/gexlens-watchdog.{service,timer}, instaluje a zapíná scripts/server/bootstrap.sh).
# Pravidla jsou čisté funkce v lib/DockerHost.ps1 (Resolve-ServerDockerAction, Get-ServerProblems,
# Resolve-ServerIncident, Format-ServerWatchdogMessage). Hlídá:
#   - Docker: `docker info` do 20 s a API `GET :8010/status` do 10 s. Docker je na serveru služba
#     systemd s Restart=always, spadlý daemon restartuje systemd. Zaseknutý daemon (neodpovídá CLI
#     ani API 2 průchody za sebou, #1565) restartuje hlídač `sudo -n systemctl restart docker`
#     nejvýš jednou za 30 min (pravidlo sudo jen na tento příkaz zakládá bootstrap.sh). Kontejner
#     IB Gateway má restart "no": po restartu Dockeru ho spustí služba Gateway s pushem IB Key (2 A);
#     hlídač sám na gex-ib-gateway-1 ani postgres nesahá;
#   - kontejnery postgres, api, engine, news-engine a frontend; ib-gateway jen, když ho služba
#     Gateway drží v běhu (gateway_state.json `running`, #1850). `ops` běží jen jako úloha.
#     Výpadek je i pád s restartem od minulého průchodu (nárůst RestartCount, smyčka restartů);
#   - stav enginu v API, jen na aktivním stroji a při otevřeném trhu: engine běží, ale stav
#     do API neposílá (> 3 min).
# Upozornění (téma Noční údržba, Send-OpsAlert) jedno na incident, až po 2 průchodech za sebou
# a jen při otevřeném trhu (Test-MarketClosed = compute/marketclock.is_market_closed); při zavřeném
# trhu jen log a problém, který trvá přes otevření trhu, se ohlásí po otevření. Kdo dostal
# upozornění na výpadek, dostane i konec, i při zavřeném trhu. Telegram ze serveru jde až s tokenem v .env (F12 #1809,
# 1 A); do té doby Send-OpsAlert zapíše „Telegram není nastavený — upozornění jen v logu“.
# Server celý dole (Oracle ho zastavil, síť) hlídá zvenku alarm Oracle (3 B, ADMIN-MANUAL kap. 14).
# Role stroje a cíl Gateway čte jediný parser `python -m gexlens_engine.instance gateway` z .venv
# repa; v prohlížení hlídač stav enginu nekontroluje (sběr na stroji neběží) a roli, kterou nejde
# přečíst, hlídá jako aktivní (Rozhodnuto 3. 12., 2 A).
# Stav: /var/lib/gexlens-watchdog/state.json (StateDirectory jednotky, vlastník gex): incident,
# průchody bez Dockeru, poslední restart hlídačem a RestartCount kontejnerů.
# Log: journalctl -u gexlens-watchdog (exit 1 = potvrzený výpadek, jednotka failed).
#
# Ručně (jako gex na serveru):  pwsh -NoProfile -File scripts/server-watchdog.ps1 [-DryRun]
#   -DryRun  vypíše zjištění a rozhodnutí; nic nerestartuje, neposílá ani neukládá
[CmdletBinding()]
param(
    [switch]$DryRun,
    # Stav incidentu; jednotka nastaví STATE_DIRECTORY (StateDirectory=gexlens-watchdog)
    [string]$StatePath = (Join-Path ($env:STATE_DIRECTORY ?? '/var/lib/gexlens-watchdog') 'state.json'),
    # Jak dlouho po restartu čekat, než daemon odpoví
    [int]$ReadyMinutes = 5
)
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'lib/GlobexClock.ps1')
. (Join-Path $PSScriptRoot 'lib/DockerHost.ps1')
. (Join-Path $PSScriptRoot 'lib/OpsAlert.ps1')

if (-not $IsLinux) {
    Write-Step 'CHYBA: hlídač serveru patří jen na Linux server; na PC běží docker-watchdog.ps1.'
    exit 1
}

$repo = Get-RepoRoot
$apiBase = 'http://127.0.0.1:8010'
$nowUtc = [DateTime]::UtcNow

function Get-LastLine([string]$Text) { "$Text".Trim() -split "`r?`n" | Where-Object { $_ } | Select-Object -Last 1 }

# Čas do textu a logu v místním čase serveru (Europe/Prague, bootstrap)
function Format-Local($Value) {
    $utc = ConvertTo-UtcDateTime $Value
    if ($null -eq $utc) { return '?' }
    $utc.ToLocalTime().ToString('d. M. HH:mm', [Globalization.CultureInfo]::InvariantCulture)
}

function New-WatchdogState { @{ incident = $null; docker_streak = 0; last_restart = $null; restarts = $null } }

function Read-WatchdogState {
    if (-not (Test-Path -LiteralPath $StatePath)) { return New-WatchdogState }
    try { return Get-Content -LiteralPath $StatePath -Raw | ConvertFrom-Json -AsHashtable }
    catch {
        Write-Warning "Stav hlídače $StatePath nejde přečíst ($($_.Exception.Message)) — začínám bez incidentu."
        return New-WatchdogState
    }
}

# Zápis přes dočasný soubor a přejmenování (rename je atomický)
function Save-WatchdogState($State) {
    if ($DryRun) { return }
    $tmp = "$StatePath.tmp"
    $State | ConvertTo-Json -Depth 5 | Set-Content -LiteralPath $tmp -Encoding utf8
    Move-Item -LiteralPath $tmp -Destination $StatePath -Force
}

# Role stroje a cíl Gateway z parseru enginu (#1847, #1850). Role $null = nejde přečíst (Error);
# GatewayExpected jen při uloženém stavu služby Gateway `running`
function Get-ServerInstance {
    $python = Get-RepoPython
    if (-not $python) {
        return [pscustomobject]@{ Role = $null; GatewayExpected = $false; Error = "Python v .venv repa ($repo) nenalezen (bootstrap.sh: uv sync)" }
    }
    $result = Invoke-Native $python @('-X', 'utf8', '-m', 'gexlens_engine.instance', 'gateway', '--data-dir', (Join-Path $repo 'data')) 60 -Utf8
    if ($result.ExitCode -ne 0) {
        return [pscustomobject]@{ Role = $null; GatewayExpected = $false; Error = "roli stroje nejde přečíst (kód $($result.ExitCode)): $(Get-LastLine $result.Err)" }
    }
    try { $info = $result.Out | ConvertFrom-Json }
    catch { return [pscustomobject]@{ Role = $null; GatewayExpected = $false; Error = "výstup parseru role není JSON: $(Get-LastLine $result.Out)" } }
    # Poškozený gateway_state.json: Gateway se tento průchod nehlídá, ale ne potichu
    if ($info.saved_error) { Write-Warning "Stav služby Gateway nejde přečíst ($($info.saved_error)) — IB Gateway tento průchod nehlídám." }
    [pscustomobject]@{ Role = [string]$info.role; GatewayExpected = (Test-GatewayHeld $info.saved); Error = $null }
}

# Kontejnery služeb projektu gex (bez jednorázových `docker compose run`): States (služba → stav)
# a Restarts (služba → RestartCount); $null = Docker neodpověděl. Kontejner smazaný mezi
# `ps` a `inspect` (nasazení) vrátí chybu jen za sebe, ostatní řádky platí.
function Get-ServerContainers {
    $ids = Invoke-Docker @('ps', '-aq', '--filter', 'label=com.docker.compose.project=gex',
        '--filter', 'label=com.docker.compose.oneoff=False')
    if ($ids.ExitCode -ne 0) { return $null }
    $list = @("$($ids.Out)" -split '\s+' | Where-Object { $_ })
    if ($list.Count -eq 0) { return ConvertFrom-ServiceStates '' }
    $result = Invoke-Docker (@('inspect', '--format',
            '{{index .Config.Labels "com.docker.compose.service"}} {{.State.Status}} {{.RestartCount}}') + $list)
    if ($result.ExitCode -ne 0 -and -not "$($result.Out)".Trim()) { return $null }
    ConvertFrom-ServiceStates $result.Out
}

# Stáří posledního stavu enginu v API v minutách (+∞ = API stav nemá)
function Get-EngineAgeMinutes($Api) {
    if ($null -eq $Api.UpdatedAt) { return [double]::PositiveInfinity }
    ([DateTimeOffset]::UtcNow.ToUnixTimeMilliseconds() / 1000.0 - [double]$Api.UpdatedAt) / 60.0
}

function Send-WatchdogAlert([string]$Message) {
    if ($DryRun) { Write-Step "DryRun: upozornění by znělo: $Message"; return }
    Send-OpsAlert $Message -Topic 'maintenance'
}

$saved = Read-WatchdogState
$infoOk = Test-DockerReady
$api = Get-EngineStatus $apiBase
$apiOk = $null -ne $api
$dockerStreak = if (-not $infoOk -and -not $apiOk) { [int]$saved.docker_streak + 1 } else { 0 }
$lastRestart = $saved.last_restart
$dockerAction = Resolve-ServerDockerAction -InfoOk $infoOk -ApiOk $apiOk -Streak $dockerStreak -LastRestart $lastRestart -UtcNow $nowUtc
$instance = Get-ServerInstance
$roleAction = Resolve-RoleAction 'docker-watchdog' $instance.Role
if ($roleAction -eq 'run-alert') { Write-Warning "$($instance.Error) — hlídám jako aktivní stroj." }
$closed = Test-MarketClosed -UtcNow $nowUtc

$restart = $null  # výsledek restartu v tomto průchodu: ok | failed
switch ($dockerAction) {
    'cli-slow' { Write-Step 'CLI Dockeru neodpovídá (docker info do 20 s), API běží — bez zásahu (#1565).' }
    'held' {
        Write-Step ("Docker ani API neodpovídají $dockerStreak průchody za sebou; hlídač restartoval Docker " +
            "$(Format-Local $lastRestart), další restart nejdřív po 30 min.")
    }
    'restart' {
        if ($DryRun) { Write-Step 'DryRun: Docker ani API neodpovídají 2 průchody za sebou → sudo -n systemctl restart docker.' }
        else {
            # Čas restartu uložit předem: restart a čekání trvají minuty a jednotku může ukončit limit
            $lastRestart = $nowUtc
            $saved.last_restart = $lastRestart
            $saved.docker_streak = $dockerStreak
            Save-WatchdogState $saved
            Write-Step 'Docker ani API neodpovídají 2 průchody za sebou → sudo -n systemctl restart docker.'
            $result = Invoke-Native 'sudo' @('-n', '/usr/bin/systemctl', 'restart', 'docker') 300
            if ($result.ExitCode -ne 0) {
                # Restart se nespustil (chybí pravidlo sudo, systemd odmítl): text to musí říct
                $sudoError = "sudo -n systemctl restart docker skončil kódem $($result.ExitCode): $(Get-LastLine $result.Err)"
                Write-Warning $sudoError
                $restart = 'error'
            } elseif (Wait-DockerReady $ReadyMinutes) {
                # Kontejnery s restart: unless-stopped naběhnou samy, API potřebuje chvíli
                Start-Sleep -Seconds 30
                $restart = 'ok'
                $infoOk = $true
                $api = Get-EngineStatus $apiBase
                $apiOk = $null -ne $api
                $dockerStreak = 0
            } else { $restart = 'failed' }
        }
    }
}

$containers = if ($infoOk) { Get-ServerContainers } else { $null }
$states = if ($containers) { $containers.States } else { $null }
$restarts = if ($containers) { $containers.Restarts } else { $null }
# Stav enginu jen na aktivním stroji a při otevřeném trhu (v prohlížení engine nesbírá, #1847)
$engineAge = if ($apiOk -and $roleAction -ne 'docker-only' -and -not $closed) { Get-EngineAgeMinutes $api } else { $null }
$problems = @(Get-ServerProblems -InfoOk $infoOk -ApiOk $apiOk -Containers $states -Restarts $restarts -PreviousRestarts $saved.restarts `
        -GatewayExpected $instance.GatewayExpected -EngineAgeMinutes $engineAge)
$step = Resolve-ServerIncident -Saved $saved.incident -Problems $problems -MarketClosed $closed -UtcNow $nowUtc
$since = if ($step.Incident) { Format-Local $step.Incident.since } elseif ($saved.incident) { Format-Local $saved.incident.since } else { Format-Local $nowUtc }
$market = if ($closed) { 'trh zavřený' } else { 'trh otevřený' }
$role = if ($instance.Role) { $instance.Role } else { 'neznámá' }
$summary = $problems -join '; '
if ($DryRun) {
    Write-Step ("DryRun: docker info $(if ($infoOk) { 'OK' } else { 'bez odpovědi' }), API $(if ($apiOk) { "OK (engine $($api.Engine))" } else { 'bez odpovědi' }), " +
        "role $role, Gateway má běžet: $($instance.GatewayExpected), $market → Docker: $dockerAction, incident: $($step.Action)" +
        $(if ($summary) { " ($summary)" } else { '' }))
}

$messageArgs = @{ RoleAction = $roleAction; Since = $since; GatewayExpected = $instance.GatewayExpected; RoleError = $instance.Error }
if ($restart) {
    # Restart se ohlásí jen při otevřeném trhu; upozornění nahradí upozornění incidentu v tomto průchodu
    $kind = switch ($restart) { 'ok' { 'restarted' } 'failed' { 'failed' } default { 'restart-error' } }
    $detail = if ($restart -eq 'error') { $sudoError } else { $summary }
    $text = Format-ServerWatchdogMessage $kind -Summary $detail @messageArgs
    if ($closed) { Write-Step "Trh zavřený — bez upozornění: $text" }
    else {
        Send-WatchdogAlert $text
        if ($step.Incident) { $step.Incident.alerted = $true }
    }
}

switch ($step.Action) {
    'start' { Write-Step "Možný výpadek ($market): $summary — upozornění až po druhém průchodu za sebou." }
    'wait' { Write-Step "Výpadek trvá ($market): $summary." }
    { $_ -in 'closed', 'ongoing' } {
        # Do logu jen změna problémů, ne každých 5 min totéž
        if ($summary -ne (@($saved.incident.problems) -join '; ')) { Write-Step "Výpadek od $since trvá ($market): $summary." }
        elseif ($_ -eq 'closed' -and [int]$saved.incident.streak -lt 2) { Write-Step "Trh zavřený — bez upozornění: výpadek od $since ($summary)." }
    }
    'alert' {
        if (-not $restart) { Send-WatchdogAlert (Format-ServerWatchdogMessage 'down' -Problems $problems @messageArgs) }
    }
    'resolved' {
        Write-Step "Výpadek od $since skončil ($market)."
        if ($step.Notify -and -not $restart) { Send-WatchdogAlert (Format-ServerWatchdogMessage 'up' @messageArgs) }
    }
}

Save-WatchdogState @{
    incident = $step.Incident; docker_streak = $dockerStreak; last_restart = $lastRestart
    restarts = $(if ($restarts) { $restarts } else { $saved.restarts })
}
if ($restart -in 'failed', 'error' -or $step.Action -in 'closed', 'alert', 'ongoing') { exit 1 }
