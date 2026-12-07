# Naplnění DEV prostředí kopií produkčních dat (#568, #1854).
#
# 1. PG: bez -Backup udělá čerstvý dump běžící produkce PC (backup-postgres.ps1
#    do dočasné složky, včetně ověření celým čtením pg_restore). S -Backup vezme
#    zadaný dump.
# 2. Parquet: hned potom zrcadlí data/ → data-dev/ (robocopy /MIR — data-dev je
#    jednorázová kopie, smí se přepsat; OPAČNÝM směrem nikdy). Partice jsou
#    novější než PG o ověření dumpu (~1 min) a dobu kopie (první seed kopíruje
#    celé data/, další jen změny).
# 3. Dump obnoví do dev Postgresu (projekt gexdev, volume gexdev_pgdata).
#
# Produkce může při seedu běžet — pg_dump i kopie data/ jen čtou. Doporučeně
# mimo RTH: dump a jeho ověření zatíží gex-postgres-1 a dev postgres bere paměť
# VM Dockeru. Na PC v roli prohlížení nesou PG a data/ stav serveru z poslední
# synchronizace (#1851). Při chybě zůstane dočasný dump na místě, které skript vypíše.
#
# Použití:
#   .\scripts\seed-dev.ps1                            # čerstvý dump produkce PC
#   .\scripts\seed-dev.ps1 -Backup D:\Programy\GEX\zalohy-pg\gexlens-2026-08-10_0700.dump
[CmdletBinding()]
param(
    [string]$Backup,
    [string]$Container = 'gexdev-postgres-1',
    [string]$Database = 'gexlens',
    [string]$User = 'gexlens'
)
$ErrorActionPreference = 'Stop'
Set-Location (Split-Path -Parent $PSScriptRoot)

if ($Backup -and -not (Test-Path $Backup)) { throw "Záloha $Backup neexistuje." }

# Dev postgres musí běžet — nastartovat umíme sami, na zbytek stacku nesaháme
if (-not (docker ps --filter "name=$Container" --format '{{.Names}}')) {
    Write-Host 'Startuji dev postgres…' -ForegroundColor Cyan
    docker compose -f compose.dev.yml up -d --wait postgres
    if ($LASTEXITCODE -ne 0) { throw 'Dev postgres nenaběhl.' }
}

$tempDir = $null
$done = $false
try {
    if (-not $Backup) {
        # Dočasná složka mimo repo: dump nesmí do rotace záloh (D:\Programy\GEX\zalohy-pg)
        $tempDir = Join-Path ([IO.Path]::GetTempPath()) "gexlens-seed-$PID"
        & (Join-Path $PSScriptRoot 'backup-postgres.ps1') -Target $tempDir -Keep 1
        $Backup = (Get-ChildItem $tempDir -Filter 'gexlens-*.dump' | Select-Object -First 1).FullName
        if (-not $Backup) { throw "backup-postgres.ps1 nezanechal dump v $tempDir." }
    }

    Write-Host 'Kopíruji data/ -> data-dev/ …' -ForegroundColor Cyan
    robocopy 'data' 'data-dev' /MIR /NFL /NDL /NJH /NJS | Out-Null
    # Robocopy: 0–7 = úspěch (0 beze změn, 1 zkopírováno, …), >=8 = chyba
    if ($LASTEXITCODE -ge 8) { throw "robocopy selhal (kód $LASTEXITCODE)" }

    Write-Host "Obnovuji $([IO.Path]::GetFileName($Backup)) -> $Container/$Database" -ForegroundColor Cyan
    # Přesměrování dělá cmd, ne PowerShell — ten by binární vstup rozbil převodem
    # na text (stejný důvod jako v backup-postgres.ps1). --clean --if-exists:
    # opakovaný seed přepíše předchozí obsah.
    cmd /c "docker exec -i $Container pg_restore --username $User --dbname $Database --clean --if-exists --no-owner --no-privileges < `"$Backup`""
    if ($LASTEXITCODE -ne 0) { throw "pg_restore selhal (kód $LASTEXITCODE)" }
    Write-Host 'PG obnoveno.' -ForegroundColor Green
    $done = $true
}
finally {
    if ($tempDir -and (Test-Path $tempDir)) {
        # Při chybě dump (i přejmenovaný na .invalid) zůstává k diagnostice — hláška na něj odkazuje
        if ($done) { Remove-Item $tempDir -Recurse -Force }
        else { Write-Warning "Seed nedoběhl, dočasný dump zůstal v $tempDir (smaž ho ručně)." }
    }
}

$size = (Get-ChildItem 'data-dev' -Recurse -File | Measure-Object Length -Sum).Sum / 1MB
Write-Host ("Hotovo: data-dev {0:N0} MB. DEV má čerstvou kopii produkce." -f $size) -ForegroundColor Green
