/** Settings → „IBKR na serveru“ (#2027): přepínač, stav Gateway, přihlášení a role prohlížení. */
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, expect, test, vi } from 'vitest'
import { IbkrServerSettings } from './IbkrServerSettings'
import { SettingsView } from './SettingsView'
import { saveApiToken } from '../api/apiToken'
import { AppStateProvider } from '../state/AppState'
import { resetRole } from '../state/role'
import { isWriteDisabled, setMachineRole } from '../test/viewer'

interface Call {
  method: string
  url: string
  headers: Record<string, string>
  body: unknown
}

const ACTIVE = {
  state: 'running',
  reason: 'active',
  detail: null,
  pushes: 0,
  push_at: '2026-12-17T22:45:16Z',
  alerted: false,
  liveness_at: null,
  changed_at: '2026-12-17T22:50:31Z',
}

const DONE_REQUEST = {
  id: 'r1',
  kind: 'ibkr_login',
  state: 'done',
  requested_at: '2026-12-14T10:37:14Z',
  updated_at: '2026-12-14T10:40:31Z',
  detail: 'IBKR na serveru přihlášené',
}

const INSTANCE_POLL_MS = 5_000
const TOKEN_MISSING = 'Přihlášení potřebuje API token — zadej ho v sekci Záloha.'

let instance: Record<string, unknown>
let calls: Call[]
// Kolik dalších čtení `/instance` selže (výpadek sítě)
let instanceFailures = 0

/** Čas tak, jak ho ukazuje sekce (místní pásmo běhu testu): den a hodina. */
function localStamp(iso: string): string {
  const date = new Date(iso)
  const time = date.toLocaleTimeString('cs-CZ', { hour: 'numeric', minute: '2-digit' })
  return `${date.getDate()}. ${date.getMonth() + 1}. ${time}`
}

function json(payload: unknown, status = 200): Response {
  return new Response(JSON.stringify(payload), { status })
}

beforeEach(() => {
  instance = {
    role: 'active',
    peer_url: null,
    ibkr_on_server: true,
    gateway_state: ACTIVE,
    last_request: DONE_REQUEST,
    errors: {},
  }
  calls = []
  instanceFailures = 0
  const fetchMock = vi.fn(async (input: string, init?: RequestInit) => {
    const method = init?.method ?? 'GET'
    const headers = (init?.headers ?? {}) as Record<string, string>
    const body = typeof init?.body === 'string' ? (JSON.parse(init.body) as unknown) : undefined
    calls.push({ method, url: input, headers, body })
    if (input === '/api/instance') {
      if (instanceFailures > 0) {
        instanceFailures -= 1
        throw new TypeError('síť nedostupná')
      }
      return json(instance)
    }
    if (method === 'PUT' && input === '/api/settings/ibkr_on_server') {
      // Služba Gateway na zápis souboru stroje zastaví nebo spustí kontejner (#1850)
      const on = (body as { value: boolean }).value
      instance = {
        ...instance,
        ibkr_on_server: on,
        gateway_state: on
          ? { ...ACTIVE, reason: 'login', detail: 'push IB Key 1/3', pushes: 1 }
          : { ...ACTIVE, state: 'stopped', reason: 'ibkr_off' },
      }
      return json({ key: 'ibkr_on_server', value: on })
    }
    if (method === 'POST' && input === '/api/instance/requests') {
      if (headers['X-GEXLens-Token'] !== 'tajny-token') return json({ detail: 'token' }, 401)
      const request = {
        id: 'r2',
        kind: 'ibkr_login',
        state: 'pending',
        requested_at: new Date().toISOString(),
        updated_at: new Date().toISOString(),
        detail: null,
      }
      instance = { ...instance, last_request: request }
      return json(request, 201)
    }
    // Ostatní volání Settings (nastavení, notifikace…): API nedostupné, jako v settings.test
    throw new TypeError('API v testu nedostupné')
  })
  vi.stubGlobal('fetch', fetchMock)
  saveApiToken('tajny-token')
})

afterEach(() => {
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
  vi.useRealTimers()
  saveApiToken('')
  resetRole()
})

const instanceGets = () => calls.filter((call) => call.url === '/api/instance').length

function gatewayLine(): string {
  return screen.getByTestId('gateway-state').textContent ?? ''
}

function loginButton(): HTMLButtonElement {
  return screen.getByRole('button', { name: 'Přihlásit IBKR na serveru' })
}

test('bez gateway_state (PC) se sekce neukáže a stav se dál nečte', async () => {
  vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] })
  instance = { ...instance, gateway_state: null, last_request: null }
  render(<IbkrServerSettings hasToken />)
  await waitFor(() => expect(instanceGets()).toBe(1))
  // Odpověď (`null` Gateway) musí dojít do stavu, jinak by čtení do první odpovědi běželo dál
  await act(() => new Promise((resolve) => setTimeout(resolve, 0)))
  expect(screen.queryByRole('region', { name: 'IBKR na serveru' })).toBeNull()
  expect(screen.queryByRole('checkbox', { name: 'IBKR na serveru' })).toBeNull()
  act(() => vi.advanceTimersByTime(INSTANCE_POLL_MS * 3))
  expect(instanceGets()).toBe(1)
})

test.each([
  [ACTIVE, 'běží, přihlášená'],
  [
    { ...ACTIVE, reason: 'login', detail: 'push IB Key 2/3', pushes: 2 },
    'přihlašuje se — potvrď push IB Key na telefonu (push 2/3)',
  ],
  [
    { ...ACTIVE, state: 'stopped', reason: 'awaiting_login', pushes: 3 },
    'čeká na přihlášení — IB Key nepotvrzen ani na 3. pokus, server jede přes tasty',
  ],
  [
    { ...ACTIVE, reason: 'unresponsive' },
    'neodpovídá — při otevřeném trhu ji služba po 10 min restartuje',
  ],
  [
    { ...ACTIVE, reason: 'unresponsive', liveness_at: '2026-12-17T23:00:00Z' },
    'restart nepomohl — přihlas ji znovu',
  ],
  [{ ...ACTIVE, state: 'stopped', reason: 'ibkr_off' }, 'stojí — IBKR na serveru je vypnuté'],
  [
    { ...ACTIVE, state: 'stopped', reason: 'viewer' },
    'stojí — stroj jen prohlíží, IBKR drží aktivní stroj',
  ],
  [
    { ...ACTIVE, reason: 'error', detail: 'docker compose start selhal' },
    'chyba služby: docker compose start selhal',
  ],
])('stav Gateway %#: text s časem změny', async (gateway, text) => {
  instance = { ...instance, gateway_state: gateway }
  render(<IbkrServerSettings hasToken />)
  await screen.findByTestId('gateway-state')
  expect(gatewayLine()).toContain(`Gateway: ${text}`)
  expect(gatewayLine()).toMatch(/ · od \d+\. \d+\. \d+:\d\d$/)
})

test('tlačítko Přihlásit jde, jen když Gateway přihlášená není (Rozhodnuto 18. 12.: 2 A)', async () => {
  const cases: [Record<string, unknown>, boolean, RegExp | null][] = [
    [ACTIVE, false, /Gateway je přihlášená/],
    [{ ...ACTIVE, reason: 'login', pushes: 1 }, true, null],
    [{ ...ACTIVE, state: 'stopped', reason: 'awaiting_login' }, true, null],
    [{ ...ACTIVE, reason: 'unresponsive' }, true, null],
    [{ ...ACTIVE, reason: 'error', detail: 'x' }, true, null],
    [{ ...ACTIVE, state: 'stopped', reason: 'ibkr_off' }, false, /vypnuté/],
    [{ ...ACTIVE, state: 'stopped', reason: 'viewer' }, false, /prohlíží/],
  ]
  for (const [gateway, enabled, title] of cases) {
    instance = { ...instance, gateway_state: gateway }
    const view = render(<IbkrServerSettings hasToken />)
    await screen.findByTestId('gateway-state')
    expect(loginButton().disabled, String(gateway.reason)).toBe(!enabled)
    if (title !== null) expect(loginButton().title).toMatch(title)
    view.unmount()
  }
})

test('Přihlásit po potvrzení pošle požadavek s tokenem a ukáže průběh', async () => {
  const confirm = vi.spyOn(window, 'confirm').mockReturnValue(true)
  instance = {
    ...instance,
    gateway_state: { ...ACTIVE, state: 'stopped', reason: 'awaiting_login', pushes: 3 },
  }
  render(<IbkrServerSettings hasToken />)
  await screen.findByTestId('gateway-state')
  expect(screen.getByTestId('ibkr-login-request').textContent).toBe(
    `Poslední přihlášení: hotovo ${localStamp(DONE_REQUEST.updated_at)}: IBKR na serveru přihlášené`,
  )

  fireEvent.click(loginButton())

  expect(confirm.mock.calls[0][0]).toContain('push IB Key')
  await waitFor(() =>
    expect(screen.getByTestId('ibkr-login-request').textContent).toMatch(
      /^Poslední přihlášení: odesláno \d+:\d\d — čeká na službu Gateway$/,
    ),
  )
  const post = calls.find((call) => call.method === 'POST')
  expect(post).toMatchObject({
    url: '/api/instance/requests',
    headers: { 'X-GEXLens-Token': 'tajny-token' },
    body: { kind: 'ibkr_login' },
  })
  // Otevřený požadavek: další klik by vrátil týž požadavek, tlačítko čeká
  expect(loginButton().disabled).toBe(true)
  expect(loginButton().title).toMatch(/už běží/)
})

test('průběh požadavku: probíhá a selhalo s detailem', async () => {
  instance = {
    ...instance,
    gateway_state: { ...ACTIVE, reason: 'login', pushes: 1 },
    last_request: { ...DONE_REQUEST, state: 'running', detail: 'push IB Key 1/3' },
  }
  const view = render(<IbkrServerSettings hasToken />)
  expect((await screen.findByTestId('ibkr-login-request')).textContent).toBe(
    'Poslední přihlášení: probíhá: push IB Key 1/3',
  )
  view.unmount()
  instance = {
    ...instance,
    gateway_state: { ...ACTIVE, state: 'stopped', reason: 'awaiting_login', pushes: 3 },
    last_request: { ...DONE_REQUEST, state: 'failed', detail: '3 pushe bez potvrzení' },
  }
  render(<IbkrServerSettings hasToken />)
  expect((await screen.findByTestId('ibkr-login-request')).textContent).toBe(
    `Poslední přihlášení: selhalo ${localStamp(DONE_REQUEST.updated_at)}: 3 pushe bez potvrzení`,
  )
})

test('bez tokenu tlačítko vysvětlí, kde ho zadat; neplatný token = hláška', async () => {
  instance = { ...instance, gateway_state: { ...ACTIVE, reason: 'unresponsive' } }
  const view = render(<IbkrServerSettings hasToken={false} />)
  await screen.findByTestId('gateway-state')
  expect(loginButton().disabled).toBe(true)
  expect(loginButton().title).toBe(TOKEN_MISSING)
  expect(screen.getByText(TOKEN_MISSING)).toBeDefined()
  view.unmount()

  vi.spyOn(window, 'confirm').mockReturnValue(true)
  saveApiToken('stary-token')
  render(<IbkrServerSettings hasToken />)
  await screen.findByTestId('gateway-state')
  fireEvent.click(loginButton())
  expect((await screen.findByRole('alert')).textContent).toBe(
    'API token nesedí — zkontroluj ho v sekci Záloha.',
  )
})

test('zrušené potvrzení nic neodešle', async () => {
  vi.spyOn(window, 'confirm').mockReturnValue(false)
  instance = { ...instance, gateway_state: { ...ACTIVE, reason: 'unresponsive' } }
  render(<IbkrServerSettings hasToken />)
  await screen.findByTestId('gateway-state')
  fireEvent.click(loginButton())
  fireEvent.click(screen.getByRole('checkbox', { name: 'IBKR na serveru' }))
  expect(calls.filter((call) => call.method !== 'GET')).toEqual([])
})

test('přepínač zapnuto → vypnuto → zapnuto: zápis nastavení stroje a čerstvý stav', async () => {
  vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] })
  const confirm = vi.spyOn(window, 'confirm').mockReturnValue(true)
  render(<IbkrServerSettings hasToken />)
  const toggle = (await screen.findByRole('checkbox', {
    name: 'IBKR na serveru',
  })) as HTMLInputElement
  expect(toggle.checked).toBe(true)
  expect(screen.getByText('IBKR na serveru: zapnuto')).toBeDefined()

  // Stav po zápisu přijde hned dalším čtením, ne až s dotazem po 5 s
  fireEvent.click(toggle)
  expect(confirm.mock.calls[0][0]).toContain('server pojede jen přes tasty')
  await screen.findByText('IBKR na serveru: vypnuto')
  expect(toggle.checked).toBe(false)
  expect(gatewayLine()).toContain('stojí — IBKR na serveru je vypnuté')
  expect(calls.find((call) => call.method === 'PUT')).toMatchObject({
    url: '/api/settings/ibkr_on_server',
    body: { value: false },
  })

  fireEvent.click(toggle)
  expect(confirm.mock.calls[1][0]).toContain('push IB Key')
  await screen.findByText('IBKR na serveru: zapnuto')
  expect(gatewayLine()).toContain('přihlašuje se — potvrď push IB Key na telefonu (push 1/3)')
  expect(calls.filter((call) => call.method === 'PUT').map((call) => call.body)).toEqual([
    { value: false },
    { value: true },
  ])
})

test('na serveru se stav čte každých 5 s, dokud jsou Settings otevřené', async () => {
  vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] })
  const view = render(<IbkrServerSettings hasToken />)
  await screen.findByTestId('gateway-state')
  instance = {
    ...instance,
    gateway_state: { ...ACTIVE, reason: 'login', pushes: 1, changed_at: '2026-12-18T22:10:00Z' },
  }
  act(() => vi.advanceTimersByTime(INSTANCE_POLL_MS))
  await waitFor(() => expect(gatewayLine()).toContain('přihlašuje se'))
  expect(instanceGets()).toBe(2)
  view.unmount()
  act(() => vi.advanceTimersByTime(INSTANCE_POLL_MS * 3))
  expect(instanceGets()).toBe(2)
})

test('první čtení selže: sekce se ukáže s dalším pokusem po 5 s, ne až po novém otevření', async () => {
  vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] })
  instanceFailures = 1
  render(<IbkrServerSettings hasToken />)
  await waitFor(() => expect(instanceGets()).toBe(1))
  expect(screen.queryByTestId('gateway-state')).toBeNull()
  act(() => vi.advanceTimersByTime(INSTANCE_POLL_MS))
  expect((await screen.findByTestId('gateway-state')).textContent).toContain('běží, přihlášená')
})

test('v prohlížení je sekce použitelná: přepínač mimo WriteGuard, přihlášení čeká na roli', async () => {
  instance = {
    ...instance,
    role: 'viewer',
    gateway_state: { ...ACTIVE, state: 'stopped', reason: 'viewer' },
  }
  render(
    <AppStateProvider>
      <SettingsView />
    </AppStateProvider>,
  )
  setMachineRole('viewer')
  const toggle = await screen.findByRole('checkbox', { name: 'IBKR na serveru' })
  expect(isWriteDisabled(toggle)).toBe(false)
  // Kontrola, že WriteGuard v prohlížení opravdu vypíná (sekce Engine, Alerty, Vzhled…)
  expect(document.querySelectorAll('fieldset.write-guard[disabled]').length).toBeGreaterThan(0)
  expect(loginButton().disabled).toBe(true)
  expect(loginButton().closest('fieldset')).toBeNull()
  expect(gatewayLine()).toContain('stroj jen prohlíží')
})

test('nečitelný přepínač se nehádá', async () => {
  instance = { ...instance, ibkr_on_server: null }
  render(<IbkrServerSettings hasToken />)
  const toggle = (await screen.findByRole('checkbox', {
    name: 'IBKR na serveru',
  })) as HTMLInputElement
  expect(toggle.disabled).toBe(true)
  expect(screen.getByText('Přepínač nejde přečíst')).toBeDefined()
})
