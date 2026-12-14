# Služba Gateway na Linux serveru (#1850, #1976, ADR-0063 body 2, 8 a 11): IB Gateway běží jen
# na aktivním stroji se zapnutým přepínačem „IBKR na serveru“ a přihlašuje se s nejvýš 3 pushi
# IB Key za kolo.
#   - role prohlížení nebo ibkr_on_server = false → `docker compose stop ib-gateway`;
#   - role aktivní a přepínač zapnutý (výchozí) → Gateway běží. Každý start Gateway je jeden
#     push IB Key (IBC se sám znovu nepřihlašuje, kontejner má restart "no", #1976): bez loginu
#     další start až po zavření dialogu 2FA a nejdřív 15 min po předchozím, bez řádku o zavření
#     po 25 min (#1995); po 3. pushi Gateway stojí ve stavu „čeká na přihlášení“ a server jede
#     přes tasty;
#   - požadavek přihlášení z UI (data/local/requests/ibkr_login.json, POST /instance/requests,
#     #1992) začne nové kolo s plným loginem jako -Login; průběh a výsledek služba zapíše přes
#     PUT /instance/requests/ibkr_login (requests/ je pro gex jen ke čtení, #1850);
#   - živost (#1992, nález #1985): u přihlášené Gateway služba v každém kroku zkusí úvod
#     připojení přes API; bez odpovědi stav „neodpovídá“ (unresponsive), po 10 min při
#     otevřeném trhu restart (= push 1/3) a Telegram, při zavřeném trhu restart po otevření;
#   - přihlášená běžící Gateway se jinak restartuje jen nedělním loginem 22:30 Europe/Prague,
#     ručně (-Login) nebo požadavkem, nikdy kvůli zápisu role nebo nastavení;
#   - výsledek do data/local/gateway_state.json (API ho přeposílá v GET /instance, UI F21);
#   - „čeká na přihlášení“ při otevřeném trhu jednou na Telegram (téma ibkr_connection), při
#     zavřeném trhu jen do logu a na Telegram po otevření.
# Rozhodnutí kroku je čistá funkce Resolve-GatewayStep (scripts/lib/DockerHost.ps1).
#
# Spouští ho systemd: gexlens-gateway.path při každém zápisu data/local/instance.json,
# instance_settings.json nebo requests/ibkr_login.json, gexlens-gateway.timer každých 5 min
# (Rozhodnuto 12. 12. v #1094, 2 A) a gexlens-gateway.service po startu systému (po rebootu se
# stav Gateway řídí souborem). Instaluje a zapíná scripts/server/bootstrap.sh.
# Log: journalctl -u gexlens-gateway
#
# Roli a přepínač čte jediný parser (`python -m gexlens_engine.instance gateway`) z .venv
# repa (Rozhodnuto 10. 12. v #1094, 2 A); tvar gateway_state.json drží týž modul
# (`gateway-state`). Poškozený soubor stavu stroje = Gateway se nemění, stav „error“
# s důvodem a exit 1 (jednotka failed). Kontejnery docker socket nemají (#542).
#
# Ručně (jako gex na serveru):  pwsh -NoProfile -File scripts/gateway-control.ps1 [-Login] [-WhatIf]
#   -Login   nové kolo loginu i u přihlášené Gateway (push IB Key 1/3): nasazení změny
#            kontejneru Gateway, přihlášení ze stavu „čeká na přihlášení“
#   -WhatIf  vypíše, co by udělal, a nic nemění (ani gateway_state.json, ani Telegram).
[CmdletBinding(SupportsShouldProcess)]
param(
    [switch]$Login,
    # Kolikrát nejvýš dorovnat stav, když se role nebo přepínač změní během zásahu
    # (systemd druhé spuštění téže jednotky během běhu sloučí)
    [int]$MaxRounds = 5
)
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'lib/GlobexClock.ps1')
. (Join-Path $PSScriptRoot 'lib/DockerHost.ps1')
. (Join-Path $PSScriptRoot 'lib/OpsAlert.ps1')

$repo = Get-RepoRoot
$dataDir = Join-Path $repo 'data'
# Absolutní cesty: Set-Location nemění pracovní adresář spouštěných procesů (Invoke-Native)
$compose = @('compose', '-f', (Join-Path $repo 'compose.yml'), '-f', (Join-Path $repo 'compose.server.yml'))
$requestFile = Join-Path $dataDir 'local/requests/ibkr_login.json'
# API na hostiteli (compose.yml: 127.0.0.1:8010)
$apiBase = 'http://127.0.0.1:8010'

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

function Format-Utc($Value) {
    $utc = ConvertTo-UtcDateTime $Value
    if ($null -eq $utc) { return $null }
    $utc.ToString("yyyy-MM-dd'T'HH:mm:ss'Z'", [Globalization.CultureInfo]::InvariantCulture)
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

# Log IBC od posledního startu ($null = Docker neodpověděl). Jen pro Test-IbcLoginCompleted
# a Test-IbcTwoFactorClosed: titulky oken nesou číslo účtu, nic z logu se nevypisuje.
function Get-GatewayLog($SinceUtc) {
    $result = Invoke-Docker ($compose + @('logs', '--no-log-prefix', '--since', (Format-Utc $SinceUtc), 'ib-gateway')) 60
    if ($result.ExitCode -ne 0) {
        Write-Step "CHYBA: docker compose logs (kód $($result.ExitCode)): $(Get-LastLine $result.Err)"
        return $null
    }
    "$($result.Out)`n$($result.Err)"
}

# IP kontejneru ib-gateway v síti Compose pro sondu API (#1992): port 4003 (socat → 4001) se na
# hostitele nepublikuje. $null = Docker neodpověděl nebo kontejner IP nemá (sonda neproběhne).
function Get-GatewayAddress {
    $ps = Invoke-Docker ($compose + @('ps', '-q', 'ib-gateway')) 60
    $id = "$("$($ps.Out)" -split "`r?`n" | Where-Object { $_.Trim() } | Select-Object -First 1)".Trim()
    if ($ps.ExitCode -ne 0 -or -not $id) {
        Write-Step "VAROVÁNÍ: id kontejneru ib-gateway nejde zjistit (kód $($ps.ExitCode)) — živost se v tomto kroku neměří."
        return $null
    }
    $inspect = Invoke-Docker @('inspect', '-f', '{{range .NetworkSettings.Networks}}{{.IPAddress}} {{end}}', $id) 60
    $address = "$($inspect.Out)".Trim() -split '\s+' | Where-Object { $_ } | Select-Object -First 1
    if ($inspect.ExitCode -ne 0 -or -not $address) {
        Write-Step "VAROVÁNÍ: IP kontejneru ib-gateway nejde zjistit (kód $($inspect.ExitCode)) — živost se v tomto kroku neměří."
        return $null
    }
    $address
}

# Požadavek přihlášení z UI (#1992); $null = žádný. Poškozený soubor = žádný požadavek s varováním
# (API ho dalším požadavkem přepíše).
function Read-LoginRequest {
    if (-not (Test-Path -LiteralPath $requestFile)) { return $null }
    try { Get-Content -LiteralPath $requestFile -Raw -Encoding utf8 | ConvertFrom-Json }
    catch { Write-Step "VAROVÁNÍ: požadavek $requestFile nejde přečíst: $($_.Exception.Message)"; $null }
}

# Průběh nebo výsledek požadavku přes API (#1992), jen když se liší od zapsaného. Token z .env
# jménem GEXLENS_API_TOKEN, hodnota se nikdy nevypisuje. Selhání jen varuje: další krok výsledek
# spočítá znovu (stav kola je uložený před startem Gateway, druhé kolo nezačne).
function Send-LoginRequestResult($Request, [string]$State, [string]$Detail) {
    $text = if ($Detail.Length -gt 500) { $Detail.Substring(0, 500) } else { $Detail }
    if ("$($Request.state)" -eq $State -and "$($Request.detail)" -eq $text) { return }
    if ($WhatIfPreference) { Write-Step "WhatIf: požadavek ibkr_login → $State ($text)"; return }
    $token = Get-OpsAlertSetting 'GEXLENS_API_TOKEN'
    if (-not $token) {
        Write-Step 'VAROVÁNÍ: GEXLENS_API_TOKEN není v prostředí ani v .env — stav požadavku ibkr_login se nezapíše.'
        return
    }
    $body = @{ id = "$($Request.id)"; state = $State; detail = $text } | ConvertTo-Json -Compress
    try {
        Invoke-RestMethod -Method Put -Uri "$apiBase/instance/requests/ibkr_login" -TimeoutSec 10 `
            -Headers @{ 'X-GEXLens-Token' = $token } -ContentType 'application/json; charset=utf-8' `
            -Body ([Text.Encoding]::UTF8.GetBytes($body)) | Out-Null
        Write-Step "Požadavek ibkr_login $($Request.id): $State ($text)"
    } catch {
        Write-Step "VAROVÁNÍ: stav požadavku ibkr_login nejde zapsat přes API: $($_.Exception.Message)"
    }
}

# Zápis gateway_state.json ($Step z Resolve-GatewayStep nebo stejný tvar)
function Save-GatewayState($Step) {
    if ($WhatIfPreference) { return $true }
    $arguments = @('gateway-state', $Step.State, $Step.Reason, '--pushes', [string][int]$Step.Pushes)
    if ($Step.Detail) { $arguments += @('--detail', $Step.Detail) }
    if ($Step.PushAt) { $arguments += @('--push-at', (Format-Utc $Step.PushAt)) }
    if ($Step.Alerted) { $arguments += '--alerted' }
    if ($Step.LivenessAt) { $arguments += @('--liveness-at', (Format-Utc $Step.LivenessAt)) }
    $result = Invoke-Instance $arguments
    if ($result.ExitCode -ne 0) {
        Write-Step "CHYBA: gateway_state.json nejde zapsat (kód $($result.ExitCode)): $(Get-LastLine $result.Err)"
        return $false
    }
    if ("$($result.Out)".Trim() -eq 'changed') {
        Write-Step "gateway_state.json: $($Step.State) ($($Step.Reason))$(if ($Step.Detail) { " — $($Step.Detail)" })"
    }
    $true
}

# Chyba: Gateway zůstává, jak je; stav se zapíše, jen když je stav kontejneru známý. Počítadlo
# kola loginu zůstává ($Round = krok, který chybou skončil, jinak uložený stav): start, který
# Docker ohlásil jako chybu, mohl push poslat, takže se do limitu počítá (Test-GatewayInRound).
function Exit-GatewayError([string]$Why, $Round) {
    Write-Step "CHYBA: $Why — Gateway se nemění."
    $container = Get-GatewayContainer
    if ($null -ne $container) {
        $state = if (Test-GatewayUp $container) { 'running' } else { 'stopped' }
        if ($Round) {
            $was = $Round.Reason; $pushes = [int]$Round.Pushes; $pushAt = $Round.PushAt; $alerted = $Round.Alerted
            $liveAt = $Round.LivenessAt
        } elseif ($saved) {
            $was = "$($saved.reason)"; $pushes = [int]$saved.pushes; $pushAt = $saved.push_at; $alerted = $saved.alerted
            $liveAt = $saved.liveness_at
        } else { $was = ''; $pushes = 0; $pushAt = $null; $alerted = $false; $liveAt = $null }
        if ($was -notin 'login', 'awaiting_login', 'error') { $pushes = 0 }
        # Odeslané upozornění „čeká na přihlášení“ zůstává: chyba ho nesmí poslat znovu; čas
        # restartu kvůli živosti taky (5 A: chyba nesmí povolit další restart)
        [void](Save-GatewayState ([pscustomobject]@{
                    State = $state; Reason = 'error'; Detail = $Why; Pushes = $pushes; PushAt = $pushAt
                    Alerted = [bool]$alerted; LivenessAt = $liveAt
                }))
    }
    # Otevřený požadavek z UI končí chybou s důvodem; nový požadavek začne nové kolo (#1992)
    if (Test-LoginRequestOpen $request) { Send-LoginRequestResult $request 'failed' "chyba služby Gateway: $Why" }
    exit 1
}

$previous = $null
$saved = $null
$request = $null
$manual = [bool]$Login
for ($round = 1; $round -le $MaxRounds; $round++) {
    $request = Read-LoginRequest
    $read = Invoke-Instance @('gateway')
    if ($read.ExitCode -ne 0) { Exit-GatewayError "stav stroje nejde přečíst: $(Get-LastLine $read.Err)" $null }
    $target = "$($read.Out)" | ConvertFrom-Json
    $key = "$($target.state)/$($target.reason)/$(if (Test-LoginRequestOpen $request) { $request.id })"
    # Po zásahu se cíl a požadavek čtou znovu: změna během zásahu (role, přepínač, nový požadavek,
    # jehož spuštění systemd sloučil s běžící službou) = další kolo, beze změny = hotovo
    if ($key -eq $previous) { exit 0 }
    $saved = $target.saved
    if ($target.saved_error) {
        Write-Step "VAROVÁNÍ: $($target.saved_error) — krok bez uloženého stavu, soubor se přepíše."
    }

    $container = Get-GatewayContainer
    if ($null -eq $container) { Exit-GatewayError 'stav kontejneru ib-gateway nejde zjistit' $null }
    $now = [DateTime]::UtcNow
    # Požadavek z UI začne nové kolo s plným loginem jako -Login (#1992, Rozhodnuto 14. 12., 4 A)
    $due = $target.state -eq 'running' -and (Test-LoginRequestDue $request $saved)
    $loginSeen = $false
    $twoFactorClosed = $false
    if ($target.state -eq 'running' -and (Test-GatewayInRound $saved) -and $saved.push_at) {
        $log = Get-GatewayLog $saved.push_at
        if ($null -eq $log) { Exit-GatewayError 'log ib-gateway nejde přečíst' $null }
        $loginSeen = Test-IbcLoginCompleted $log
        $twoFactorClosed = Test-IbcTwoFactorClosed $log
    }
    $weekly = Test-WeeklyLoginDue -UtcNow $now -PushAt $(if ($saved) { $saved.push_at })
    # Živost (#1992): běžící Gateway mimo kolo loginu a mimo „čeká na přihlášení“ (i po chybě
    # nebo bez uloženého stavu, ať se měření neztratí); nové kolo sondu nepotřebuje
    $probe = ''
    $marketClosed = $false
    if ($target.state -eq 'running' -and (Test-GatewayUp $container) -and -not (Test-GatewayInRound $saved) -and
        "$(if ($saved) { $saved.reason })" -ne 'awaiting_login' -and -not ($manual -or $due -or $weekly)) {
        $address = Get-GatewayAddress
        if ($address) { $probe = Test-GatewayApi -HostName $address }
        if ($probe -and $probe -ne 'ok') { $marketClosed = Test-MarketClosed -UtcNow $now }
        # Čas kroku až po sondě (do 10 s): push_at je čas startu Gateway a požadavek, který přišel
        # během sondy, splní kolo tohoto kroku (jinak by další kolo poslalo druhý push)
        $now = [DateTime]::UtcNow
    }
    $step = Resolve-GatewayStep -Target $target.state -TargetReason $target.reason -Container $container `
        -Saved $saved -LoginSeen $loginSeen -TwoFactorClosed $twoFactorClosed -WeeklyDue $weekly `
        -Login:($manual -or $due) -Probe $probe -MarketClosed $marketClosed -UtcNow $now
    $shown = if ($container) { $container } else { 'kontejner není' }
    $was = if ($saved) { "$($saved.state)/$($saved.reason)$(if ([int]$saved.pushes) { " $($saved.pushes)×" })" } else { 'nic' }
    Write-Step ("Role $($target.role), IBKR na serveru $($target.ibkr_on_server) → Gateway $($target.state) ($($target.reason)); " +
        "uloženo: $was; kontejner: $shown$(if ($probe) { "; API: $probe" })$(if ($loginSeen) { '; login hotový' })" +
        "$(if ($twoFactorClosed) { '; dialog 2FA zavřený' })$(if ($weekly) { '; nedělní login' })" +
        "$(if ($due) { "; požadavek ibkr_login $($request.id)" }); " +
        "akce: $($step.Action) → $($step.State)/$($step.Reason)$(if ($step.Detail) { " ($($step.Detail))" })")
    if ($step.Reason -eq 'unresponsive' -and $marketClosed -and -not $step.RestartFailed) {
        Write-Step 'Trh zavřený: Gateway neodpovídá, restart až v prvním kroku po otevření trhu (Rozhodnuto 14. 12., 2 C).'
    }

    if ($step.Action -ne 'none') {
        if (-not $PSCmdlet.ShouldProcess('ib-gateway', "$($step.Action)$(if ($step.Cold) { ' (plný login)' })")) { exit 0 }
        # Stav kola napřed (nález ověřovatele #1976): když zápis selže, Gateway se nespustí —
        # jinak by každý krok časovače poslal znovu push 1/3 a limit by neplatil
        if ($false -eq (Save-GatewayState $step)) { exit 1 }
        # Restart kvůli živosti jen při otevřeném trhu (Resolve-GatewayStep), role aktivní plyne
        # z cíle running: Telegram vysvětlí push, který vzápětí přijde na telefon
        if ($step.Liveness -and $PSCmdlet.ShouldProcess('Telegram', 'upozornění „Gateway neodpovídá“')) {
            $since = ConvertTo-UtcDateTime $saved.changed_at
            $minutes = if ($since) { " $([int][Math]::Floor(($now - $since).TotalMinutes)) min" } else { '' }
            Send-OpsAlert ("IBKR na serveru: API IB Gateway neodpovídá$minutes, kontejner přitom běží (zaseklá JVM, #1985). " +
                'Služba Gateway ji restartuje: může přijít push IB Key 1/3, bez potvrzení platí limit 3 pushů.') `
                -Topic 'ibkr_connection'
        }
        # restart = stop + up: nová JVM, nový login (push), a `up` po změně compose.server.yml
        # kontejner vytvoří znovu; stop má od compose 10 s, up případně i init svazku.
        # Plný login (nedělní, -Login): před `up` smazat token denního restartu ve svazku,
        # jinak IBC naběhne bez plného přihlášení (ibcstart.sh find_auto_restart)
        $commands = [Collections.Generic.List[object]]::new()
        if ($step.Action -in 'stop', 'restart') { $commands.Add(@('stop', 'ib-gateway')) }
        if ($step.Cold -and $step.Action -in 'start', 'restart') {
            $commands.Add(@('run', '--rm', '-T', '--no-deps', '--entrypoint', 'find', 'ib-gateway-init',
                    '/home/ibgateway/tws_settings', '-type', 'f', '-name', 'autorestart', '-print', '-delete'))
        }
        if ($step.Action -in 'start', 'restart') { $commands.Add(@('up', '-d', 'ib-gateway')) }
        foreach ($verb in $commands) {
            $result = Invoke-Docker ($compose + $verb) $(if ($verb[0] -in 'up', 'run') { 300 } else { 90 })
            if ($result.ExitCode -ne 0) {
                Exit-GatewayError "docker compose $($verb[0..1] -join ' ') skončil kódem $($result.ExitCode): $(Get-LastLine $result.Err)" $step
            }
            if ($verb[0] -eq 'run') {
                # Cesty nese adresář podle uživatele IBKR — vypisuje se jen počet
                $deleted = @("$($result.Out)" -split "`r?`n" | Where-Object { $_.Trim() }).Count
                Write-Step "Plný login: smazáno souborů autorestart: $deleted"
            }
        }
        $container = Get-GatewayContainer
        if ($null -eq $container) { Exit-GatewayError 'stav kontejneru ib-gateway po zásahu nejde zjistit' $step }
        if ((Test-GatewayUp $container) -ne ($step.State -eq 'running')) {
            Exit-GatewayError "po akci $($step.Action) je kontejner '$container', čeká se $($step.State)" $step
        }
        # Start = čas po `up` (#1992): log od něj nese jen řádky nové JVM (zastavená stará JVM
        # může zalogovat zavření svého dialogu 2FA, #1995) a požadavek, který přišel během
        # zastavení a startu, toto kolo splní (jinak by další kolo poslalo druhý push)
        if ($step.Action -in 'start', 'restart') { $step.PushAt = [DateTime]::UtcNow }
        Write-Step "Gateway $($step.State): kontejner $container"
    }

    if ($step.Reason -eq 'awaiting_login' -and -not $step.Alerted) {
        if (Test-GatewayAlertDue $step.Reason $step.Alerted (Test-MarketClosed -UtcNow $now)) {
            if ($PSCmdlet.ShouldProcess('Telegram', 'upozornění „čeká na přihlášení“')) {
                Send-OpsAlert ("IBKR na serveru čeká na přihlášení: $($step.Pushes) pushe IB Key bez potvrzení, " +
                    'Gateway stojí a server jede přes tasty. Nový login: nedělní 22:30, požadavek ibkr_login ' +
                    '(POST /api/instance/requests), ručně ' +
                    "``sudo -u gex pwsh -NoProfile -File $repo/scripts/gateway-control.ps1 -Login`` na serveru, " +
                    'nebo přepínač IBKR na serveru vypnout a zapnout.') `
                    -Topic 'ibkr_connection'
                $step.Alerted = $true
            }
        } else {
            Write-Step 'Trh zavřený: „čeká na přihlášení“ jen v logu; na Telegram půjde po otevření trhu.'
        }
    }
    # 5 A: API neodpovídá ani po restartu kvůli živosti — další restart nebude, jedno upozornění,
    # při zavřeném trhu až po otevření (AGENTS.md); $marketClosed je spočtený, sonda selhala
    if ($step.RestartFailed -and -not $step.Alerted) {
        if ($marketClosed) {
            Write-Step 'Trh zavřený: „restart nepomohl“ jen v logu; na Telegram půjde po otevření trhu.'
        } elseif ($PSCmdlet.ShouldProcess('Telegram', 'upozornění „restart nepomohl“')) {
            Send-OpsAlert ('IBKR na serveru: API IB Gateway neodpovídá ani po restartu kvůli živosti ' +
                "(restart $(Format-Utc $step.LivenessAt)), další restart služba nezkusí a server jede přes tasty. " +
                'Nový login: požadavek ibkr_login (POST /api/instance/requests), ručně ' +
                "``sudo -u gex pwsh -NoProfile -File $repo/scripts/gateway-control.ps1 -Login`` na serveru.") `
                -Topic 'ibkr_connection'
            $step.Alerted = $true
        }
    } elseif ($step.RestartFailed) {
        Write-Step 'API Gateway neodpovídá ani po restartu kvůli živosti; další restart nebude (Rozhodnuto 14. 12., 5 A).'
    }
    if ($false -eq (Save-GatewayState $step)) { exit 1 }
    $result = Resolve-LoginRequestResult $request $step $target.reason
    if ($result) { Send-LoginRequestResult $request $result.State $result.Detail }
    $previous = $key
    $manual = $false
}
Write-Step "VAROVÁNÍ: role nebo přepínač se měnily i po $MaxRounds kolech — další zápis službu spustí znovu."
exit 1
