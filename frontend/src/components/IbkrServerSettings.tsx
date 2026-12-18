/** Settings → „IBKR na serveru“ (#2027, ADR-0063 body 8 a 11): přepínač, stav IB Gateway
a tlačítko přihlášení.

Sekce je jen na stroji se službou Gateway (`gateway_state` v `GET /instance` není `null`,
dnes server). Přepínač je nastavení stroje a požadavek přihlášení patří pod `/instance*`:
API obojí pouští i v roli prohlížení (#1848), proto sekce neleží ve `WriteGuard`.
Stav zapisuje služba Gateway na hostiteli a API se o změně nedozví, takže se `/instance`
čte při otevření a pak každých 5 s, dokud jsou Settings otevřené (Rozhodnuto 18. 12.: 1 A).
Tlačítko Přihlásit čeká i na otevřený požadavek: API by ho vrátilo beze změny (#1848).
*/
import { useEffect, useState } from 'react'
import { fetchInstance, requestIbkrLogin } from '../api/instance'
import type { GatewayState, InstanceInfo, InstanceRequest } from '../api/instance'
import { putSetting } from '../api/settings'
import { writeErrorText } from '../api/write'

const INSTANCE_POLL_MS = 5_000

/** Pushů IB Key v jednom kole loginu (`$MaxPushes` v `scripts/lib/DockerHost.ps1`, #1976) */
const GATEWAY_MAX_PUSHES = 3

/** Kdy má smysl nové přihlášení (Rozhodnuto 18. 12.: 2 A): Gateway přihlášená není.
V `login` začne nové kolo a předchozí push propadne (#1992). */
const LOGIN_REASONS = new Set(['login', 'awaiting_login', 'unresponsive', 'error'])

const TOKEN_MISSING = 'Přihlášení potřebuje API token — zadej ho v sekci Záloha.'

const CONFIRM_OFF = `Vypnout IBKR na serveru?

Gateway se zastaví, server pojede jen přes tasty.`
const CONFIRM_ON = `Zapnout IBKR na serveru?

Gateway se spustí a na telefon přijde push IB Key — měj ho po ruce.`
const CONFIRM_LOGIN = `Přihlásit IBKR na serveru?

Gateway se spustí znovu a na telefon přijde push IB Key — měj ho po ruce. Předchozí nepotvrzený push propadne.`

/** Čas z ISO v místním čase: „17. 12. 23:50“; `todayShort` = dnes jen hodina („0:12“). */
function stamp(iso: string, todayShort = false): string {
  const date = new Date(iso)
  if (Number.isNaN(date.getTime())) return iso
  const time = date.toLocaleTimeString('cs-CZ', { hour: 'numeric', minute: '2-digit' })
  if (todayShort && date.toDateString() === new Date().toDateString()) return time
  return `${date.getDate()}. ${date.getMonth() + 1}. ${time}`
}

/** Texty stavů Gateway (Rozhodnuto 18. 12.: 3). */
function gatewayText(gateway: GatewayState): string {
  switch (gateway.reason) {
    case 'active':
      return 'běží, přihlášená'
    case 'login':
      return `přihlašuje se — potvrď push IB Key na telefonu (push ${gateway.pushes}/${GATEWAY_MAX_PUSHES})`
    case 'awaiting_login':
      return 'čeká na přihlášení — IB Key nepotvrzen ani na 3. pokus, server jede přes tasty'
    case 'unresponsive':
      // `liveness_at` drží restart kvůli živosti, po kterém API Gateway neodpovědělo (#1992)
      return gateway.liveness_at !== null
        ? 'restart nepomohl — přihlas ji znovu'
        : 'neodpovídá — při otevřeném trhu ji služba po 10 min restartuje'
    case 'ibkr_off':
      return 'stojí — IBKR na serveru je vypnuté'
    case 'viewer':
      return 'stojí — stroj jen prohlíží, IBKR drží aktivní stroj'
    case 'error':
      return `chyba služby: ${gateway.detail ?? 'bez detailu'}`
    default:
      return `${gateway.state} / ${gateway.reason}`
  }
}

function requestText(request: InstanceRequest): string {
  switch (request.state) {
    case 'pending':
      return `odesláno ${stamp(request.requested_at, true)} — čeká na službu Gateway`
    case 'running':
      return `probíhá: ${request.detail ?? 'služba Gateway požadavek převzala'}`
    case 'done':
      return `hotovo ${stamp(request.updated_at, true)}: ${request.detail ?? 'IBKR na serveru přihlášené'}`
    case 'failed':
      return `selhalo ${stamp(request.updated_at, true)}: ${request.detail ?? 'bez detailu'}`
  }
}

/** Proč tlačítko Přihlásit nejde; `null` = jde. */
function loginBlocked(info: InstanceInfo, gateway: GatewayState, hasToken: boolean): string | null {
  if (gateway.reason === 'viewer') return 'Stroj jen prohlíží — Gateway běží jen na aktivním stroji'
  if (info.ibkrOnServer === false || gateway.reason === 'ibkr_off')
    return 'IBKR na serveru je vypnuté — nejdřív zapni přepínač'
  const request = info.lastRequest
  if (
    request?.kind === 'ibkr_login' &&
    (request.state === 'pending' || request.state === 'running')
  )
    return 'Přihlášení už běží — průběh je pod tlačítkem'
  if (gateway.reason === 'active')
    return 'Gateway je přihlášená — nové přihlášení by ji odpojilo a poslalo push IB Key'
  if (!LOGIN_REASONS.has(gateway.reason)) return `Přihlášení teď nejde (stav ${gateway.reason})`
  if (!hasToken) return TOKEN_MISSING
  return null
}

export function IbkrServerSettings({ hasToken }: { hasToken: boolean }) {
  const [info, setInfo] = useState<InstanceInfo | null>(null)
  const [loadFailed, setLoadFailed] = useState(false)
  const [busy, setBusy] = useState(false)
  const [note, setNote] = useState<string | null>(null)
  // Každé zvýšení = nové čtení `/instance`; odpověď staršího čtení se zahodí (cleanup)
  const [refresh, setRefresh] = useState(0)
  const reload = () => setRefresh((count) => count + 1)

  useEffect(() => {
    let cancelled = false
    fetchInstance().then(
      (next) => {
        if (cancelled) return
        setInfo(next)
        setLoadFailed(false)
      },
      () => {
        if (!cancelled) setLoadFailed(true)
      },
    )
    return () => {
      cancelled = true
    }
  }, [refresh])

  // Na stroji s Gatewayí stav každých 5 s; do první odpovědi také (výpadek sítě při otevření
  // by jinak sekci schoval až do dalšího otevření Settings). PC po první odpovědi dál nečte.
  const polling = info === null || info.gatewayState !== null
  useEffect(() => {
    if (!polling) return
    const timer = window.setInterval(() => setRefresh((count) => count + 1), INSTANCE_POLL_MS)
    return () => window.clearInterval(timer)
  }, [polling])

  if (info === null || info.gatewayState === null) return null
  const gateway = info.gatewayState
  const switchOn = info.ibkrOnServer

  const run = (action: () => Promise<unknown>, fallback: string) => {
    setBusy(true)
    setNote(null)
    void action()
      .then(reload)
      .catch((error: unknown) =>
        setNote(writeErrorText(error, error instanceof Error ? error.message : fallback)),
      )
      .finally(() => setBusy(false))
  }

  const toggle = (next: boolean) => {
    if (!window.confirm(next ? CONFIRM_ON : CONFIRM_OFF)) return
    run(() => putSetting('ibkr_on_server', next), 'Uložení přepínače selhalo.')
  }

  const login = () => {
    if (!window.confirm(CONFIRM_LOGIN)) return
    run(requestIbkrLogin, 'Požadavek přihlášení selhal.')
  }

  const blocked = loginBlocked(info, gateway, hasToken)
  const request = info.lastRequest?.kind === 'ibkr_login' ? info.lastRequest : null

  return (
    <section aria-label="IBKR na serveru">
      <h2>IBKR na serveru</h2>
      <div className="setting-row">
        <label>
          <input
            type="checkbox"
            aria-label="IBKR na serveru"
            checked={switchOn !== false}
            disabled={switchOn === null || busy}
            onChange={(event) => toggle(event.target.checked)}
          />
          {switchOn === null
            ? 'Přepínač nejde přečíst'
            : `IBKR na serveru: ${switchOn ? 'zapnuto' : 'vypnuto'}`}
        </label>
        <p className="muted setting-help">
          Vypnuto = server jede jen přes tasty a na telefon nechodí žádosti o IB Key. Server jede na
          druhém username; market data z IBKR bere až po zaplacení jeho subskripce.
        </p>
      </div>
      <p data-testid="gateway-state">
        Gateway: {gatewayText(gateway)}
        {gateway.changed_at !== null ? ` · od ${stamp(gateway.changed_at)}` : ''}
      </p>
      {loadFailed && (
        <p className="muted" role="status">
          Stav nejde obnovit — ukazuje poslední načtený.
        </p>
      )}
      <button
        type="button"
        disabled={blocked !== null || busy}
        title={blocked ?? undefined}
        onClick={login}
      >
        Přihlásit IBKR na serveru
      </button>
      {!hasToken && <p className="muted">{TOKEN_MISSING}</p>}
      {request !== null && (
        <p className="muted" data-testid="ibkr-login-request">
          Poslední přihlášení: {requestText(request)}
        </p>
      )}
      {note !== null && <p role="alert">{note}</p>}
    </section>
  )
}
