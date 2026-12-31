/** Chip IV percentilu v hlavičce (#871): primární IVR z řady ibkr_index (#1905). */
import { render, screen } from '@testing-library/react'
import { beforeEach, expect, test, vi } from 'vitest'
import { IvRankChip } from './IvRankChip'
import { AppStateProvider } from '../state/AppState'
import { LiveSocket } from '../api/ws'
import { FakeWebSocket } from '../test/fakeWs'

// ES 30. 12. 2026: SPX IV z IBKR (sonda #1905) a stará řada ibkr z futures (0,1191 = 3 × √252/400)
const ROWS = [
  { session_date: '2026-12-30', source: 'ibkr_index', iv: 0.1333, iv_rank: 0.11, iv_percentile: 0.39, sample: 250 }, // prettier-ignore
  { session_date: '2026-12-30', source: 'ibkr', iv: 0.1191, iv_rank: 0.02, iv_percentile: 0.01, sample: 252 }, // prettier-ignore
  { session_date: '2026-12-30', source: 'tasty', iv: 0.1703, iv_rank: 0.25, iv_percentile: 0.31, sample: 0 }, // prettier-ignore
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

test('čip ukazuje percentil řady ibkr_index, stará řada ibkr se nečte (#1905)', async () => {
  mockIvRank(ROWS)
  renderChip()
  const chip = await screen.findByTestId('ivrank-chip')
  expect(chip.textContent).toBe('IV p39')
  const title = chip.getAttribute('title') ?? ''
  expect(title).toContain('SPX')
  expect(title).toContain('\n• ') // odrážky pod sebou (vzor ivRankTooltip)
  expect(title).toContain('IV Rank (poloha mezi ročním min–max): 11.')
  expect(title).toContain('Křížová kontrola tasty: IV 17.0 % p31')
})

test('jen stará řada ibkr: čip se nekreslí (#1905)', async () => {
  mockIvRank([ROWS[1], ROWS[2]])
  renderChip()
  await new Promise((resolve) => setTimeout(resolve, 0))
  expect(screen.queryByTestId('ivrank-chip')).toBeNull()
})

test('bez řádků IV Rank se chip nekreslí (#871)', async () => {
  mockIvRank([])
  renderChip()
  // Úvodní fetch doběhne v mikroúlohách; chip se neobjeví ani potom
  await new Promise((resolve) => setTimeout(resolve, 0))
  expect(screen.queryByTestId('ivrank-chip')).toBeNull()
})
