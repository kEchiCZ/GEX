# Nasazení mimo seanci (#600, #1807) — stažení image, restart, kontrola, rollback při selhání.
#
# Engine se restartuje jen tehdy, když je trh zavřený: restart za běhu udělá
# v opčních snapshotech díru, kterou nejde dohnat (#221 backfill neexistuje).
# Bezpečné okno je denní pauza Globexu 16:00–17:00 CT (= 23:00–24:00 v CEST).
#
# Skript je psaný na běh BEZ dohledu: když engine po restartu nenaběhne, vrátí
# se předchozí image, protože stojící sběr přes noc je horší než nenasazená změna.
#
# Nasazuje všechny služby (#1807): engine, API, news-engine a frontend; `ops` běží v image
# API (scripts/lib/Deploy.ps1). Stejný skript na PC i na serveru (-Server), na server
# jedním příkazem z PC `scripts/deploy-server.ps1`.
[CmdletBinding()]
param(
    # Značka zálohy předchozího image — návrat je pak `docker tag`, ne rebuild
    [string]$BackupTag = 'pre-600',
    # Jak dlouho po startu se čeká, než se kontroluje stav (s)
    [int]$SettleSeconds = 90,
    # Přeskočí kontrolu obchodních hodin (jen pro ruční nasazení mimo okno)
    [switch]$Force,
    # Linux server (#1094): přidá compose.server.yml (IB Gateway jako kontejner)
    [switch]$Server,
    # Lokální build místo stažení image z GHCR (#1139) — jen nouzově (CI nefunguje)
    [switch]$Build,
    # Jak dlouho čekat, než CI dodá image pro HEAD main (s)
    [int]$ImageWaitSeconds = 900,
    # Revize k nasazení (#1807): `latest` = HEAD main, `sha-<7>` = přesná revize z GHCR (i návrat
    # na předchozí). Jednorázově pro tento běh, bez pinu v .env; trvalý návrat = pin (ADMIN kap. 3)
    [string]$Tag = 'latest',
    # Interní: nové spuštění po pullu, který změnil skript (#1968) — podruhé se nepulluje
    [switch]$SkipPull
)
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'lib\OpsAlert.ps1')
# Get-RunningImage (#1939); vlastní Write-Step níže knihovní přepíše
. (Join-Path $PSScriptRoot 'lib\DockerHost.ps1')
. (Join-Path $PSScriptRoot 'lib\Deploy.ps1')
$repo = Split-Path -Parent $PSScriptRoot
Set-Location $repo

$target = Resolve-DeployTag $Tag
if ($Build -and $target.Revision) { throw '-Build staví HEAD main, s -Tag sha-… nejde kombinovat.' }

# Sada compose souborů (#1094): na PC jen compose.yml, na serveru navíc override
# s IB Gateway — bez něj by `up -d engine` vrátil engine na host.docker.internal
$composeArgs = @('-f', 'compose.yml')
if ($Server) { $composeArgs += @('-f', 'compose.server.yml') }
# Proměnné jen pro volání compose (-Tag, návrat), ne pro okno pwsh (Invoke-DeployCompose)
$composeEnv = @{}

# Pin revize image (#1393): s pinem by compose spustil pinovanou revizi a ověření revize
# by selhalo — proto stop. Hlídá všech pět proměnných včetně GEXLENS_NEWS_TAG (#1807).
$envFile = Join-Path $repo '.env'
$envLines = if (Test-Path $envFile) { @(Get-Content $envFile) } else { @() }
$pinned = @(Get-ImagePins -EnvFileLines $envLines -Environment ([Environment]::GetEnvironmentVariables()))
if ($pinned.Count -gt 0) {
    throw "Nastavený pin image ($($pinned -join ', ')) — nasazení by ho obešlo. Zruš pin v .env (ADMIN manuál kap. 3), pak spusť znovu; jinou revizi nasadíš přes -Tag sha-…."
}

function Write-Step($text) { Write-Host "[$(Get-Date -Format 'HH:mm:ss')] $text" }
function Get-ShortId([string]$Value, [int]$Length) {
    if (-not $Value) { return '-' }
    $Value.Substring(0, [Math]::Min($Length, $Value.Length))
}

# Image se staví v CI (#1139) — doma se jen stahují. `latest` v GHCR může
# být ještě z předchozího mergu (workflow běží ~5 min), proto se po pullu
# porovná label revize image s očekávanou revizí a čeká se, dokud nesedí.
function Get-ImageRevision([string]$Image) {
    $rev = docker image inspect $Image --format '{{index .Config.Labels "org.opencontainers.image.revision"}}' 2>$null
    if ($LASTEXITCODE -ne 0) { return $null }
    return ($rev | Out-String).Trim()
}
function Update-ServiceImage([string]$Service, [string]$Revision) {
    <# Stáhne image služby z GHCR a ověří jeho revizi. `latest` čeká, než CI dodá image
       pro HEAD main; `sha-…` je neměnný, jiná revize je chyba hned. Vrací $true při shodě. #>
    if ($Build) {
        Invoke-DeployCompose -ComposeArgs $composeArgs -Environment $composeEnv -Arguments @('build', $Service)
        return ($LASTEXITCODE -eq 0)
    }
    $image = Get-ServiceImage $Service $target.Tag
    $deadline = (Get-Date).AddSeconds($ImageWaitSeconds)
    while ($true) {
        Invoke-DeployCompose -ComposeArgs $composeArgs -Environment $composeEnv -Arguments @('pull', '--quiet', $Service)
        if ($LASTEXITCODE -ne 0) { Write-Warning "Pull $Service ($image) selhal (GHCR nedostupné? neexistující tag?)"; return $false }
        $rev = Get-ImageRevision $image
        if ($rev -and $rev.StartsWith($Revision)) { Write-Step "Image $Service = revize $(Get-ShortId $rev 7) ($($target.Tag))."; return $true }
        if ($target.Revision -or (Get-Date) -gt $deadline) {
            Write-Warning "Image $Service ($image) má revizi '$rev', čeká se $(Get-ShortId $Revision 7) — CI ještě nedoběhlo nebo selhalo (workflow Images)."
            return $false
        }
        Write-Step "Image $Service zatím z revize '$rev' — čekám na CI (do $($deadline.ToString('HH:mm:ss')))..."
        Start-Sleep -Seconds 30
    }
}

# Log běžícího kontejneru zmizí s jeho recreate (json-file driver žije s
# kontejnerem). 7. 9. (#1054) tak po deployi nešlo dohledat, co engine dělal
# v pátek, a falešný poplach se řešil hodinu bez důkazu. Proto se před KAŽDÝM
# recreate log uloží do data/logs/ — a když se uložit nedá, deploy se zastaví:
# log je důkaz, ne volitelný krok (#1056). Na serveru zakládá data/logs bootstrap
# (2775 10001:10001, gex zapisuje přes skupinu gexlens, #1968).
function Save-EngineLog([string]$Suffix = '') {
    $dir = Join-Path $repo 'data/logs'
    New-Item -ItemType Directory -Force $dir | Out-Null
    $stamp = Get-Date -Format 'yyyyMMdd-HHmm'
    $path = Join-Path $dir "engine-$stamp$Suffix.log"
    docker logs gex-engine-1 2>&1 | Out-File -FilePath $path -Encoding utf8
    if ($LASTEXITCODE -ne 0) {
        throw "Uložení logu enginu do $path selhalo (docker logs exit $LASTEXITCODE) — bez důkazu se nenasazuje (#1056)."
    }
    $size = (Get-Item $path).Length
    if ($size -eq 0) {
        throw "Log enginu je prázdný ($path) — kontejner gex-engine-1 neběží nebo nic nezapsal; ověř ručně, než ho nahradíš (#1056)."
    }
    Write-Step "Log enginu uložen: $path ($([math]::Round($size / 1KB)) kB)"
    # Retence 30 dní — data/logs/ je mimo retention job enginu (ten sahá jen
    # na snapshots/ a derived/), takže úklid dělá skript sám
    Get-ChildItem $dir -Filter 'engine-*.log' |
        Where-Object { $_.LastWriteTime -lt (Get-Date).AddDays(-30) } |
        Remove-Item -Force
}

function Get-DeployedRows {
    # Stav služeb z kontejnerů (#1939: co běží, z `docker inspect`, ne z lokálního tagu)
    foreach ($svc in Get-DeployServices) {
        $fields = docker inspect -f '{{.State.Status}}|{{.Image}}|{{index .Config.Labels "org.opencontainers.image.revision"}}|{{.State.StartedAt}}' "gex-$svc-1" 2>$null
        $parts = if ($LASTEXITCODE -eq 0) { "$fields".Trim() -split '\|' } else { @('chybí', '', '', '') }
        $targetId = docker image inspect (Get-ServiceImage $svc $target.Tag) --format '{{.Id}}' 2>$null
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

function Show-InstanceVersions {
    # Revize, které služby samy hlásí v /instance (F16 #1848; frontend od #1807). Jen výpis:
    # rozhoduje docker inspect výše. API po restartu chvíli startuje, proto několik pokusů.
    for ($i = 0; $i -lt 6; $i++) {
        try {
            $versions = (Invoke-RestMethod -Uri 'http://127.0.0.1:8010/instance' -TimeoutSec 10).versions
            foreach ($svc in @('engine', 'api', 'news-engine', 'frontend', 'ops')) {
                $v = $versions.$svc
                $label = if ($v) { "$(Get-ShortId $v.build_sha 7) od $($v.started_at)" } else { 'nehlásí' }
                Write-Step "  /instance $($svc.PadRight(11)) $label"
            }
            return
        } catch { Start-Sleep -Seconds 10 }
    }
    Write-Warning 'GET /instance neodpovídá — revize služeb z /instance nevypsány (rozhoduje docker inspect výše).'
}

# ── 1) Je trh zavřený? ────────────────────────────────────────────────
# Sdílená brána (scripts/lib/GlobexClock.ps1): Globex jede neděle 17:00 CT →
# pátek 16:00 CT s denní pauzou 16:00–17:00 CT.
. (Join-Path $PSScriptRoot 'lib\GlobexClock.ps1')
$clock = Get-GlobexClock
switch (Get-DeployWindowDecision -Closed $clock.Closed -Force $Force.IsPresent) {
    'refused' { throw "Trh je otevřený (CT $($clock.Label)) — restart by udělal díru ve sběru. Použij -Force jen vědomě." }
    'closed' { Write-Step "Trh zavřený (CT $($clock.Label)) — pokračuju." }
    'forced' { Write-Step "Trh OTEVŘENÝ (CT $($clock.Label)), -Force — pokračuju; restart udělá mezeru ve sběru." }
}

# ── 2) Kód z main ─────────────────────────────────────────────────────
$branch = (git rev-parse --abbrev-ref HEAD).Trim()
if ($branch -ne 'main') { throw "Nasazuje se výhradně z main (jsi na '$branch')." }
if (-not $SkipPull) {
    $before = (git rev-parse HEAD).Trim()
    git pull --ff-only
    if ($LASTEXITCODE -ne 0) { throw 'git pull --ff-only selhal — nic se nenasadilo.' }
    $changed = @(git diff --name-only $before HEAD)
    # #1968: pull změnil tento skript nebo jeho knihovny → v paměti běží stará verze
    if (Test-DeployScriptChanged $changed) {
        Write-Step 'Pull změnil skript nasazení — spouštím znovu jeho novou verzi.'
        $pwshPath = (Get-Process -Id $PID).Path
        & $pwshPath @(Get-RestartArguments -ScriptPath $PSCommandPath -BoundParameters $PSBoundParameters)
        exit $LASTEXITCODE
    }
}
$head = (git rev-parse HEAD).Trim()
if ($target.Revision) {
    $revision = $target.Revision
    # Tag jen pro volání compose tohoto běhu (#1807, Invoke-DeployCompose); .env zůstává bez pinu
    $composeEnv['GEXLENS_IMAGE_TAG'] = $target.Tag
    Write-Step "main na $($head.Substring(0, 7)); nasazuje se $($target.Tag)"
} else {
    # Image z CI nese revizi POSLEDNÍHO commitu, který sahal na vstupy workflow
    # Images (stejný seznam cest jako `paths:` v .github/workflows/images.yml).
    # Commit jen ve scripts/ nebo docs/ image nestaví, takže porovnání s HEAD
    # by po něm navždy hlásilo „CI nedoběhlo" (24. 9. 2026: 8315200 vs. 4bef411).
    $revision = (git log -1 --format=%H -- engine api news-engine pyproject.toml uv.lock frontend docker .github/workflows/images.yml).Trim()
    Write-Step "main na $($head.Substring(0, 7)); image se čeká z revize $($revision.Substring(0, 7))"
}

# ── 3) Záloha běžícího image + stažení nového z GHCR (#1139) ──────────
# Rollback tag na lokálním jménu `gex-python:pre-*` (docker-cleanup.ps1 nechá 3).
# Záloha z image BĚŽÍCÍHO enginu, ne z lokálního `latest` (#1939): po nasazení
# s pinem ukazuje `latest` na jinou revizi a návrat by vrátil starší engine.
docker tag (Get-RunningImage 'gex-engine-1') "gex-python:$BackupTag"
if ($LASTEXITCODE -ne 0) { throw "Záloha běžícího image enginu selhala — nic se nerestartovalo." }
$backupRev = Get-ImageRevision "gex-python:$BackupTag"
$backupLabel = if ($backupRev) { $backupRev.Substring(0, [Math]::Min(7, $backupRev.Length)) } else { 'neznámá' }
Write-Step "Záloha image: gex-python:$BackupTag = běžící engine, revize $backupLabel"
if (-not (Update-ServiceImage 'engine' $revision)) { throw "Image enginu pro $($target.Tag) není k dispozici — nic se nerestartovalo. (Nouzově: -Build.)" }

# ── 3a) Log dosavadního běhu, než ho recreate smaže (#1056) ───────────
Save-EngineLog

# ── 4) Restart enginu ─────────────────────────────────────────────────
# --no-deps: Postgres ani IB Gateway (server) se nedotýkáme; ostatní služby až po zdravém enginu
Invoke-DeployCompose -ComposeArgs $composeArgs -Environment $composeEnv -Arguments @('up', '-d', '--no-deps', 'engine')
if ($LASTEXITCODE -ne 0) { throw 'Start enginu selhal.' }
Write-Step "Engine nastartován, čekám ${SettleSeconds} s na ustálení."
Start-Sleep -Seconds $SettleSeconds

# ── 5) Kontrola: běží a nespadl na výjimce ────────────────────────────
$state = (docker inspect -f '{{.State.Status}}' gex-engine-1).Trim()
$restarts = [int](docker inspect -f '{{.RestartCount}}' gex-engine-1).Trim()
$log = docker logs gex-engine-1 --tail 200 2>&1 | Out-String
$crashed = $log -match 'Traceback \(most recent call last\)|CRITICAL'
$healthy = ($state -eq 'running') -and ($restarts -eq 0) -and (-not $crashed)

if ($healthy) {
    Write-Step "OK — engine běží (status $state, restartů $restarts, log čistý)."

    # ── 5b) API, news-engine a frontend ve stejném okně (#513, #1807) ──
    # Buildy image na prod daemonu umí daemon shodit (výpadek 26. 8. při
    # buildu během US RTH) — proto se i ostatní služby nasazují až v pauze
    # Globexu, kdy případný pád nic nesbíraného nestojí. Selhání téhle
    # části NEshazuje engine deploy (engine už je zdravý); ohlásí ho
    # ověření v kroku 5c nenulovým kódem.
    foreach ($svc in @(Get-DeployServices | Where-Object { $_ -ne 'engine' })) {
        if (-not (Update-ServiceImage $svc $revision)) { Write-Warning "Image $svc pro $($target.Tag) není k dispozici — služba zůstává na staré verzi."; continue }
        Invoke-DeployCompose -ComposeArgs $composeArgs -Environment $composeEnv -Arguments @('up', '-d', '--no-deps', $svc)
        if ($LASTEXITCODE -ne 0) { Write-Warning "Start $svc selhal — zkontroluj docker logs." }
        else { Write-Step "OK — $svc nasazen." }
    }

    # ── 5c) Ověření všech služeb z docker inspect (#1807) ─────────────
    # Image kontejneru = image cílového tagu a revize = nasazovaná revize; HTTP 200 nestačí.
    $rows = @(Get-DeployedRows)
    $checks = @(Compare-DeployedService -Rows $rows -Revision $(if ($Build) { '' } else { $revision }))
    foreach ($row in $rows) {
        $check = $checks | Where-Object Service -EQ $row.Service
        $verdict = if ($check.Ok) { 'OK' } else { "CHYBA: $($check.Problem)" }
        Write-Step "  $($row.Service.PadRight(11)) revize $(Get-ShortId $row.RunningRevision 7), start $($row.StartedAt), image $(Get-ShortId ("$($row.RunningImage)" -replace '^sha256:', '') 12) — $verdict"
    }
    Show-InstanceVersions
    $failed = @($checks | Where-Object { -not $_.Ok })

    # ── 5d) Úklid Dockeru (#1127) ──────────────────────────────────────
    # Každý deploy přidá rollback tag a vrstvy do build cache; 12. 9. 2026
    # to narostlo na 71 GB, zaplnilo disk a shodilo containerd. Úklid maže
    # jen rollback tagy (nechá 3), build cache > 7 dnů a osiřelé image —
    # volumes nikdy. Selhání úklidu deploy NEshazuje (engine už je zdravý),
    # nedostatek místa hlásí skript sám alertem do zvonku.
    try {
        & (Join-Path $PSScriptRoot 'docker-cleanup.ps1') -KeepTags 3 -CacheAgeHours 168
        if ($LASTEXITCODE -eq 2) { Write-Warning 'Úklid Dockeru hlásí problém (málo místa, nezměřitelné místo nebo nevypsané značky) — viz alert disk_low a log úklidu.' }
    } catch { Write-Warning "Úklid Dockeru selhal: $_" }
    if ($failed.Count -gt 0) {
        Write-Warning "Nasazení $($target.Tag) neúplné: $(($failed | ForEach-Object { $_.Service }) -join ', ') — engine běží, zkontroluj služby výše."
        exit 1
    }
    Write-Step "Nasazeno $($target.Tag): všechny služby na revizi $(Get-ShortId $revision 7)."
    exit 0
}

# ── 6) Rollback ───────────────────────────────────────────────────────
Write-Warning "Engine není zdravý (status $state, restartů $restarts, pád v logu: $crashed) — vracím $BackupTag (revize $backupLabel)."
# Log padlé verze je přesně to, co se bude zítra ladit — uložit, než ho
# force-recreate zahodí (#1056); selhání uložení tady rollback NEzastaví
try { Save-EngineLog -Suffix '-crashed' } catch { Write-Warning "Log padlé verze se nepodařilo uložit: $_" }
$plan = Get-EngineRollbackPlan -Tag $target.Tag -BackupTag $BackupTag
docker tag "gex-python:$BackupTag" $plan.Retag
if ($plan.EngineTag) { $composeEnv['GEXLENS_ENGINE_TAG'] = $plan.EngineTag }
Invoke-DeployCompose -ComposeArgs $composeArgs -Environment $composeEnv -Arguments @('up', '-d', '--no-deps', '--force-recreate', 'engine')
Start-Sleep -Seconds 20
$after = (docker inspect -f '{{.State.Status}}' gex-engine-1).Trim()
Write-Step "Po rollbacku: $after"
# Deploy běží i bez dohledu (23:xx) — upozornit mimo Docker (#1279). Rollback
# restartuje jen engine (--no-deps), API běží: nastavení Telegramu (#1284) si
# Send-OpsAlert načte samo; když API neodpoví, pošle se (fail-open)
Send-OpsAlert "Deploy enginu selhal, vrácena verze $BackupTag, revize $backupLabel (stav po rollbacku: $after). Zkontroluj docker logs gex-engine-1." -Topic 'maintenance'
throw 'Nasazení enginu selhalo, vrácena předchozí verze. Zkontroluj docker logs gex-engine-1.'
