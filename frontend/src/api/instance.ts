/** Stav stroje z `GET /instance` (#1848, #1853). Roli UI bere ze `/status`; tady jen adresa
druhého stroje pro banner prohlížení. Blok Stroj (F20 #1852) sem přidá zbytek. */
import { API_BASE } from '../config'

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

/** `peer_url` stroje; `null` = nenastavená, neplatná nebo API nedostupné. */
export async function fetchPeerUrl(): Promise<string | null> {
  try {
    const response = await fetch(`${API_BASE}/instance`)
    if (!response.ok) return null
    const payload = (await response.json()) as { peer_url?: unknown }
    return safePeerUrl(payload.peer_url)
  } catch {
    return null
  }
}
