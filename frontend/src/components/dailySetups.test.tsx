/** Setupy → Denní setupy (#2113, #2127): záložka nad `GET /daily-setups`.

Záznam je syntetický a má tvar odpovědi z `api/tests/test_daily_setups_api.py`: z dat po
25. 11. 2026 se před prvním výpočtem (fáze 5) nic nepočítá. Stavy podmínek pravidel v2
a čísla karet pravidel jsou zadané ručně. */
import { act, render, screen, waitFor, within } from '@testing-library/react'
import { beforeEach, expect, test, vi } from 'vitest'
import {
  checkpointStateLabel,
  conditionSourceText,
  conditionStateText,
  conditionValuesText,
  formatGex,
  formatIbs,
  formatMinute,
  formatSigned,
  HALTED_ROLL_NOTE,
  ruleLabel,
  ruleShortLabel,
  statusText,
  tradeEntryText,
} from '../api/dailySetups'
import type {
  DailySetupCondition,
  DailySetupPositioning,
  DailySetupRule,
  DailySetupSeries,
  DailySetupStatus,
  DailySetupSymbol,
  DailySetupTrade,
  DailySetupsPayload,
} from '../api/dailySetups'
import { LiveSocket } from '../api/ws'
import { DAILY_SETUPS_REFRESH_MS } from '../hooks/useDailySetups'
import { AppStateProvider } from '../state/AppState'
import { FakeWebSocket } from '../test/fakeWs'
import { SetupsView } from './SetupsView'

const CHECKPOINTS: DailySetupSeries['checkpoints'] = [
  { day: '2027-02-24', sessions: 60, verdict: false, state: null },
  { day: '2027-05-28', sessions: 126, verdict: false, state: null },
  { day: '2027-11-29', sessions: 252, verdict: true, state: null },
]

const EMPTY_SERIES: DailySetupSeries = {
  variant: 'v1',
  definition: 1,
  card: {
    trades: 0,
    unfilled: 0,
    win_rate: null,
    sum_r: 0,
    mean_r: null,
    sum_usd: 0,
    days: 0,
    max_drawdown: 0,
    worst_day: null,
    sharpe: null,
  },
  open_trades: 0,
  pending_signals: 0,
  value_usd: null,
  hold_usd: null,
  measured_sharpe: 0.92,
  checkpoints: CHECKPOINTS,
}

const RULE_VARIANTS = ['v2_gamma', 'v2_put_wall', 'v2_max_pain']
const EMPTY_GROUP = { trades: 0, sum_r: 0, mean_r: null }

/** Karta pravidla bez obchodů; `changes` přepíše, co test potřebuje. */
function rule(variant: string, changes: Partial<DailySetupRule> = {}): DailySetupRule {
  return {
    variant,
    definition: 1,
    card: {
      trades: 0,
      win_rate: null,
      sum_r: 0,
      mean_r: null,
      sum_usd: 0,
      days: 0,
      max_drawdown: 0,
      worst_day: null,
      sharpe: null,
    },
    open_trades: 0,
    value_usd: null,
    hold_usd: null,
    comparison: { holds: EMPTY_GROUP, fails: EMPTY_GROUP, no_data: EMPTY_GROUP },
    ...changes,
  }
}

function symbolBlock(
  symbol: 'ES' | 'NQ',
  changes: Partial<DailySetupSymbol> = {},
): DailySetupSymbol {
  return {
    symbol,
    micro: symbol === 'ES' ? 'MES' : 'MNQ',
    point_usd: symbol === 'ES' ? 5 : 2,
    error: null,
    status: null,
    closed_day: null,
    days: 0,
    incomplete_days: [],
    missing_days: [],
    rolls: [],
    series: [{ ...EMPTY_SERIES, measured_sharpe: symbol === 'ES' ? 0.92 : 0.82 }],
    rules: RULE_VARIANTS.map((variant) => rule(variant)),
    trades: [],
    ...changes,
  }
}

function record(es: Partial<DailySetupSymbol> = {}, recorded = true): DailySetupsPayload {
  return {
    recorded,
    measurement_start: '2026-11-27',
    symbols: recorded
      ? [symbolBlock('ES', es), symbolBlock('NQ')]
      : [
          symbolBlock('ES', { series: [], rules: [] }),
          symbolBlock('NQ', { series: [], rules: [] }),
        ],
  }
}

const RUNNING: DailySetupStatus = {
  status: 'running',
  reason: null,
  detail: null,
  evaluated_to: '2026-11-30T21:59:00+00:00',
  updated_at: '2026-11-30T22:15:00+00:00',
}

const ROW_TS = '2026-11-27T18:14:00+00:00'
const READ_AT = '2026-11-27T18:30:07+00:00'

function condition(
  variant: string,
  state: string,
  changes: Partial<DailySetupCondition> = {},
): DailySetupCondition {
  return {
    variant,
    definition: 1,
    state,
    reason: null,
    values: null,
    row_ts: null,
    read_at: null,
    ...changes,
  }
}

/** Signál z 27. 11.: gamma platí, put wall neplatí, max pain bez dat (archiv řetěz nenese). */
const FIRST_POSITIONING: DailySetupPositioning = {
  close: 5321.25,
  rules: [
    condition('v2_gamma', 'holds', { values: { flip: 5300, total_gex: 1.5e9 }, row_ts: ROW_TS }),
    condition('v2_put_wall', 'fails', { values: { put_wall: 5350 }, row_ts: ROW_TS }),
    condition('v2_max_pain', 'no_data', { reason: 'no_archive', read_at: READ_AT }),
  ],
}

/** Neprovedený signál z 2. 12.: všechny tři podmínky platí, gamma bez flipu. */
const SECOND_POSITIONING: DailySetupPositioning = {
  close: 5290,
  rules: [
    condition('v2_gamma', 'holds', { values: { flip: null, total_gex: 2.5e8 }, row_ts: ROW_TS }),
    condition('v2_put_wall', 'holds', { values: { put_wall: 5250 }, row_ts: ROW_TS }),
    condition('v2_max_pain', 'holds', { values: { max_pain: 5400 }, read_at: READ_AT }),
  ],
}

/** 27. 11. signál, 30. 11. vstup za 93 se stopem 82; obchod je otevřený. */
const OPEN_TRADE: DailySetupTrade = {
  variant: 'v1',
  definition: 1,
  symbol: 'ES',
  signal_day: '2026-11-27',
  decided_at: '2026-11-27T22:15:00+00:00',
  ibs: 0.1,
  atr: 4,
  stop: 82,
  status: 'open',
  entry_ts: '2026-11-29T23:00:00+00:00',
  entry: 93,
  cost: 3.72,
  exit_ts: null,
  exit: null,
  reason: null,
  rolls: [],
  usd: null,
  r: null,
  provisional: false,
  positioning: FIRST_POSITIONING,
}

const CLOSED_TRADE: DailySetupTrade = {
  ...OPEN_TRADE,
  status: 'closed',
  exit_ts: '2026-12-01T23:00:00+00:00',
  exit: 98,
  reason: 'rule',
  usd: 21.28,
  r: 21.28 / 55,
}

/** Signál po 2. 12. nevstoupil: vstupní minuta otevřela pod stopem 80. */
const UNFILLED: DailySetupTrade = {
  ...OPEN_TRADE,
  signal_day: '2026-12-02',
  ibs: 0.05,
  stop: 80,
  status: 'unfilled',
  entry_ts: '2026-12-02T23:00:00+00:00',
  entry: 79,
  cost: null,
  reason: 'stop',
  positioning: SECOND_POSITIONING,
}

const OPEN_RECORD: Partial<DailySetupSymbol> = {
  status: RUNNING,
  closed_day: '2026-11-30',
  days: 2,
  series: [
    {
      ...EMPTY_SERIES,
      card: { ...EMPTY_SERIES.card, days: 2, max_drawdown: 0, worst_day: 0 },
      open_trades: 1,
      value_usd: 6.28,
      hold_usd: -25,
    },
  ],
  // Otevřený obchod vzalo jen v2_gamma (stav podmínek FIRST_POSITIONING)
  rules: RULE_VARIANTS.map((variant) =>
    rule(variant, {
      card: { ...rule(variant).card, days: 2, worst_day: 0 },
      open_trades: variant === 'v2_gamma' ? 1 : 0,
      value_usd: variant === 'v2_gamma' ? 6.28 : 0,
      hold_usd: -25,
    }),
  ),
  trades: [OPEN_TRADE],
}

const FIVE_DAYS: Partial<DailySetupSymbol> = {
  status: { ...RUNNING, evaluated_to: '2026-12-03T21:59:00+00:00' },
  closed_day: '2026-12-03',
  days: 5,
  incomplete_days: [{ day: '2026-12-03', minutes: 1380, excluded: 3 }],
  series: [
    {
      ...EMPTY_SERIES,
      card: {
        trades: 1,
        unfilled: 1,
        win_rate: 1,
        sum_r: 21.28 / 55,
        mean_r: 21.28 / 55,
        sum_usd: 21.28,
        days: 5,
        max_drawdown: -5,
        worst_day: -5,
        sharpe: { sharpe: 9.41, error: 7.75, t: 1.33 },
      },
      value_usd: 21.28,
      hold_usd: -80,
    },
  ],
  // Jediný uzavřený obchod v1: gamma ho vzalo, put wall vynechalo, max pain je bez dat
  rules: [
    rule('v2_gamma', {
      card: {
        trades: 1,
        win_rate: 1,
        sum_r: 21.28 / 55,
        mean_r: 21.28 / 55,
        sum_usd: 21.28,
        days: 5,
        max_drawdown: -5,
        worst_day: -5,
        sharpe: { sharpe: 9.41, error: 7.75, t: 1.33 },
      },
      value_usd: 21.28,
      hold_usd: -80,
      comparison: {
        holds: { trades: 1, sum_r: 21.28 / 55, mean_r: 21.28 / 55 },
        fails: EMPTY_GROUP,
        no_data: EMPTY_GROUP,
      },
    }),
    rule('v2_put_wall', {
      card: { ...rule('v2_put_wall').card, days: 5, worst_day: 0 },
      value_usd: 0,
      comparison: {
        holds: EMPTY_GROUP,
        fails: { trades: 1, sum_r: 21.28 / 55, mean_r: 21.28 / 55 },
        no_data: EMPTY_GROUP,
      },
    }),
    rule('v2_max_pain', {
      card: { ...rule('v2_max_pain').card, days: 5, worst_day: 0 },
      value_usd: 0,
      comparison: {
        holds: EMPTY_GROUP,
        fails: EMPTY_GROUP,
        no_data: { trades: 1, sum_r: 21.28 / 55, mean_r: 21.28 / 55 },
      },
    }),
  ],
  trades: [UNFILLED, CLOSED_TRADE],
}

function mockApi(payload: DailySetupsPayload | null) {
  const state = { payload }
  const fetchMock = vi.fn(async (url: unknown) => {
    if (String(url).includes('/daily-setups')) {
      if (state.payload === null) return { ok: false, status: 503, json: async () => ({}) }
      return { ok: true, json: async () => state.payload }
    }
    return { ok: false, status: 404, json: async () => ({}) }
  })
  vi.stubGlobal('fetch', fetchMock)
  return { fetchMock, state }
}

function renderDaily() {
  // Podzáložka se pamatuje (persist): test začíná rovnou v Denních setupech
  window.localStorage.setItem('gexlens.setupsTab', JSON.stringify('daily'))
  const socket = new LiveSocket('ws://test/ws/live', {
    webSocketFactory: (url) => new FakeWebSocket(url),
  })
  return render(
    <AppStateProvider socket={socket}>
      <SetupsView />
    </AppStateProvider>,
  )
}

function cell(row: HTMLElement, label: string): string | null | undefined {
  return row.querySelector(`td[data-label="${label}"]`)?.textContent
}

beforeEach(() => {
  FakeWebSocket.reset()
  vi.restoreAllMocks()
})

test('třetí záložka Denní setupy čte jen GET /daily-setups a říká, že setup je jen měřený', async () => {
  const { fetchMock } = mockApi(record())
  renderDaily()
  expect(screen.getAllByRole('tab').map((tab) => tab.textContent)).toEqual([
    'Přehled',
    'Knihovna',
    'Denní setupy',
  ])
  expect(screen.getByRole('tab', { name: 'Denní setupy' }).getAttribute('aria-selected')).toBe(
    'true',
  )
  await screen.findByTestId('daily-symbol-ES')
  const note = screen.getByTestId('daily-measured').textContent ?? ''
  expect(note).toContain('Jen měřený setup')
  expect(note).toContain('MES 5 $ za bod, MNQ 2 $ za bod')
  expect(note).toContain('ne ×10')
  expect(screen.getByTestId('daily-scope').textContent).toContain('měří se od 27. 11. 2026')
  // součty se nemíchají se souhrnem setupů: záložka souhrn ani knihovnu šablon nečte
  const urls = fetchMock.mock.calls.map(([url]) => String(url))
  expect(urls.some((url) => url.includes('/daily-setups'))).toBe(true)
  expect(urls.some((url) => url.includes('/setups/summary'))).toBe(false)
})

test('bez tabulek záložka řekne, že záznam na stroji ještě není, a neukáže prázdné tabulky', async () => {
  mockApi(record({}, false))
  renderDaily()
  const note = await screen.findByTestId('daily-not-recorded')
  expect(note.textContent).toContain('Záznam na tomto stroji ještě není')
  expect(screen.queryByTestId('daily-symbol-ES')).toBeNull()
  expect(screen.queryByRole('table')).toBeNull()
})

test('prázdný záznam: úloha nic nezapsala, karta v1 bez obchodů a body ještě nenastaly', async () => {
  mockApi(record())
  renderDaily()
  const es = await screen.findByTestId('daily-symbol-ES')
  expect(within(es).getByTestId('daily-status-ES').textContent).toContain(
    'úloha o symbolu ještě nic nezapsala',
  )
  expect(within(es).getByTestId('daily-evaluated-ES').textContent).toContain('zatím žádná minuta')
  const card = within(es).getByTestId('daily-card-ES-v1')
  expect(within(card).getByTestId('daily-trades').textContent).toContain('0')
  expect(within(card).getByTestId('daily-sum-usd').textContent).toContain('—')
  expect(within(card).getByTestId('daily-value-usd').textContent).toContain('—')
  expect(within(card).getByTestId('daily-sharpe').textContent).toContain('—')
  expect(within(card).getAllByText('ještě nenastal')).toHaveLength(3)
  expect(within(card).getByText(/Žádný verdikt není svolení obchodovat/)).not.toBeNull()
  expect(within(es).getByTestId('daily-trades-empty-ES')).not.toBeNull()
  // oba instrumenty naráz, nezávisle na zobrazeném symbolu
  expect(screen.getByTestId('daily-symbol-NQ').textContent).toContain('1 MNQ, 2 $ za bod')
})

test('chyba symbolu je vidět jako chyba, ne jako prázdná karta; druhý symbol se ukáže', async () => {
  mockApi(
    record({
      error: 'ValueError: Řádek ES 2026-11-27 nemá konečná čísla',
      status: RUNNING,
      series: [],
    }),
  )
  renderDaily()
  const alert = await screen.findByTestId('daily-error-ES')
  expect(alert.getAttribute('role')).toBe('alert')
  expect(alert.textContent).toContain('ValueError: Řádek ES 2026-11-27 nemá konečná čísla')
  const es = screen.getByTestId('daily-symbol-ES')
  expect(within(es).queryByTestId('daily-card-ES-v1')).toBeNull()
  expect(within(es).queryByTestId('daily-trades-empty-ES')).toBeNull()
  // stav symbolu zůstává vidět i s chybou
  expect(within(es).getByTestId('daily-evaluated-ES').textContent).toContain(
    formatMinute(RUNNING.evaluated_to),
  )
  expect(screen.getByTestId('daily-card-NQ-v1')).not.toBeNull()
})

test('otevřený obchod: řádek bez výstupu, R a USD; karta ho nepočítá a řada ho oceňuje', async () => {
  mockApi(record(OPEN_RECORD))
  renderDaily()
  const row = await screen.findByTestId('daily-trade-ES-2026-11-27-v1')
  expect(cell(row, 'Signál')).toBe('27. 11. 2026')
  expect(cell(row, 'Stav')).toBe('otevřený')
  expect(cell(row, 'Vstup')).toBe(`${formatMinute(OPEN_TRADE.entry_ts)} · 93.00`)
  expect(cell(row, 'Stop')).toBe('82.00')
  expect(cell(row, 'Výstup')).toBe('—')
  expect(cell(row, 'R')).toBe('—')
  expect(cell(row, 'USD / 1 MES')).toBe('—')
  const card = screen.getByTestId('daily-card-ES-v1')
  expect(within(card).getByTestId('daily-trades').textContent).toContain('0')
  expect(within(card).getByTestId('daily-value-usd').textContent).toContain('+6.28 $')
  expect(card.textContent).toContain('otevřené obchody 1')
  expect(card.textContent).toContain('-25.00 $')
  expect(screen.getByTestId('daily-status-ES').textContent).toContain('běží')
  expect(screen.getByTestId('daily-evaluated-ES').textContent).toContain(
    `vyhodnoceno do: ${formatMinute(RUNNING.evaluated_to)}`,
  )
  // pravidlo, které otevřený obchod vzalo: v počtu není, řada ho oceňuje závěrem
  const gamma = screen.getByTestId('daily-card-ES-v2_gamma')
  expect(gamma.textContent).toContain('otevřené obchody 1')
  expect(within(gamma).getByTestId('daily-trades').textContent).toBe('0')
  expect(within(gamma).getByTestId('daily-sum-usd').textContent).toBe('—')
  expect(within(gamma).getByTestId('daily-value-usd').textContent).toBe('+6.28 $')
  const wall = screen.getByTestId('daily-card-ES-v2_put_wall')
  expect(wall.textContent).toContain('otevřené obchody 0')
  expect(within(wall).getByTestId('daily-value-usd').textContent).toBe('0.00 $')
})

test('neprovedený signál má důvod a vstupní minutu, uzavřený obchod R a USD za 1 mikro', async () => {
  mockApi(record(FIVE_DAYS))
  renderDaily()
  const unfilled = await screen.findByTestId('daily-trade-ES-2026-12-02-v1')
  expect(cell(unfilled, 'Stav')).toBe('neprovedený')
  expect(cell(unfilled, 'Důvod')).toBe('open na stopu nebo pod ním')
  expect(cell(unfilled, 'Vstup')).toBe(
    `vstupní minuta ${formatMinute(UNFILLED.entry_ts)} · open 79.00`,
  )
  expect(cell(unfilled, 'R')).toBe('—')
  const closed = screen.getByTestId('daily-trade-ES-2026-11-27-v1')
  expect(cell(closed, 'Stav')).toBe('uzavřený')
  expect(cell(closed, 'Důvod')).toBe('pravidlo')
  expect(cell(closed, 'Výstup')).toBe(`${formatMinute(CLOSED_TRADE.exit_ts)} · 98.00`)
  expect(cell(closed, 'R')).toBe('+0.39')
  expect(cell(closed, 'USD / 1 MES')).toBe('+21.28 $')
  expect(closed.querySelector('td[data-label="USD / 1 MES"]')?.getAttribute('title')).toContain(
    '• náklad 3.72 $',
  )
  // nejnovější signál nahoře, jak je vrací server
  const rows = screen.getAllByTestId(/^daily-trade-ES-/)
  expect(rows.map((item) => item.dataset.testid)).toEqual([
    'daily-trade-ES-2026-12-02-v1',
    'daily-trade-ES-2026-11-27-v1',
  ])
  const card = screen.getByTestId('daily-card-ES-v1')
  expect(within(card).getByTestId('daily-trades').textContent).toContain('1')
  expect(within(card).getByTestId('daily-sum-usd').textContent).toContain('+21.28 $')
  expect(within(card).getByTestId('daily-sharpe').textContent).toContain('9.41 ± 7.75')
  expect(card.textContent).toContain('100 %')
  // výhrada k datům: bar s příznakem
  expect(screen.getByTestId('daily-caveats-ES').textContent).toContain(
    'bar s příznakem 1× (3. 12. 2026 (1380 minut, 3 vyřazených))',
  )
})

test('náhled neuzavřeného dne je označený', async () => {
  const preview: DailySetupTrade = {
    ...OPEN_TRADE,
    status: 'closed',
    exit_ts: '2026-12-01T15:07:00+00:00',
    exit: 82,
    reason: 'stop',
    usd: -58.72,
    r: -58.72 / 55,
    provisional: true,
  }
  mockApi(record({ ...OPEN_RECORD, trades: [preview] }))
  renderDaily()
  const row = await screen.findByTestId('daily-trade-ES-2026-11-27-v1')
  expect(row.classList.contains('daily-provisional')).toBe(true)
  expect(cell(row, 'Stav')).toBe('uzavřený náhled')
  expect(cell(row, 'Důvod')).toBe('stop')
  expect(cell(row, 'USD / 1 MES')).toBe('-58.72 $')
  // karta je jen z uzavřených dnů: obchod v ní zůstává otevřený
  const card = screen.getByTestId('daily-card-ES-v1')
  expect(within(card).getByTestId('daily-trades').textContent).toContain('0')
  expect(card.textContent).toContain('otevřené obchody 1')
  expect(screen.getByText(/náhled = neuzavřený den/)).not.toBeNull()
})

test('čeká na ověření rollu: důvod, podrobnost, čas vyhodnocení a prozatímní hranice', async () => {
  mockApi(
    record({
      ...OPEN_RECORD,
      status: {
        status: 'waiting',
        reason: 'roll_verification',
        detail: 'spojení s IBKR není',
        evaluated_to: '2026-12-10T21:59:00+00:00',
        updated_at: '2026-12-11T08:00:00+00:00',
      },
      rolls: [
        {
          old_contract: null,
          new_contract: '202612',
          detected_at: '2026-12-01T08:00:00+00:00',
          boundary_ts: null,
          gap: null,
          excluded_minutes: 0,
          verified_through: null,
          verified_at: null,
          halt_reason: null,
        },
        {
          old_contract: '202612',
          new_contract: '202703',
          detected_at: '2026-12-10T21:01:00+00:00',
          boundary_ts: '2026-12-10T21:01:00+00:00',
          gap: 63.5,
          excluded_minutes: 60,
          verified_through: null,
          verified_at: null,
          halt_reason: null,
        },
      ],
    }),
  )
  renderDaily()
  const status = await screen.findByTestId('daily-status-ES')
  expect(status.textContent).toContain('čeká: ověření přepnutí kontraktu (historie z IBKR)')
  expect(status.textContent).toContain('spojení s IBKR není')
  expect(screen.getByTestId('daily-evaluated-ES').textContent).toContain(
    `vyhodnoceno do: ${formatMinute('2026-12-10T21:59:00+00:00')}`,
  )
  const rolls = screen.getByTestId('daily-rolls-ES')
  expect(rolls.textContent).toContain('výchozí kontrakt záznamu 202612')
  expect(rolls.textContent).toContain(
    `202612 → 202703: hranice ${formatMinute('2026-12-10T21:01:00+00:00')}, mezera +63.50 b`,
  )
  expect(rolls.textContent).toContain('vyřazeno 60 minut jiného kontraktu')
  expect(rolls.textContent).toContain('prozatímní, ověřování běží')
})

test('stojí: důvod je vidět a text neslibuje, že záznam bude pokračovat sám', async () => {
  const halt = 'Mezeru 202612 → 202703 nejde změřit'
  mockApi(
    record({
      ...OPEN_RECORD,
      status: { ...RUNNING, status: 'halted', reason: 'roll', detail: halt },
      rolls: [
        {
          old_contract: '202612',
          new_contract: '202703',
          detected_at: '2026-12-10T21:01:00+00:00',
          boundary_ts: null,
          gap: null,
          excluded_minutes: 0,
          verified_through: null,
          verified_at: null,
          halt_reason: halt,
        },
      ],
    }),
  )
  renderDaily()
  const status = await screen.findByTestId('daily-status-ES')
  expect(status.classList.contains('daily-status-halted')).toBe(true)
  expect(status.textContent).toContain('stojí: přepnutí kontraktu nejde vyhodnotit')
  expect(status.textContent).toContain(halt)
  expect(status.textContent).toContain(HALTED_ROLL_NOTE)
  expect(status.textContent).toContain('Záznam se sám nerozjede')
  expect(screen.getByTestId('daily-evaluated-ES').textContent).toContain(
    formatMinute(RUNNING.evaluated_to),
  )
  expect(screen.getByTestId('daily-rolls-ES').textContent).toContain(`záznam stojí: ${halt}`)
  expect(screen.getByTestId('daily-rolls-ES').textContent).toContain('hranice zatím nezměřena')
  // stojící přepnutí se nevydává za běžící ověřování
  expect(screen.getByTestId('daily-rolls-ES').textContent).toContain('neověřeno, ověřování stojí')
  expect(screen.getByTestId('daily-rolls-ES').textContent).not.toContain('ověřování běží')
})

test('ověřené přepnutí, na kterém záznam stojí, zůstává ověřené', async () => {
  const halt = 'pipeline sleduje kontrakt 202612, starší než poslední zapsaný 202703'
  mockApi(
    record({
      ...OPEN_RECORD,
      status: { ...RUNNING, status: 'halted', reason: 'roll', detail: halt },
      rolls: [
        {
          old_contract: '202612',
          new_contract: '202703',
          detected_at: '2026-12-10T21:01:00+00:00',
          boundary_ts: '2026-12-10T21:01:00+00:00',
          gap: 63.5,
          excluded_minutes: 0,
          verified_through: '2026-12-10',
          verified_at: '2026-12-11T22:15:00+00:00',
          halt_reason: halt,
        },
      ],
    }),
  )
  renderDaily()
  await screen.findByTestId('daily-status-ES')
  const rolls = screen.getByTestId('daily-rolls-ES').textContent ?? ''
  expect(rolls).toContain('ověřeno dnem 10. 12. 2026')
  expect(rolls).not.toContain('neověřeno')
  expect(rolls).toContain(`záznam stojí: ${halt}`)
})

test('nedostupné API: chyba místo prázdné stránky; výpadek při obnově drží poslední záznam', async () => {
  const { state } = mockApi(null)
  const view = renderDaily()
  expect((await screen.findByTestId('daily-failed')).getAttribute('role')).toBe('alert')
  expect(screen.queryByTestId('daily-symbol-ES')).toBeNull()
  view.unmount()

  state.payload = record(OPEN_RECORD)
  const interval = vi.spyOn(window, 'setInterval')
  renderDaily()
  await screen.findByTestId('daily-trade-ES-2026-11-27-v1')
  expect(screen.queryByTestId('daily-stale')).toBeNull()
  const refresh = interval.mock.calls.find(([, delay]) => delay === DAILY_SETUPS_REFRESH_MS)?.[0]
  expect(typeof refresh).toBe('function')
  state.payload = null
  act(() => (refresh as () => void)())
  await waitFor(() => expect(screen.getByTestId('daily-stale')).not.toBeNull())
  // poslední záznam zůstává s časem poslední vyhodnocené minuty, nic se nedopočítává
  expect(screen.getByTestId('daily-trade-ES-2026-11-27-v1')).not.toBeNull()
  expect(screen.getByTestId('daily-evaluated-ES').textContent).toContain(
    formatMinute(RUNNING.evaluated_to),
  )
})

test('texty stavů: chyba vyhodnocení, neznámé kódy a kontrolní body', () => {
  const failed = statusText({ ...RUNNING, status: 'halted', reason: 'error', detail: 'KeyError' })
  expect(failed.label).toBe('stojí: vyhodnocení symbolu spadlo')
  expect(failed.note).toContain('zkusí znovu')
  // kód, který UI nezná, se ukáže doslova a nic se k němu nedomýšlí
  expect(statusText({ ...RUNNING, status: 'waiting', reason: 'novy_duvod' }).label).toBe(
    'čeká: novy_duvod',
  )
  expect(statusText({ ...RUNNING, status: 'halted', reason: 'jiny' })).toMatchObject({
    label: 'stojí: jiny',
    note: null,
  })
  expect(statusText({ ...RUNNING, status: 'paused', reason: null }).label).toBe('paused')

  const point = { day: '2027-02-24', sessions: 60, verdict: false, state: null }
  expect(checkpointStateLabel(point, '2027-02-23')).toBe('ještě nenastal')
  expect(checkpointStateLabel(point, '2027-02-24')).toBe('nehodnotí se (konečný stav padl dřív)')
  expect(checkpointStateLabel({ ...point, state: 'collapse' }, '2027-02-24')).toBe('kolaps')
  expect(checkpointStateLabel({ ...point, state: 'proven' }, '2027-12-01')).toBe(
    'kladná hrana doložena',
  )

  // čas v zóně prohlížeče: okamžik složený z místního času se vypíše stejně
  expect(formatMinute(new Date(2026, 10, 30, 0, 5).toISOString())).toBe('30. 11. 2026 0:05')
  expect(formatMinute(null)).toBe('—')
  // nula a zaokrouhlená nula bez znaménka
  expect([0, -0.001, 0.004, 0.39, -5].map((value) => formatSigned(value))).toEqual([
    '0.00',
    '0.00',
    '0.00',
    '+0.39',
    '-5.00',
  ])
  expect(formatMinute('není čas')).toBe('—')
  // chyba symbolu bez stavu není „úloha nic nezapsala“; IBS na tři místa (0,196 není 0.20)
  expect(statusText(null, true).label).toBe('stav symbolu nejde přečíst')
  expect(statusText(null).label).toBe('úloha o symbolu ještě nic nezapsala')
  expect(formatIbs(0.196)).toBe('0.196')
  // čekající signál bez vstupní minuty a neprovedený signál bez open
  expect(tradeEntryText({ ...UNFILLED, status: 'pending', entry_ts: null, entry: null })).toBe('—')
  expect(tradeEntryText({ ...UNFILLED, reason: 'late', entry: null })).toBe(
    `vstupní minuta ${formatMinute(UNFILLED.entry_ts)}`,
  )
})

// ── pravidla v2 (#2127) ──────────────────────────────────────────────────────

function groupCells(symbol: string, variant: string, state: string): (string | null)[] {
  const row = screen.getByTestId(`daily-group-${symbol}-${variant}-${state}`)
  return Array.from(row.querySelectorAll('td')).map((item) => item.textContent)
}

test('pod kartou v1 jsou tři karty pravidel v2 se srovnáním tří skupin a bez verdiktu', async () => {
  mockApi(record(FIVE_DAYS))
  renderDaily()
  const rules = await screen.findByTestId('daily-rules-ES')
  // co je nutné pro čtení, je text, ne jen tooltip
  expect(rules.textContent).toContain('Karty jsou popis bez verdiktu a kontrolních bodů')
  expect(rules.textContent).toContain('žádné pravidlo není svolení obchodovat')
  const es = screen.getByTestId('daily-symbol-ES')
  const cards = within(es).getAllByTestId(/^daily-card-ES-/)
  expect(cards.map((card) => card.dataset.testid)).toEqual([
    'daily-card-ES-v1',
    'daily-card-ES-v2_gamma',
    'daily-card-ES-v2_put_wall',
    'daily-card-ES-v2_max_pain',
  ])

  const gamma = screen.getByTestId('daily-card-ES-v2_gamma')
  expect(gamma.textContent).toContain('kladný gamma režim řetězu dalšího dne')
  expect(gamma.textContent).toContain('otevřené obchody 0')
  expect(within(gamma).getByTestId('daily-trades').textContent).toBe('1')
  expect(within(gamma).getByTestId('daily-sum-usd').textContent).toBe('+21.28 $')
  expect(within(gamma).getByTestId('daily-value-usd').textContent).toBe('+21.28 $')
  expect(within(gamma).getByTestId('daily-sharpe').textContent).toBe('9.41 ± 7.75')
  // karta pravidla je popis: verdikt, kontrolní body, Sharpe z měření ani neprovedené nemá
  for (const text of ['Kontrolní bod', 'Sharpe z měření', 'Neprovedené signály']) {
    expect(gamma.textContent).not.toContain(text)
    expect(screen.getByTestId('daily-card-ES-v1').textContent).toContain(text)
  }
  // měřítko držení je stejné jako u karty v1 (stejné období a bary)
  expect(gamma.textContent).toContain('Držení 1 MES-80.00 $')
  expect(within(gamma).getByTestId('daily-sharpe').parentElement?.getAttribute('title')).toContain(
    '• pravidlo v2 nemá Sharpe z měření ani verdikt',
  )

  expect(groupCells('ES', 'v2_gamma', 'holds')).toEqual(['vzalo', '1', '+0.39', '+0.39'])
  expect(groupCells('ES', 'v2_gamma', 'fails')).toEqual(['vynechalo', '0', '—', '—'])
  expect(groupCells('ES', 'v2_put_wall', 'fails')).toEqual(['vynechalo', '1', '+0.39', '+0.39'])
  expect(groupCells('ES', 'v2_max_pain', 'no_data')).toEqual(['bez dat', '1', '+0.39', '+0.39'])
  // záložka čísla jen vykresluje: u každého pravidla ukáže tři počty, které dávají počet
  // obchodů karty v1 (že je server tak počítá, hlídá test API)
  const v1Trades = within(screen.getByTestId('daily-card-ES-v1')).getByTestId('daily-trades')
  for (const variant of RULE_VARIANTS) {
    const total = ['holds', 'fails', 'no_data']
      .map((state) => Number(groupCells('ES', variant, state)[1]))
      .reduce((sum, count) => sum + count, 0)
    expect(String(total)).toBe(v1Trades.textContent)
  }
  // pravidlo bez obchodu: nula a pomlčky, ne prázdné místo
  const wall = screen.getByTestId('daily-card-ES-v2_put_wall')
  expect(within(wall).getByTestId('daily-trades').textContent).toBe('0')
  expect(within(wall).getByTestId('daily-sum-usd').textContent).toBe('—')
  expect(within(wall).getByTestId('daily-value-usd').textContent).toBe('0.00 $')

  // tooltipy odrážkami
  const heading = gamma.querySelector('h4')?.getAttribute('title') ?? ''
  expect(heading.split('\n')[0]).toBe('v2_gamma: kladný gamma režim řetězu dalšího dne')
  expect(heading).toContain('\n• platí, když je závěr dne na flipu nebo nad ním')
  const comparison = within(gamma).getByRole('table').getAttribute('title') ?? ''
  expect(comparison).toContain('\n• bez dat = podmínku nešlo vyhodnotit')
  expect(comparison).toContain('\n• neprovedený signál není obchod a není v žádné skupině')
  // druhý instrument má své tři karty také, i bez záznamu
  expect(screen.getByTestId('daily-card-NQ-v2_max_pain')).not.toBeNull()
})

test('knihovna ukazuje u každého signálu stav tří podmínek, u bez dat důvod', async () => {
  mockApi(record(FIVE_DAYS))
  renderDaily()
  const closed = await screen.findByTestId('daily-trade-ES-2026-11-27-v1')
  const line = (row: HTMLElement, variant: string) =>
    within(row).getByTestId(`daily-condition-${variant}`).textContent
  expect(line(closed, 'v2_gamma')).toBe(
    `gamma: platí · flip 5300.00, total GEX +1.50 mld · řádek ${formatMinute(ROW_TS)}`,
  )
  expect(line(closed, 'v2_put_wall')).toBe(
    `put wall: neplatí · put wall 5350.00 · řádek ${formatMinute(ROW_TS)}`,
  )
  // bez dat: důvod slovy a čas přečtení archivu OI, ne prázdné místo
  expect(line(closed, 'v2_max_pain')).toBe(
    `max pain: bez dat: archiv OI řetěz nenese · archiv OI čten ${formatMinute(READ_AT)}`,
  )
  expect(cell(closed, 'Pravidla v2')).toContain('závěr dne 5321.25')
  // neprovedený signál stav podmínek nese také; gamma bez flipu určuje znaménko total GEX
  const unfilled = screen.getByTestId('daily-trade-ES-2026-12-02-v1')
  expect(line(unfilled, 'v2_gamma')).toBe(
    `gamma: platí · flip není, total GEX +250.00 mil. · řádek ${formatMinute(ROW_TS)}`,
  )
  expect(line(unfilled, 'v2_max_pain')).toBe(
    `max pain: platí · max pain 5400.00 · archiv OI čten ${formatMinute(READ_AT)}`,
  )
  const title =
    closed.querySelector('td[data-label="Pravidla v2"]')?.getAttribute('title')?.split('\n') ?? []
  expect(title[0]).toBe('Stav podmínek pravidel v2 u signálu:')
  expect(title[1]).toBe('• závěr dne signálu 5321.25')
  expect(title[2]).toBe(
    `• v2_gamma: platí (flip 5300.00, total GEX +1.50 mld; řádek ${formatMinute(ROW_TS)})`,
  )
  expect(title[4]).toBe(
    `• v2_max_pain: bez dat: archiv OI řetěz nenese (archiv OI čten ${formatMinute(READ_AT)})`,
  )
  expect(title.every((item, index) => index === 0 || item.startsWith('• '))).toBe(true)
  expect(screen.getByText(/Pravidla v2\s+= stav tří podmínek zapsaný při uzavření/)).not.toBeNull()
})

test('API starší než záložka: věta místo pádu, v1 a knihovna zůstávají', async () => {
  const oldTrade: DailySetupTrade = { ...CLOSED_TRADE, positioning: undefined }
  mockApi(record({ ...FIVE_DAYS, rules: undefined, trades: [oldTrade] }))
  renderDaily()
  const missing = await screen.findByTestId('daily-rules-missing-ES')
  expect(missing.getAttribute('role')).toBe('alert')
  expect(missing.textContent).toContain('Karty pravidel v2 server nedodal')
  expect(screen.queryByTestId('daily-card-ES-v2_gamma')).toBeNull()
  expect(screen.getByTestId('daily-card-ES-v1')).not.toBeNull()
  const row = screen.getByTestId('daily-trade-ES-2026-11-27-v1')
  expect(cell(row, 'Pravidla v2')).toBe('server stav podmínek nedodal')
  expect(cell(row, 'R')).toBe('+0.39')
})

test('texty podmínek: neznámé kódy doslova, chybějící hodnoty pomlčkou', () => {
  expect(conditionStateText(condition('v2_gamma', 'fails'))).toBe('neplatí')
  expect(conditionStateText(condition('v2_gamma', 'novy_stav'))).toBe('novy_stav')
  expect(conditionStateText(condition('v2_gamma', 'no_data', { reason: 'stale' }))).toBe(
    'bez dat: řádek starší než 15 minut',
  )
  expect(conditionStateText(condition('v2_gamma', 'no_data', { reason: 'novy_duvod' }))).toBe(
    'bez dat: novy_duvod',
  )
  expect(conditionStateText(condition('v2_gamma', 'no_data'))).toBe('bez dat: důvod neuveden')
  const reasons = [
    ['no_chain', 'řetěz se nesleduje'],
    ['no_partition', 'bez partice dne'],
    ['no_row', 'žádný řádek před časem čtení'],
    ['empty_profile', 'prázdný profil'],
    ['no_level', 'řádek bez úrovně'],
    ['roll', 'hranice rollu mezi řádkem a závěrem'],
  ]
  for (const [reason, text] of reasons) {
    expect(conditionStateText(condition('v2_put_wall', 'no_data', { reason }))).toBe(
      `bez dat: ${text}`,
    )
  }
  // prázdný profil: řádek se přečetl, hodnoty v něm nejsou
  const empty = condition('v2_gamma', 'no_data', {
    reason: 'empty_profile',
    values: { flip: null, total_gex: null },
    row_ts: ROW_TS,
  })
  expect(conditionValuesText(empty)).toBe('flip není, total GEX —')
  expect(conditionSourceText(empty)).toBe(`řádek ${formatMinute(ROW_TS)}`)
  expect(
    conditionValuesText(condition('v2_put_wall', 'no_data', { values: { put_wall: null } })),
  ).toBe('put wall —')
  // žádný řádek se nepřečetl: bez hodnot a bez zdroje
  expect(conditionValuesText(condition('v2_gamma', 'no_data', { reason: 'no_chain' }))).toBe('')
  expect(conditionSourceText(condition('v2_gamma', 'no_data', { reason: 'no_chain' }))).toBe('')
  // pravidlo, které tato verze UI nezná
  expect(ruleLabel('v2_nove')).toBe('v2_nove')
  expect(ruleShortLabel('v2_nove')).toBe('v2_nove')
  expect(
    conditionValuesText(condition('v2_nove', 'holds', { values: { hladina: 5, jina: null } })),
  ).toBe('hladina 5, jina —')
  expect([1.5e9, -2e9, 2.5e8, -1234, 0, null].map((value) => formatGex(value))).toEqual([
    '+1.50 mld',
    '-2.00 mld',
    '+250.00 mil.',
    '-1234',
    '0',
    '—',
  ])
})
