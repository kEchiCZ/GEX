# Bezpečný úklid Dockeru (#1127) — rollback tagy, build cache, osiřelé image, hlídka místa.
#
# Proč: 12. 9. 2026 měl VHDX Dockeru 71 GB (build cache 43 GB z 507 buildů,
# 36 rollback tagů `gex-*:pre-<issue>` z deploy skriptu), build zaplnil disk D:
# na 0 B, containerd ve VM spadl a Docker Desktop se nerozjel.
#
# Co se maže (vše jde znovu vyrobit buildem nebo stáhnout z GHCR):
#   1. rollback tagy `gex-*:pre-*` i `ghcr.io/kechicz/gex-*:pre-*` a piny `sha-*`
#      (#1567) kromě N nejnovějších image na jméno a image použitých kontejnerem
#      (každá revize je v GHCR jako `sha-*`, Select-StaleImageTags),
#   2. build cache starší než -CacheAgeHours,
#   3. osiřelé (dangling) image.
# Co se NIKDY nemaže: volumes (`pgdata` = Postgres), aktuální tagované image
# (`latest`, dev image). `docker volume prune` sem nepatří ani v budoucnu.
#
# Hlídka místa: když je na disku s VHDX méně než -MinFreeGB nebo VHDX větší
# než -MaxVhdxGB, pošle alert do zvonku aplikace (kanál `alerts`, jako
# provozní alerty enginu); když je VHDX nad prahem, spustí elevovanou úlohu
# „GEXLens compact-vhdx" (#1127) — ta sama hlídá práh, zavřený trh, rezervu
# do otevření a počká na doběhnutí deploye (#1277).
# Na Linuxu (server, #1567) VHDX ani Task Scheduler nejsou: hlídá se volné místo
# disku s datovým adresářem Dockeru (`docker info` DockerRootDir, `df`).
#
# Volání: z deploy skriptu po úspěšném nasazení, nebo týdně z Task Scheduleru
# (`register-docker-cleanup-task.ps1`, sobota ráno — trh zavřený); na serveru
# časovač systemd `gexlens-docker-cleanup.timer` (sobota 08:00, bootstrap.sh).
[CmdletBinding()]
param(
    # Kolik nejnovějších image se značkou `pre-*` nebo `sha-*` na jméno ponechat
    [int]$KeepTags = 3,
    # Build cache starší než tolik hodin se maže (168 = 7 dní)
    [int]$CacheAgeHours = 168,
    # Práh volného místa na disku s VHDX (GB) pro alert
    [double]$MinFreeGB = 15,
    # Práh velikosti VHDX (GB) pro alert — nad ním dává smysl kompakce
    [double]$MaxVhdxGB = 40,
    # Jen vypsat, nic nemazat
    [switch]$WhatIf
)
$ErrorActionPreference = 'Stop'
$repo = Split-Path -Parent $PSScriptRoot
Set-Location $repo
. (Join-Path $PSScriptRoot '_docker.ps1')
. (Join-Path $PSScriptRoot 'lib\DockerHost.ps1')

Assert-DockerReady

# ── 1) Rollback a pin značky: nechat jen $KeepTags nejnovějších image na jméno ──
# gex-python/gex-frontend = rollback tagy od #1139 (image z GHCR); gex-engine…
# = starší lokální jména, ať se dočistí i pozůstatky. Lokální jméno (`gex-python:pre-*`,
# deploy-engine-offhours.ps1) i jméno z registru (`ghcr.io/kechicz/gex-python:pre-*`,
# ruční nasazení; do #1825 se hromadily po ~1,1 GB a VHDX narostl na 74 GB) a piny
# `sha-*` (do #1567 se nemazaly, na PC ~10 GB). Image kontejneru, i zastaveného, zůstává.
$services = @('gex-python', 'gex-frontend', 'gex-engine', 'gex-api', 'gex-news-engine')
# Bez seznamu image nebo image kontejnerů se značky nemažou; chyba jde do alertu (sekce 5)
# a hlídka místa níž proběhne i tak
$problems = @()
$stale = @()
$rows = @(docker images --format '{{.CreatedAt}}|{{.Repository}}:{{.Tag}}|{{.ID}}')
$listed = $LASTEXITCODE -eq 0
$containers = @(docker ps -aq)
$listed = $listed -and $LASTEXITCODE -eq 0
$usedIds = @()
if ($listed -and $containers.Count -gt 0) {
    $usedIds = @(docker inspect --format '{{.Image}}' @containers)
    $listed = $LASTEXITCODE -eq 0
}
if ($listed) {
    $stale = @(Select-StaleImageTags -Rows $rows -Names $services -Keep $KeepTags -UsedIds $usedIds)
} else {
    $problems += 'značky image nešly vypsat (docker images, ps nebo inspect selhal), nic se nesmazalo'
}
$removedTags = 0
foreach ($tag in $stale) {
    if ($WhatIf) { Write-Step "WhatIf: smazal bych $tag"; continue }
    docker rmi $tag *> $null
    if ($LASTEXITCODE -eq 0) { $removedTags++; Write-Step "Smazána značka $tag" }
    else { Write-Warning "Značku $tag se nepodařilo smazat — nechávám." }
}
Write-Step "Značky pre-* a sha-*: smazáno $removedTags, ponecháno ≤ $KeepTags image na jméno a image kontejnerů."

# ── 2) Build cache starší než $CacheAgeHours ─────────────────────────────
if ($WhatIf) {
    Write-Step "WhatIf: docker builder prune --filter until=${CacheAgeHours}h"
} else {
    $out = docker builder prune -f --filter "until=${CacheAgeHours}h" 2>&1 | Out-String
    $line = ($out -split "`n" | Where-Object { $_ -match 'reclaimed' } | Select-Object -Last 1)
    # Bez řádku „reclaimed" (nic k uvolnění, jiný formát výstupu) je $line $null
    # a .Trim() padal na „Metodu nelze volat u výrazu s hodnotou null" (#1259)
    if (-not $line) { $line = 'nic k uvolnění' }
    Write-Step "Build cache (> $CacheAgeHours h): $("$line".Trim())"
}

# ── 3) Osiřelé image ─────────────────────────────────────────────────────
if ($WhatIf) {
    Write-Step 'WhatIf: docker image prune -f'
} else {
    $out = docker image prune -f 2>&1 | Out-String
    $line = ($out -split "`n" | Where-Object { $_ -match 'reclaimed' } | Select-Object -Last 1)
    if (-not $line) { $line = 'nic k uvolnění' }
    Write-Step "Osiřelé image: $("$line".Trim())"
}

# ── 4) Report: docker system df + VHDX + volné místo ────────────────────
docker system df | ForEach-Object { Write-Host "  $_" }

# Linux (server, #1567): Docker Engine bez VHDX — volné místo disku s DockerRootDir
if (-not $IsWindows) {
    $root = "$(docker info --format '{{.DockerRootDir}}')".Trim()
    $free = if ($LASTEXITCODE -eq 0 -and $root) { ConvertFrom-DfAvail @(df -B1 --output=avail $root) } else { $null }
    if ($null -eq $free) {
        $problems += "volné místo disku s daty Dockeru nejde změřit (DockerRootDir '$root', df)"
    } else {
        $freeGB = [math]::Round($free / 1GB, 1)
        Write-Step "Data Dockeru $root`: volných $freeGB GB"
        if ($freeGB -lt $MinFreeGB) { $problems += "na disku s $root zbývá $freeGB GB (práh $MinFreeGB GB)" }
    }
}

# VHDX Docker Desktopu: cesta z jeho nastavení (CustomWslDistroDir), jinak výchozí umístění (#1567)
$found = if ($IsWindows) { Find-DockerVhdx } else { $null }
$vhdx = if ($found -and $found.Path) { Get-Item -LiteralPath $found.Path } else { $null }
if ($vhdx) {
    $vhdxGB = [math]::Round($vhdx.Length / 1GB, 1)
    $drive = Get-PSDrive ($vhdx.FullName.Substring(0, 1))
    $freeGB = [math]::Round($drive.Free / 1GB, 1)
    Write-Step "VHDX $($vhdx.FullName): $vhdxGB GB; disk $($drive.Name): volných $freeGB GB"
    if ($freeGB -lt $MinFreeGB) { $problems += "na disku $($drive.Name): zbývá $freeGB GB (práh $MinFreeGB GB)" }
    if ($vhdxGB -gt $MaxVhdxGB) {
        # Kompaktace automaticky (#1127, 24. 9. 2026): elevovaná úloha z
        # register-compact-vhdx-task.ps1; skript sám hlídá prahy i zavřený trh
        # (Docker se na 2–5 min zastaví). Bez úlohy zůstává jen hlášení.
        $compactTask = Get-ScheduledTask -TaskName 'GEXLens compact-vhdx' -ErrorAction SilentlyContinue
        if ($compactTask -and -not $WhatIf) {
            try {
                Start-ScheduledTask -TaskName 'GEXLens compact-vhdx'
                Write-Step "VHDX $vhdxGB GB nad prahem $MaxVhdxGB GB — spuštěna úloha „GEXLens compact-vhdx“ (běží jen při zavřeném trhu; log %LOCALAPPDATA%\GEXLens\logs\compact-vhdx.log)."
            } catch { $problems += "VHDX Dockeru má $vhdxGB GB (práh $MaxVhdxGB GB) a úlohu compact-vhdx se nepodařilo spustit: $_" }
        } elseif ($compactTask) {
            Write-Step "WhatIf: VHDX $vhdxGB GB nad prahem — spustila by se úloha „GEXLens compact-vhdx“."
        } else {
            $problems += "VHDX Dockeru má $vhdxGB GB (práh $MaxVhdxGB GB) — zaregistruj jako správce scripts/register-compact-vhdx-task.ps1 (kompaktace pak běží sama), nebo spusť ručně scripts/compact-docker-vhdx.ps1"
        }
    }
} elseif ($IsWindows) {
    # Upozornění na chybějící disk posílá kompaktace (compact-docker-vhdx.ps1, Noční údržba, #1567)
    Write-Warning "VHDX Dockeru nenalezen (hledáno: $($found.Candidates -join ', ')) — hlídka místa přeskočena."
}

# ── 5) Alert do zvonku aplikace při nedostatku místa ────────────────────
# Stejný kanál a tvar jako provozní alerty enginu (`connection_stall`,
# `strikes_stalled`): POST /internal/publish {channel: alerts, data: {...}}
# s hlavičkou X-GEXLens-Token; token se čte z prostředí nebo .env a nikdy
# se nevypisuje.
if ($problems.Count -gt 0) {
    $message = "Docker: " + ($problems -join '; ') + ". Plný disk shodí containerd i sběr dat (12. 9. 2026)."
    Write-Warning $message
    $token = $env:GEXLENS_API_TOKEN
    if (-not $token) {
        $line = Get-Content .env -ErrorAction SilentlyContinue |
            Where-Object { $_ -match '^GEXLENS_API_TOKEN=' } | Select-Object -First 1
        if ($line) { $token = $line.Substring('GEXLENS_API_TOKEN='.Length).Trim('"') }
    }
    if ($token) {
        $body = @{
            channel = 'alerts'
            data    = @{
                kind    = 'disk_low'
                symbol  = '*'
                message = $message
                ts      = [double][DateTimeOffset]::UtcNow.ToUnixTimeMilliseconds() / 1000
            }
        } | ConvertTo-Json -Depth 4
        try {
            Invoke-RestMethod -Method Post -Uri 'http://127.0.0.1:8010/internal/publish' `
                -Headers @{ 'X-GEXLens-Token' = $token } -ContentType 'application/json' -Body $body | Out-Null
            Write-Step 'Alert disk_low odeslán do zvonku.'
        } catch {
            Write-Warning "Alert se nepodařilo odeslat (API neběží?): $($_.Exception.Message)"
        }
    } else {
        Write-Warning 'GEXLENS_API_TOKEN není v prostředí ani v .env — alert jen do logu.'
    }
    exit 2
}
Write-Step 'Úklid hotov, místo v pořádku.'
