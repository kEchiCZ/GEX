# Nasazení produkce na server jedním příkazem z PC (#1807, F10a).
#
# Tag a pauza Globexu se kontrolují tady, PŘED jakýmkoli zásahem do serveru: mimo pauzu
# bez -Force se na server ani nepřipojí (ani git pull). Pak přes ssh v tailnetu:
#   cd /srv/gexlens && git pull --ff-only && pwsh scripts/deploy-engine-offhours.ps1 -Server -Tag …
# Pull běží před skriptem, takže na serveru běží jeho nová verze (#1968). Skript nasadí
# engine, API, news-engine a frontend s `--no-deps`; IB Gateway se nedotkne (každý její
# start pošle push IB Key). Výsledek = ověření služeb z `docker inspect` na serveru,
# kód návratu je kód skriptu na serveru.
#
# Použití (v pauze Globexu, po dotazu vlastníka — AGENTS.md):
#   pwsh scripts/deploy-server.ps1                  # HEAD main (latest)
#   pwsh scripts/deploy-server.ps1 -Tag sha-8e122b7 # konkrétní revize, i návrat na předchozí
[CmdletBinding()]
param(
    # `latest` = HEAD main, `sha-<7>` = přesná revize z GHCR (scripts/lib/Deploy.ps1)
    [string]$Tag = 'latest',
    # Mimo pauzu Globexu jen s výslovným svolením vlastníka (restart udělá mezeru ve sběru serveru)
    [switch]$Force,
    # uživatel@stroj v tailnetu; jen v negitovaném nastavení (.claude/settings.local.json,
    # #1858), adresy do repa nepatří
    [string]$SshTarget = $env:GEXLENS_SERVER_SSH,
    [string]$ServerRepo = '/srv/gexlens',
    # Jen pro testy brány pauzy (jako Get-GlobexClock -UtcNow)
    [DateTime]$UtcNow = [DateTime]::UtcNow
)
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'lib\GlobexClock.ps1')
. (Join-Path $PSScriptRoot 'lib\Deploy.ps1')
. (Join-Path $PSScriptRoot 'lib\DockerHost.ps1')

$target = Resolve-DeployTag $Tag
if (-not $SshTarget) { throw 'Chybí cíl SSH: nastav GEXLENS_SERVER_SSH (uživatel@stroj v tailnetu) nebo předej -SshTarget.' }
# Cíl začínající pomlčkou by ssh přečetl jako volbu (-oProxyCommand=…)
if ($SshTarget -match '^-' -or $SshTarget -match '\s') { throw "Neplatný cíl SSH '$SshTarget'." }

$clock = Get-GlobexClock -UtcNow $UtcNow
# Zavřený trh podle compute/marketclock, který zná svátky CME (#2100); hodiny jen pro popisek
$closed = Test-MarketClosed -UtcNow $UtcNow
switch (Get-DeployWindowDecision -Closed $closed -Force $Force.IsPresent) {
    'refused' { throw "Trh je otevřený (CT $($clock.Label)) — server se nemění. Mimo pauzu jen s -Force a výslovným svolením vlastníka." }
    'closed' { Write-Host "Trh zavřený (CT $($clock.Label)) — nasazuji $($target.Tag) na server." }
    'forced' { Write-Host "Trh OTEVŘENÝ (CT $($clock.Label)), -Force — nasazuji $($target.Tag); restart udělá mezeru ve sběru serveru." }
}

$remote = Get-ServerDeployCommand -Tag $target.Tag -Force:$Force -Repo $ServerRepo
ssh -o BatchMode=yes -o ConnectTimeout=20 $SshTarget $remote
$code = $LASTEXITCODE
if ($code -ne 0) { Write-Warning "Nasazení na server skončilo kódem $code — viz výpis výše." }
exit $code
