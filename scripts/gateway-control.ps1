# Služba Gateway na Linux serveru (#1850, ADR-0063 body 2 a 8): IB Gateway běží jen na
# aktivním stroji se zapnutým přepínačem „IBKR na serveru“.
#   - role prohlížení nebo ibkr_on_server = false → `docker compose stop ib-gateway`;
#   - role aktivní a přepínač zapnutý (výchozí) → `docker compose up -d ib-gateway`,
#     jen když Gateway stojí; běžící Gateway se nerestartuje (nový login = push IB Key);
#   - výsledek do data/local/gateway_state.json (API ho přeposílá v GET /instance, UI F21).
#
# Spouští ho systemd: gexlens-gateway.path při každém zápisu data/local/instance.json
# nebo instance_settings.json a gexlens-gateway.service po startu systému (po rebootu se
# stav Gateway řídí souborem). Instaluje a zapíná scripts/server/bootstrap.sh.
# Log: journalctl -u gexlens-gateway
#
# Roli a přepínač čte jediný parser (`python -m gexlens_engine.instance gateway`) z .venv
# repa (Rozhodnuto 10. 12. v #1094, 2 A); tvar gateway_state.json drží týž modul
# (`gateway-state`). Poškozený soubor stavu stroje = Gateway se nemění, stav „error“
# s důvodem a exit 1 (jednotka failed). Kontejnery docker socket nemají (#542).
#
# Ručně (jako gex na serveru):  pwsh -NoProfile -File scripts/gateway-control.ps1 [-WhatIf]
#   -WhatIf vypíše, co by udělal, a nic nemění (ani gateway_state.json).
[CmdletBinding(SupportsShouldProcess)]
param(
    # Kolikrát nejvýš dorovnat stav, když se role nebo přepínač změní během zásahu
    # (systemd druhé spuštění téže jednotky během běhu sloučí)
    [int]$MaxRounds = 5
)
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'lib/DockerHost.ps1')

$repo = Get-RepoRoot
$dataDir = Join-Path $repo 'data'
# Absolutní cesty: Set-Location nemění pracovní adresář spouštěných procesů (Invoke-Native)
$compose = @('compose', '-f', (Join-Path $repo 'compose.yml'), '-f', (Join-Path $repo 'compose.server.yml'))

if (-not $IsLinux) {
    Write-Step 'CHYBA: služba Gateway patří jen na Linux server (compose.server.yml); na PC TWS přihlašuje vlastník.'
    exit 1
}
$python = Get-RepoPython
if (-not $python) {
    Write-Step "CHYBA: Python v .venv repa ($repo) nenalezen — bootstrap.sh ho zakládá (uv sync). Gateway se nemění."
    exit 1
}

function Invoke-Instance([string[]]$Arguments) {
    Invoke-Native $python (@('-X', 'utf8', '-m', 'gexlens_engine.instance') + $Arguments + @('--data-dir', $dataDir)) 60 -Utf8
}

function Get-LastLine([string]$Text) {
    "$Text".Trim() -split "`r?`n" | Where-Object { $_ } | Select-Object -Last 1
}

# Stav kontejneru ib-gateway ('' = kontejner není); $null = Docker neodpověděl
function Get-GatewayContainer {
    $result = Invoke-Docker ($compose + @('ps', '-a', '--format', '{{.State}}', 'ib-gateway')) 60
    if ($result.ExitCode -ne 0) {
        Write-Step "CHYBA: docker compose ps (kód $($result.ExitCode)): $(Get-LastLine $result.Err)"
        return $null
    }
    "$("$($result.Out)" -split "`r?`n" | Where-Object { $_.Trim() } | Select-Object -First 1)".Trim()
}

function Save-GatewayState([string]$State, [string]$Reason, [string]$Detail) {
    if ($WhatIfPreference) { return }
    $arguments = @('gateway-state', $State, $Reason)
    if ($Detail) { $arguments += @('--detail', $Detail) }
    $result = Invoke-Instance $arguments
    if ($result.ExitCode -ne 0) {
        Write-Step "CHYBA: gateway_state.json nejde zapsat (kód $($result.ExitCode)): $(Get-LastLine $result.Err)"
        return $false
    }
    if ("$($result.Out)".Trim() -eq 'changed') { Write-Step "gateway_state.json: $State ($Reason)$(if ($Detail) { " — $Detail" })" }
    $true
}

# Chyba: Gateway zůstává, jak je; stav se zapíše, jen když je stav kontejneru známý
function Exit-GatewayError([string]$Why) {
    Write-Step "CHYBA: $Why — Gateway se nemění."
    $container = Get-GatewayContainer
    if ($null -ne $container) {
        $state = if (Test-GatewayUp $container) { 'running' } else { 'stopped' }
        [void](Save-GatewayState $state 'error' $Why)
    }
    exit 1
}

$previous = $null
for ($round = 1; $round -le $MaxRounds; $round++) {
    $read = Invoke-Instance @('gateway')
    if ($read.ExitCode -ne 0) { Exit-GatewayError "stav stroje nejde přečíst: $(Get-LastLine $read.Err)" }
    $target = "$($read.Out)" | ConvertFrom-Json
    $key = "$($target.state)/$($target.reason)"
    # Po zásahu se cíl čte znovu: změna během zásahu = další kolo, beze změny = hotovo
    if ($key -eq $previous) { exit 0 }

    $container = Get-GatewayContainer
    if ($null -eq $container) { Exit-GatewayError 'stav kontejneru ib-gateway nejde zjistit' }
    $action = Resolve-GatewayAction -Target $target.state -Container $container
    $shown = if ($container) { $container } else { 'kontejner není' }
    Write-Step "Role $($target.role), IBKR na serveru $($target.ibkr_on_server) → Gateway $($target.state) ($($target.reason)); kontejner: $shown; akce: $action"

    if ($action -ne 'none') {
        $verb = if ($action -eq 'start') { @('up', '-d', 'ib-gateway') } else { @('stop', 'ib-gateway') }
        if (-not $PSCmdlet.ShouldProcess('ib-gateway', "docker compose $($verb -join ' ')")) { exit 0 }
        # stop: Gateway má od compose 10 s na ukončení; up: případně i pull image a init svazku
        $result = Invoke-Docker ($compose + $verb) $(if ($action -eq 'start') { 300 } else { 90 })
        if ($result.ExitCode -ne 0) {
            Exit-GatewayError "docker compose $($verb -join ' ') skončil kódem $($result.ExitCode): $(Get-LastLine $result.Err)"
        }
        $container = Get-GatewayContainer
        if ($null -eq $container) { Exit-GatewayError 'stav kontejneru ib-gateway po zásahu nejde zjistit' }
        if ((Test-GatewayUp $container) -ne ($target.state -eq 'running')) {
            Exit-GatewayError "po docker compose $($verb -join ' ') je kontejner '$container', čeká se $($target.state)"
        }
        Write-Step "Gateway $($target.state): kontejner $container"
    }
    if ($false -eq (Save-GatewayState $target.state $target.reason $null)) { exit 1 }
    $previous = $key
}
Write-Step "VAROVÁNÍ: role nebo přepínač se měnily i po $MaxRounds kolech — další zápis službu spustí znovu."
exit 1
