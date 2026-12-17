/** Briefing (#674): smoke render + předvyplnění ranního plánu do deníku. */
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, expect, test, vi } from 'vitest'
import { BriefingView, PinnedContractHint } from './BriefingView'
import { expectWriteGuarded } from '../test/viewer'
import { IVR_PRIMARY_HIDDEN_BY } from '../api/briefing'

const useAppStateMock = vi.fn()
vi.mock('../state/AppState', () => ({
  useAppState: () => useAppStateMock(),
}))

const fetchMock = vi.fn()
const setJournalDraft = vi.fn()
const setView = vi.fn()

function appState(overrides: Record<string, unknown> = {}) {
  return {
    regimeInfo: { state: null, measuredFlip: null, dynamicFlip: null },
    symbol: 'ES',
    selectedExpiry: '20260813',
    setJournalDraft,
    setView,
    status: { engine: 'online' },
    alerts: [],
    ...overrides,
  }
}

beforeEach(() => {
  vi.stubGlobal('fetch', fetchMock)
  fetchMock.mockReset()
  setJournalDraft.mockReset()
  setView.mockReset()
  useAppStateMock.mockReturnValue(appState())
})

afterEach(() => {
  vi.useRealTimers()
})

/** Pevné „teď" pro testy verdiktu dne: stav karty závisí na obchodním dni a US openu,
takže test nesmí záviset na dni běhu. Falšuje se jen Date — časovače běží reálně. */
function freezeDate(iso: string) {
  vi.useFakeTimers({ toFake: ['Date'] })
  vi.setSystemTime(new Date(iso))
}

/** Uložený verdikt enginu (#1595): čtvrtek 24. 9. 2026, US open 13:30 UTC = 15:30 SELČ. */
const STORED_ROW = {
  id: 7,
  session_date: '2026-09-24',
  symbol: 'ES',
  verdict: 'long',
  score: 5,
  votes: [
    { name: 'trend_higher', vote: 2, reason: 'vyšší TF (týden, den) rostoucí' },
    { name: 'overnight', vote: -1, reason: 'cena 6446 pod včerejším close 6450' },
    { name: 'gamma', vote: 0, reason: 'pozitivní gamma, ale po útesu 83 % gammy — tlumení tenké, nehlasuje' }, // prettier-ignore
  ],
  rules_version: 3,
  created_at: '2026-09-23T22:05:00+00:00',
  updated_at: '2026-09-24T13:25:00+00:00',
}

function mockApis(overrides: Record<string, unknown> = {}) {
  fetchMock.mockImplementation((url: string) => {
    const path = String(url)
    const body = (data: unknown, status = 200) =>
      Promise.resolve({ ok: status < 300, status, json: () => Promise.resolve(data) })
    if (path.includes('/bars/')) {
      // Bary podle seance (?date=) — „včerejšek“ PDC je jiná seance než dnešek (#1596)
      const date = new URL(path, 'http://x').searchParams.get('date') ?? ''
      const byDate = overrides['barsByDate'] as Record<string, unknown> | undefined
      return body(byDate?.[date] ?? overrides['bars'] ?? { bars: [] })
    }
    if (path.includes('/instruments/')) return body(overrides['days'] ?? { days: [] })
    if (path.includes('/levels/')) return body(overrides['levels'] ?? { levels: [] })
    if (path.includes('/oidelta/')) return body({ symbol: 'ES', expiry: '20260813', days: null })
    if (path.includes('/gammacliff/'))
      return body(overrides['gammacliff'] ?? { today: null, rows: [] })
    if (path.includes('/news/upcoming')) return body({ upcoming: [] })
    if (path.includes('/sentiment/state')) return body(null)
    if (path.includes('/gexforward/')) return body({ days: [] })
    if (path.includes('/volregime/')) return body(overrides['volregime'] ?? { rows: [] })
    if (path.includes('/emrespect/')) return body(overrides['emrespect'] ?? { summary: null })
    if (path.includes('/ivrank/')) return body(overrides['ivrank'] ?? { latest: [] })
    if (path.includes('/tendency/')) return body(overrides['tendency'] ?? { tendency: [] })
    if (path.includes('/news/reactions/typical')) return body(overrides['typical'] ?? { typical: [] }) // prettier-ignore
    if (path.includes('/briefing/verdicts'))
      return body(overrides['verdicts'] ?? { verdicts: [] }, (overrides['verdictsStatus'] as number) ?? 200) // prettier-ignore
    if (path.includes('/candles/')) {
      const tf = new URL(path, 'http://x').searchParams.get('tf') ?? 'D'
      const byTf = (overrides['candles'] ?? {}) as Record<string, unknown[]>
      return body({ candles: byTf[tf] ?? [] })
    }
    if (path.includes('/option-plans/') && path.endsWith('/image'))
      return Promise.resolve({ ok: true, status: 200, blob: () => Promise.resolve(new Blob(['png'])) }) // prettier-ignore
    if (path.includes('/option-plans'))
      return body(overrides['optionPlans'] ?? { option_plans: [] }, (overrides['optionPlansStatus'] as number) ?? 200) // prettier-ignore
    if (path.includes('/scenarios')) return body(overrides['scenarios'] ?? { scenarios: [] })
    if (path.includes('/settings')) return body(overrides['settings'] ?? { settings: {} })
    return body({})
  })
}

/** Briefing verdikt nikdy nepočítá ani neposílá (#1595) — zapisuje jen engine. */
function postCalls() {
  return fetchMock.mock.calls.filter((call) => (call[1] as RequestInit | undefined)?.method === 'POST') // prettier-ignore
}

/** Rostoucí zigzag: swingy > trend, ať struktura HH/HL vyjde (viz trend.test.ts). */
function risingCandles(count: number, step = 2): Array<Record<string, unknown>> {
  return Array.from({ length: count }, (_, i) => {
    const phase = (i % 8) / 8
    const swing = (phase < 0.5 ? phase * 2 : (1 - phase) * 2) * 12
    const close = 6000 + step * i + swing
    return {
      ts: new Date(Date.UTC(2026, 7, 1) + i * 3_600_000).toISOString(),
      open: close,
      high: close + 1,
      low: close - 1,
      close,
      volume: 100,
      partial: false,
    }
  })
}

test('karta Trend (#1089): směr per timeframe a čtení shora dolů', async () => {
  mockApis({
    candles: {
      W: risingCandles(60),
      D: risingCandles(60),
      '240': risingCandles(60),
      '60': risingCandles(60, -2),
      '15': risingCandles(5),
    },
  })
  render(<BriefingView />)
  await waitFor(() => {
    expect(screen.getByTestId('trend-reading').textContent).toContain('Vyšší TF: rostoucí.')
  })
  expect(screen.getByTestId('trend-row-W').textContent).toContain('rostoucí ●')
  expect(screen.getByTestId('trend-row-60').textContent).toContain('klesající')
  // Málo dat se přizná, nic se nedosazuje
  expect(screen.getByTestId('trend-row-15').textContent).toContain('málo dat (5/20 svíček)')
})

test('Shrnutí dne (#1595): uložený verdikt enginu před openem — předběžný se stářím, hlasy z řádku, úrovně obratu', async () => {
  freezeDate('2026-09-24T13:28:00Z') // čtvrtek, 2 min před US openem (13:30 UTC)
  const rising = risingCandles(60)
  mockApis({
    candles: { W: rising, D: rising, '240': rising, '60': rising, '15': rising },
    bars: { bars: [{ ts_min: '2026-08-13T13:00:00Z', open: 6440, high: 6450, low: 6430, close: 6446, volume: 10 }] }, // prettier-ignore
    levels: { levels: [{ ts_min: '2026-08-13T14:00:00Z', flip: 6430, call_wall: 6500, put_wall: 6400, centroid: 6445, total_gex: -900 }] }, // prettier-ignore
    verdicts: { verdicts: [{ ...STORED_ROW, session_date: '2026-09-23', verdict: 'short' }, STORED_ROW] }, // prettier-ignore
  })
  render(<BriefingView />)
  await waitFor(() => {
    expect(screen.getByTestId('summary-verdict').textContent).toBe('Spíše LONG den')
  })
  expect(screen.getByTestId('summary-verdict-text').textContent).toContain('skóre +5')
  expect(screen.getByTestId('summary-verdict-state').textContent).toBe(
    'předběžný: engine ho přepočítává každých 5 min, od 15:15 každou minutu; platí poslední stav před openem 15:30. Uloženo 15:25, před 3 min.',
  )
  // Hlasy a důvody z uloženého řádku — Briefing nic nepřepočítává
  expect(screen.getByText(/cena 6446 pod včerejším close 6450/)).toBeTruthy()
  expect(screen.getByText(/tlumení tenké, nehlasuje/)).toBeTruthy()
  // Tooltip v odrážkách s odřádkováním (vzor ivRankTooltip)
  const title = screen.getByTestId('summary-verdict').getAttribute('title') ?? ''
  expect(title).toContain('\n• ')
  expect(title).toContain('engine')
  const verdictGet = fetchMock.mock.calls.find((call) => String(call[0]).includes('/briefing/verdicts')) // prettier-ignore
  expect(String(verdictGet?.[0])).toContain('/briefing/verdicts?symbol=ES&days=1')
  const levelsText = screen.getByTestId('summary-levels').textContent ?? ''
  expect(levelsText).toContain('Těžiště GEX · podpora')
  expect(levelsText).toContain('Call wall · odpor')
  expect(postCalls()).toHaveLength(0)
})

test('po US openu je uložený verdikt zmrazený — poslední zápis (#1585, #1595)', async () => {
  freezeDate('2026-09-24T15:00:00Z') // čtvrtek, 1,5 h po US openu
  mockApis({ verdicts: { verdicts: [{ ...STORED_ROW, updated_at: '2026-09-24T13:29:05Z' }] } })
  render(<BriefingView />)
  await waitFor(() => {
    expect(screen.getByTestId('summary-verdict').textContent).toBe('Spíše LONG den')
  })
  expect(screen.getByTestId('summary-verdict-state').textContent).toBe(
    'zmrazený — poslední zápis 15:29',
  )
  expect(postCalls()).toHaveLength(0)
})

test('bez uloženého řádku po openu je vidět mezera, žádný náhradní výpočet (#1595)', async () => {
  freezeDate('2026-09-24T15:00:00Z')
  const rising = risingCandles(60)
  mockApis({ candles: { W: rising, D: rising, '240': rising, '60': rising, '15': rising } })
  render(<BriefingView />)
  await waitFor(() => {
    expect(screen.getByTestId('summary-verdict').textContent).toBe(
      'Verdikt pro tuto seanci nevznikl.',
    )
  })
  expect(screen.queryByTestId('summary-verdict-text')).toBeNull()
  expect(postCalls()).toHaveLength(0)
})

test('o víkendu se verdikt nevydává — sobota nemá US open ani settle (#1309)', async () => {
  freezeDate('2026-09-26T15:00:00Z') // sobota
  mockApis()
  render(<BriefingView />)
  await waitFor(() => {
    expect(screen.getByTestId('summary-verdict').textContent).toBe(
      'Verdikt se nevydává — sobota 26. 9. není obchodní seance.',
    )
  })
  expect(postCalls()).toHaveLength(0)
})

test('symbol bez pipeline enginu: verdikt nikdo nepočítá (#1595)', async () => {
  freezeDate('2026-09-24T12:00:00Z')
  useAppStateMock.mockReturnValue(appState({ symbol: 'AAPL', status: { engine: 'online', symbols: 'ES,NQ' } })) // prettier-ignore
  mockApis()
  render(<BriefingView />)
  await waitFor(() => {
    expect(screen.getByTestId('summary-verdict').textContent).toBe(
      'Engine pro tento symbol verdikt nepočítá.',
    )
  })
})

test('chyba čtení verdiktu je výslovná s kódem, ne „bez verdiktu" (#1595)', async () => {
  freezeDate('2026-09-24T12:00:00Z')
  mockApis({ verdicts: { detail: 'db down' }, verdictsStatus: 503 })
  render(<BriefingView />)
  const alert = await screen.findByRole('alert')
  expect(alert.textContent).toBe('Verdikt se nepodařilo načíst (HTTP 503)')
  expect(alert.getAttribute('data-testid')).toBe('summary-verdict')
})

test('karta Trend bez svíček říká, že se načítají / chybí', async () => {
  mockApis()
  render(<BriefingView />)
  await waitFor(() => {
    expect(screen.getByTestId('trend-reading').textContent).toBe(
      'Zatím málo svíček pro čtení trendu.',
    )
  })
})

test('prázdný stav drží tvar — všechny karty s fallback texty', async () => {
  mockApis()
  render(<BriefingView />)
  expect(screen.getByText(/Ranní briefing · ES/)).toBeTruthy()
  await waitFor(() => {
    expect(screen.getByText('Levels dnešní seance zatím nejsou.')).toBeTruthy()
  })
  expect(screen.getByText(/ΔOI bude po ranním OI archivu/)).toBeTruthy()
  expect(screen.getByText(/Odpad gammy se spočítá/)).toBeTruthy()
  expect(screen.getByText('Dnes žádné plánované eventy v kalendáři.')).toBeTruthy()
})

test('karta Volatilita (#873): hodnoty z /volregime a /emrespect, EM z prop', async () => {
  mockApis({
    volregime: {
      rows: [
        { session_date: '2026-08-25', session_range: 42, percentile: 0.54, bucket: 'normal', sample: 252 }, // prettier-ignore
      ],
    },
    emrespect: {
      summary: { window_days: 90, n: 12, close_in_band_share: 0.75, touch_upper_share: 0.25, touch_lower_share: 0.17 }, // prettier-ignore
    },
  })
  render(
    <BriefingView
      expectedMove={{ refMinuteIdx: 0, preOpen: true, anchor: 7600, atmStrike: 7600, em: 38.5, upper: 7638.5, lower: 7561.5 }} // prettier-ignore
    />,
  )
  await waitFor(() => {
    expect(screen.getByTestId('vol-bucket').textContent).toContain('normální · p54 (252 seancí)')
  })
  expect(screen.getByTestId('vol-em').textContent).toContain('±38.5 b (0.51 % spotu)')
  expect(screen.getByTestId('vol-em').textContent).toContain('pre-open odhad')
  expect(screen.getByTestId('vol-emrespect').textContent).toContain('close uvnitř pásma 75 % dnů (n=12/90 d)') // prettier-ignore
})

test.runIf(IVR_PRIMARY_HIDDEN_BY !== null)(
  'skryté primární IVR (#1905): řádek „—“ s odkazem, prémie se nepočítá',
  async () => {
    mockApis({
      ivrank: {
        latest: [
          { session_date: '2026-11-25', source: 'ibkr', iv: 0.912784, iv_rank: 0.95, iv_percentile: 0.99, sample: 252 }, // prettier-ignore
          { session_date: '2026-11-25', source: 'tasty', iv: 0.243, iv_rank: 0.4, iv_percentile: 0.5, sample: 252 }, // prettier-ignore
        ],
      },
    })
    render(<BriefingView />)
    await waitFor(() => {
      expect(screen.getByTestId('vol-ivr').textContent).toContain('— dočasně skrytý (#1905)')
    })
    const title = screen.getByTestId('vol-ivr').getAttribute('title') ?? ''
    expect(title).toContain('dočasně skrytý (#1905)')
    expect(title).not.toContain('p99')
    expect(screen.getByTestId('vol-premium').textContent).toContain(
      '— IV percentil je dočasně skrytý (#1905)',
    )
  },
)

// Dočasně (#1905): primární IVR je skryté, testy se vrátí s opravou řady ibkr
test.skipIf(IVR_PRIMARY_HIDDEN_BY !== null)(
  'IV percentil (#871): primárně ibkr percentil, rank a tasty v tooltipu',
  async () => {
    mockApis({
      ivrank: {
        latest: [
          { session_date: '2026-08-26', source: 'ibkr', iv: 0.1191, iv_rank: 0.31, iv_percentile: 0.19, sample: 252 }, // prettier-ignore
          { session_date: '2026-08-26', source: 'tasty', iv: 0.1557, iv_rank: 0.3119, iv_percentile: 0.1883, sample: 0 }, // prettier-ignore
        ],
      },
    })
    render(<BriefingView />)
    await waitFor(() => {
      expect(screen.getByTestId('vol-ivr').textContent).toContain('p19 · IV 11.9 % (252 dnů)')
    })
    const title = screen.getByTestId('vol-ivr').getAttribute('title') ?? ''
    expect(title).toContain('IV Rank')
    expect(title).toContain('31')
    expect(title).toContain('tasty')
    // Řada pod MIN_SAMPLE (percentil null) se chová jako bez dat
  },
)

test.skipIf(IVR_PRIMARY_HIDDEN_BY !== null)(
  'IV percentil bez ibkr řady říká, že se plní po settle',
  async () => {
    mockApis({
      ivrank: {
        latest: [
          { session_date: '2026-08-26', source: 'ibkr', iv: 0.12, iv_rank: null, iv_percentile: null, sample: 10 }, // prettier-ignore
        ],
      },
    })
    render(<BriefingView />)
    await waitFor(() => {
      expect(screen.getByTestId('vol-ivr').textContent).toContain('bez dat')
    })
  },
)

test('karta Volatilita bez dat říká proč — žádný dosazený default (ADR-0028)', async () => {
  mockApis()
  render(<BriefingView />)
  await waitFor(() => {
    expect(screen.getByTestId('vol-bucket').textContent).toContain('bez dat')
  })
  expect(screen.getByTestId('vol-em').textContent).toContain('bez straddlu')
  expect(screen.getByTestId('vol-emrespect').textContent).toContain('statistika se teprve sbírá')
})

test('☀ založí ranní plán s kostrou textu a přepne na Deník', async () => {
  mockApis({
    levels: {
      levels: [
        {
          ts_min: '2026-08-13T14:00:00Z',
          flip: 6430,
          call_wall: 6500,
          put_wall: 6400,
          centroid: 6445,
          total_gex: 900,
        },
      ],
    },
  })
  render(<BriefingView />)
  await waitFor(() => {
    expect(screen.getByText('6430')).toBeTruthy()
  })

  fireEvent.click(screen.getByText('☀ Založit ranní plán do deníku'))

  expect(setView).toHaveBeenCalledWith('journal')
  const draft = setJournalDraft.mock.calls[0][0] as { text: string }
  expect(draft.text).toContain('Plán dne ES:')
  expect(draft.text).toContain('flip 6430')
  // Volatility box (#873) je v kostře vždy — i bez dat s poctivým „bez dat"
  expect(draft.text).toContain('- Volatilita: ')
  expect(draft.text).toContain('- [ ] riziko přizpůsobeno režimu')
})

test('☀ plán bere verdikt z uloženého řádku enginu (#1595)', async () => {
  freezeDate('2026-09-24T13:28:00Z')
  mockApis({ verdicts: { verdicts: [STORED_ROW] } })
  render(<BriefingView />)
  await waitFor(() => {
    expect(screen.getByTestId('summary-verdict').textContent).toBe('Spíše LONG den')
  })

  fireEvent.click(screen.getByText('☀ Založit ranní plán do deníku'))

  const draft = setJournalDraft.mock.calls[0][0] as { text: string }
  expect(draft.text).toContain('- Verdikt dne: Spíše long den (skóre +5)')
  expect(draft.text).toContain('(předběžný, uloženo 15:25)')
  expect(postCalls()).toHaveLength(0)
})

test('Ranní checklist (#1241): útes minulé seance, slabá zeď, gap-and-hold', async () => {
  mockApis({
    candles: { W: risingCandles(60), D: risingCandles(60), '4h': risingCandles(60), '1h': risingCandles(60), '15m': risingCandles(60) }, // prettier-ignore
    bars: { bars: [{ ts_min: '2026-09-21T13:15:00Z', open: 30240, high: 30245, low: 30235, close: 30240, volume: 1 }] }, // prettier-ignore
    days: { days: [{ date: '2026-09-18' }] },
    levels: { levels: [{ ts_min: '2026-09-21T13:15:00Z', flip: 29834, call_wall: 30300, put_wall: 29875, centroid: 30150, total_gex: 74, call_wall_dom: 0.18, put_wall_dom: 0.2 }] }, // prettier-ignore
    gammacliff: { today: null, rows: [{ session_date: '2026-09-18', cliff_share: 0.826, is_opex: true }] }, // prettier-ignore
  })
  render(<BriefingView />)
  const cliff = await screen.findByTestId('check-cliff')
  expect(cliff.textContent).toContain('odpadlo 83 % (OPEX)')
  expect(cliff.className).toContain('checklist-go')
  const wall = screen.getByTestId('check-wall')
  expect(wall.textContent).toContain('dominance 18 %')
  // Stav mapy (#1245) bez kolektoru: bod je, ale „bez dat" — žádný dosazený verdikt
  expect(screen.getByTestId('check-map').className).toContain('checklist-na')
  expect(wall.textContent).toContain('průraz')
  expect(screen.getByTestId('check-rules').textContent).toContain('50 $')
})

test('Včera a overnight (#1596): v pondělí páteční settle = RTH close, gap vůči němu', async () => {
  freezeDate('2026-10-19T12:00:00Z') // pondělí před US openem (13:30 UTC)
  const bar = (ts: string, high: number, low: number, close: number) => ({
    ts_min: ts,
    open: close,
    high,
    low,
    close,
    volume: 100,
  })
  mockApis({
    barsByDate: {
      '2026-10-16': {
        bars: [
          bar('2026-10-16T13:30:00Z', 6660, 6630, 6655),
          bar('2026-10-16T19:59:00Z', 6672, 6668, 6670), // 15:59 ET — PDC
          bar('2026-10-16T20:59:00Z', 6686, 6620, 6676), // 16:59 ET — konec Globexu
        ],
      },
      '2026-10-19': { bars: [bar('2026-10-19T08:00:00Z', 6702, 6698, 6700)] },
    },
  })
  render(<BriefingView />)
  const settle = await screen.findByText('Včerejší settle (16.10.)')
  await waitFor(() => expect(settle.nextElementSibling?.textContent).toBe('6670'))
  expect(screen.getByText('Včerejší rozsah').nextElementSibling?.textContent).toBe('6620 – 6686')
  // Gap +30 b proti RTH close 6670 = 0,45 %; proti poslední minutě Globexu 6676 by byl 0,36 %
  await waitFor(() => expect(screen.getByText(/\(0\.45 %\)/)).toBeTruthy())
  // Nedělní ani sobotní partice se nečte (#1596: v pondělí dřív PDC „—“)
  const barDates = fetchMock.mock.calls
    .map(([url]) => String(url))
    .filter((url) => url.includes('/bars/'))
    .map((url) => new URL(url, 'http://x').searchParams.get('date'))
  expect(barDates).not.toContain('2026-10-18')
  expect(barDates).not.toContain('2026-10-17')
})

/** Scénář NQ dne a plán opce QQQ z něj (F5a #1746); čísla syntetická. */
const NQ_SCENARIO = {
  id: 70,
  symbol: 'NQ',
  day: '2026-11-18',
  created_at: '2026-11-18T14:15:00+00:00',
  deadline: '2026-11-18',
  deadline_ts: '2026-11-18T21:00:00+00:00',
  entry: 20000,
  targets: [19950, 19900],
  path: [],
  annotation_id: null,
  note: null,
  has_image: false,
  image_bytes: 0,
  evaluated_at: null,
  result: null,
  source: 'auto',
  rationale: null,
}

function nqPlan(id: number, scenarioId: number) {
  return {
    id,
    scenario_id: scenarioId,
    day: '2026-11-18',
    created_at: '2026-11-18T14:15:00+00:00',
    rules_version: 1,
    status: 'bez opce',
    verdict: null,
    evaluated_at: null,
    result: null,
    has_image: false,
    live_alerts: [],
    effective: { slot: '9:15', main: null, prices: null, reasons: ['řetěz chybí'], repricing_reasons: null }, // prettier-ignore
  }
}

test('NQ: plán opce pod scénářem, ze kterého vznikl; nenastavený účet = varování', async () => {
  URL.createObjectURL = vi.fn(() => 'blob:plan')
  URL.revokeObjectURL = vi.fn()
  useAppStateMock.mockReturnValue(appState({ symbol: 'NQ' }))
  mockApis({
    scenarios: { scenarios: [NQ_SCENARIO] },
    optionPlans: { option_plans: [nqPlan(9, 70), nqPlan(8, 69)] },
    settings: { settings: { option_plan_account_usd: 1000, option_plan_max_loss_usd: null } },
  })
  render(<BriefingView />)
  const card = await screen.findByTestId('option-plan-9')
  expect(card.previousElementSibling?.getAttribute('data-testid')).toBe('scenario-70')
  expect(card.textContent).toContain('Bez opce: řetěz chybí')
  expect(await screen.findByTestId('option-plan-account-missing')).toBeTruthy()
  expect(screen.queryByTestId('option-plan-8')).toBeNull() // scénář 69 v Briefingu není
  expect(screen.queryByTestId('option-plan-other-symbol')).toBeNull()
})

test('NQ: chyba seznamu plánů je výslovná, žádná náhradní data', async () => {
  useAppStateMock.mockReturnValue(appState({ symbol: 'NQ' }))
  mockApis({ scenarios: { scenarios: [NQ_SCENARIO] }, optionPlansStatus: 503 })
  render(<BriefingView />)
  expect((await screen.findByTestId('option-plan-list-error')).textContent).toBe(
    'Plány opce QQQ se nenačetly: HTTP 503',
  )
  expect(screen.queryByTestId('option-plan-9')).toBeNull()
})

test('ES: plán opce ze scénáře ES nevzniká (#1790), seznam plánů se nečte', async () => {
  mockApis({ scenarios: { scenarios: [{ ...NQ_SCENARIO, symbol: 'ES' }] } })
  render(<BriefingView />)
  expect((await screen.findByTestId('option-plan-other-symbol')).textContent).toContain('#1790')
  const urls = fetchMock.mock.calls.map((call) => String(call[0]))
  expect(urls.some((url) => url.includes('/option-plans'))).toBe(false)
  expect(urls.some((url) => url.includes('/settings'))).toBe(false)
})

test('NQ: alert plánu přes WS načte plány znovu, jiný alert ne (polling není)', async () => {
  URL.createObjectURL = vi.fn(() => 'blob:plan')
  URL.revokeObjectURL = vi.fn()
  useAppStateMock.mockReturnValue(appState({ symbol: 'NQ' }))
  mockApis({
    scenarios: { scenarios: [NQ_SCENARIO] },
    optionPlans: { option_plans: [nqPlan(9, 70)] },
  })
  const { rerender } = render(<BriefingView />)
  await screen.findByTestId('option-plan-9')
  const planCalls = () =>
    fetchMock.mock.calls.filter((call) => /\/option-plans\?/.test(String(call[0]))).length
  expect(planCalls()).toBe(1)
  const setupAlert = { kind: 'setup', symbol: 'NQ', message: 'setup', ts: 1 }
  useAppStateMock.mockReturnValue(appState({ symbol: 'NQ', alerts: [setupAlert] }))
  rerender(<BriefingView />)
  expect(planCalls()).toBe(1)
  const planAlert = {
    kind: 'option_plan_state',
    symbol: 'QQQ',
    message: 'VSTUP',
    ts: 2,
    event: 'vstup',
  }
  useAppStateMock.mockReturnValue(appState({ symbol: 'NQ', alerts: [setupAlert, planAlert] }))
  rerender(<BriefingView />)
  await waitFor(() => expect(planCalls()).toBe(2))
})

test('NQ: nejnovější plán bez scénáře v kartě se ukáže zvlášť, nezmizí', async () => {
  URL.createObjectURL = vi.fn(() => 'blob:plan')
  URL.revokeObjectURL = vi.fn()
  useAppStateMock.mockReturnValue(appState({ symbol: 'NQ' }))
  mockApis({ scenarios: { scenarios: [] }, optionPlans: { option_plans: [nqPlan(9, 71)] } })
  render(<BriefingView />)
  expect((await screen.findByTestId('option-plan-orphan')).textContent).toContain('#71')
  expect(screen.getByTestId('option-plan-9')).toBeTruthy()
  expect(screen.getByTestId('option-plan-toggle-9')).toBeTruthy() // sbalený, jde rozbalit
})

test('NQ: plán vyhodnoceného scénáře je řádek, rozbalí se na celou kartu (Q2 C)', async () => {
  URL.createObjectURL = vi.fn(() => 'blob:plan')
  URL.revokeObjectURL = vi.fn()
  useAppStateMock.mockReturnValue(appState({ symbol: 'NQ' }))
  const evaluated = {
    ...NQ_SCENARIO,
    id: 69,
    day: '2026-11-17',
    evaluated_at: '2026-11-17T21:05:00+00:00',
  }
  mockApis({
    scenarios: { scenarios: [NQ_SCENARIO, evaluated] },
    optionPlans: { option_plans: [nqPlan(9, 70), nqPlan(8, 69)] },
  })
  render(<BriefingView />)
  const full = await screen.findByTestId('option-plan-9')
  expect(full.textContent).toContain('Bez opce: řetěz chybí')
  expect(screen.queryByTestId('option-plan-toggle-9')).toBeNull()
  expect(screen.getByTestId('option-plan-line-8')).toBeTruthy()
  fireEvent.click(screen.getByTestId('option-plan-toggle-8'))
  expect(screen.getByTestId('option-plan-8').textContent).toContain('Bez opce: řetěz chybí')
  expect(screen.queryByTestId('option-plan-line-8')).toBeNull()
})

test('prohlížení (#1853): přidání pinovaného tickeru do watchlistu vypnuté', () => {
  render(<PinnedContractHint root="ES" code="Z6" next="H7" />)
  expectWriteGuarded(() => [screen.getByRole('button', { name: 'Přidat ESZ6' })])
})
