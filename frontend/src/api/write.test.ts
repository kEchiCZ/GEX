/** Strážce zápisu (#1853): obal `apiWrite`, role v klientu a seznam zápisových volání. */
import { afterEach, expect, test, vi } from 'vitest'
import { ViewerWriteError, apiWrite, writeErrorText } from './write'
import { requestAdhoc } from '../components/SymbolSearch'
import { VIEWER_WRITE_TITLE, applyStatusRole, roleSnapshot, writeFailureText } from '../state/role'

afterEach(() => vi.unstubAllGlobals())

const REJECTED = {
  detail: 'Tento stroj je v režimu prohlížení — zapisuj na aktivním stroji',
  role: 'viewer',
  active_url: 'https://aktivni.example',
}

test('409 z role prohlížení: hláška místo chyby HTTP, klient hned přejde do prohlížení', async () => {
  vi.stubGlobal(
    'fetch',
    vi.fn(async () => new Response(JSON.stringify(REJECTED), { status: 409 })),
  )
  applyStatusRole('active')
  const error = await apiWrite('/api/journal', { method: 'POST' }).catch(
    (caught: unknown) => caught,
  )
  expect(error).toBeInstanceOf(ViewerWriteError)
  expect((error as Error).message).toBe(VIEWER_WRITE_TITLE)
  expect(writeErrorText(error, 'API nedostupné')).toBe(VIEWER_WRITE_TITLE)
  // Klienti, kteří chybu polykají (deník, PlayBook), vezmou text z role
  expect(writeFailureText('Uložení se nepovedlo.')).toBe(VIEWER_WRITE_TITLE)
  expect(roleSnapshot()).toEqual({ role: 'viewer', activeUrl: 'https://aktivni.example' })
  // Další stav z API platí znovu: roli určuje soubor stroje, ne poslední odmítnutí
  applyStatusRole('active')
  expect(roleSnapshot().role).toBe('active')
})

test('jiná 409 (duplicita, běžící záloha) jde volajícímu beze změny i s tělem', async () => {
  vi.stubGlobal(
    'fetch',
    vi.fn(async () => new Response(JSON.stringify({ detail: 'duplicitní' }), { status: 409 })),
  )
  const response = await apiWrite('/api/watchlist', { method: 'POST' })
  expect(response.status).toBe(409)
  expect(await response.json()).toEqual({ detail: 'duplicitní' })
  expect(roleSnapshot().role).toBeNull()
  expect(writeErrorText(new Error('jiná'), 'API nedostupné')).toBe('API nedostupné')
  expect(writeFailureText('Uložení se nepovedlo.')).toBe('Uložení se nepovedlo.')
})

test('úspěšný zápis projde a roli nemění; neznámá role zápis nevypíná', async () => {
  const fetchMock = vi.fn(async () => new Response('{}', { status: 201 }))
  vi.stubGlobal('fetch', fetchMock)
  const response = await apiWrite('/api/annotations', { method: 'POST', body: '{}' })
  expect(response.status).toBe(201)
  expect(fetchMock).toHaveBeenCalledWith('/api/annotations', { method: 'POST', body: '{}' })
  expect(roleSnapshot()).toEqual({ role: null, activeUrl: null })
  applyStatusRole('jiná hodnota')
  expect(roleSnapshot().role).toBeNull()
})

test('ad-hoc pohled se v prohlížení nežádá (stroj nesbírá), v roli aktivní ano', async () => {
  const fetchMock = vi.fn(async () => new Response('{}'))
  vi.stubGlobal('fetch', fetchMock)
  applyStatusRole('viewer')
  await requestAdhoc('AAPL')
  expect(fetchMock).not.toHaveBeenCalled()
  applyStatusRole('active')
  await requestAdhoc('AAPL')
  expect(fetchMock).toHaveBeenCalledTimes(1)
})

// ── Seznam zápisů ───────────────────────────────────────────────────────────────

const SOURCES = import.meta.glob(
  ['/src/**/*.{ts,tsx}', '!/src/**/*.test.{ts,tsx}', '!/src/test/**'],
  {
    query: '?raw',
    import: 'default',
    eager: true,
  },
) as Record<string, string>

const WRITE_METHOD = /method: ?'(POST|PUT|PATCH|DELETE)'/

/** Soubory se zápisem do API a kde je zápisový prvek v prohlížení vypnutý (test).

Nový zápis bez zařazení test shodí: patří do obalu `apiWrite` a jeho prvek pod `useCanWrite`
nebo `WriteGuard` s testem `expectWriteGuarded` (#1853). */
const WRITE_FILES: Record<string, string> = {
  'api/annotations.ts':
    'kreslení a ⚡ Order v grafu — setups.test.tsx; odmítnutý zápis — annotations.test.tsx; ↶ ↷ a ✎ Scénář jen kódem (v testu bez historie a živého dne vypnuté i v roli aktivní)',
  'api/backup.ts': 'záloha (lístek), API ji v prohlížení pouští — bez strážce',
  'api/instance.ts':
    'Přihlásit IBKR na serveru (požadavek ibkr_login), API ho v prohlížení pouští — bez strážce; IbkrServerSettings.test.tsx',
  'api/journal.ts': 'deník a PlayBook — journal.test.tsx',
  'api/news.ts': 'Vysvětlit, oprava klasifikace, zdroje zpráv — newsExplain, newsSources',
  'api/paper.ts': 'paper chip a ticket, ⚡ Order v grafu — paperTicket.test.tsx',
  'api/scenarios.ts': '✎ Scénář v grafu, Settings → Scénáře ve WriteGuard se Vzhledem — settings',
  'api/settings.ts':
    'Settings, přepojení, seznamy zdrojů — settings, newsSources; přepínač IBKR na serveru je nastavení stroje, bez strážce — IbkrServerSettings.test.tsx',
  'api/setupLibrary.ts': 'změna stádia — setupLibrary.test.tsx',
  'api/setups.ts': 'hodnocení setupu, Settings → Risk (WriteGuard) — setups, settings',
  'components/BriefingView.tsx': 'pinovaný ticker do watchlistu — briefing.test.tsx',
  'components/Sidebar.tsx': 'watchlist — Sidebar.test.tsx',
  'components/SymbolSearch.tsx': 'ad-hoc pohled se v prohlížení nežádá — tento soubor',
}

test('každý zápis do API jde přes apiWrite a soubor je v seznamu zápisů', () => {
  const found = new Set<string>()
  for (const [path, source] of Object.entries(SOURCES)) {
    const file = path.replace(/^\/src\//, '')
    if (file === 'api/write.ts') continue
    const lines = source.split('\n')
    lines.forEach((line, index) => {
      if (!WRITE_METHOD.test(line)) return
      const call = lines.slice(Math.max(0, index - 3), index + 1).join('\n')
      expect(call, `${file}:${index + 1}`).toContain('apiWrite(')
      found.add(file)
    })
  }
  expect([...found].sort()).toEqual(Object.keys(WRITE_FILES).sort())
})
