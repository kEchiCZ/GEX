# Noční walk-forward report parametrů setupů (#794 fáze 3, ADR-0034).
#
# Jen čte archiv a PG (Max Pain z OI archivu, baseline z parameter store) a
# zapíše markdown do data/reports/walkforward-<datum>.md. NIC nezapisuje do DB —
# autonomie stupeň 1: případný návrh verze parametrů schvaluje a odesílá člověk.
#
# Spouštět po settle (např. 23:30) ručně nebo z Task Scheduleru (registrace:
# `scripts/register-walkforward-task.ps1`, úloha „GEXLens walk-forward"):
#   pwsh -NoProfile -File scripts/walkforward-nightly.ps1
# Při otevřeném trhu se přeskočí (#1568): replay je ~12–15 min plného CPU vedle
# enginu. V týdnech posunu letního času (USA letní, Evropa ne) je 23:30 = 17:30 CT,
# Globex otevřený — po–čt se běh přeskočí, v pátek už je víkendová zavírka.
# Vědomý ruční běh za otevřeného trhu: -Force.
# Jen na aktivním stroji (#1857, ADR-0063 bod 2): v prohlížení by report v data/reports/
# přepsala synchronizace. Roli -Force nepřebíjí.
# Připojení k DB: GEXLENS_HOST_DATABASE_URL, jinak se složí z GEXLENS_PG_PASSWORD
# (prostředí nebo .env) a portu 55432; hodnotu nikdy nevypisuje a Pythonu ji předává
# prostředím, ne argumentem (#2105).
[CmdletBinding()]
param(
    [string]$Symbols = 'ES,NQ',
    [int]$InSample = 20,
    [int]$OutSample = 5,
    [ValidateSet('sharpe', 'sum_r')][string]$Metric = 'sharpe',
    # Kolik dní reportů držet (adresář je mimo retention job enginu)
    [int]$KeepDays = 90,
    # Spustit i za otevřeného trhu (jen vědomě ručně, ne z úlohy)
    [switch]$Force
)
$ErrorActionPreference = 'Stop'
$repo = Split-Path -Parent $PSScriptRoot
Set-Location $repo

. (Join-Path $PSScriptRoot 'lib\GlobexClock.ps1')
. (Join-Path $PSScriptRoot 'lib\DockerHost.ps1')
. (Join-Path $PSScriptRoot 'lib\OpsAlert.ps1')

# Brána trhu (#1568): zdroj pravdy compute/marketclock.is_market_closed (svátky CME),
# bez .venv náhradou Get-GlobexClock. Tichý konec s hláškou jako u PG níže.
if (-not $Force -and -not (Test-MarketClosed)) {
    Write-Step "Trh je otevřený (CT $((Get-GlobexClock).Label)) — walk-forward se přeskakuje (-Force jen vědomě)."
    exit 0
}

# Role stroje (#1857): v prohlížení tichý konec; roli nejde přečíst → upozornění a běh
# jako na aktivním stroji (Rozhodnuto 3. 12., 2 A)
$role = Get-MachineRole
switch (Resolve-RoleAction 'walkforward' $role.Role) {
    'skip' { Write-Step 'Stroj je v prohlížení — walk-forward se přeskakuje (běží jen na aktivním stroji, #1857).'; exit 0 }
    'run-alert' { Send-OpsAlert "Walk-forward: $($role.Error); běží jako na aktivním stroji." -Topic 'maintenance' }
}

# Běží aplikace? Bez PG kontejneru není z čeho číst (Max Pain, baseline ze store)
# — Task Scheduler pouští úlohu i po probuzení PC, kdy compose ještě nejede.
# Tichý konec s hláškou, ne chyba: „nic k měření" není porucha.
$pg = docker ps --filter 'name=gex-postgres-1' --filter 'status=running' --format '{{.Names}}' 2>$null
if (-not $pg) {
    Write-Step 'gex-postgres-1 neběží (aplikace vypnutá) — walk-forward se přeskakuje.'
    exit 0
}

# Připojení z HOSTITELE: compose publikuje PG na 55432 (na vývojovém PC běží na 5432
# nativní PostgreSQL — kap. 4 ADMIN manuálu), takže GEXLENS_DATABASE_URL z .env
# (adresa v compose síti) tady neplatí. URL se skládá z GEXLENS_PG_PASSWORD a
# hodnota se nikdy nevypisuje (CLAUDE.md pravidlo 5). Přebít lze proměnnou
# GEXLENS_HOST_DATABASE_URL.
$dbUrl = $env:GEXLENS_HOST_DATABASE_URL
if (-not $dbUrl) {
    $password = $env:GEXLENS_PG_PASSWORD
    if (-not $password) {
        $line = Get-Content .env -ErrorAction SilentlyContinue |
            Where-Object { $_ -match '^GEXLENS_PG_PASSWORD=' } | Select-Object -First 1
        if (-not $line) { throw 'GEXLENS_PG_PASSWORD není v prostředí ani v .env' }
        $password = $line.Substring('GEXLENS_PG_PASSWORD='.Length).Trim('"')
    }
    $dbUrl = "postgresql+psycopg://gexlens:$([uri]::EscapeDataString($password))@127.0.0.1:55432/gexlens"
    Write-Step 'DB URL složena z GEXLENS_PG_PASSWORD (port 55432)'
}

# Do data/reports zapisuje jen Python — report, složku i retenci (#1638): repo chrání
# Defender „Řízený přístup ke složkám" a pwsh tam má povolení jen pro konkrétní
# verzi ze Store (po aktualizaci „Could not find file"), Python z .venv zápis má.
$out = Join-Path $repo "data/reports/walkforward-$(Get-Date -Format 'yyyy-MM-dd').md"

Write-Step "Walk-forward $Symbols (IS $InSample / OOS $OutSample, $Metric) -> $out"
# URL s heslem jde procesu prostředím, ne argumentem (#2105): argumenty jsou po celou dobu
# běhu čitelné ve výpisu procesů. `walkforward_setups.py` bere GEXLENS_HOST_DATABASE_URL jako
# výchozí --db. Po běhu se proměnná vrátí, aby URL nezůstala v prostředí volajícího shellu.
$previousDbUrl = $env:GEXLENS_HOST_DATABASE_URL
$env:GEXLENS_HOST_DATABASE_URL = $dbUrl
try {
    uv run python scripts/walkforward_setups.py --symbols $Symbols --in-sample $InSample `
        --out-sample $OutSample --metric $Metric --out $out --keep-days $KeepDays
    $exitCode = $LASTEXITCODE
}
finally {
    $env:GEXLENS_HOST_DATABASE_URL = $previousDbUrl
}
if ($exitCode -ne 0) { throw "walkforward_setups.py skončil s kódem $exitCode" }

# Verdikt do konzole (řádky souhrnné tabulky), ať je vidět bez otevírání souboru
Get-Content $out | Select-String -Pattern '^\| (ES|NQ|portfolio)' | ForEach-Object { $_.Line }

Write-Step 'Hotovo.'
