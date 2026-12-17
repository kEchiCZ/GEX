/** Obal zápisových volání API (#1853): jediná cesta pro POST, PUT, PATCH a DELETE z UI.

V roli prohlížení API zápis odmítne s 409 `{detail, role: "viewer", active_url}` (#1848).
Obal tu odpověď nepředá volajícímu jako chybu HTTP: přepne roli v klientu (`state/role.ts`,
zápisové prvky se hned vypnou a ukáže se banner) a vyhodí `ViewerWriteError` s hláškou
„Tento stroj jen prohlíží…“. Jiná 409 (duplicitní položka, běžící záloha) jde volajícímu beze
změny. Test `writeGuard.test.ts` hlídá, že žádný zápis nejde mimo tento obal.
*/
import { VIEWER_WRITE_TITLE, applyViewerRejection } from '../state/role'

export class ViewerWriteError extends Error {
  readonly activeUrl: string | null

  constructor(activeUrl: string | null) {
    super(VIEWER_WRITE_TITLE)
    this.name = 'ViewerWriteError'
    this.activeUrl = activeUrl
  }
}

export async function apiWrite(input: string, init: RequestInit): Promise<Response> {
  const response = await fetch(input, init)
  if (response.status !== 409) return response
  // Tělo jde přečíst jen jednou: u jiné 409 ho volající čte sám
  const payload = (await response
    .clone()
    .json()
    .catch(() => null)) as { role?: unknown; active_url?: unknown } | null
  if (payload?.role !== 'viewer') return response
  const activeUrl = typeof payload.active_url === 'string' ? payload.active_url : null
  applyViewerRejection(activeUrl)
  throw new ViewerWriteError(activeUrl)
}

/** Text chyby zápisu pro UI: odmítnutí v prohlížení vlastní hláškou, jinak `fallback`. */
export function writeErrorText(error: unknown, fallback: string): string {
  return error instanceof ViewerWriteError ? error.message : fallback
}
