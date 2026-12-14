# Rozhodovací logika nasazení (#1807, F10a) a aktualizace PC na verzi serveru (#2006, F10c).
#
# Dot-sourcují je `deploy-engine-offhours.ps1` (PC i server), `deploy-server.ps1` (PC → server)
# a `update-pc-to-peer.ps1` (úloha hostitele PC); testy volají pwsh z pytestu
# (engine/tests/test_deploy_lib.py). Sem jdou rozhodnutí jako čisté funkce: tag, pin, pauza,
# návrat, porovnání revizí, nové spuštění, cíl ze serveru, role a checkout. Dockeru se dotýkají
# jen Invoke-DeployCompose, Get-ImageRevision a Get-DeployedRows, které sdílí nasazení
# i aktualizace PC; git a ssh zůstávají ve skriptech.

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
    <# #1968: `git pull` uvnitř běžícího skriptu nezmění kód v paměti. Změnil-li pull běžící
       skript ($Script ve scripts/: nasazení, aktualizace PC #2006) nebo knihovny, které načítá,
       musí se spustit znovu v nové verzi. #>
    param([string[]]$ChangedPaths = @(), [string]$Script = 'deploy-engine-offhours.ps1')
    $pattern = "^scripts/($([regex]::Escape($Script))$|lib/)"
    @($ChangedPaths | Where-Object { $_ -match $pattern }).Count -gt 0
}

# ── Aktualizace PC na verzi serveru (#2006, F10c; Rozhodnuto 14. 12. 1–4 A v #1094) ──

function Resolve-PeerTarget {
    <# Cíl aktualizace PC: revize, kterou hlásí všechny služby z Get-DeployServices ve `versions`
       GET /instance serveru (služby ji zapisují při startu, F16 #1848, frontend od #1807; `ops`
       nehlásí, běží v image API). Musí to být revize gitu a u všech služeb táž — jinak není na co
       aktualizovat (rozpracované nasazení serveru, lokální build `dev`, frontend před #1807).
       Vrací @{ Tag; Revision; Error }: Tag `sha-<7>` pro compose (images.yml: type=sha, short),
       Revision 7 znaků pro Compare-DeployedService, Error = proč cíl není. #>
    param($Versions)
    $short = [ordered]@{}
    $missing = @()
    foreach ($svc in Get-DeployServices) {
        $entry = if ($Versions) { $Versions.$svc } else { $null }
        $sha = if ($entry) { "$($entry.build_sha)" } else { '' }
        if ($sha -cmatch '^[0-9a-f]{7,40}$') { $short[$svc] = $sha.Substring(0, 7) } else { $missing += $svc }
    }
    if ($missing.Count -gt 0) {
        return [pscustomobject]@{ Tag = $null; Revision = $null; Error = "server nehlásí revizi gitu služeb $($missing -join ', ')" }
    }
    $distinct = @($short.Values | Sort-Object -Unique)
    if ($distinct.Count -gt 1) {
        $list = @($short.Keys | ForEach-Object { "$_ $($short[$_])" }) -join ', '
        return [pscustomobject]@{ Tag = $null; Revision = $null; Error = "služby serveru nemají stejnou revizi ($list)" }
    }
    [pscustomobject]@{ Tag = "sha-$($distinct[0])"; Revision = $distinct[0]; Error = $null }
}

function Resolve-UpdatePcRole {
    <# Smí úloha aktualizovat PC? Jen v roli prohlížení (ADR-0063 bod 2): aktivní stroj sbírá
       a nasazuje se v pauze Globexu po dotazu (deploy-engine-offhours.ps1); roli nejde přečíst
       = nic se nemění (nehádá se). $Role a $RoleError z Get-MachineRole (lib/DockerHost.ps1).
       Vrací $null = pokračovat, jinak důvod pro `failed`. #>
    param([AllowNull()][AllowEmptyString()][string]$Role, [AllowNull()][AllowEmptyString()][string]$RoleError)
    if ($Role -ceq 'viewer') { return $null }
    if ($Role -ceq 'active') { return 'PC je v roli aktivní: na verzi serveru se aktualizuje jen v prohlížení, nic se nezměnilo' }
    $why = if ($RoleError) { $RoleError } else { 'roli stroje nejde přečíst' }
    "$why — nic se nezměnilo"
}

function Get-CheckoutProblem {
    <# Smí úloha udělat `git pull --ff-only` hlavního checkoutu (Rozhodnuto 14. 12. 3 A)? Jen na
       `main` a bez změn sledovaných souborů: rozdělanou práci nepřepíše ani o ni nepřijde.
       $StatusLines = `git status --porcelain --untracked-files=no`. Vrací $null = smí. #>
    param([AllowNull()][AllowEmptyString()][string]$Branch, [string[]]$StatusLines = @())
    if ($Branch -cne 'main') { return "checkout PC není na main ('$Branch'), git pull se nedělá — nic se nezměnilo" }
    $dirty = @($StatusLines | Where-Object { "$_".Trim() })
    if ($dirty.Count -gt 0) { return "checkout PC má neuložené změny ($($dirty.Count) souborů), git pull se nedělá — nic se nezměnilo" }
    $null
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

function Get-ImageRevision([string]$Image) {
    # Label revize lokálního image; $null = image lokálně není
    $rev = docker image inspect $Image --format '{{index .Config.Labels "org.opencontainers.image.revision"}}' 2>$null
    if ($LASTEXITCODE -ne 0) { return $null }
    return ($rev | Out-String).Trim()
}

function Get-DeployedRows {
    <# Řádky pro Compare-DeployedService z kontejnerů (#1939: co běží, z `docker inspect`, ne
       z lokálního tagu). TargetImage = ID lokálního image tagu $Tag (prázdné = image lokálně není). #>
    param([Parameter(Mandatory)][string]$Tag)
    foreach ($svc in Get-DeployServices) {
        $fields = docker inspect -f '{{.State.Status}}|{{.Image}}|{{index .Config.Labels "org.opencontainers.image.revision"}}|{{.State.StartedAt}}' "gex-$svc-1" 2>$null
        $parts = if ($LASTEXITCODE -eq 0) { "$fields".Trim() -split '\|' } else { @('chybí', '', '', '') }
        $targetId = docker image inspect (Get-ServiceImage $svc $Tag) --format '{{.Id}}' 2>$null
        [pscustomobject]@{
            Service         = $svc
            State           = $parts[0]
            RunningImage    = $parts[1]
            TargetImage     = if ($LASTEXITCODE -eq 0) { "$targetId".Trim() } else { '' }
            RunningRevision = $parts[2]
            StartedAt       = $parts[3]
        }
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
