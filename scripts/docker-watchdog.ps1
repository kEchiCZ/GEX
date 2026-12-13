# Hlídač Dockeru na hostiteli (#1552, varianta B; rozhodnutí vlastníka 13. 10. 2026).
#
# 13. 10. 2026 Windows Update sám nainstaloval WSL 3.0.3.0, ukončil VM Dockeru
# a Docker Desktop engine sám neobnovil: produkce 4 h 49 min dole během Globexu
# a nikdo o tom nevěděl — hlídače žijí uvnitř kontejnerů, které neběžely.
# Tento skript běží MIMO Docker každých 5 min (úloha „GEXLens docker-watchdog",
# register-docker-watchdog-task.ps1). Soudí podle CLI (`docker info` do 20 s) i podle API
# produkce z hostitele (`GET :8010/status` do 10 s, #1813 Rozhodnuto 12. 12., 1 A);
# pravidla v Resolve-WatchdogAction (lib/DockerHost.ps1):
#   - API odpovídá → nic (konec incidentu se zapíše do logu); CLI přitom neodpovídá → jen
#     zápis do logu, Docker běží a CLI zdržuje nedostatek paměti (#1565, #1834);
#   - CLI odpovídá, `docker ps` ne (engine Dockeru stojí, #1813) → restart;
#   - CLI i `docker ps` odpovídají, API ne (porty hostitele, #1779) → jen upozornění;
#   - CLI ani API: `docker desktop status` stopped → restart hned, unknown → restart na
#     druhém průchodu (#1834), running → jen upozornění (restart jen při ≠ running);
#     restart = `docker desktop restart`, čekání na daemon, výpis kontejnerů gex-*,
#     spojení enginu s IBKR (/status);
#   - běží deploy (příkazový řádek) nebo kompaktace / aktualizace v pauze (zámek
#     údržby — elevované procesy neelevovaný hlídač jinak nevidí) → bez zásahu,
#     Docker restartují záměrně a samy ho hlídají.
# Každý průchod navíc měří volné místo na systémovém disku (C:): pod -MinFreeGB jedno
# upozornění na epizodu při otevřeném trhu (#1813, plný C: vypne engine Dockeru).
# Restart proběhne kdykoli (díra v datech minuty místo hodin); upozornění na
# Telegram (přepínač „maintenance") jen při otevřeném trhu podle
# compute/marketclock.is_market_closed (Test-MarketClosed, zná svátky CME) —
# při zavřeném trhu jen log (AGENTS.md: zavřený trh = žádná upozornění).
# Jedno upozornění na incident; stav incidentu v %LOCALAPPDATA%\GEXLens.
# Role stroje (#1857, ADR-0063 bod 2) se čte jen při výpadku (a v -DryRun pro výpis):
# v prohlížení hlídač dělá jen Docker (restart, upozornění Noční údržba), spojení enginu
# s IBKR nekontroluje a „sběr dat stojí“ nehlásí — sběr na stroji neběží. Roli nejde
# přečíst → hlídá jako aktivní a chyba jde do upozornění (Rozhodnuto 3. 12., 2 A).
#
# Záměrné zastavení Docker Desktopu: nejdřív
#   Disable-ScheduledTask -TaskName 'GEXLens docker-watchdog'
# jinak ho hlídač do 5 min znovu spustí.
#
#   pwsh -File scripts/docker-watchdog.ps1           jeden průchod (to dělá úloha)
#   pwsh -File scripts/docker-watchdog.ps1 -DryRun   jen rozhodnutí a role, nic nerestartuje
[CmdletBinding()]
param(
    [switch]$DryRun,
    # Jak dlouho čekat na daemon a na spojení enginu po restartu
    [int]$ReadyMinutes = 5,
    [int]$EngineMinutes = 5,
    # Práh volného místa na systémovém disku hostitele (#1813, Rozhodnuto 12. 12.: 5 GB)
    [double]$MinFreeGB = 5,
    # Datový adresář s local/instance.json (role stroje); jiný jen pro ověření role nanečisto
    [string]$DataDir = (Join-Path (Split-Path -Parent $PSScriptRoot) 'data')
)
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'lib\GlobexClock.ps1')
. (Join-Path $PSScriptRoot 'lib\OpsAlert.ps1')
. (Join-Path $PSScriptRoot 'lib\DockerHost.ps1')

$statePath = Join-Path (Split-Path -Parent (Get-OpsLogDir)) 'docker-watchdog.json'
# Stav epizody { since, alerted }; $null = žádná. ConvertFrom-Json převede `since` na DateTime
# a ten by se do textu upozornění vypsal americky („10/14/2026“, #1565), proto zpět na ISO.
function Read-State([string]$Path) {
    if (-not (Test-Path $Path)) { return $null }
    try { $state = Get-Content $Path -Raw | ConvertFrom-Json } catch { return $null }
    $state.since = ([datetime]$state.since).ToString('s')
    $state
}
function Read-Incident { Read-State $statePath }
function Save-Incident($incident) { $incident | ConvertTo-Json | Set-Content -Path $statePath -Encoding utf8 }

# Role stroje → co hlídač při výpadku dělá (Resolve-RoleAction) a popis do logu
function Get-WatchdogRole {
    $role = Get-MachineRole -DataDir $DataDir
    $action = Resolve-RoleAction 'docker-watchdog' $role.Role
    if ($action -eq 'run-alert') { Write-Warning "$($role.Error) — hlídám jako aktivní stroj." }
    $scope = switch ($action) {
        'run' { 'role active: při výpadku restart Dockeru a kontrola spojení enginu s IBKR' }
        'docker-only' { 'role viewer: při výpadku jen Docker (restart, upozornění Noční údržba), bez kontroly IBKR' }
        'run-alert' { 'role neznámá: hlídám jako aktivní stroj, s kontrolou IBKR' }
    }
    [pscustomobject]@{ Action = $action; Error = $role.Error; Scope = $scope }
}

# Volné místo na systémovém disku (#1813): jedna epizoda = jeden stavový soubor, do logu
# jen začátek, upozornění a konec (hlídač běží každých 5 min a log by jinak rostl)
$diskStatePath = Join-Path (Split-Path -Parent (Get-OpsLogDir)) 'host-disk-low.json'
function Invoke-HostDiskCheck {
    try { $free = [System.IO.DriveInfo]::new($env:SystemDrive).AvailableFreeSpace }
    catch { Write-Warning "Volné místo na $($env:SystemDrive) nejde změřit: $($_.Exception.Message)"; return }
    $freeGB = [math]::Round($free / 1GB, 1)
    $episode = Read-State $diskStatePath
    $minBytes = $MinFreeGB * 1GB
    # Brána trhu (Python) se volá, jen když místo dochází
    $closed = if ($free -lt $minBytes) { Test-MarketClosed } else { $true }
    $disk = Resolve-HostDiskAction -FreeBytes $free -MinBytes $minBytes -Alerted ([bool]$episode.alerted) -MarketClosed $closed
    if ($DryRun) { Write-Step "DryRun: volno na $($env:SystemDrive) $freeGB GB (práh $MinFreeGB GB) → $disk"; return }
    if ($disk -eq 'ok') {
        if ($episode) { Write-Step "Na $($env:SystemDrive) je zase $freeGB GB volno (málo místa od $($episode.since))."; Remove-Item $diskStatePath -Force }
        return
    }
    if (-not $episode) {
        $episode = [pscustomobject]@{ since = (Get-Date).ToString('s'); alerted = $false }
        Write-Step "Na $($env:SystemDrive) zbývá $freeGB GB (práh $MinFreeGB GB)$(if ($closed) { ' — trh zavřený, bez upozornění' })."
    }
    if ($disk -eq 'alert') {
        Send-OpsAlert ("Na disku $($env:SystemDrive) hostitele zbývá $freeGB GB (méně než $MinFreeGB GB). Při plném " +
            "$($env:SystemDrive) Docker Desktop vypne engine a sběr dat stojí (12. 11. 2026); uvolni místo.") -Topic 'maintenance'
        $episode.alerted = $true
        Write-Step "Upozornění: na $($env:SystemDrive) zbývá $freeGB GB."
    }
    $episode | ConvertTo-Json | Set-Content -Path $diskStatePath -Encoding utf8
}
Invoke-HostDiskCheck

$infoOk = Test-DockerReady
$api = Get-EngineStatus
$incident = Read-Incident
if ($api) {
    if ($incident) {
        Write-Step "API zase odpovídá (incident od $($incident.since))."
        if (-not $DryRun) {
            # Kdo dostal upozornění na výpadek, dostane i konec (jen při otevřeném trhu)
            if ($incident.alerted -and -not (Test-MarketClosed)) {
                Send-OpsAlert "API na :8010 zase odpovídá (výpadek od $($incident.since))." -Topic 'maintenance'
            }
            Remove-Item $statePath -Force
        }
    }
    if (-not $infoOk) {
        # #1565, #1834: CLI na hostiteli zdržuje nedostatek paměti, Docker přitom běží
        Write-Step "CLI Dockeru neodpovídá (docker info do 20 s), API běží (engine $($api.Engine), poslední tick $($api.LastTick)) — bez zásahu."
    } elseif ($DryRun) { Write-Step "DryRun: Docker i API odpovídají — nic; $((Get-WatchdogRole).Scope)." }
    exit 0
}

# API neodpovídá. Úlohy, které Docker zastavují záměrně a samy ho po sobě obnovují: deploy
# (neelevovaný, příkazový řádek) a kompaktace / aktualizace (zámek údržby)
$psOk = $infoOk -and (Test-DockerPs)
$busy = @(Get-BusyJobs 'deploy-engine-offhours') + @(Get-MaintenanceLockHolder | Where-Object { $_ })
$status = Get-DockerDesktopStatus
$now = Get-Date
if (-not $incident) { $incident = [pscustomobject]@{ since = $now.ToString('s'); alerted = $false } }
$minutes = ($now - [datetime]$incident.since).TotalMinutes
$action = Resolve-WatchdogAction -InfoOk $infoOk -ApiOk $false -PsOk $psOk -Status $status -Busy $busy -IncidentMinutes $minutes
$clock = Get-GlobexClock
$closed = Test-MarketClosed
$market = if ($closed) { 'trh zavřený' } else { 'trh otevřený' }
$role = Get-WatchdogRole
$cli = if (-not $infoOk) { 'CLI neodpovídá' } elseif ($psOk) { 'CLI i docker ps odpovídají' } else { 'CLI odpovídá, docker ps ne (engine Dockeru stojí)' }
Write-Step "API na :8010 neodpovídá, $cli, stav Docker Desktopu '$status', incident od $($incident.since) ($([math]::Round($minutes)) min), $market (CT $($clock.Label)), $($role.Scope) → $action"
if ($DryRun) { exit 0 }
if ($action -eq 'skip-busy') { Write-Step "Běží $($busy -join ', ') — bez zásahu."; exit 0 }

# Nastavení Telegramu čte Send-OpsAlert z API; když API s Dockerem neodpovídá,
# posílá se (fail-open, OpsAlert). -Always: zpráva o konci incidentu (restart
# proběhl) jde i po dřívějším upozornění
function Send-IncidentAlert([string]$Message, [switch]$Always) {
    if ($closed) { Write-Step "Trh zavřený — bez upozornění: $Message"; return }
    if ($incident.alerted -and -not $Always) { Write-Step "Už upozorněno v tomto incidentu: $Message"; return }
    Send-OpsAlert $Message -Topic 'maintenance'
    $incident.alerted = $true
}

switch ($action) {
    'wait' { Save-Incident $incident; exit 0 }
    'hung' {
        Send-IncidentAlert (Format-WatchdogMessage 'hung' $role.Action -Since $incident.since -RoleError $role.Error)
        Save-Incident $incident
        exit 1
    }
    'api-down' {
        # #1779: kontejnery běží, porty hostitele neodpovídají — restart by stál minuty sběru
        $services = @(Get-GexServices)
        $running = @(Get-GexRunning)
        $stopped = @($services | Where-Object { $_ -notin $running })
        $summary = "kontejnery $($running.Count)/$($services.Count)" + $(if ($stopped.Count) { ", neběží $($stopped -join ', ')" } else { '' })
        Send-IncidentAlert (Format-WatchdogMessage 'api-down' $role.Action -Since $incident.since -Summary $summary -RoleError $role.Error)
        Save-Incident $incident
        exit 1
    }
}

# restart — incident uložit předem: restart a čekání trvají až ~23 min a úlohu by
# při překročení limitu zabil Task Scheduler bez zápisu
Save-Incident $incident
Write-Step 'docker desktop restart...'
$result = Invoke-Docker @('desktop', 'restart', '--timeout', '300') 330
if ($result.ExitCode -ne 0) {
    Write-Warning "docker desktop restart skončil $($result.ExitCode): $("$($result.Err)".Trim()) — zkouším docker desktop start."
    [void](Invoke-Docker @('desktop', 'start', '--timeout', '300') 330)
}
if (-not (Wait-DockerReady $ReadyMinutes)) {
    Send-IncidentAlert (Format-WatchdogMessage 'failed' $role.Action -Since $incident.since -RoleError $role.Error)
    Save-Incident $incident
    exit 1
}

# Kontejnery s restart: unless-stopped naběhnou samy (kromě ručně zastavených)
Start-Sleep -Seconds 20
$services = @(Get-GexServices)
$running = @(Get-GexRunning)
$stopped = @($services | Where-Object { $_ -notin $running })
$summary = "kontejnery $($running.Count)/$($services.Count)" + $(if ($stopped.Count) { " (neběží $($stopped -join ', '))" } else { '' })
# Spojení enginu s IBKR jen na aktivním stroji: v prohlížení engine nesbírá a /status
# nese connection null, čekání by skončilo planým „nepřipojeno“ (#1857)
$checkEngine = $role.Action -ne 'docker-only'
$engine = $null
if ($checkEngine) {
    $engine = Wait-EngineConnected $EngineMinutes
    $summary += ', ' + $(if ($engine) { "engine $($engine.Engine), IBKR $($engine.Connection)" } else { 'API /status neodpovídá' })
}
Write-Step "Docker po restartu běží: $summary."
$cause = if ($infoOk) { "$status, docker ps bez odpovědi" } else { $status }
Send-IncidentAlert (Format-WatchdogMessage 'restarted' $role.Action -Since $incident.since -Status $cause -Summary $summary -RoleError $role.Error) -Always
Remove-Item $statePath -Force -ErrorAction SilentlyContinue
if ($stopped.Count -gt 0 -or ($checkEngine -and (-not $engine -or $engine.Connection -ne 'connected'))) { exit 1 }
