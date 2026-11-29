/** Chip IV percentilu v hlavičce (#871): primární IVR dočasně skryté (#1905). */
import { render, screen } from '@testing-library/react'
import { beforeEach, expect, test, vi } from 'vitest'
import { IvRankChip } from './IvRankChip'
import { AppStateProvider } from '../state/AppState'
import { IVR_PRIMARY_HIDDEN_BY } from '../api/briefing'
import { LiveSocket } from '../api/ws'
import { FakeWebSocket } from '../test/fakeWs'

// ES 25. 11. 2026 z nálezu #1905: řada ibkr 0,912784 (23 × √252/400)
const ROWS = [
  { session_date: '2026-11-25', source: 'ibkr', iv: 0.912784, iv_rank: 0.95, iv_percentile: 0.99, sample: 252 }, // prettier-ignore
  { session_date: '2026-11-25', source: 'tasty', iv: 0.243, iv_rank: 0.4, iv_percentile: 0.5, sample: 252 }, // prettier-ignore
]

function mockIvRank(latest: unknown[]) {
  vi.stubGlobal(
    'fetch',
    vi.fn((input: RequestInfo | URL) => {
      const body = String(input).includes('/ivrank/') ? { latest } : { expiries: [] }
      return Promise.resolve({ ok: true, json: () => Promise.resolve(body) })
    }),
  )
}

function renderChip() {
  const socket = new LiveSocket('ws://test/ws/live', {
    webSocketFactory: (url) => new FakeWebSocket(url),
  })
  render(
    <AppStateProvider socket={socket}>
      <IvRankChip />
    </AppStateProvider>,
  )
}

beforeEach(() => FakeWebSocket.reset())

test.runIf(IVR_PRIMARY_HIDDEN_BY !== null)(
  'skryté primární IVR (#1905): čip „IV —“, tooltip říká proč, číslo z řady ibkr nikde',
  async () => {
    mockIvRank(ROWS)
    renderChip()
    const chip = await screen.findByTestId('ivrank-chip')
    expect(chip.textContent).toBe('IV —')
    const title = chip.getAttribute('title') ?? ''
    expect(title).toContain('dočasně skrytý (#1905)')
    expect(title).toContain('\n• ') // odrážky pod sebou (vzor ivRankTooltip)
    expect(title).not.toContain('p99') // percentil ze zkažené řady
    expect(title).not.toContain('IV Rank (poloha') // rank je z téže řady
    expect(title).toContain('Křížová kontrola tasty: IV 24.3 % p50')
  },
)

test('bez řádků IV Rank se chip nekreslí (#871)', async () => {
  mockIvRank([])
  renderChip()
  // Úvodní fetch doběhne v mikroúlohách; chip se neobjeví ani potom
  await new Promise((resolve) => setTimeout(resolve, 0))
  expect(screen.queryByTestId('ivrank-chip')).toBeNull()
})
