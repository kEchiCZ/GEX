# Rozhodovací logika nasazení (#1807, F10a) — čisté funkce bez Dockeru a sítě.
#
# Dot-sourcují je `deploy-engine-offhours.ps1` (PC i server) a `deploy-server.ps1` (PC → server);
# testy volají pwsh z pytestu (engine/tests/test_deploy_lib.py). IO (docker, git, ssh) zůstává
# ve skriptech, sem jdou jen rozhodnutí: tag, pin, pauza, návrat, porovnání revizí, nové spuštění.

# Služby v pořadí nasazení: engine první (kontrola zdraví a návrat), ostatní až po zdravém enginu.
# `ops` nemá stálý kontejner: noční záloha ho pouští v image běžícího API (GEXLENS_OPS_IMAGE
# z `docker inspect`, compose.yml), takže jeho revize je vždy revize API a zvlášť se nenasazuje
# (do /instance ji ops nehlásí, stálý proces a jeho verze přibudou s #1851, ADR-0063).
# `postgres` ani `ib-gateway` (server) se nasazení nedotkne: každý start Gateway pošle push IB Key.
function Get-DeployServices { @('engine', 'api', 'news-engine', 'frontend') }

# Proměnné pinu revize image (#1393, compose.yml): kterákoli z nich v .env nebo v prostředí by
# nasazovanou revizi obešla — compose by spustil pinovanou a ověření revize by selhalo
function Get-DeployPinVars {
    @('GEXLENS_IMAGE_TAG', 'GEXLENS_ENGINE_TAG', 'GEXLENS_API_TAG', 'GEXLENS_NEWS_TAG', 'GEXLENS_FRONTEND_TAG')
}

function Get-ServiceImage {
    param([Parameter(Mandatory)][string]$Service, [Parameter(Mandatory)][string]$Tag)
    $repository = if ($Service -eq 'frontend') { 'ghcr.io/kechicz/gex-frontend' } else { 'ghcr.io/kechicz/gex-python' }
    "${repository}:$Tag"
}

function Resolve-DeployTag {
    <# `latest` = HEAD main (revizi určí git, čeká se na CI); `sha-<7>` = přesná revize z GHCR
       (images.yml: type=sha, format=short), i pro návrat na předchozí. Nic jiného: tag jde
       do příkazu ssh na serveru i do compose, proto přísná validace. #>
    param([Parameter(Mandatory)][AllowEmptyString()][string]$Tag)
    if ($Tag -ceq 'latest') { return [pscustomobject]@{ Tag = 'latest'; Revision = $null } }
    if ($Tag -cmatch '^sha-([0-9a-f]{7})$') { return [pscustomobject]@{ Tag = $Tag; Revision = $Matches[1] } }
    throw "Neplatný tag '$Tag' — čeká se 'latest' nebo 'sha-' a 7 znaků revize (např. sha-8e122b7)."
}

function Get-ImagePins {
    <# Jména nastavených pinů z řádků .env a z prostředí procesu. Vrací jen jména — hodnoty
       z .env se nevypisují (AGENTS.md). #>
    param([string[]]$EnvFileLines = @(), [System.Collections.IDictionary]$Environment = @{})
    $names = Get-DeployPinVars
    $found = @($names | Where-Object { $Environment.Contains($_) -and "$($Environment[$_])".Trim() })
    foreach ($line in $EnvFileLines) {
        if ($line -match '^\s*(?:export\s+)?(GEXLENS_[A-Z]+_TAG)\s*=\s*\S' -and $names -ccontains $Matches[1]) {
            $found += $Matches[1]
        }
    }
    @($found | Sort-Object -Unique)
}

function Get-DeployWindowDecision {
    <# Brána pauzy Globexu (#1099, AGENTS.md): `closed` = trh zavřený, `forced` = otevřený
       s -Force (výslovné svolení vlastníka), `refused` = otevřený bez -Force → beze změny. #>
    param([Parameter(Mandatory)][bool]$Closed, [bool]$Force = $false)
    if ($Closed) { return 'closed' }
    if ($Force) { return 'forced' }
    'refused'
}

function Get-EngineRollbackPlan {
    <# Návrat enginu, který po nasazení nenaběhl. `latest`: přeznačit `latest` na zálohu, takže
       i pozdější `compose up` bez tagu (start-prod.ps1, restore.sh) spustí zálohu (dosavadní
       chování). `sha-…`: tag revize se nepřeznačuje — `sha-<7>` musí dál znamenat svou revizi;
       záloha dostane jméno v repozitáři GHCR a engine se spustí s GEXLENS_ENGINE_TAG. #>
    param([Parameter(Mandatory)][string]$Tag, [Parameter(Mandatory)][string]$BackupTag)
    if ($Tag -ceq 'latest') {
        return [pscustomobject]@{ Retag = (Get-ServiceImage 'engine' 'latest'); EngineTag = $null }
    }
    [pscustomobject]@{ Retag = (Get-ServiceImage 'engine' $BackupTag); EngineTag = $BackupTag }
}

function Compare-DeployedService {
    <# Ověření nasazení z `docker inspect` (AGENTS.md: čerstvost image, ne HTTP 200). Řádek:
       Service, State, RunningImage (ID image kontejneru), TargetImage (ID image cílového tagu),
       RunningRevision (label org.opencontainers.image.revision). $Revision = celá revize
       (latest z gitu) nebo 7 znaků z tagu `sha-…`; prázdná = jen shoda image (-Build). #>
    param([Parameter(Mandatory)][object[]]$Rows, [string]$Revision)
    foreach ($row in $Rows) {
        $problems = @()
        if ($row.State -ne 'running') { $problems += "kontejner není running ($($row.State))" }
        if (-not $row.TargetImage) { $problems += 'image cílového tagu chybí' }
        elseif ($row.RunningImage -ne $row.TargetImage) { $problems += 'image kontejneru není image cílového tagu' }
        if ($Revision -and -not "$($row.RunningRevision)".StartsWith($Revision)) {
            $problems += "revize '$($row.RunningRevision)' místo $Revision"
        }
        [pscustomobject]@{ Service = $row.Service; Ok = ($problems.Count -eq 0); Problem = ($problems -join '; ') }
    }
}

function Test-DeployScriptChanged {
    <# #1968: `git pull` uvnitř běžícího skriptu nezmění kód v paměti. Změnil-li pull skript
       nasazení nebo knihovny, které načítá, musí se spustit znovu v nové verzi. #>
    param([string[]]$ChangedPaths = @())
    @($ChangedPaths | Where-Object { $_ -match '^scripts/(deploy-engine-offhours\.ps1$|lib/)' }).Count -gt 0
}

function Invoke-DeployCompose {
    <# `docker compose` s proměnnými jen po dobu volání (-Tag → GEXLENS_IMAGE_TAG, návrat →
       GEXLENS_ENGINE_TAG). Po návratu jsou proměnné procesu jako předtím: skript spuštěný
       v otevřeném okně pwsh (`.\scripts\deploy-engine-offhours.ps1`) by jinak nechal pin
       v okně a další nasazení by na něm skončilo. $LASTEXITCODE je kód docker compose. #>
    param(
        [string[]]$ComposeArgs = @(),
        [System.Collections.IDictionary]$Environment = @{},
        [Parameter(Mandatory)][string[]]$Arguments
    )
    $saved = @{}
    foreach ($name in $Environment.Keys) {
        $saved[$name] = [Environment]::GetEnvironmentVariable($name)
        [Environment]::SetEnvironmentVariable($name, [string]$Environment[$name])
    }
    try {
        docker compose @ComposeArgs @Arguments
    } finally {
        foreach ($name in $saved.Keys) { [Environment]::SetEnvironmentVariable($name, $saved[$name]) }
    }
}

function Get-RestartArguments {
    <# Argumenty pro nové spuštění téhož skriptu po pullu: stejné parametry a -SkipPull
       (podruhé se nepulluje). Přepínače jen přítomné, hodnoty jako text. -ExecutionPolicy
       Bypass jako launcher deploy-engine-offhours.cmd (na Linuxu se ignoruje). #>
    param([Parameter(Mandatory)][string]$ScriptPath, [System.Collections.IDictionary]$BoundParameters = @{})
    $arguments = @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', $ScriptPath)
    foreach ($name in @($BoundParameters.Keys | Sort-Object)) {
        if ($name -eq 'SkipPull') { continue }
        $value = $BoundParameters[$name]
        if ($value -is [System.Management.Automation.SwitchParameter]) {
            if ($value.IsPresent) { $arguments += "-$name" }
        } else {
            $arguments += @("-$name", "$value")
        }
    }
    $arguments + '-SkipPull'
}

function Get-ServerDeployCommand {
    <# Příkaz pro shell serveru (deploy-server.ps1): pull PŘED spuštěním skriptu, takže běží
       nová verze (#1968), a jen služby z Get-DeployServices (`--no-deps`, Gateway se nedotkne).
       Tag se validuje znovu — jde do vzdáleného shellu. #>
    param([Parameter(Mandatory)][string]$Tag, [switch]$Force, [string]$Repo = '/srv/gexlens')
    $resolved = Resolve-DeployTag $Tag
    if ($Repo -cnotmatch '^/[A-Za-z0-9._/-]+$') { throw "Neplatná cesta repa na serveru: '$Repo'" }
    $deploy = "pwsh -NoProfile -File scripts/deploy-engine-offhours.ps1 -Server -Tag $($resolved.Tag)"
    if ($Force) { $deploy += ' -Force' }
    "cd $Repo && git pull --ff-only && $deploy"
}
