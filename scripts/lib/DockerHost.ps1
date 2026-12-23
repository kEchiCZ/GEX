# Docker a WSL na hostiteli — sdílené funkce provozních skriptů, které Docker
# zastavují, restartují nebo aktualizují (kompaktace VHDX #1127, aktualizace WSL
# a Docker Desktop v pauze a hlídač Dockeru #1552), a brány úloh hostitele: zavřený
# trh (Test-MarketClosed) a role stroje (Get-MachineRole, Resolve-RoleAction, #1857),
# služba Gateway serveru (Resolve-GatewayStep, #1850, #1976). Jedna definice místo kopií.
#
# Použití:  . (Join-Path $PSScriptRoot 'lib\GlobexClock.ps1')
#           . (Join-Path $PSScriptRoot 'lib\DockerHost.ps1')

function Write-Step($text) { Write-Host "[$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')] $text" }

# Logy úloh Task Scheduleru MIMO repo: repo leží v D:\Documents, které chrání
# Defender „Řízený přístup ke složkám" — pwsh tam zápis tiše nedostane
# („Could not find file", lessons-learned 2026-09-10). %LOCALAPPDATA% chráněné není.
function Get-OpsLogDir {
    $dir = Join-Path $env:LOCALAPPDATA 'GEXLens\logs'
    New-Item -ItemType Directory -Force $dir | Out-Null
    $dir
}

# Nativní příkaz s časovým limitem (#1279): při napůl živém daemonu `docker info`
# visí (lessons-learned: docker CLI při pádu lže/visí) a termín čekání by se
# nikdy nezkontroloval — úlohu by ve 60. minutě zabil Task Scheduler bez
# upozornění. Vypršení = příkaz nereaguje (ExitCode -1).
# -Utf8: výstup se čte jako UTF-8 (Python s `-X utf8`), jinak kódovou stránkou konzole.
function Invoke-Native([string]$FilePath, [string[]]$ArgumentList, [int]$TimeoutSec = 20, [switch]$Utf8) {
    $psi = [System.Diagnostics.ProcessStartInfo]::new($FilePath)
    foreach ($arg in $ArgumentList) { $psi.ArgumentList.Add($arg) }
    $psi.RedirectStandardOutput = $true
    $psi.RedirectStandardError = $true
    if ($Utf8) {
        $psi.StandardOutputEncoding = [Text.UTF8Encoding]::new($false)
        $psi.StandardErrorEncoding = [Text.UTF8Encoding]::new($false)
    }
    $psi.UseShellExecute = $false
    try { $proc = [System.Diagnostics.Process]::Start($psi) }
    catch { return [pscustomobject]@{ ExitCode = -1; Out = ''; Err = $_.Exception.Message } }
    $out = $proc.StandardOutput.ReadToEndAsync()
    $err = $proc.StandardError.ReadToEndAsync()
    if (-not $proc.WaitForExit($TimeoutSec * 1000)) {
        try { $proc.Kill($true) } catch { }
        return [pscustomobject]@{ ExitCode = -1; Out = ''; Err = "$FilePath $($ArgumentList[0]): bez odpovědi do $TimeoutSec s" }
    }
    [pscustomobject]@{ ExitCode = $proc.ExitCode; Out = $out.Result; Err = $err.Result }
}
function Invoke-Docker([string[]]$DockerArgs, [int]$TimeoutSec = 20) { Invoke-Native 'docker' $DockerArgs $TimeoutSec }

function Test-DockerReady { (Invoke-Docker @('info', '--format', '{{.ServerVersion}}') 20).ExitCode -eq 0 }
# Odpovídá engine Dockeru? `docker info` při zastaveném enginu skončí kódem 0 (12. 11. 2026),
# `docker ps` vrátí chybu daemonu (#1813)
function Test-DockerPs { (Invoke-Docker @('ps', '-q') 20).ExitCode -eq 0 }

# ID image, ze kterého BĚŽÍ kontejner (#1939). Co běží a na co se vrací, se bere
# odsud, nikdy z lokálního tagu: `latest` je jen ukazatel a po nasazení s pinem
# (`GEXLENS_ENGINE_TAG=sha-…`) ukazuje na jinou revizi, než běží. 3. 12. 2026 běžel
# engine `feee11a` a `latest` ukazoval na `c0b7c32`, takže návrat by vrátil starší
# engine. `docker` se volá přímo (ne přes Invoke-Native), aby ho test mohl nahradit.
function Get-RunningImage([Parameter(Mandatory)][string]$Container) {
    $id = docker inspect -f '{{.Image}}' $Container 2>$null
    if ($LASTEXITCODE -ne 0 -or -not "$id".Trim()) {
        throw "Kontejner $Container neexistuje — není z čeho vzít zálohu pro návrat (#1939)."
    }
    return "$id".Trim()
}

# Běžící služby produkčního projektu (bez one-off kontejnerů typu gex-greeks-probe
# a bez crash loopu — status=running); prázdné i při nereagujícím daemonu
function Get-GexRunning {
    $result = Invoke-Docker @('ps', '--filter', 'label=com.docker.compose.project=gex',
        '--filter', 'label=com.docker.compose.oneoff=False', '--filter', 'status=running', '--format', '{{.Names}}')
    if ($result.ExitCode -ne 0) { return }  # nic = daemon nereaguje; @($null) by mělo Count 1
    @($result.Out -split "`r?`n" | Where-Object { $_ } | Sort-Object)
}

# Všechny kontejnery služeb projektu včetně zastavených — po pádu daemonu nejde
# zjistit, co běželo předtím; `unless-stopped` je po startu daemonu spustí samy
# kromě ručně zastavených
function Get-GexServices {
    $result = Invoke-Docker @('ps', '-a', '--filter', 'label=com.docker.compose.project=gex',
        '--filter', 'label=com.docker.compose.oneoff=False', '--format', '{{.Names}}')
    if ($result.ExitCode -ne 0) { return }
    @($result.Out -split "`r?`n" | Where-Object { $_ } | Sort-Object)
}

# Po startu daemonu: kontejnery s restart: unless-stopped naběhnou samy; co
# z očekávaných chybí, spustí `docker start` (ne `compose up`: up by kontejner
# mohl recreatovat na novější image z GHCR, než ho nasadí deploy). Postgres
# první. Vrací kontejnery, které ani pak neběží (prázdné = vše běží).
function Restore-GexRunning([string[]]$Expected) {
    Start-Sleep -Seconds 20
    $running = @(Get-GexRunning)
    $missing = @($Expected | Where-Object { $_ -notin $running })
    if ($missing.Count -eq 0) { return @() }
    $order = @($missing | Sort-Object { $_ -notlike '*postgres*' }, { $_ })
    Write-Warning "Neběží $($order -join ', ') — zkouším docker start."
    $result = Invoke-Docker (@('start') + $order) 120
    if ($result.ExitCode -ne 0) { Write-Warning "docker start skončil kódem $($result.ExitCode): $($result.Err.Trim())" }
    Start-Sleep -Seconds 20
    $running = @(Get-GexRunning)
    @($Expected | Where-Object { $_ -notin $running })
}

function Wait-DockerReady([int]$Minutes) {
    $deadline = (Get-Date).AddMinutes($Minutes)
    while ((Get-Date) -lt $deadline) {
        Start-Sleep -Seconds 10
        if (Test-DockerReady) { return $true }
    }
    return $false
}

# Souběžné provozní úlohy, které Docker zastavují nebo potřebují (#1277):
# deploy recreatuje engine, walk-forward a záloha PG čtou Postgres. Vlastní
# proces se nepočítá. Elevované úlohy (kompaktace, aktualizace) tudy NEJDOU
# vidět: neelevovaný proces jejich příkazový řádek nepřečte (Win32_Process
# vrátí prázdný, ověřeno 13. 10. 2026) — ty drží zámek údržby níže.
function Get-BusyJobs([string]$Pattern) {
    @(Get-CimInstance Win32_Process -Filter "Name='pwsh.exe' OR Name='powershell.exe'" -ErrorAction SilentlyContinue |
        ForEach-Object { if ($_.ProcessId -ne $PID -and $_.CommandLine -match $Pattern) { $matches[0] } } |
        Sort-Object -Unique)
}

# Noční záloha PG (#1566): přeskočený běh se hlásí, až je poslední dump starší než
# $MaxAgeHours (druhá noc za sebou); $null = žádný dump, hlásit hned
function Test-PgBackupStale($LastWriteTime, [double]$MaxAgeHours, [datetime]$Now = (Get-Date)) {
    $null -eq $LastWriteTime -or ($Now - [datetime]$LastWriteTime).TotalHours -gt $MaxAgeHours
}

# Zámek údržby Dockeru (#1552): kompaktace VHDX a aktualizace WSL / Docker
# Desktopu se nesmí potkat (diskpart drží datový VHDX, instalátor restartuje VM)
# a hlídač je musí poznat i jako neelevovaný proces. Soubor nese jméno úlohy
# a PID; bere se až po čekání na ostatní úlohy (dvě čekající úlohy se tak
# navzájem neblokují) a jen jednou (CreateNew). Zámek mrtvého procesu (úlohu
# zabil Task Scheduler) nebo starší než MaxHours se při čtení smaže.
function Get-MaintenanceLockPath { Join-Path (Split-Path -Parent (Get-OpsLogDir)) 'docker-maintenance.lock' }

# Jméno úlohy, která zámek drží; $null = volno
function Get-MaintenanceLockHolder([double]$MaxHours = 3) {
    $path = Get-MaintenanceLockPath
    if (-not (Test-Path $path)) { return $null }
    try { $lock = Get-Content $path -Raw | ConvertFrom-Json } catch { $lock = $null }
    $alive = $lock -and $lock.pid -and (Get-Process -Id ([int]$lock.pid) -ErrorAction SilentlyContinue) -and
        ((Get-Date) - [datetime]$lock.since).TotalHours -lt $MaxHours
    if ($alive) { return [string]$lock.name }
    $who = if ($lock) { "$($lock.name), PID $($lock.pid), od $($lock.since)" } else { 'nečitelný' }
    Write-Step "Zámek údržby bez živého držitele ($who) — odstraňuji."
    Remove-Item $path -Force -ErrorAction SilentlyContinue
    $null
}

# $true = zámek získán; $false = drží ho jiná úloha
function Enter-MaintenanceLock([string]$Name) {
    $path = Get-MaintenanceLockPath
    [void](Get-MaintenanceLockHolder)  # uklidí zámek mrtvého držitele
    try { $stream = [IO.File]::Open($path, [IO.FileMode]::CreateNew, [IO.FileAccess]::Write, [IO.FileShare]::Read) }
    catch [IO.IOException] { if (Test-Path $path) { return $false } else { throw } }
    try {
        $json = @{ name = $Name; pid = $PID; since = (Get-Date).ToString('s') } | ConvertTo-Json -Compress
        $bytes = [Text.Encoding]::UTF8.GetBytes($json)
        $stream.Write($bytes, 0, $bytes.Length)
    } finally { $stream.Dispose() }
    $true
}

function Exit-MaintenanceLock {
    $path = Get-MaintenanceLockPath
    try { $lock = Get-Content $path -Raw -ErrorAction Stop | ConvertFrom-Json } catch { return }
    if ([int]$lock.pid -eq $PID) { Remove-Item $path -Force -ErrorAction SilentlyContinue }
}

# Čeká, až neběží úlohy z $Pattern ani jiná údržba, a vezme zámek; $false = po
# $Minutes pořád obsazeno (úloha to zkusí příště). Volající zámek uvolní ve finally.
function Wait-MaintenanceSlot([string]$Name, [string]$Pattern, [int]$Minutes) {
    $deadline = (Get-Date).AddMinutes($Minutes)
    while ($true) {
        $busy = @(Get-BusyJobs $Pattern) + @(Get-MaintenanceLockHolder | Where-Object { $_ })
        if ($busy.Count -eq 0 -and (Enter-MaintenanceLock $Name)) { return $true }
        if ((Get-Date) -gt $deadline) { Write-Step "Pořád běží $($busy -join ', ') ani po $Minutes min."; return $false }
        Write-Step "Běží $($busy -join ', ') — čekám..."
        Start-Sleep -Seconds 15
    }
}

# Je trh zavřený? Zdroj pravdy je compute/marketclock.is_market_closed (AGENTS.md):
# zná svátky CME — Velký pátek, Vánoce, Nový rok, polední zastavení o US svátku —
# které Get-GlobexClock nezná. Volá se přes Python z .venv repa; když chybí nebo
# selže, náhradou Get-GlobexClock (svátek pak vyjde jako otevřený trh) s varováním.
function Test-MarketClosed([DateTime]$UtcNow = [DateTime]::UtcNow) {
    $repo = Get-RepoRoot
    $python = Get-RepoPython
    $iso = [DateTime]::SpecifyKind($UtcNow, 'Utc').ToString("yyyy-MM-dd'T'HH:mm:ss'+00:00'")
    if ($python) {
        $code = 'import datetime as dt, sys; from gexlens_engine.compute.marketclock import is_market_closed; ' +
            'print(int(is_market_closed(dt.datetime.fromisoformat(sys.argv[1]))))'
        $result = Invoke-Native $python @('-c', $code, $iso) 60
        $out = "$($result.Out)".Trim()
        if ($result.ExitCode -eq 0 -and $out -in '0', '1') { return $out -eq '1' }
        Write-Warning "is_market_closed přes $python selhal ($($result.ExitCode)): $("$($result.Err)".Trim()) — náhradou Get-GlobexClock bez svátků."
    } else {
        Write-Warning "Python v .venv repa ($repo) nenalezen — náhradou Get-GlobexClock bez svátků."
    }
    (Get-GlobexClock -UtcNow $UtcNow).Closed
}

function Get-RepoRoot { Split-Path -Parent (Split-Path -Parent $PSScriptRoot) }

# Python z .venv repa (`uv sync --all-packages`, ADMIN-MANUAL kap. 13.6): rozvrh trhu
# i role stroje mají logiku jen v Pythonu, skripty ji nekopírují; $null = .venv chybí
function Get-RepoPython {
    @('.venv\Scripts\python.exe', '.venv/bin/python') | ForEach-Object { Join-Path (Get-RepoRoot) $_ } |
        Where-Object { Test-Path $_ } | Select-Object -First 1
}

# Role stroje (#1857, ADR-0063 bod 2): `active` | `viewer` z data/local/instance.json.
# Parser je jediný, `python -m gexlens_engine.instance role` (#1847); bez souboru vrací
# active. Python z .venv repa, ne `docker exec` do enginu (Rozhodnuto 3. 12., 1 A): hlídač
# roli potřebuje, právě když Docker neodpovídá, a engine s poškozeným souborem neběží.
# Vrací @{ Role; Error }: Role $null = roli nejde přečíst a Error nese důvod, nic se nehádá.
function Get-MachineRole {
    param(
        [string]$DataDir = (Join-Path (Get-RepoRoot) 'data'),
        [string]$Python = (Get-RepoPython)
    )
    if (-not $Python) {
        return [pscustomobject]@{ Role = $null; Error = "Python v .venv repa ($(Get-RepoRoot)) nenalezen (uv sync --all-packages)" }
    }
    # -X utf8: chyba parseru má diakritiku a Invoke-Native ji čte jako UTF-8
    $result = Invoke-Native $Python @('-X', 'utf8', '-m', 'gexlens_engine.instance', 'role', '--data-dir', $DataDir) 60 -Utf8
    $out = "$($result.Out)".Trim()
    if ($result.ExitCode -eq 0 -and $out -in 'active', 'viewer') { return [pscustomobject]@{ Role = $out; Error = $null } }
    $why = ("$($result.Err)".Trim() -split "`r?`n" | Where-Object { $_ } | Select-Object -Last 1)
    if (-not $why) { $why = "neočekávaný výstup '$out'" }
    [pscustomobject]@{ Role = $null; Error = "roli stroje nejde přečíst (kód $($result.ExitCode)): $why" }
}

# Co úloha hostitele udělá podle role stroje (#1857, ADR-0063 bod 2) — čistá funkce kvůli
# testům; $Role je Role z Get-MachineRole:
#   run          aktivní, i bez instance.json: úloha jako dřív
#   skip         prohlížení: walk-forward (report v data/reports/ by přepsala synchronizace)
#                a záloha PG (PG je kopie ze synchronizace, hlídka stáří dumpu by hlásila planě)
#   docker-only  prohlížení u hlídače Dockeru: restart a upozornění Noční údržba, bez kontroly
#                spojení enginu s IBKR a bez „sběr dat stojí“ (sběr na stroji neběží)
#   run-alert    roli nejde přečíst: upozornit a jet jako aktivní (Rozhodnuto 3. 12., 2 A) —
#                na aktivním stroji tak nevypadne noční záloha PG, na stroji v prohlížení
#                navíc proběhne nanejvýš zbytečný dump nebo report
function Resolve-RoleAction {
    param(
        [Parameter(Mandatory)][ValidateSet('walkforward', 'backup-postgres', 'docker-watchdog')][string]$Task,
        [AllowNull()][AllowEmptyString()][string]$Role
    )
    switch ($Role) {
        'active' { return 'run' }
        'viewer' { if ($Task -eq 'docker-watchdog') { return 'docker-only' } return 'skip' }
        default { return 'run-alert' }
    }
}

# Běží kontejner IB Gateway? (#1850) Stav z `docker compose ps -a --format '{{.State}}'`:
# running, restarting a paused = Gateway drží (nebo zkouší) relaci IBKR; created, exited,
# dead a '' (kontejner není) = stojí. Čistá funkce kvůli testům.
function Test-GatewayUp([AllowEmptyString()][AllowNull()][string]$Container) {
    "$Container".Trim() -in 'running', 'restarting', 'paused'
}

# Čas jako UTC DateTime: řetězec ISO 8601 se zónou, DateTime z ConvertFrom-Json (Kind Local
# nebo Utc) nebo DateTime bez zóny (Unspecified = UTC, tak ho píšou testy); $null zůstane $null
function ConvertTo-UtcDateTime($Value) {
    if ($null -eq $Value -or "$Value" -eq '') { return $null }
    if ($Value -is [DateTimeOffset]) { return $Value.UtcDateTime }
    if ($Value -is [DateTime]) {
        if ($Value.Kind -eq 'Unspecified') { return [DateTime]::SpecifyKind($Value, 'Utc') }
        return $Value.ToUniversalTime()
    }
    [DateTimeOffset]::Parse("$Value", [Globalization.CultureInfo]::InvariantCulture).UtcDateTime
}

# Nedělní plný login IB Gateway (#1976, Rozhodnuto 10. 12. v #1094, 3 A): v neděli 22:30–23:00
# Europe/Prague a jen jednou — když poslední start Gateway ($PushAt, UTC) byl před dnešními
# 22:30. Okno je krátké schválně: zmeškaný nedělní login (server dole) se nedohání restartem
# přihlášené Gateway při otevřeném trhu; po startu serveru Gateway stejně startuje znovu.
# Globex v neděli otevírá v 0:00 SEČ, v týdnech posunu času už ve 23:00. Čistá funkce kvůli testům.
function Test-WeeklyLoginDue {
    param(
        [Parameter(Mandatory)][DateTime]$UtcNow,
        $PushAt
    )
    $tz = $null
    # Linux zná IANA, Windows bez ICU jen vlastní jména (jako Get-GlobexClock)
    foreach ($id in @('Europe/Prague', 'Central Europe Standard Time')) {
        try { $tz = [TimeZoneInfo]::FindSystemTimeZoneById($id); break } catch { }
    }
    if (-not $tz) { throw 'Časová zóna Europe/Prague není v systému — bez ní nejde určit nedělní login.' }
    $local = [TimeZoneInfo]::ConvertTimeFromUtc((ConvertTo-UtcDateTime $UtcNow), $tz)
    if ($local.DayOfWeek -ne [DayOfWeek]::Sunday) { return $false }
    $start = $local.Date.AddHours(22).AddMinutes(30)
    if ($local -lt $start -or $local -ge $start.AddMinutes(30)) { return $false }
    $last = ConvertTo-UtcDateTime $PushAt
    ($null -eq $last) -or ($last -lt [TimeZoneInfo]::ConvertTimeToUtc($start, $tz))
}

# Dokončila IB Gateway login? (#1976) $LogText = `docker compose logs --since <start>` služby
# ib-gateway. IBC píše `IBC: Login has completed` po potvrzení pushe IB Key i po denním
# restartu bez pushe (autorestart). Řádky s titulky oken nesou číslo účtu, proto se nic
# z logu nikam nekopíruje, jen se hledá tento řádek. Čistá funkce kvůli testům.
function Test-IbcLoginCompleted([AllowEmptyString()][AllowNull()][string]$LogText) {
    "$LogText" -match 'IBC: Login has completed'
}

# Zavřel se dialog 2FA posledního pushe? (#1995) $LogText jako u Test-IbcLoginCompleted. IBC píše
# `IBC: detected dialog entitled: Second Factor Authentication; event=Closed` po vypršení pushe
# i po potvrzení (pak následuje login). Dialog visel 11,6–17,1 min (#1995, 13. 12. ještě 14:52 min
# při zastavení po 3. pushi), takže pevný odstup 15 min nezaručí, že předchozí push vypršel.
# Čistá funkce kvůli testům.
function Test-IbcTwoFactorClosed([AllowEmptyString()][AllowNull()][string]$LogText) {
    "$LogText" -match 'Second Factor Authentication; event=Closed'
}

# Běží kolo loginu? (#1976) Uložený stav `login`, nebo `error` s počítadlem pushů: start, který
# Docker ohlásil jako chybu, mohl push poslat, a chyba nesmí počítadlo vynulovat. Čistá funkce.
function Test-GatewayInRound($Saved) {
    if (-not $Saved) { return $false }
    "$($Saved.reason)" -eq 'login' -or ("$($Saved.reason)" -eq 'error' -and [int]$Saved.pushes -gt 0)
}

# Krok služby Gateway serveru (#1850, #1976; ADR-0063 body 2, 8 a 11) — čistá funkce kvůli
# testům. Každý běh služby (změna role nebo nastavení, start systému, časovač 5 min) je jeden
# krok stavového automatu nad uloženým stavem `gateway_state.json`:
#   $Target, $TargetReason  cíl z `python -m gexlens_engine.instance gateway` (gateway_target)
#   $Container              stav kontejneru (Test-GatewayUp)
#   $Saved                  `saved` z téhož výstupu ($null = služba nic neuložila nebo soubor
#                           nejde přečíst); pole state, reason, pushes, push_at, alerted
#   $LoginSeen              Test-IbcLoginCompleted nad logem od posledního startu (jen v kole)
#   $TwoFactorClosed        Test-IbcTwoFactorClosed nad týmž logem (jen v kole, #1995)
#   $WeeklyDue              Test-WeeklyLoginDue
#   $Login                  nové kolo s plným loginem: ruční `gateway-control.ps1 -Login`
#                           a požadavek `ibkr_login` z UI (Test-LoginRequestDue, #1992)
#   $Probe                  sonda API Test-GatewayApi (#1992): ok | timeout | refused | closed |
#                           error; '' = neproběhla (nic se z ní nehádá, stav zůstává)
#   $MarketClosed           Test-MarketClosed; potřeba jen při selhání sondy
# Vrací Action (start | restart | stop | none), Cold (plný login: před startem smazat token
# denního restartu `autorestart` — nedělní login a -Login), Liveness (restart kvůli živosti,
# služba posílá Telegram) a nový stav: State (skutečný stav kontejneru po akci), Reason,
# Pushes, PushAt (UTC), Alerted, Detail. Limit pushů (Rozhodnuto 10. 12., 2 A): IBC se sám
# znovu nepřihlašuje (RELOGIN_AFTER_TWOFA_TIMEOUT=no, restart "no"), takže každý start Gateway
# je právě jeden push. Bez loginu se další start smí až po zavření dialogu 2FA předchozího pushe
# a nejdřív $PushWaitMinutes po něm, bez řádku o zavření po $PushMaxWaitMinutes (#1995,
# Rozhodnuto 14. 12., 3 A; zavření nejdřív po 15 min drží odstup i pro odmítnutý push); po
# $MaxPushes služba Gateway zastaví a čeká na přihlášení, také až po zavření dialogu. Z čekání
# vede ven jen nedělní login, ruční -Login nebo požadavek a změna role nebo přepínače (přes
# stav viewer / ibkr_off).
# Živost (#1992, nález #1985; Rozhodnuto 14. 12., 1 A a 2 C): přihlášená Gateway, jejíž API
# neodpovídá, má stav `unresponsive`; od kdy, drží `changed_at` uloženého stavu (soubor se beze
# změny nepřepisuje, detail je proto stálý). Odpověď API ji vrátí na `active`. Restart = push 1/3
# až po $UnresponsiveMinutes a jen při otevřeném trhu; při zavřeném trhu stav zůstává a restart
# přijde v prvním kroku po otevření. Jeden restart na výpadek (Rozhodnuto 14. 12., 5 A): LivenessAt
# (`liveness_at`) drží čas restartu kvůli živosti napříč stavy, dokud API neodpoví; neodpoví-li
# ani po něm, další restart nepřijde, jen RestartFailed (služba pošle jedno upozornění, `alerted`).
# Práh: 10 min = 3. krok časovače po sobě; `changed_at`
# prvního selhání zapisuje Python o sekundy později než čas kroku a sonda trvá do 10 s, proto
# 9,5 (krok z .path mezi kroky časovače tak restartuje nejdřív v 9,5. minutě).
# Přihlášená běžící Gateway se jinak restartuje jen nedělním loginem, ručně nebo požadavkem:
# zápis role nebo nastavení (.path) push nepošle.
function Resolve-GatewayStep {
    param(
        [Parameter(Mandatory)][ValidateSet('running', 'stopped')][string]$Target,
        [Parameter(Mandatory)][ValidateSet('active', 'viewer', 'ibkr_off')][string]$TargetReason,
        [AllowEmptyString()][AllowNull()][string]$Container = '',
        $Saved,
        [bool]$LoginSeen = $false,
        [bool]$TwoFactorClosed = $false,
        [bool]$WeeklyDue = $false,
        [switch]$Login,
        [AllowEmptyString()][AllowNull()][string]$Probe = '',
        [bool]$MarketClosed = $false,
        [Parameter(Mandatory)][DateTime]$UtcNow,
        [int]$MaxPushes = 3,
        [int]$PushWaitMinutes = 15,
        [int]$PushMaxWaitMinutes = 25,
        [double]$UnresponsiveMinutes = 9.5
    )
    $now = ConvertTo-UtcDateTime $UtcNow
    $up = Test-GatewayUp $Container
    $savedReason = if ($Saved) { "$($Saved.reason)" } else { '' }
    $pushes = if ($Saved -and $Saved.pushes) { [int]$Saved.pushes } else { 0 }
    $pushAt = if ($Saved) { ConvertTo-UtcDateTime $Saved.push_at } else { $null }
    $alerted = [bool]($Saved -and $Saved.alerted)
    # Restart kvůli živosti, po kterém API ještě neodpovědělo (5 A); drží se napříč stavy
    $liveAt = if ($Saved) { ConvertTo-UtcDateTime $Saved.liveness_at } else { $null }

    $step = { param($Action, $State, $Reason, $Pushes, $PushAt, $Alerted, $Detail, [bool]$Cold = $false, [bool]$Liveness = $false)
        [pscustomobject]@{
            Action = $Action; Cold = $Cold; Liveness = $Liveness; State = $State; Reason = $Reason
            Pushes = $Pushes; PushAt = $PushAt; Alerted = $Alerted; Detail = $Detail
            LivenessAt = $liveAt; RestartFailed = $false
        }
    }
    # Start Gateway = push $n z $MaxPushes (restart = stop + up: nová JVM, nový login)
    $push = { param([int]$n, [bool]$Cold = $false, [bool]$Liveness = $false)
        & $step $(if ($up) { 'restart' } else { 'start' }) 'running' 'login' $n $now $false "push IB Key $n/$MaxPushes" $Cold $Liveness
    }
    $upState = if ($up) { 'running' } else { 'stopped' }

    if ($Target -eq 'stopped') {
        return & $step $(if ($up) { 'stop' } else { 'none' }) 'stopped' $TargetReason 0 $pushAt $false $null
    }
    if ($Login) { return & $push 1 $true }
    $phase = if (Test-GatewayInRound $Saved) { 'login' } else { $savedReason }
    switch ($phase) {
        'awaiting_login' {
            if ($WeeklyDue) { return & $push 1 $true }
            # Ruční start mimo službu se nesleduje; ručně se přihlašuje přes -Login
            return & $step 'none' $upState 'awaiting_login' $pushes $pushAt $alerted "$($Saved.detail)"
        }
        'login' {
            if ($LoginSeen -and $up) { return & $step 'none' 'running' 'active' 0 $pushAt $false $null }
            if ($LoginSeen) { return & $push 1 }  # po loginu skončila: nové kolo
            $minutes = if ($pushAt) { ($now - $pushAt).TotalMinutes } else { $null }
            $waited = ($null -eq $minutes) -or ($minutes -ge $PushMaxWaitMinutes) -or
                ($TwoFactorClosed -and $minutes -ge $PushWaitMinutes)
            if (-not $waited) {
                # Předchozí push ještě platí, i když IBC mezitím skončil (stav = kontejner)
                return & $step 'none' $upState 'login' $pushes $pushAt $false "push IB Key $pushes/$MaxPushes"
            }
            if ($pushes -lt $MaxPushes) { return & $push ($pushes + 1) }
            # Upozornění zůstává odeslané, když se kolo vrací z chyby (stav error s počítadlem)
            $detail = "$pushes pushe IB Key bez potvrzení"
            return & $step $(if ($up) { 'stop' } else { 'none' }) 'stopped' 'awaiting_login' $pushes $pushAt $alerted $detail
        }
        default {
            # active, unresponsive, viewer, ibkr_off, error nebo nic uloženého
            if ($WeeklyDue) { return & $push 1 $true }
            if (-not $up) { return & $push 1 }
            $failed = $Probe -and $Probe -ne 'ok'
            $stuck = 'API Gateway neodpovídá'
            # `alerted` u unresponsive = upozornění „restart nepomohl“ odešlo
            $stuckAlerted = $savedReason -eq 'unresponsive' -and $alerted
            if ($savedReason -eq 'unresponsive' -and -not $Probe) {
                return & $step 'none' 'running' 'unresponsive' 0 $pushAt $stuckAlerted $stuck
            }
            if (-not $failed) {
                $liveAt = $null  # API odpovědělo: další výpadek smí zase restartovat
                return & $step 'none' 'running' 'active' 0 $pushAt $false $null
            }
            $since = if ($savedReason -eq 'unresponsive') { ConvertTo-UtcDateTime $Saved.changed_at } else { $now }
            $long = ($null -eq $since) -or (($now - $since).TotalMinutes -ge $UnresponsiveMinutes)
            if ($long -and $liveAt) {
                # Jeden restart na výpadek (Rozhodnuto 14. 12., 5 A): po restartu kvůli živosti API
                # neodpovědělo, další by nepomohl — jen stav a jedno upozornění (RestartFailed)
                $result = & $step 'none' 'running' 'unresponsive' 0 $pushAt $stuckAlerted $stuck
                $result.RestartFailed = $true
                return $result
            }
            if ($long -and -not $MarketClosed) {
                $liveAt = $now
                return & $push 1 $false $true
            }
            return & $step 'none' 'running' 'unresponsive' 0 $pushAt $stuckAlerted $stuck
        }
    }
}

# Odpovídá API IB Gateway? (#1992, nález #1985; Rozhodnuto 14. 12. v #1094, 1 A) Stav kontejneru
# `running` nestačí: od 1. 12. byla JVM zaseklá (160–190 % CPU, žádný řádek IBC, engine
# 1 234× za den `TimeoutError`) a jádro přijímá TCP spojení i za zaseklou JVM. Sonda pošle úvod
# každého připojení přes API (handshake TWS API jako ib_async: `API\0`, délka a rozsah verzí
# `v157..178`) a čeká na odpověď s verzí serveru. Bez clientId a startApi Gateway žádného klienta
# nezaloží a IBC nic nezaloguje (pokus na serveru 13. 12.: verze 178 za 8 ms); žádné přihlašovací
# údaje. Vrací ok | timeout | refused | closed | error.
function Test-GatewayApi {
    param(
        [Parameter(Mandatory)][string]$HostName,
        [int]$Port = 4003,
        [int]$TimeoutMs = 10000
    )
    $client = [Net.Sockets.TcpClient]::new()
    $watch = [Diagnostics.Stopwatch]::StartNew()
    try {
        if (-not $client.ConnectAsync($HostName, $Port).Wait($TimeoutMs)) { return 'timeout' }
        $stream = $client.GetStream()
        $hello = Get-ApiHandshakeBytes
        $stream.Write($hello, 0, $hello.Length)
        $head = Read-StreamBytes $stream 4 $watch $TimeoutMs
        if ($null -eq $head) { return 'closed' }
        $length = [int](([uint32]$head[0] -shl 24) -bor ([uint32]$head[1] -shl 16) -bor ([uint32]$head[2] -shl 8) -bor $head[3])
        if ($length -lt 1 -or $length -gt 4096) { return 'error' }
        $payload = Read-StreamBytes $stream $length $watch $TimeoutMs
        if ($null -eq $payload) { return 'closed' }
        if ($null -eq (ConvertFrom-ApiHandshake $payload)) { return 'error' }
        'ok'
    } catch {
        $inner = $_.Exception
        while ($inner.InnerException) { $inner = $inner.InnerException }
        if ($inner -is [TimeoutException]) { return 'timeout' }
        if ($inner -is [Net.Sockets.SocketException]) {
            switch ("$($inner.SocketErrorCode)") {
                'ConnectionRefused' { return 'refused' }
                'TimedOut' { return 'timeout' }
                { $_ -in 'ConnectionReset', 'ConnectionAborted', 'Shutdown' } { return 'closed' }
            }
        }
        'error'
    } finally {
        $client.Dispose()
    }
}

# Úvod připojení přes TWS API (#1992): `API\0` + délka (4 bajty big-endian) + `v157..178`
function Get-ApiHandshakeBytes {
    $versions = [Text.Encoding]::ASCII.GetBytes('v157..178')
    $length = [byte[]]@(0, 0, 0, $versions.Length)
    , ([byte[]]([Text.Encoding]::ASCII.GetBytes("API`0") + $length + $versions))
}

# Verze serveru z odpovědi Gateway na úvod (#1992): `verze\0čas připojení\0`; $null = cizí tvar.
# Čistá funkce kvůli testům.
function ConvertFrom-ApiHandshake([byte[]]$Payload) {
    $fields = [Text.Encoding]::ASCII.GetString($Payload) -split "`0"
    $version = 0
    if ($fields.Count -ge 2 -and [int]::TryParse($fields[0], [ref]$version) -and $version -gt 0) { return $version }
    $null
}

# Přečte přesně $Count bajtů do vypršení $TimeoutMs od startu $Watch; $null = spojení skončilo
function Read-StreamBytes($Stream, [int]$Count, $Watch, [int]$TimeoutMs) {
    $buffer = [byte[]]::new($Count)
    $offset = 0
    while ($offset -lt $Count) {
        $left = $TimeoutMs - [int]$Watch.ElapsedMilliseconds
        if ($left -le 0) { throw [TimeoutException]::new('API Gateway neodpověděla včas') }
        $Stream.ReadTimeout = $left
        $read = $Stream.Read($buffer, $offset, $Count - $offset)
        if ($read -eq 0) { return $null }
        $offset += $read
    }
    , $buffer
}

# Čas na celé sekundy UTC: API zapisuje `requested_at` a služba `push_at` bez zlomků (#1992)
function ConvertTo-UtcSecond($Value) {
    $utc = ConvertTo-UtcDateTime $Value
    if ($null -eq $utc) { return $null }
    $utc.AddTicks(-($utc.Ticks % [TimeSpan]::TicksPerSecond))
}

# Otevřený požadavek z UI pro úlohu hostitele? (#1992 ibkr_login, #2006 update_pc) $Request =
# obsah data/local/requests/<druh>.json přes ConvertFrom-Json ($null = žádný); tvar zapisuje API
# (`POST /instance/requests`, #1848). Čistá funkce kvůli testům.
function Test-HostRequestOpen($Request, [Parameter(Mandatory)][string]$Kind) {
    if (-not $Request -or "$($Request.kind)" -ne $Kind -or -not "$($Request.id)") { return $false }
    if ("$($Request.state)" -notin 'pending', 'running') { return $false }
    try { $null -ne (ConvertTo-UtcDateTime $Request.requested_at) } catch { $false }
}
function Test-LoginRequestOpen($Request) { Test-HostRequestOpen $Request 'ibkr_login' }

# Požadavek z data/local/requests/<druh>.json (#1992, #2006); $null = žádný. Poškozený soubor =
# žádný požadavek s varováním (API ho dalším požadavkem přepíše).
function Read-HostRequest([Parameter(Mandatory)][string]$Path) {
    if (-not (Test-Path -LiteralPath $Path)) { return $null }
    try { Get-Content -LiteralPath $Path -Raw -Encoding utf8 | ConvertFrom-Json }
    catch { Write-Step "VAROVÁNÍ: požadavek $Path nejde přečíst: $($_.Exception.Message)"; $null }
}

# Průběh nebo výsledek požadavku přes `PUT /instance/requests/<druh>` (#1992, #2006), jen když se
# liší od zapsaného: pwsh do data/ nezapisuje (Defender, #1638) a requests/ je na serveru pro gex
# jen ke čtení (#1850). Token z .env jménem GEXLENS_API_TOKEN (Get-OpsAlertSetting z lib/OpsAlert.ps1),
# hodnota se nikdy nevypisuje. -Attempts: API se může právě restartovat (aktualizace PC nasazuje
# i API). Selhání jen varuje; s -WhatIf volajícího jen výpis.
function Send-HostRequestResult {
    param(
        [Parameter(Mandatory)][string]$ApiBase,
        [Parameter(Mandatory)][string]$Kind,
        [Parameter(Mandatory)]$Request,
        [Parameter(Mandatory)][string]$State,
        [AllowNull()][AllowEmptyString()][string]$Detail = '',
        [int]$Attempts = 1,
        [int]$DelaySeconds = 10
    )
    $text = if ($Detail.Length -gt 500) { $Detail.Substring(0, 500) } else { $Detail }
    if ("$($Request.state)" -eq $State -and "$($Request.detail)" -eq $text) { return }
    if ($WhatIfPreference) { Write-Step "WhatIf: požadavek $Kind → $State ($text)"; return }
    $token = Get-OpsAlertSetting 'GEXLENS_API_TOKEN'
    if (-not $token) {
        Write-Step "VAROVÁNÍ: GEXLENS_API_TOKEN není v prostředí ani v .env — stav požadavku $Kind se nezapíše."
        return
    }
    $body = @{ id = "$($Request.id)"; state = $State; detail = $text } | ConvertTo-Json -Compress
    $why = $null
    for ($i = 1; $i -le [Math]::Max(1, $Attempts); $i++) {
        try {
            Invoke-RestMethod -Method Put -Uri "$ApiBase/instance/requests/$Kind" -TimeoutSec 10 `
                -Headers @{ 'X-GEXLens-Token' = $token } -ContentType 'application/json; charset=utf-8' `
                -Body ([Text.Encoding]::UTF8.GetBytes($body)) | Out-Null
            Write-Step "Požadavek $Kind $($Request.id): $State ($text)"
            return
        } catch {
            $why = $_.Exception.Message
            # 4xx (cizí id, uzavřený požadavek, token) se opakováním nezmění; jen spojení a 5xx
            $code = try { [int]$_.Exception.Response.StatusCode } catch { 0 }
            if ($code -ge 400 -and $code -lt 500) { break }
            if ($i -lt $Attempts) { Start-Sleep -Seconds $DelaySeconds }
        }
    }
    Write-Step "VAROVÁNÍ: stav požadavku $Kind nejde zapsat přes API: $why"
}

# Začne požadavek nové kolo loginu? (#1992, Rozhodnuto 14. 12., 4 A) Požadavek splní jen kolo,
# které začalo po něm: poslední start Gateway (`push_at` uloženého stavu) je starší než požadavek,
# nebo žádný není. I během běžícího kola tak začne nové s pushem 1/3 („mám telefon v ruce“).
# Stav kola se zapisuje před startem Gateway, takže požadavek nespustí druhé kolo, ani když
# zápis jeho průběhu přes API selže. Čistá funkce kvůli testům.
function Test-LoginRequestDue($Request, $Saved) {
    if (-not (Test-LoginRequestOpen $Request)) { return $false }
    $pushAt = if ($Saved) { ConvertTo-UtcSecond $Saved.push_at } else { $null }
    ($null -eq $pushAt) -or ($pushAt -lt (ConvertTo-UtcSecond $Request.requested_at))
}

# Průběh nebo výsledek požadavku přihlášení po kroku služby (#1992) — čistá funkce kvůli testům.
# $Step z Resolve-GatewayStep, $TargetReason z cíle. Vrací @{ State; Detail } pro
# `PUT /instance/requests/ibkr_login`, nebo $null (žádný otevřený požadavek, kolo po něm nezačalo):
#   role prohlížení / vypnutý přepínač  failed s důvodem, Gateway se nespustí
#   kolo běží (login)                    running „push IB Key n/3“
#   login hotový (active, unresponsive)  done
#   čeká na přihlášení                   failed „3 pushe IB Key bez potvrzení“
function Resolve-LoginRequestResult($Request, $Step, [string]$TargetReason) {
    if (-not (Test-LoginRequestOpen $Request)) { return $null }
    $result = { param($State, $Detail) [pscustomobject]@{ State = $State; Detail = $Detail } }
    if ($TargetReason -eq 'viewer') { return & $result 'failed' 'role prohlížení: IBKR drží aktivní stroj, Gateway se nespouští' }
    if ($TargetReason -eq 'ibkr_off') { return & $result 'failed' 'přepínač „IBKR na serveru“ je vypnutý, Gateway se nespouští' }
    $pushAt = ConvertTo-UtcSecond $Step.PushAt
    if ($null -eq $pushAt -or $pushAt -lt (ConvertTo-UtcSecond $Request.requested_at)) { return $null }
    switch ("$($Step.Reason)") {
        'login' { return & $result 'running' "$($Step.Detail)" }
        { $_ -in 'active', 'unresponsive' } { return & $result 'done' 'IBKR na serveru přihlášené' }
        'awaiting_login' { return & $result 'failed' "$($Step.Detail)" }
    }
    $null
}

# Co udělat s požadavkem snímku teď na startu služby (F19b #2067) — čistá funkce kvůli testům.
# $Request = requests/sync_snapshot.json přes ConvertFrom-Json ($null = žádný), $Busy = jména
# běžících kontejnerů ops: gex-ops-snapshot (sync-snapshot.ps1) a gex-ops-nightly (noční záloha
# F7b #1805 se jménem jako na PC v backup-nightly.ps1; repo snímek sdílí s ní). Vrací @{ Action; Detail }:
#   none         žádný otevřený požadavek (služba se spouští i po vlastním zápisu stavu přes API)
#   interrupted  požadavek `running` na startu: systemd druhý běh téže služby nepustí, takže
#                předchozí běh skončil bez výsledku (restart serveru, pád služby) → failed
#   busy         běží noční záloha nebo jiný snímek → failed s důvodem, repo beze změny
#   run          snímek teď
function Resolve-SnapshotStart($Request, [string[]]$Busy = @()) {
    $result = { param($Action, $Detail) [pscustomobject]@{ Action = $Action; Detail = $Detail } }
    if (-not (Test-HostRequestOpen $Request 'sync_snapshot')) { return & $result 'none' $null }
    if ("$($Request.state)" -eq 'running') {
        return & $result 'interrupted' 'snímek přerušen bez výsledku (restart serveru nebo pád služby) — pošli požadavek znovu'
    }
    if ($Busy -contains 'gex-ops-nightly') { return & $result 'busy' 'běží noční záloha (gex-ops-nightly) — snímek až po jejím konci' }
    if ($Busy -contains 'gex-ops-snapshot') { return & $result 'busy' 'běží jiný snímek (gex-ops-snapshot)' }
    & $result 'run' $null
}

# Výsledek `python -m gexlens_api.ops snapshot` → stav požadavku (F19b #2067) — čistá funkce kvůli
# testům. $ExitCode, $Out a $Err z Invoke-Native (-1 = nedoběhl do limitu nebo docker nejde
# spustit). Vrací @{ State; Detail }: done s id snímku (64 hex, poslední řádek stdout
# `{"snapshot_id": …}`), jinak failed s důvodem (řádek „Snímek selhal: …“ z ops, jinak konec stderr).
function Resolve-SnapshotResult([int]$ExitCode, [AllowNull()][string]$Out, [AllowNull()][string]$Err, [int]$TimeoutMinutes) {
    $result = { param($State, $Detail) [pscustomobject]@{ State = $State; Detail = $Detail } }
    $errLines = @("$Err" -split "`r?`n" | ForEach-Object { $_.Trim() } | Where-Object { $_ })
    $lastErr = $errLines | Select-Object -Last 1
    if ($ExitCode -eq -1) {
        if ("$Err" -match 'bez odpovědi do') { return & $result 'failed' "snímek nedoběhl do $TimeoutMinutes min (kontejner odstraněn)" }
        return & $result 'failed' "docker nejde spustit: $lastErr"
    }
    if ($ExitCode -eq 0) {
        $last = "$Out" -split "`r?`n" | ForEach-Object { $_.Trim() } | Where-Object { $_ } | Select-Object -Last 1
        $id = try { "$(($last | ConvertFrom-Json -ErrorAction Stop).snapshot_id)" } catch { '' }
        if ($id -cmatch '^[0-9a-f]{64}$') { return & $result 'done' $id }
        return & $result 'failed' "ops snapshot nevrátil id snímku: $last"
    }
    $why = $errLines | Where-Object { $_.StartsWith('Snímek selhal: ') } | Select-Object -Last 1
    if ($why) { return & $result 'failed' $why.Substring('Snímek selhal: '.Length) }
    & $result 'failed' "ops snapshot skončil s kódem ${ExitCode}: $lastErr"
}

# Poslat upozornění „IBKR na serveru čeká na přihlášení“? (#1976, AGENTS.md: zavřený trh =
# žádná upozornění na chybějící data) Jednou za čekání a jen při otevřeném trhu: když Gateway
# zastaví o víkendu, upozornění odejde při prvním kroku po otevření. Role aktivní plyne z cíle
# running (prohlížení čekání ukončí). Čistá funkce kvůli testům.
function Test-GatewayAlertDue([string]$Reason, [bool]$Alerted, [bool]$MarketClosed) {
    $Reason -eq 'awaiting_login' -and -not $Alerted -and -not $MarketClosed
}

# Proxuje `tailscale serve` na $Target? (#1850, tailscale-serve-pc.ps1) Stejné čtení jako
# krok stage_tailscale v bootstrap.sh: libovolný handler webu s Proxy = $Target. $StatusJson
# je výstup `tailscale serve status --json` (prázdný = nic nenastaveno). Čistá funkce kvůli testům.
function Test-TailscaleServeProxy([AllowEmptyString()][AllowNull()][string]$StatusJson, [Parameter(Mandatory)][string]$Target) {
    if (-not "$StatusJson".Trim()) { return $false }
    $web = ($StatusJson | ConvertFrom-Json -AsHashtable)['Web']
    if (-not $web) { return $false }
    foreach ($site in $web.Values) {
        if (-not $site -or -not $site['Handlers']) { continue }
        foreach ($handler in $site['Handlers'].Values) { if ($handler -and $handler['Proxy'] -eq $Target) { return $true } }
    }
    $false
}

# Smí noční záloha (#1804) připojit repo restic do kontejneru ops? Čistá funkce kvůli
# testům; '' = ano, jinak důvod pro GEXLENS_BACKUP_SKIP_REASON (rozhoduje o něm Python,
# gexlens_api.ops). Docker Desktop chybějící zdroj bind mountu založí i s
# create_host_path: false (dodatek ADR-0063 bod 13, ověřeno 6. 12. 2026), takže jedinou
# pojistkou proti zápisu na jiný disk s týmž písmenem je kontrola tady, těsně před
# `docker compose run`: repo musí už nést soubor `config`, který zapíše jen `restic init`
# vlastníka. Kořen disku se nepřipojuje nikdy (Rozhodnuto 19. 11. v #1094).
#   nenastaveno      GEXLENS_BACKUP_REPO prázdné — bez upozornění
#   neplatná cesta   relativní cesta nebo kořen disku — chyba nastavení, upozorní hned
#   nepřipojeno      adresář nebo `config` chybí (T7 odpojený) — upozorní po 72 h
# Repo je bez hesla (Rozhodnuto 6. 12. B): repo založené s heslem ohlásí až restic (kód 12).
function Get-BackupRepoState {
    param([AllowNull()][AllowEmptyString()][string]$RepoDir)
    $dir = "$RepoDir".Trim()
    if (-not $dir) { return 'nenastaveno' }
    if (-not [IO.Path]::IsPathFullyQualified($dir)) { return 'neplatná cesta' }
    if ($dir.TrimEnd('\', '/') -eq ([IO.Path]::GetPathRoot($dir)).TrimEnd('\', '/')) { return 'neplatná cesta' }
    if (-not (Test-Path -LiteralPath (Join-Path $dir 'config') -PathType Leaf)) { return 'nepřipojeno' }
    return ''
}

# Služby s `build:`, jejichž image na stroji chybí (#1971): `docker compose run` nebo `up`
# by je stáhl (služba s `image:`, build až po neúspěšném stažení), nebo rovnou sestavil
# (bez `image:` dostane služba jméno `<projekt>-<služba>`, tak celý dev stack compose.dev.yml).
# Na produkčním Docker daemonu se mimo pauzu Globexu nebuildí (AGENTS.md): restore.ps1
# stažitelné image stáhne sám (pull nikdy nebuildí) a se zbytkem skončí dřív, než na něco
# sáhne. Čistá funkce kvůli testům:
#   $Config   výstup `docker compose config --format json` převedený ConvertFrom-Json
#   $Present  image na stroji jako `repozitář:tag` nebo `repozitář@digest` (`docker image ls`)
# Vrací objekty Service, Image, Pullable (má `image:`) seřazené podle služby.
function Get-ComposeBuildNeeded {
    param([Parameter(Mandatory)]$Config, [AllowEmptyCollection()][string[]]$Present = @())
    # Odkaz bez tagu je `:latest`; dvojtečka před posledním lomítkem je port registru
    $normalize = { param($ref) if ($ref -match '@' -or ($ref -split '/')[-1] -match ':') { $ref } else { "${ref}:latest" } }
    $have = @{}
    foreach ($ref in $Present) { if ($ref) { $have[(& $normalize $ref)] = $true } }
    $needed = foreach ($svc in $Config.services.PSObject.Properties) {
        if (-not $svc.Value.build) { continue }
        $pullable = [bool]$svc.Value.image
        $image = if ($pullable) { "$($svc.Value.image)" } else { "$($Config.name)-$($svc.Name)" }
        if (-not $have.ContainsKey((& $normalize $image))) {
            [pscustomobject]@{ Service = $svc.Name; Image = $image; Pullable = $pullable }
        }
    }
    @($needed | Sort-Object Service)
}

# Datový disk Docker Desktopu (VHDX, #1567). Umístění drží nastavení Docker Desktopu
# (Settings → Resources → Advanced → Disk image location = klíč CustomWslDistroDir
# v %APPDATA%\Docker\settings-store.json), jinak výchozí %LOCALAPPDATA%\Docker\wsl; jiný klíč
# než CustomWslDistroDir se nečte (do #1567 se hledal neexistující). Čistá funkce kvůli testům:
# $SettingsJson = obsah souboru nastavení ($null = soubor chybí), vrací kandidáty v pořadí.
# Nastavené umístění je jediný kandidát: starý disk ve výchozím umístění by kompaktace
# zpracovala zbytečně. Poškozený JSON = jako bez nastavení.
function Get-DockerVhdxCandidates {
    param([AllowNull()][AllowEmptyString()][string]$SettingsJson, [Parameter(Mandatory)][string]$LocalAppData)
    $custom = $null
    if ($SettingsJson) {
        try {
            $prop = ($SettingsJson | ConvertFrom-Json -ErrorAction Stop).PSObject.Properties['CustomWslDistroDir']
            if ($prop -and "$($prop.Value)".Trim()) { $custom = "$($prop.Value)".Trim().TrimEnd('\', '/') }
        } catch { $custom = $null }
    }
    # Cesty Windows i při testu na Linuxu (Join-Path by tam vložil '/')
    if ($custom) { return "$custom\disk\docker_data.vhdx" }
    $base = $LocalAppData.TrimEnd('\', '/')
    # ext4.vhdx = umístění starších verzí Docker Desktopu
    "$base\Docker\wsl\disk\docker_data.vhdx", "$base\Docker\wsl\data\ext4.vhdx"
}

# VHDX Docker Desktopu tohoto stroje: Path = první existující kandidát ($null = žádný),
# Candidates = prohledané cesty (do upozornění).
function Find-DockerVhdx {
    $json = $null
    foreach ($name in 'settings-store.json', 'settings.json') {
        $file = Join-Path $env:APPDATA "Docker\$name"
        if (Test-Path -LiteralPath $file -PathType Leaf) { $json = Get-Content -LiteralPath $file -Raw; break }
    }
    $candidates = @(Get-DockerVhdxCandidates -SettingsJson $json -LocalAppData $env:LOCALAPPDATA)
    [pscustomobject]@{
        Path       = $candidates | Where-Object { Test-Path -LiteralPath $_ -PathType Leaf } | Select-Object -First 1
        Candidates = $candidates
    }
}

# Volné místo v bajtech z výstupu `df -B1 --output=avail <cesta>` (Linux, #1567): hlavička
# a jedno číslo. Čistá funkce kvůli testům; nečitelný výstup = $null (úklid pak upozorní,
# že místo nejde změřit).
function ConvertFrom-DfAvail {
    param([AllowNull()][AllowEmptyCollection()][string[]]$Lines)
    $last = @($Lines | ForEach-Object { "$_" -split "`r?`n" } | ForEach-Object { $_.Trim() } | Where-Object { $_ }) |
        Select-Object -Last 1
    if ("$last" -match '^\d+$') { return [double]$last }
    $null
}

# Značky image k úklidu (#1127, #1567): rollback `pre-*` z deploye i piny `sha-*`
# (GEXLENS_IMAGE_TAG, ruční pull; do #1567 se hromadily po ~1,3 GB). Na jméno image zůstane
# $Keep nejnovějších image (počítají se image, ne značky: jeden image mívá víc značek)
# a image použitý kontejnerem, i zastaveným, se nemaže nikdy (Rozhodnuto 9. 12. v #1094, 3 A).
# Revize zůstávají v GHCR, návrat přes pin si image stáhne. Čistá funkce kvůli testům:
#   $Rows     `docker images --format '{{.CreatedAt}}|{{.Repository}}:{{.Tag}}|{{.ID}}'`
#   $UsedIds  ID image kontejnerů (`docker inspect --format '{{.Image}}'`, i s předponou sha256:)
# Vrací značky (`repozitář:tag`) ke smazání.
function Select-StaleImageTags {
    param(
        [AllowEmptyCollection()][string[]]$Rows = @(),
        [Parameter(Mandatory)][string[]]$Names,
        [int]$Keep = 3,
        [AllowEmptyCollection()][string[]]$UsedIds = @()
    )
    $short = { param($id) $s = "$id" -replace '^sha256:', ''; $s.Substring(0, [Math]::Min(12, $s.Length)) }
    $used = @{}
    foreach ($id in $UsedIds) { if ($id) { $used[(& $short $id)] = $true } }
    foreach ($name in $Names) {
        # Datum na začátku řádku: sestupné řazení řádků = nejnovější první
        $rows = @($Rows | Where-Object { $_ -match "^[^|]*\|([^|]*/)?$([regex]::Escape($name)):(pre|sha)-[^|]*\|" } |
            Sort-Object -Descending)
        $keepIds = [System.Collections.Generic.List[string]]::new()
        foreach ($row in $rows) {
            $id = & $short $row.Split('|')[2]
            if ($keepIds.Count -lt $Keep -and -not $keepIds.Contains($id)) { $keepIds.Add($id) }
        }
        foreach ($row in $rows) {
            $id = & $short $row.Split('|')[2]
            if (-not $keepIds.Contains($id) -and -not $used.ContainsKey($id)) { $row.Split('|')[1] }
        }
    }
}

# Parametry skriptu do příkazu akce úlohy Task Scheduleru (#1567): ` -Jméno 'hodnota'`
# s apostrofy zdvojenými pro řetězec PowerShellu. Prázdné hodnoty se vynechají, takže
# registrace bez parametru vytvoří stejnou akci jako dřív. Čistá funkce kvůli testům.
function Format-TaskScriptArgs {
    param([System.Collections.IDictionary]$Params = @{})
    $parts = foreach ($key in @($Params.Keys | Sort-Object)) {
        $value = "$($Params[$key])"
        if ($value) { " -$key '$($value -replace "'", "''")'" }
    }
    -join @($parts)
}

# Upozornění hlídače Dockeru (#1552) podle role stroje (#1857) — čistá funkce kvůli
# testům. Na stroji v prohlížení se sběr neočekává: text nemluví o sběru dat a souhrn
# po restartu nenese stav enginu. Chyba čtení role jde do textu.
#   hung       daemon ani API neodpovídají, Docker Desktop hlásí running
#   api-down   API neodpovídá, Docker běží; $Summary = kontejnery (#1779)
#   failed     Docker nenaběhl ani po restartu
#   restarted  hlídač Docker restartoval; $Summary = kontejnery (a engine na aktivním)
function Format-WatchdogMessage {
    param(
        [Parameter(Mandatory)][ValidateSet('hung', 'api-down', 'failed', 'restarted')][string]$Kind,
        [Parameter(Mandatory)][ValidateSet('run', 'docker-only', 'run-alert')][string]$RoleAction,
        [string]$Since,
        [string]$Status,
        [string]$Summary,
        [string]$RoleError
    )
    $collects = $RoleAction -ne 'docker-only'
    $text = switch ($Kind) {
        'hung' {
            "Docker daemon ani API na :8010 neodpovídají od $Since, Docker Desktop přitom hlásí running" +
                $(if ($collects) { ' — sběr dat může stát' } else { '' }) +
                '. Hlídač restartuje jen zastavený Docker; zkontroluj Docker Desktop.'
        }
        'api-down' {
            "API na :8010 neodpovídá od $Since, Docker přitom běží ($Summary)" +
                $(if ($collects) { ' — sběr dat může běžet dál, restart by ho přerušil' } else { '' }) +
                '. Hlídač nerestartuje; zkontroluj kontejner API a porty Docker Desktopu.'
        }
        'failed' {
            "Docker nenaběhl ani po restartu hlídačem (výpadek od $Since)" +
                $(if ($collects) { ' — sběr dat stojí' } else { '' }) +
                '. Další pokus za 5 min; zkontroluj Docker Desktop.'
        }
        'restarted' { "Hlídač restartoval Docker Desktop (výpadek od $Since, stav byl '$Status'): $Summary." }
    }
    if ($RoleAction -eq 'docker-only') { $text += ' Stroj je v prohlížení, sběr na něm neběží.' }
    if ($RoleAction -eq 'run-alert') { $text += " Pozor: $RoleError — hlídám jako aktivní stroj." }
    $text
}

# Verze z registru odinstalace (MSI) — nezávisí na běžícím daemonu ani na jazyku
# výstupu `wsl --version` (UTF-16, lokalizovaný); $null = není nainstalováno
function Get-InstalledVersion([string]$DisplayName) {
    $keys = 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\*'
    $hit = Get-ItemProperty $keys -ErrorAction SilentlyContinue | Where-Object { $_.DisplayName -eq $DisplayName } |
        Select-Object -First 1
    if ($hit) { [string]$hit.DisplayVersion } else { $null }
}
function Get-WslVersion { Get-InstalledVersion 'Windows Subsystem for Linux' }
function Get-DockerDesktopVersion { Get-InstalledVersion 'Docker Desktop' }

# Stav Docker Desktopu: running / stopped / starting / …; 'unknown' = CLI neodpovědělo
function Get-DockerDesktopStatus {
    $result = Invoke-Docker @('desktop', 'status', '--format', 'json') 30
    if ($result.ExitCode -ne 0) { return 'unknown' }
    try { [string](($result.Out | ConvertFrom-Json).Status) } catch { 'unknown' }
}

# Stav enginu z API produkce (/status): online + spojení s IBKR; $null = API neodpovídá.
# UpdatedAt = čas posledního stavu od enginu (unix s, `StatusStore`), $null = API od startu žádný nemá.
function Get-EngineStatus([string]$ApiBase = 'http://127.0.0.1:8010') {
    try {
        $s = Invoke-RestMethod -Uri "$ApiBase/status" -TimeoutSec 10 -Verbose:$false -Debug:$false
        [pscustomobject]@{
            Engine = [string]$s.engine; Connection = [string]$s.connection; LastTick = [string]$s.last_tick_ts
            UpdatedAt = $(if ($null -ne $s.updated_at) { [double]$s.updated_at } else { $null })
        }
    } catch { $null }
}
function Wait-EngineConnected([int]$Minutes, [string]$ApiBase = 'http://127.0.0.1:8010') {
    $deadline = (Get-Date).AddMinutes($Minutes)
    $last = $null
    while ((Get-Date) -lt $deadline) {
        $last = Get-EngineStatus $ApiBase
        if ($last -and $last.Engine -eq 'online' -and $last.Connection -eq 'connected') { return $last }
        Start-Sleep -Seconds 15
    }
    $last
}

# Přesné počty řádků všech tabulek schématu public, read-only (#1552): před a po
# aktualizaci Docker Desktopu — instalátor starších verzí uměl smazat datový disk
# WSL, na kterém leží volume pgdata. Vrací hashtable tabulka → počet; $null = chyba.
function Get-PgRowCounts([string]$Container = 'gex-postgres-1', [string]$Database = 'gexlens', [string]$User = 'gexlens') {
    $sql = "SELECT table_name, (xpath('/row/c/text()', query_to_xml(format('SELECT count(*) AS c FROM %I.%I', " +
        "table_schema, table_name), false, true, '')))[1]::text FROM information_schema.tables " +
        "WHERE table_schema = 'public' AND table_type = 'BASE TABLE' ORDER BY 1"
    $result = Invoke-Docker @('exec', '-e', 'PGOPTIONS=-c default_transaction_read_only=on', $Container,
        'psql', '-X', '-q', '-A', '-t', '-F', '|', '-v', 'ON_ERROR_STOP=1', '-U', $User, '-d', $Database, '-c', $sql) 120
    if ($result.ExitCode -ne 0) { Write-Warning "Počty řádků PG: psql skončil $($result.ExitCode): $($result.Err.Trim())"; return $null }
    $counts = @{}
    foreach ($line in $result.Out -split "`r?`n") {
        if ($line -match '^([^|]+)\|(\d+)$') { $counts[$matches[1]] = [long]$matches[2] }
    }
    if ($counts.Count -eq 0) { Write-Warning 'Počty řádků PG: prázdný výsledek.'; return $null }
    $counts
}

# Rozhodnutí hlídače Dockeru (#1552, varianta B; #1813 Rozhodnuto 12. 12., 1 A) — čistá
# funkce kvůli testům. Hlídač soudí podle CLI na hostiteli ($InfoOk = `docker info` do 20 s)
# i podle toho, co chrání: API produkce z hostitele ($ApiOk = `GET :8010/status` do 10 s).
# CLI samo lže oběma směry: při nedostatku paměti neodpoví, ač Docker běží (#1565, #1834),
# a se zastaveným enginem odpoví, ač nic neběží (#1813). $PsOk = `docker ps` při $InfoOk.
#   ok        CLI i API odpovídají
#   cli-slow  CLI neodpovídá, API ano → jen log, bez restartu a upozornění (#1565, #1834)
#   skip-busy běží úloha, která Docker restartuje sama (deploy, kompaktace, aktualizace)
#   api-down  CLI i `docker ps` odpovídají, API ne (porty hostitele, 10. 11. 2026, #1779) →
#             jen upozornit: restart by přerušil sběr, který nejspíš běží
#   restart   CLI odpovídá, `docker ps` ne (engine Dockeru stojí, 12. 11. 2026, #1813);
#             CLI ani API: stopped hned, unknown od UnknownMinutes (druhý průchod úlohy
#             po 5 min, #1834), přechodový stav (starting, stopping…) od TransitionMinutes
#   hung      CLI ani API, Docker Desktop hlásí running → jen upozornit; restart podle
#             rozhodnutí vlastníka (13. 10.) jen při stavu ≠ running
#   wait      unknown nebo přechodový stav, ještě bez restartu
function Resolve-WatchdogAction {
    param(
        [bool]$InfoOk,
        [bool]$ApiOk,
        [bool]$PsOk,
        [string]$Status,
        [string[]]$Busy = @(),
        [double]$IncidentMinutes = 0,
        [double]$UnknownMinutes = 4,
        [double]$TransitionMinutes = 10
    )
    if ($ApiOk) { return $(if ($InfoOk) { 'ok' } else { 'cli-slow' }) }
    if (@($Busy | Where-Object { $_ }).Count -gt 0) { return 'skip-busy' }
    if ($InfoOk) { return $(if ($PsOk) { 'api-down' } else { 'restart' }) }
    if ($Status -eq 'running') { return 'hung' }
    if (-not $Status -or $Status -eq 'stopped') { return 'restart' }
    $limit = if ($Status -eq 'unknown') { $UnknownMinutes } else { $TransitionMinutes }
    if ($IncidentMinutes -ge $limit) { return 'restart' }
    'wait'
}

# Upozornění na málo místa na systémovém disku hostitele (#1813, Rozhodnuto 12. 12., 1 A):
# na C: leží VM a logy Docker Desktopu, pagefile i stahování aplikací. Když C: dojde,
# Docker Desktop vypne engine (12. 11. 2026: ~3 h bez sběru v RTH). Čistá funkce kvůli testům:
#   ok     volno aspoň $MinBytes (stav epizody se smaže)
#   alert  málo místa při otevřeném trhu a v této epizodě ještě bez upozornění
#   wait   málo místa, upozornění už odešlo, nebo je trh zavřený (AGENTS.md: jen log)
function Resolve-HostDiskAction([double]$FreeBytes, [double]$MinBytes, [bool]$Alerted, [bool]$MarketClosed) {
    if ($FreeBytes -ge $MinBytes) { return 'ok' }
    if ($Alerted -or $MarketClosed) { return 'wait' }
    'alert'
}

# ── Hlídač serveru (#1806; Rozhodnuto 14. 12. v #1094: 1 A, 2 A, 3 B, 4 A) ─────────────────
# Čisté funkce pro scripts/server-watchdog.ps1. Docker je na Linux serveru služba systemd
# s Restart=always: spadlý daemon restartuje systemd, hlídač řeší zaseknutý daemon, kontejnery
# a stav enginu v API.

# Restart Dockeru na serveru (2 A) — čistá funkce kvůli testům. $InfoOk = `docker info` do 20 s,
# $ApiOk = `GET :8010/status` do 10 s, $Streak = kolik průchodů za sebou (včetně tohoto) neodpovídá
# ani jedno, $LastRestart = poslední restart hlídačem (UTC; $null = žádný).
#   ok        Docker odpovídá (API bez odpovědi při odpovídajícím Dockeru hlásí Get-ServerProblems)
#   cli-slow  CLI neodpovídá, API ano → jen log (#1565, #1834: Docker běží, CLI zdržuje paměť)
#   wait      daemon ani API, zatím méně než $Needed průchodů za sebou (#1565)
#   restart   `sudo -n systemctl restart docker`
#   held      restart hlídačem byl před méně než $MinRestartMinutes → jen upozornění incidentu
function Resolve-ServerDockerAction {
    param(
        [bool]$InfoOk,
        [bool]$ApiOk,
        [int]$Streak,
        $LastRestart,
        [Parameter(Mandatory)][DateTime]$UtcNow,
        [int]$Needed = 2,
        [double]$MinRestartMinutes = 30
    )
    if ($ApiOk) { return $(if ($InfoOk) { 'ok' } else { 'cli-slow' }) }
    if ($InfoOk) { return 'ok' }
    if ($Streak -lt $Needed) { return 'wait' }
    $last = ConvertTo-UtcDateTime $LastRestart
    if ($last -and ((ConvertTo-UtcDateTime $UtcNow) - $last).TotalMinutes -lt $MinRestartMinutes) { return 'held' }
    'restart'
}

# Stav a počet restartů kontejnerů z `docker inspect --format '<služba> {{.State.Status}} {{.RestartCount}}'` →
# States (služba → stav: running, restarting, exited, created, paused, dead) a Restarts (služba →
# RestartCount). Čistá funkce kvůli testům.
function ConvertFrom-ServiceStates([AllowEmptyString()][AllowNull()][string]$Text) {
    $states = @{}
    $restarts = @{}
    foreach ($line in "$Text" -split "`r?`n") {
        $parts = $line.Trim() -split '\s+'
        if ($parts.Count -ne 3 -or -not $parts[0]) { continue }
        $states[$parts[0]] = $parts[1]
        $count = 0
        if ([int]::TryParse($parts[2], [ref]$count)) { $restarts[$parts[0]] = $count }
    }
    [pscustomobject]@{ States = $states; Restarts = $restarts }
}

# Drží služba Gateway IB Gateway v běhu? `saved` z `python -m gexlens_engine.instance gateway`
# (gateway_state.json, #1850); $null = nic uloženého nebo soubor nejde přečíst. Čistá funkce.
function Test-GatewayHeld($Saved) { [bool]($Saved -and "$($Saved.state)" -eq 'running') }

# Problémy serveru v jednom průchodu hlídače (#1806) — čistá funkce kvůli testům; texty jdou do
# upozornění po jednom na výstup (volající je sbírá `@(…)`), nic = vše v pořádku.
#   $InfoOk, $ApiOk     jako u Resolve-ServerDockerAction
#   $Containers         služba → stav (States z ConvertFrom-ServiceStates); $null = `docker ps`
#                       neodpověděl
#   $Restarts           služba → RestartCount teď; $PreviousRestarts totéž z minulého průchodu.
#                       Nárůst = Docker kontejner od minulého průchodu restartoval (pád). Smyčku
#                       restartů stav `restarting` skoro nikdy neukáže: Docker vynuluje prodlevu
#                       restartu, když kontejner běžel ≥ 10 s. Nový kontejner (nasazení) má počet
#                       0, pokles proto nevadí. Upozornění až po 2 průchodech za sebou = pád
#                       v dvou pětiminutových oknech po sobě (Resolve-ServerIncident)
#   $GatewayExpected    IB Gateway má běžet: Test-GatewayHeld; prohlížení, vypnuté IBKR a čekání na
#                       přihlášení ji zastavují úmyslně (#1850). `ops` běží jen jako úloha (`docker
#                       compose run`, profil ops), `ib-gateway-init` jen před startem Gateway
#   $EngineAgeMinutes   stáří posledního stavu enginu v API v minutách; $null = nekontroluje se
#                       (prohlížení, zavřený trh), +∞ = API od startu stav enginu nemá
function Get-ServerProblems {
    param(
        [bool]$InfoOk,
        [bool]$ApiOk,
        [AllowNull()][hashtable]$Containers,
        [AllowNull()][hashtable]$Restarts,
        [AllowNull()][hashtable]$PreviousRestarts,
        [bool]$GatewayExpected,
        $EngineAgeMinutes = $null,
        [double]$StaleMinutes = 3
    )
    if (-not $InfoOk) {
        if ($ApiOk) { return }  # cli-slow: Docker běží, stav kontejnerů teď zjistit nejde
        return 'Docker neodpovídá (docker info ani API :8010)'
    }
    if ($null -eq $Containers) { return 'Docker: docker ps neodpovídá (engine Dockeru stojí?)' }
    $problems = [System.Collections.Generic.List[string]]::new()
    $expected = @('postgres', 'api', 'engine', 'news-engine', 'frontend') + @(if ($GatewayExpected) { 'ib-gateway' })
    foreach ($service in $expected) {
        $state = if ($Containers.ContainsKey($service)) { "$($Containers[$service])" } else { '' }
        if ($state -eq 'running') {
            if ($Restarts -and $PreviousRestarts -and $Restarts.ContainsKey($service) -and $PreviousRestarts.ContainsKey($service)) {
                $delta = [int]$Restarts[$service] - [int]$PreviousRestarts[$service]
                if ($delta -gt 0) { $problems.Add("kontejner $service od minulé kontroly $($delta)× restartoval (pád)") }
            }
            continue
        }
        $problems.Add($(if ($state) { "kontejner $($service): $state" } else { "kontejner $service chybí" }))
    }
    if (-not $ApiOk -and $Containers['api'] -eq 'running') {
        $problems.Add('API :8010 neodpovídá, kontejner api přitom běží')
    }
    if ($ApiOk -and $null -ne $EngineAgeMinutes -and $Containers['engine'] -eq 'running' -and [double]$EngineAgeMinutes -gt $StaleMinutes) {
        $problems.Add($(if ([double]::IsInfinity([double]$EngineAgeMinutes)) { 'engine běží, ale API od něj stav nemá' }
                else { "engine běží, ale stav do API neposlal $([math]::Round([double]$EngineAgeMinutes)) min" }))
    }
    $problems.ToArray()
}

# Krok incidentu hlídače serveru (#1806) — čistá funkce kvůli testům. Incident začíná prvním
# průchodem s problémem a končí prvním průchodem bez něj. Upozornění jedno na incident, až po
# $Needed průchodech za sebou (#1565) a jen při otevřeném trhu (AGENTS.md: zavřený trh = jen log);
# problém, který trvá přes otevření trhu, se ohlásí po otevření. Konec dostane, kdo dostal
# začátek, i při zavřeném trhu: není to upozornění na chybějící data a výpadek ohlášený před
# zavírkou by jinak zůstal bez konce celý víkend. $Saved = uložený incident (since, streak,
# alerted) nebo $null. Vrací Action, Notify (poslat upozornění) a Incident (nový stav; $null = žádný):
#   ok        bez problému a bez incidentu
#   start     první průchod s problémem (jen log)
#   wait      ještě méně než $Needed průchodů za sebou
#   closed    trh zavřený → jen log
#   alert     upozornění na výpadek (Notify)
#   ongoing   výpadek trvá, upozornění už odešlo
#   resolved  konec incidentu; Notify, když odešlo upozornění na začátek
function Resolve-ServerIncident {
    param(
        $Saved,
        [AllowEmptyCollection()][string[]]$Problems = @(),
        [bool]$MarketClosed,
        [Parameter(Mandatory)][DateTime]$UtcNow,
        [int]$Needed = 2
    )
    $active = @($Problems | Where-Object { $_ })
    $alerted = [bool]($Saved -and $Saved.alerted)
    if ($active.Count -eq 0) {
        $action = if ($Saved) { 'resolved' } else { 'ok' }
        return [pscustomobject]@{ Action = $action; Notify = $alerted; Incident = $null }
    }
    $since = if ($Saved -and $Saved.since) { ConvertTo-UtcDateTime $Saved.since } else { ConvertTo-UtcDateTime $UtcNow }
    $streak = if ($Saved) { [int]$Saved.streak + 1 } else { 1 }
    $action = if ($alerted) { 'ongoing' }
    elseif ($streak -lt $Needed) { if ($Saved) { 'wait' } else { 'start' } }
    elseif ($MarketClosed) { 'closed' }
    else { 'alert' }
    $incident = [pscustomobject]@{ since = $since; streak = $streak; alerted = ($alerted -or $action -eq 'alert'); problems = $active }
    [pscustomobject]@{ Action = $action; Notify = ($action -eq 'alert'); Incident = $incident }
}

# Text upozornění hlídače serveru (#1806) — čistá funkce kvůli testům. Začíná „Server:“, aby šel
# odlišit od hlídače PC (oba posílají téma Noční údržba). $RoleAction z Resolve-RoleAction.
#   down       výpadek od $Since: $Problems
#   up         konec výpadku od $Since
#   restarted      hlídač restartoval Docker; $Summary = problémy po restartu ('' = vše běží)
#   failed         Docker nenaběhl ani po restartu
#   restart-error  restart se nepodařilo spustit (`sudo -n` selhal); $Summary = kód a chyba
function Format-ServerWatchdogMessage {
    param(
        [Parameter(Mandatory)][ValidateSet('down', 'up', 'restarted', 'failed', 'restart-error')][string]$Kind,
        [Parameter(Mandatory)][ValidateSet('run', 'docker-only', 'run-alert')][string]$RoleAction,
        [string]$Since,
        [AllowEmptyCollection()][string[]]$Problems = @(),
        [string]$Summary,
        [bool]$GatewayExpected,
        [string]$RoleError
    )
    $text = switch ($Kind) {
        'down' { "Server: výpadek od $Since — $($Problems -join '; ')." }
        'up' { "Server: výpadek od $Since skončil, kontejnery a API běží." }
        'restarted' {
            "Server: hlídač restartoval Docker, daemon ani API neodpovídaly od $Since. Po restartu: " +
                $(if ($Summary) { $Summary } else { 'kontejnery a API běží' }) + '.' +
                $(if ($GatewayExpected) { ' IB Gateway spustí služba Gateway do 5 min, přijde push IB Key.' } else { '' })
        }
        'failed' {
            "Server: Docker nenaběhl ani po restartu hlídačem (výpadek od $Since). " +
                'Další restart nejdřív za 30 min; zkontroluj server přes SSH.'
        }
        'restart-error' {
            "Server: Docker ani API neodpovídají od $Since a restart Dockeru se nepodařilo spustit ($Summary). " +
                'Zkontroluj server přes SSH a pravidlo sudo z bootstrap.sh; další pokus nejdřív za 30 min.'
        }
    }
    if ($RoleAction -eq 'docker-only') { $text += ' Server je v prohlížení, sběr na něm neběží.' }
    if ($RoleAction -eq 'run-alert') { $text += " Pozor: $RoleError — hlídám jako aktivní stroj." }
    $text
}

# Tabulky, které po zásahu zmizely nebo jim ubylo víc než MaxDropShare řádků —
# prázdné pole = beze ztráty. Smazaný datový disk WSL = prázdné nebo chybějící
# tabulky; malý pokles je běžný (přepočty DELETE+INSERT: news_model_stats,
# track_record, sentiment_waves…), proto výchozí práh polovina. -MaxDropShare 0
# vrátí každý pokles (jen do logu). Nové tabulky a přírůstky jsou v pořádku.
function Compare-PgRowCounts([hashtable]$Before, [hashtable]$After, [double]$MaxDropShare = 0.5) {
    @(foreach ($table in ($Before.Keys | Sort-Object)) {
        if (-not $After.ContainsKey($table)) { "$table (chybí)" }
        elseif ($After[$table] -lt $Before[$table] -and $After[$table] -le $Before[$table] * (1 - $MaxDropShare)) {
            "$table ($($Before[$table]) → $($After[$table]))"
        }
    })
}
