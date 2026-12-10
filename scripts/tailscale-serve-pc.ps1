# UI PC v tailnetu (#1850, ADR-0063): `tailscale serve` HTTPS 443 → nginx stacku na PC
# (127.0.0.1:8080), jako krok stage_tailscale v bootstrap.sh na serveru. Když je aktivní PC,
# otevře se UI z mobilu na https://<stroj>.<tailnet>.ts.net a server přes tuto adresu čte
# stav PC (pojistka dvou aktivních, F11 #1808).
#
# Idempotentní: nastavené proxy nechá být. Nic nepublikuje mimo tailnet (serve, ne funnel);
# porty PC na veřejné síti se nemění. Agenta PC nepotřebuje: TWS přihlašuje vlastník.
# Podmínky (krok vlastníka, ADMIN-MANUAL kap. 14): Tailscale na PC přihlášený (`tailscale up`)
# a v admin konzoli tailnetu zapnuté MagicDNS a HTTPS Certificates.
#
# .env nemění (Defender „Řízený přístup ke složkám“ zápis pwsh do repa blokuje): když adresa
# UI chybí v GEXLENS_ALLOWED_ORIGINS, vypíše, co doplnit; API ji načte až po recreate
# (`docker compose up -d --no-deps api`, v pauze Globexu). Adresa ts.net patří jen do .env,
# nikdy do repa.
#
# Použití:  pwsh -NoProfile -File scripts/tailscale-serve-pc.ps1 [-WhatIf]
[CmdletBinding(SupportsShouldProcess)]
param(
    # Cíl proxy: nginx stacku na PC (compose.yml, GEXLENS_BIND_ADDR loopback)
    [string]$Target = 'http://127.0.0.1:8080',
    # Cesta k tailscale.exe; bez ní PATH, pak adresář služby Tailscale
    [string]$Tailscale
)
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'lib/DockerHost.ps1')
. (Join-Path $PSScriptRoot 'lib/OpsAlert.ps1')

if (-not $Tailscale) {
    $Tailscale = (Get-Command tailscale -ErrorAction SilentlyContinue).Source
}
if (-not $Tailscale -and $IsWindows) {
    # Instalace mimo Program Files není v PATH: tailscale.exe leží vedle tailscaled.exe služby
    $service = Get-CimInstance Win32_Service -Filter "Name='Tailscale'" -ErrorAction SilentlyContinue
    $daemon = if ("$($service.PathName)" -match '^\s*"([^"]+)"') { $matches[1] }
        elseif ("$($service.PathName)" -match '^\s*(.+?\.exe)') { $matches[1] }
    if ($daemon) {
        $candidate = Join-Path (Split-Path -Parent $daemon) 'tailscale.exe'
        if (Test-Path $candidate) { $Tailscale = $candidate }
    }
}
if (-not $Tailscale) { throw 'tailscale.exe nenalezen (PATH ani služba Tailscale) — nainstaluj Tailscale a přihlas PC (tailscale up), nebo zadej -Tailscale <cesta>.' }

$status = Invoke-Native $Tailscale @('status', '--json') 30 -Utf8
if ($status.ExitCode -ne 0) { throw "tailscale status skončil kódem $($status.ExitCode): $("$($status.Err)".Trim())" }
$self = "$($status.Out)" | ConvertFrom-Json
if ($self.BackendState -ne 'Running') {
    throw "Tailscale na PC není přihlášený (stav $($self.BackendState)) — krok vlastníka: tailscale up, pak skript znovu."
}
$dns = "$($self.Self.DNSName)".TrimEnd('.')
if (-not $dns) { throw 'Tailscale nevrátil jméno stroje v tailnetu (MagicDNS vypnuté?) — zapni MagicDNS v admin konzoli.' }
$origin = "https://$dns"

$serve = Invoke-Native $Tailscale @('serve', 'status', '--json') 30 -Utf8
if ($serve.ExitCode -ne 0) { throw "tailscale serve status skončil kódem $($serve.ExitCode): $("$($serve.Err)".Trim())" }
if (Test-TailscaleServeProxy "$($serve.Out)" $Target) {
    Write-Step "tailscale serve už proxuje $origin → $Target — beze změny."
} elseif ($PSCmdlet.ShouldProcess($origin, "tailscale serve --bg --https=443 $Target")) {
    $set = Invoke-Native $Tailscale @('serve', '--bg', '--https=443', $Target) 60 -Utf8
    if ($set.ExitCode -ne 0) {
        throw "tailscale serve skončil kódem $($set.ExitCode): $("$($set.Err)".Trim()) — zapni v admin konzoli tailnetu MagicDNS a HTTPS Certificates, pak skript znovu."
    }
    Write-Step "ZMĚNA: tailscale serve $origin → $Target"
}

# Kontrola Origin u WebSocketu (#542): adresa UI musí být v GEXLENS_ALLOWED_ORIGINS
if (Test-OriginListed (Get-OpsAlertSetting 'GEXLENS_ALLOWED_ORIGINS') $origin) {
    Write-Step "GEXLENS_ALLOWED_ORIGINS adresu UI obsahuje."
} else {
    Write-Warning ("GEXLENS_ALLOWED_ORIGINS v .env adresu UI neobsahuje: doplň $origin (více adres oddělit čárkou), " +
        'pak v pauze Globexu docker compose up -d --no-deps api. Bez toho UI z mobilu nedostane živá data (WebSocket 1008).')
}
Write-Step "UI PC v tailnetu: $origin"
