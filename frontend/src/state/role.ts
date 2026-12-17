/** Role stroje v klientu (#1853, ADR-0063 bod 2): jediný zdroj pro strážce zápisu a banner.

Roli nesou `/status` i WS `status` (API ji čte ze souboru stroje, #1848) a `AppState` ji sem
předává s každým stavem. Odmítnutý zápis (409 z API v roli prohlížení, `api/write.ts`) ji
nastaví hned, ještě před dalším stavem; nejpozději další stav z API (do minuty) platí znovu.
Neznámá role (API před F16, nečitelný soubor stroje) zápis nevypíná: rozhoduje API.

Modul, ne React stav: 409 přichází z obalu API mimo komponenty (vzor `backupRun.ts`).
*/
import { useSyncExternalStore } from 'react'

export type MachineRole = 'active' | 'viewer'

export interface RoleSnapshot {
  role: MachineRole | null
  /** Adresa aktivního stroje: `active_url` z odpovědi 409 nebo `peer_url` z `/instance`. */
  activeUrl: string | null
}

/** Tooltip vypnutého zápisového prvku i text hlášky po odmítnutém zápisu. */
export const VIEWER_WRITE_TITLE = 'Tento stroj jen prohlíží — zapisuj na aktivním stroji'

const INITIAL: RoleSnapshot = { role: null, activeUrl: null }
let current: RoleSnapshot = INITIAL
const listeners = new Set<() => void>()

function update(patch: Partial<RoleSnapshot>): void {
  const next = { ...current, ...patch }
  if (next.role === current.role && next.activeUrl === current.activeUrl) return
  current = next
  for (const listener of listeners) listener()
}

function parseRole(value: unknown): MachineRole | null {
  return value === 'active' || value === 'viewer' ? value : null
}

/** Role z `/status` nebo WS `status`; chybějící pole = neznámá role. */
export function applyStatusRole(value: unknown): void {
  update({ role: parseRole(value) })
}

/** API odmítlo zápis, protože stroj prohlíží (409 s `role: viewer`). */
export function applyViewerRejection(activeUrl: string | null): void {
  update(activeUrl === null ? { role: 'viewer' } : { role: 'viewer', activeUrl })
}

/** `peer_url` z `/instance` (banner si ji načte, když adresu ještě nezná). */
export function setActiveUrl(url: string | null): void {
  update({ activeUrl: url })
}

export function subscribeRole(listener: () => void): () => void {
  listeners.add(listener)
  return () => listeners.delete(listener)
}

export function roleSnapshot(): RoleSnapshot {
  return current
}

/** Jen pro testy: modul přežívá mezi testy, stav ne. */
export function resetRole(): void {
  current = INITIAL
  for (const listener of listeners) listener()
}

/** Text po neúspěšném zápisu u klientů, které chybu nevracejí (deník, PlayBook): odmítnutí
v prohlížení přepne roli dřív, než klient vrátí `false`, takže tady platí už nová role. */
export function writeFailureText(fallback: string): string {
  return current.role === 'viewer' ? VIEWER_WRITE_TITLE : fallback
}

export function useMachineRole(): RoleSnapshot {
  return useSyncExternalStore(subscribeRole, roleSnapshot)
}

export interface WriteGuard {
  canWrite: boolean
  /** Tooltip vypnutého prvku; `undefined` = zápis povolený (prvek si nechá vlastní). */
  title: string | undefined
}

const ALLOWED: WriteGuard = { canWrite: true, title: undefined }
const BLOCKED: WriteGuard = { canWrite: false, title: VIEWER_WRITE_TITLE }

/** Strážce zápisu (#1853): pohledy jen předají `disabled={!canWrite}` a `title`. */
export function useCanWrite(): WriteGuard {
  return useMachineRole().role === 'viewer' ? BLOCKED : ALLOWED
}
