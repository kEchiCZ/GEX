/** Stav stroje z `GET /instance` (#1848, #1853, #2027): jediný klient `/instance` v UI.

Roli UI bere ze `/status`; odsud banner prohlížení bere adresu druhého stroje a sekce
Settings → „IBKR na serveru“ stav IB Gateway (`gateway_state` zapisuje služba Gateway na
serveru, #1850), přepínač a průběh požadavku přihlášení (`last_request`, #1992).
Blok Stroj (F20 #1852) sem přidá zbytek. */
import { API_BASE } from '../config'
import { tokenHeaders } from './apiToken'
import { apiWrite } from './write'

/** Bezpečný odkaz: jen http(s), jinak `null` (adresa jde do `href`). */
export function safePeerUrl(value: unknown): string | null {
  if (typeof value !== 'string') return null
  try {
    const url = new URL(value)
    return url.protocol === 'https:' || url.protocol === 'http:' ? url.toString() : null
  } catch {
    return null
  }
}

/** Stav IB Gateway z `gateway_state.json` (#1850, #1976, #1992; výčet důvodů `GatewayReason`
v `engine/src/gexlens_engine/instance.py`). */
export interface GatewayState {
  state: string
  reason: string
  detail: string | null
  /** Počet startů Gateway v kole loginu, každý = jeden push IB Key */
  pushes: number
  /** Restart kvůli živosti, po kterém API Gateway ještě neodpovědělo (ISO UTC) */
  liveness_at: string | null
  /** Poslední změna stavu (ISO UTC) */
  changed_at: string | null
}

export type RequestState = 'pending' | 'running' | 'done' | 'failed'

/** Požadavek z UI pro úlohu hostitele (`data/local/requests/`, #1848). */
export interface InstanceRequest {
  id: string
  kind: string
  state: RequestState
  requested_at: string
  updated_at: string
  detail: string | null
}

export interface InstanceInfo {
  peerUrl: string | null
  /** Přepínač „IBKR na serveru“; `null` = soubor stroje nejde přečíst */
  ibkrOnServer: boolean | null
  /** `null` = stroj nemá službu Gateway (PC) */
  gatewayState: GatewayState | null
  lastRequest: InstanceRequest | null
}

const REQUEST_STATES: readonly string[] = ['pending', 'running', 'done', 'failed']

function text(value: unknown): string | null {
  return typeof value === 'string' ? value : null
}

function record(value: unknown): Record<string, unknown> | null {
  return typeof value === 'object' && value !== null ? (value as Record<string, unknown>) : null
}

function parseGateway(value: unknown): GatewayState | null {
  const raw = record(value)
  if (raw === null || typeof raw.state !== 'string' || typeof raw.reason !== 'string') return null
  return {
    state: raw.state,
    reason: raw.reason,
    detail: text(raw.detail),
    pushes: typeof raw.pushes === 'number' ? raw.pushes : 0,
    liveness_at: text(raw.liveness_at),
    changed_at: text(raw.changed_at),
  }
}

function parseRequest(value: unknown): InstanceRequest | null {
  const raw = record(value)
  if (raw === null || typeof raw.id !== 'string' || typeof raw.kind !== 'string') return null
  if (typeof raw.state !== 'string' || !REQUEST_STATES.includes(raw.state)) return null
  return {
    id: raw.id,
    kind: raw.kind,
    state: raw.state as RequestState,
    requested_at: text(raw.requested_at) ?? '',
    updated_at: text(raw.updated_at) ?? '',
    detail: text(raw.detail),
  }
}

/** Stav stroje; chyba HTTP nebo sítě se propustí (volající ji ukáže nebo sekci skryje). */
export async function fetchInstance(): Promise<InstanceInfo> {
  const response = await fetch(`${API_BASE}/instance`)
  if (!response.ok) throw new Error(`Stav stroje nejde načíst: HTTP ${response.status}`)
  const payload = record(await response.json()) ?? {}
  return {
    peerUrl: safePeerUrl(payload.peer_url),
    ibkrOnServer: typeof payload.ibkr_on_server === 'boolean' ? payload.ibkr_on_server : null,
    gatewayState: parseGateway(payload.gateway_state),
    lastRequest: parseRequest(payload.last_request),
  }
}

/** `peer_url` stroje; `null` = nenastavená, neplatná nebo API nedostupné. */
export async function fetchPeerUrl(): Promise<string | null> {
  try {
    return (await fetchInstance()).peerUrl
  } catch {
    return null
  }
}

/** Požadavek nového přihlášení IB Gateway (#1992): službu Gateway probudí zápis souboru
požadavku, průběh je pak v `last_request`. Za tokenem; API ho pouští i v prohlížení
(`/instance*`, #1848), čekající požadavek vrátí beze změny. */
export async function requestIbkrLogin(): Promise<InstanceRequest> {
  const response = await apiWrite(`${API_BASE}/instance/requests`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', ...tokenHeaders() },
    body: JSON.stringify({ kind: 'ibkr_login' }),
  })
  if (response.status === 401) {
    throw new Error('API token nesedí — zkontroluj ho v sekci Záloha.')
  }
  if (!response.ok) throw new Error(`Požadavek přihlášení selhal: HTTP ${response.status}`)
  const request = parseRequest(await response.json())
  if (request === null) throw new Error('Požadavek přihlášení: neplatná odpověď API')
  return request
}
