/** Testy živého intraday: WS append minut (#127) + hodinová pojistka refetch. */
import { StrictMode } from 'react'
import { act, renderHook } from '@testing-library/react'
import { afterEach, beforeEach, expect, test, vi } from 'vitest'
import type { LiveSocket } from '../api/ws'
import { useDayData } from './useDayData'
import { assembleReplayDay, fetchDays, fetchReplay, fetchReplayInputs } from './loader'
import { clearBundleCache } from './bundleCache'
import { sessionDateIso } from '../instrument/tz'
import type { ReplayInputs } from './loader'
import { perfCounters, resetPerf, setPerfEnabled } from '../perf/meter'

vi.mock('./loader', async (importOriginal) => {
  const actual = await importOriginal<typeof import('./loader')>()
  return { ...actual, fetchReplayInputs: vi.fn(), fetchReplay: vi.fn(), fetchDays: vi.fn() }
})

/** Minimální vstup: 1 strike × 1 minuta. */
function makeInputs(): ReplayInputs {
  return {
    symbol: 'ES',
    expiry: '20260716',
    date: '2026-07-16',
    minutes: ['2026-07-16T15:00:00.000Z'],
    minuteCapacity: 1,
    snapshotMinutes: [true],
    volumeMissing: [false],
    oiToday: [],
    oiMissing: new Set<string>(),
    oiFilled: new Set<string>(),
    oiLowMinutes: [false],
    catchUpMinutes: new Set<string>(),
    strikes: [7600],
    callOi: new Float32Array([100]),
    putOi: new Float32Array([200]),
    callOiEst: new Float32Array([100]),
    putOiEst: new Float32Array([200]),
    faMinutes: new Set<string>(),
    callPrinted: new Float32Array([0]),
    putPrinted: new Float32Array([0]),
    callStructured: new Float32Array([0]),
    putStructured: new Float32Array([0]),
    hasPrintVol: false,
    callVolume: new Float32Array([10]),
    putVolume: new Float32Array([5]),
    callVolumeKnown: new Float32Array([1]),
    putVolumeKnown: new Float32Array([1]),
    callDelta: new Float32Array([0.5]),
    putDelta: new Float32Array([-0.4]),
    callVega: new Float32Array([0]),
    putVega: new Float32Array([0]),
    callMid: new Float32Array([0]),
    putMid: new Float32Array([0]),
    staleAge: new Float32Array([0]),
    bars: [{ tsIso: '2026-07-16T15:00:00.000Z', close: 7600.5, volume: 1000 }],
    levels: [],
    flow: [],
    oiPrev: [],
    gexProfile: [],
    gexField: null,
    gexProfileFa: [],
    gexFieldFa: null,
    ladder: [],
  }
}

type FakeSocket = LiveSocket & {
  emit: (channel: string, data: unknown) => void
  /** Probuzení zařízení (#1784) a otevření nového socketu po něm. */
  wake: () => void
  reopen: () => void
}

function makeSocket(): FakeSocket {
  const handlers = new Map<string, Set<(data: unknown) => void>>()
  const wakeHandlers = new Set<() => void>()
  const reconnectHandlers = new Set<() => void>()
  const socket = {
    subscribe: (channel: string, handler: (data: unknown) => void) => {
      let set = handlers.get(channel)
      if (!set) {
        set = new Set()
        handlers.set(channel, set)
      }
      set.add(handler)
    },
    unsubscribe: (channel: string, handler: (data: unknown) => void) =>
      handlers.get(channel)?.delete(handler),
    onReconnect: (handler: () => void) => {
      reconnectHandlers.add(handler)
      return () => reconnectHandlers.delete(handler)
    },
    onWake: (handler: () => void) => {
      wakeHandlers.add(handler)
      return () => wakeHandlers.delete(handler)
    },
    connect: () => {},
    close: () => {},
    emit: (channel: string, data: unknown) => handlers.get(channel)?.forEach((h) => h(data)),
    wake: () => wakeHandlers.forEach((h) => h()),
    reopen: () => reconnectHandlers.forEach((h) => h()),
  }
  return socket as unknown as FakeSocket
}

beforeEach(() => {
  vi.useFakeTimers()
  clearBundleCache()
})
afterEach(() => {
  vi.useRealTimers()
  vi.clearAllMocks()
})

test('WS snapshot+price přidá novou minutu (append, ne refetch) — issue #127', async () => {
  vi.mocked(fetchReplayInputs).mockResolvedValue(makeInputs())
  const socket = makeSocket()
  const { result } = renderHook(() =>
    useDayData('ES', '20260716', '2026-07-16', 'intraday', socket),
  )
  await act(async () => {
    await vi.advanceTimersByTimeAsync(0) // úvodní fetch
  })
  expect(result.current.day.grid.minutes).toBe(1)
  expect(fetchReplayInputs).toHaveBeenCalledTimes(1)

  await act(async () => {
    socket.emit('snapshot.ES.20260716', {
      ts_min: '2026-07-16T15:01:00Z',
      rows: [
        { strike: 7600, right: 'C', oi: 100, volume: 30, delta: 0.5 },
        { strike: 7600, right: 'P', oi: 200, volume: 12, delta: -0.4 },
      ],
    })
    socket.emit('price.ES', {
      ts: '2026-07-16T15:01:00Z',
      open: 7600.5,
      high: 7603,
      low: 7600,
      close: 7602,
      volume: 1300,
    })
    await vi.advanceTimersByTimeAsync(500) // debounce flush
  })
  expect(result.current.day.grid.minutes).toBe(2) // minuta přibyla appendem
  expect(fetchReplayInputs).toHaveBeenCalledTimes(1) // bez dalšího refetche
})

test('plný refetch je hodinová pojistka, ne každou minutu — issue #127', async () => {
  // Živý den (#514: historický kešovaný den pojistku záměrně přeskakuje)
  vi.mocked(fetchReplayInputs).mockResolvedValue(makeInputs())
  renderHook(() => useDayData('ES', '20260716', sessionDateIso(), 'intraday', makeSocket()))
  await act(async () => {
    await vi.advanceTimersByTimeAsync(0)
  })
  expect(fetchReplayInputs).toHaveBeenCalledTimes(1)

  await act(async () => {
    await vi.advanceTimersByTimeAsync(120_000) // 2 minuty → žádný refetch
  })
  expect(fetchReplayInputs).toHaveBeenCalledTimes(1)

  await act(async () => {
    await vi.advanceTimersByTimeAsync(3_600_000) // hodina → pojistný refetch
  })
  expect(fetchReplayInputs).toHaveBeenCalledTimes(2)
})

test('živý spot přidá rozdělanou svíčku na náběžnou hranu a uzavře ji snapshotem (#128)', async () => {
  vi.mocked(fetchReplayInputs).mockResolvedValue(makeInputs())
  const socket = makeSocket()
  const { result } = renderHook(() =>
    useDayData('ES', '20260716', '2026-07-16', 'intraday', socket),
  )
  await act(async () => {
    await vi.advanceTimersByTimeAsync(0)
  })
  const staticPrice = result.current.day.overlays.price!
  expect(result.current.day.grid.minutes).toBe(1)
  expect(result.current.live.bars).toHaveLength(0)

  // spot v nové (neuzavřené) minutě 15:01 → rozdělaná svíčka v ŽIVÉ vrstvě (#141)
  await act(async () => {
    socket.emit('spot.ES', { ts: '2026-07-16T15:01:30Z', price: 7602 })
  })
  let live = result.current.live.bars
  expect(live).toHaveLength(1)
  expect(live[0].minuteIdx).toBe(1) // náběžná hrana = grid.minutes
  expect(live[0].open).toBe(7602)
  expect(live[0].close).toBe(7602)
  // Statická data se spot tickem nesmí dotknout — jinak by se překreslila statická vrstva
  expect(result.current.day.overlays.price).toBe(staticPrice)

  // další ticky téže minuty: aktualizují high/low/close, žádná další svíčka
  await act(async () => {
    socket.emit('spot.ES', { ts: '2026-07-16T15:01:45Z', price: 7605 })
    socket.emit('spot.ES', { ts: '2026-07-16T15:01:50Z', price: 7601 })
  })
  live = result.current.live.bars
  expect(live).toHaveLength(1)
  expect(live[0].high).toBe(7605)
  expect(live[0].low).toBe(7601)
  expect(live[0].close).toBe(7601)
  expect(result.current.day.overlays.price).toBe(staticPrice)

  // minuta se uzavře (snapshot+price) → svíčka přechází do statické vrstvy
  await act(async () => {
    socket.emit('snapshot.ES.20260716', {
      ts_min: '2026-07-16T15:01:00Z',
      rows: [{ strike: 7600, right: 'C', oi: 100, volume: 30, delta: 0.5 }],
    })
    socket.emit('price.ES', {
      ts: '2026-07-16T15:01:00Z',
      open: 7602,
      high: 7605,
      low: 7601,
      close: 7601,
      volume: 1300,
    })
    await vi.advanceTimersByTimeAsync(500)
  })
  expect(result.current.day.grid.minutes).toBe(2)
  expect(result.current.live.bars).toHaveLength(0)
  expect(result.current.day.overlays.price!.filter((bar) => bar.minuteIdx === 1)).toHaveLength(1)
})

test('statická data drží identitu napříč spot ticky — dynamická vrstva (#141)', async () => {
  vi.mocked(fetchReplayInputs).mockResolvedValue(makeInputs())
  const socket = makeSocket()
  const { result } = renderHook(() =>
    useDayData('ES', '20260716', '2026-07-16', 'intraday', socket),
  )
  await act(async () => {
    await vi.advanceTimersByTimeAsync(0)
  })
  const day = result.current.day

  await act(async () => {
    socket.emit('spot.ES', { ts: '2026-07-16T15:01:10Z', price: 7602 })
    socket.emit('spot.ES', { ts: '2026-07-16T15:01:20Z', price: 7607 })
    socket.emit('spot.ES', { ts: '2026-07-16T15:01:30Z', price: 7599 })
  })
  // Celý statický den (grid, overlays, panely, popisky os) musí zůstat TOTOŽNÝ objekt —
  // na tom stojí memoizace statické vrstvy overlaye v Heatmapě (#141).
  expect(result.current.day).toBe(day)
  expect(result.current.live.bars).toHaveLength(1)
  expect(result.current.live.bars[0].close).toBe(7599)
  expect(result.current.live.labels).toHaveLength(1)
})

test('bar dorazí v jiném flushi než snapshot — svíčka se přesto objeví (#133)', async () => {
  vi.mocked(fetchReplayInputs).mockResolvedValue(makeInputs())
  const socket = makeSocket()
  const { result } = renderHook(() =>
    useDayData('ES', '20260716', '2026-07-16', 'intraday', socket),
  )
  await act(async () => {
    await vi.advanceTimersByTimeAsync(0)
  })

  // Snapshot minuty 15:01 (bez baru) → mřížka roste, svíčka pro tu minutu zatím není
  await act(async () => {
    socket.emit('snapshot.ES.20260716', {
      ts_min: '2026-07-16T15:01:00Z',
      rows: [{ strike: 7600, right: 'C', oi: 100, volume: 30, delta: 0.5 }],
    })
    await vi.advanceTimersByTimeAsync(500)
  })
  expect(result.current.day.grid.minutes).toBe(2)
  expect(result.current.day.overlays.price!.filter((b) => b.minuteIdx === 1)).toHaveLength(0)

  // Bar téže minuty dorazí až v dalším flushi → musí se aplikovat na existující minutu
  await act(async () => {
    socket.emit('price.ES', {
      ts: '2026-07-16T15:01:00Z',
      open: 7601,
      high: 7605,
      low: 7600,
      close: 7602,
      volume: 1300,
    })
    await vi.advanceTimersByTimeAsync(500)
  })
  const candle = result.current.day.overlays.price!.filter((b) => b.minuteIdx === 1)
  expect(candle).toHaveLength(1) // svíčka se objevila, nezmizela
  expect(candle[0].close).toBe(7602)
})

test('StrictMode: uzavřená minuta se neztratí dvojím během updateru (#143)', async () => {
  vi.mocked(fetchReplayInputs).mockResolvedValue(makeInputs())
  const socket = makeSocket()
  const { result } = renderHook(
    () => useDayData('ES', '20260716', '2026-07-16', 'intraday', socket),
    { wrapper: StrictMode },
  )
  await act(async () => {
    await vi.advanceTimersByTimeAsync(0)
  })
  expect(result.current.day.grid.minutes).toBe(1)

  await act(async () => {
    socket.emit('snapshot.ES.20260716', {
      ts_min: '2026-07-16T15:01:00Z',
      rows: [{ strike: 7600, right: 'C', oi: 100, volume: 30, delta: 0.5 }],
    })
    socket.emit('price.ES', {
      ts: '2026-07-16T15:01:00Z',
      open: 7600.5,
      high: 7603,
      low: 7600,
      close: 7602,
      volume: 1300,
    })
    await vi.advanceTimersByTimeAsync(500)
  })
  // Updater se ve StrictMode volá dvakrát — minuta i její svíčka musí přežít oba průběhy
  expect(result.current.day.grid.minutes).toBe(2)
  expect(result.current.day.overlays.price!.filter((bar) => bar.minuteIdx === 1)).toHaveLength(1)
})

test('uzavřená minuta bez baru drží svíčku ze spotu, dokud bar nedorazí (#143)', async () => {
  vi.mocked(fetchReplayInputs).mockResolvedValue(makeInputs())
  const socket = makeSocket()
  const { result } = renderHook(() =>
    useDayData('ES', '20260716', '2026-07-16', 'intraday', socket),
  )
  await act(async () => {
    await vi.advanceTimersByTimeAsync(0)
  })

  // Spot v rozdělané minutě 15:01
  await act(async () => {
    socket.emit('spot.ES', { ts: '2026-07-16T15:01:20Z', price: 7602 })
    socket.emit('spot.ES', { ts: '2026-07-16T15:01:50Z', price: 7605 })
  })
  expect(result.current.live.bars.at(-1)!.minuteIdx).toBe(1)

  // Minuta se uzavře snapshotem, ale bar z price kanálu (zatím) nedorazil —
  // svíčka nesmí zmizet, jinak v grafu chybí předchozí svíce (#143)
  await act(async () => {
    socket.emit('snapshot.ES.20260716', {
      ts_min: '2026-07-16T15:01:00Z',
      rows: [{ strike: 7600, right: 'C', oi: 100, volume: 30, delta: 0.5 }],
    })
    await vi.advanceTimersByTimeAsync(500)
  })
  expect(result.current.day.grid.minutes).toBe(2)
  expect(result.current.day.overlays.price!.filter((bar) => bar.minuteIdx === 1)).toHaveLength(0)
  const fallback = result.current.live.bars.filter((bar) => bar.minuteIdx === 1)
  expect(fallback).toHaveLength(1)
  expect(fallback[0].high).toBe(7605)

  // Skutečný bar dorazí později → nahradí spot zálohu (jediná svíčka, hodnoty z baru)
  await act(async () => {
    socket.emit('price.ES', {
      ts: '2026-07-16T15:01:00Z',
      open: 7601,
      high: 7606,
      low: 7600,
      close: 7603,
      volume: 1300,
    })
    await vi.advanceTimersByTimeAsync(500)
  })
  const real = result.current.day.overlays.price!.filter((bar) => bar.minuteIdx === 1)
  expect(real).toHaveLength(1)
  expect(real[0].close).toBe(7603)
  expect(real[0].high).toBe(7606)
  expect(result.current.live.bars).toHaveLength(0) // záloha zanikla
})

test('provizorní bar zaplní minutu, ale nezastaví živou svíčku (ADR-0005)', async () => {
  vi.mocked(fetchReplayInputs).mockResolvedValue(makeInputs())
  const socket = makeSocket()
  const { result } = renderHook(() =>
    useDayData('ES', '20260716', '2026-07-16', 'intraday', socket),
  )
  await act(async () => {
    await vi.advanceTimersByTimeAsync(0)
  })

  // Spot běží v rozdělané minutě 15:01
  await act(async () => {
    socket.emit('spot.ES', { ts: '2026-07-16T15:01:20Z', price: 7602 })
  })
  expect(result.current.live.bars.at(-1)!.minuteIdx).toBe(1)

  // Engine pošle snapshot 15:01 + PROVIZORNÍ bar téže minuty (final: false)
  await act(async () => {
    socket.emit('snapshot.ES.20260716', {
      ts_min: '2026-07-16T15:01:00Z',
      rows: [{ strike: 7600, right: 'C', oi: 100, volume: 30, delta: 0.5 }],
    })
    socket.emit('price.ES', {
      ts: '2026-07-16T15:01:00Z',
      open: 7601,
      high: 7604,
      low: 7600,
      close: 7603,
      volume: 900,
      final: false,
    })
    await vi.advanceTimersByTimeAsync(500)
  })
  // Minuta má bar (přežije refresh), ale spot svíčka ji dál přebíjí — je živější
  expect(result.current.day.overlays.price!.some((bar) => bar.minuteIdx === 1)).toBe(true)
  expect(result.current.live.bars.some((bar) => bar.minuteIdx === 1)).toBe(true)

  // Další spot tick se pořád propisuje
  await act(async () => {
    socket.emit('spot.ES', { ts: '2026-07-16T15:01:50Z', price: 7609 })
  })
  expect(result.current.live.bars.find((bar) => bar.minuteIdx === 1)!.high).toBe(7609)

  // Finální bar minutu uzavře → spot záloha zaniká
  await act(async () => {
    socket.emit('price.ES', {
      ts: '2026-07-16T15:01:00Z',
      open: 7601,
      high: 7610,
      low: 7600,
      close: 7607,
      volume: 1300,
      final: true,
    })
    await vi.advanceTimersByTimeAsync(500)
  })
  expect(result.current.live.bars.some((bar) => bar.minuteIdx === 1)).toBe(false)
  const closed = result.current.day.overlays.price!.filter((bar) => bar.minuteIdx === 1)
  expect(closed).toHaveLength(1)
  expect(closed[0].close).toBe(7607)
})

test('bar bez pole final se bere jako finální (starší engine)', async () => {
  vi.mocked(fetchReplayInputs).mockResolvedValue(makeInputs())
  const socket = makeSocket()
  const { result } = renderHook(() =>
    useDayData('ES', '20260716', '2026-07-16', 'intraday', socket),
  )
  await act(async () => {
    await vi.advanceTimersByTimeAsync(0)
  })
  await act(async () => {
    socket.emit('spot.ES', { ts: '2026-07-16T15:01:20Z', price: 7602 })
    socket.emit('snapshot.ES.20260716', {
      ts_min: '2026-07-16T15:01:00Z',
      rows: [{ strike: 7600, right: 'C', oi: 100, volume: 30, delta: 0.5 }],
    })
    socket.emit('price.ES', {
      ts: '2026-07-16T15:01:00Z',
      open: 7601,
      high: 7605,
      low: 7600,
      close: 7602,
      volume: 1300,
    })
    await vi.advanceTimersByTimeAsync(500)
  })
  expect(result.current.live.bars.some((bar) => bar.minuteIdx === 1)).toBe(false)
  expect(result.current.day.overlays.price!.filter((b) => b.minuteIdx === 1)).toHaveLength(1)
})

test('živá bar-only minuta (výpadek opčního sběru) dostane sloupec na ose (#503)', async () => {
  vi.mocked(fetchReplayInputs).mockResolvedValue(makeInputs())
  const socket = makeSocket()
  const { result } = renderHook(() =>
    useDayData('ES', '20260716', '2026-07-16', 'intraday', socket),
  )
  await act(async () => {
    await vi.advanceTimersByTimeAsync(0)
  })
  expect(result.current.day.grid.minutes).toBe(1)

  // Price kanál jede, snapshot pro 15:01 nikdy nedorazí (výpadek sweepu, #417) —
  // osa X je sjednocení minut ze snapshotů a barů (#459), sloupec musí vzniknout
  await act(async () => {
    socket.emit('price.ES', {
      ts: '2026-07-16T15:01:00Z',
      open: 7601,
      high: 7605,
      low: 7600,
      close: 7602,
      volume: 1300,
    })
    await vi.advanceTimersByTimeAsync(500)
  })
  expect(result.current.day.grid.minutes).toBe(2)
  const candle = result.current.day.overlays.price!.filter((bar) => bar.minuteIdx === 1)
  expect(candle).toHaveLength(1)
  expect(candle[0].close).toBe(7602)
})

test('daily režim nepoužívá intraday live fetch', async () => {
  vi.mocked(fetchDays).mockResolvedValue([])
  renderHook(() => useDayData('ES', '20260716', '2026-07-16', 'daily', makeSocket()))
  await act(async () => {
    await vi.advanceTimersByTimeAsync(3_600_000)
  })
  expect(fetchReplayInputs).not.toHaveBeenCalled()
  expect(fetchReplay).not.toHaveBeenCalled()
})

test('daily skládá dny sekvenčně, sloupce přibývají a progres končí null (#1206)', async () => {
  const listing = ['2026-07-14', '2026-07-15', '2026-07-16'].map((date) => ({
    date,
    expiry: date.replaceAll('-', ''),
  }))
  vi.mocked(fetchDays).mockResolvedValue(listing)
  const order: string[] = []
  vi.mocked(fetchReplay).mockImplementation(async (_symbol, _expiry, date) => {
    order.push(date)
    return { ...assembleReplayDay(makeInputs()), date }
  })
  const { result } = renderHook(() => useDayData('ES', '20260716', '2026-07-16', 'daily'))
  expect(result.current.dailyProgress).toBeNull()
  await act(async () => {
    await vi.advanceTimersByTimeAsync(0)
  })
  // První dny jsou na ose dřív, než dorazí zbytek — a progres říká kolik chybí
  const progress = result.current.dailyProgress
  expect(progress).not.toBeNull()
  expect(progress!.total).toBe(3)
  expect(progress!.done).toBeLessThan(3)
  expect(result.current.day.source).toBe('replay')
  expect(result.current.day.grid.minutes).toBe(progress!.done)
  await act(async () => {
    await vi.advanceTimersByTimeAsync(10)
  })
  expect(order).toEqual(['2026-07-14', '2026-07-15', '2026-07-16'])
  // Daily žádá zredukovaný balík (#1206 fáze 2)
  expect(vi.mocked(fetchReplay).mock.calls[0][3]).toEqual({ resolution: 'daily' })
  expect(result.current.day.grid.minutes).toBe(3)
  expect(result.current.dailyProgress).toBeNull()
})

test('daily: den, který selže, dostane šrafovaný sloupec a progres doběhne (#1206)', async () => {
  vi.mocked(fetchDays).mockResolvedValue([
    { date: '2026-07-15', expiry: '20260715' },
    { date: '2026-07-16', expiry: '20260716' },
  ])
  vi.mocked(fetchReplay).mockImplementation(async (_symbol, _expiry, date) => {
    if (date === '2026-07-15') throw new Error('500')
    return { ...assembleReplayDay(makeInputs()), date }
  })
  const { result } = renderHook(() => useDayData('ES', '20260716', '2026-07-16', 'daily'))
  await act(async () => {
    await vi.advanceTimersByTimeAsync(10)
  })
  expect(result.current.dailyProgress).toBeNull()
  expect(result.current.day.grid.minutes).toBe(2)
  expect(result.current.day.grid.missingMinutes).toEqual([true, false])
})

// ── LRU cache balíků (#514) ────────────────────────────────────────

test('návrat na kešovaný historický den renderuje okamžitě bez dalšího fetche (#514)', async () => {
  clearBundleCache()
  vi.mocked(fetchReplayInputs).mockImplementation(async (symbol, expiry, date) => ({
    ...makeInputs(),
    symbol,
    expiry,
    date,
  }))
  const { result, rerender } = renderHook(
    ({ symbol, expiry }: { symbol: string; expiry: string }) =>
      useDayData(symbol, expiry, '2026-07-16', 'intraday'),
    { initialProps: { symbol: 'ES', expiry: '20260716' } },
  )
  await act(async () => {
    await vi.advanceTimersByTimeAsync(0)
  })
  expect(fetchReplayInputs).toHaveBeenCalledTimes(1)
  expect(result.current.day.source).toBe('replay')

  rerender({ symbol: 'NQ', expiry: '20260716' })
  await act(async () => {
    await vi.advanceTimersByTimeAsync(0)
  })
  expect(fetchReplayInputs).toHaveBeenCalledTimes(2)

  // Návrat: den je historický (2026-07-16 < dnešní seance) → žádný třetí fetch,
  // data jsou k dispozici okamžitě (žádné demo mezistadium)
  rerender({ symbol: 'ES', expiry: '20260716' })
  expect(result.current.day.source).toBe('replay') // okamžitě, žádné demo mezistadium
  expect(result.current.day.grid.minutes).toBe(1)
  await act(async () => {
    await vi.advanceTimersByTimeAsync(0)
  })
  expect(fetchReplayInputs).toHaveBeenCalledTimes(2)
})

test('živý den se po návratu z cache dorovná plným fetchem (#514)', async () => {
  clearBundleCache()
  const today = sessionDateIso()
  vi.mocked(fetchReplayInputs).mockImplementation(async (symbol, expiry, date) => ({
    ...makeInputs(),
    symbol,
    expiry,
    date,
  }))
  const { result, rerender } = renderHook(
    ({ symbol }: { symbol: string }) => useDayData(symbol, '20260716', today, 'intraday'),
    { initialProps: { symbol: 'ES' } },
  )
  await act(async () => {
    await vi.advanceTimersByTimeAsync(0)
  })
  expect(fetchReplayInputs).toHaveBeenCalledTimes(1)
  rerender({ symbol: 'NQ' })
  await act(async () => {
    await vi.advanceTimersByTimeAsync(0)
  })
  rerender({ symbol: 'ES' })
  // Okamžitý render z cache…
  expect(result.current.day.source).toBe('replay')
  expect(result.current.day.grid.minutes).toBe(1)
  await act(async () => {
    await vi.advanceTimersByTimeAsync(0)
  })
  // …ale živý den se DOROVNÁ dalším fetchem (minuty zmeškané bez WS subskripce)
  expect(fetchReplayInputs).toHaveBeenCalledTimes(3)
})

// ── Indikace zastaralých dat (#516) ────────────────────────────────

test('selhané obnovy ukážou stáří dat do 2 cyklů; obnova indikaci smaže (#516)', async () => {
  // Pevný start uprostřed seance: posuny času v testu (+1 h pojistka) nesmí
  // překročit hranici Globex seance 17:00 CT — živý den by přestal být živý
  // a test by padal jen v hodině před hranicí (nalezeno 12. 8. ve 22:21 UTC)
  vi.setSystemTime(new Date('2026-08-12T14:00:00Z'))
  const today = sessionDateIso()
  vi.mocked(fetchReplayInputs).mockResolvedValueOnce({ ...makeInputs(), date: today })
  const { result } = renderHook(() => useDayData('ES', '20260716', today, 'intraday'))
  await act(async () => {
    await vi.advanceTimersByTimeAsync(0)
  })
  expect(result.current.staleData).toBeNull()

  // Dvě selhání po sobě (retry à 30 s) → indikace se stářím posledních dat
  vi.mocked(fetchReplayInputs).mockRejectedValueOnce(new Error('down'))
  vi.mocked(fetchReplayInputs).mockRejectedValueOnce(new Error('down'))
  await act(async () => {
    await vi.advanceTimersByTimeAsync(3_600_000) // pojistka → 1. selhání
  })
  await act(async () => {
    await vi.advanceTimersByTimeAsync(30_000) // retry → 2. selhání
  })
  expect(result.current.staleData).not.toBeNull()
  expect(result.current.staleData?.failures).toBeGreaterThanOrEqual(2)
  expect(result.current.staleData?.lastMinuteIso).toBe('2026-07-16T15:00:00.000Z')
  // Data se dál ukazují (poslední známý stav), jen s indikací
  expect(result.current.day.source).toBe('replay')

  // Úspěšná obnova → indikace zmizí
  vi.mocked(fetchReplayInputs).mockResolvedValue({ ...makeInputs(), date: today })
  await act(async () => {
    await vi.advanceTimersByTimeAsync(30_000)
  })
  expect(result.current.staleData).toBeNull()
})

// ── Probuzení zařízení (#1784) ──────────────────────────────────────

test('po probuzení zařízení živý den není aktuální, dokud ho nový socket nedočte (#1784)', async () => {
  vi.setSystemTime(new Date('2026-08-12T14:00:00Z')) // uprostřed seance, viz #516 výš
  const today = sessionDateIso()
  vi.mocked(fetchReplayInputs).mockResolvedValue({ ...makeInputs(), date: today })
  const socket = makeSocket()
  const { result } = renderHook(() => useDayData('ES', '20260716', today, 'intraday', socket))
  await act(async () => {
    await vi.advanceTimersByTimeAsync(0)
  })
  expect(result.current.waking).toBeNull()

  // Spánek 5 h: hned po probuzení je vidět, že zobrazený stav je starý
  vi.setSystemTime(new Date('2026-08-12T19:00:00Z'))
  act(() => socket.wake())
  expect(result.current.waking).toEqual({ lastMinuteIso: '2026-07-16T15:00:00.000Z' })
  expect(result.current.day.source).toBe('replay') // data zůstávají, jen se značkou
  expect(fetchReplayInputs).toHaveBeenCalledTimes(1) // dočte až nový socket (síť zpět)

  await act(async () => {
    socket.reopen()
    await vi.advanceTimersByTimeAsync(0)
  })
  expect(fetchReplayInputs).toHaveBeenCalledTimes(2)
  expect(result.current.waking).toBeNull()
})

test('fetch spuštěný před spánkem značku probuzení nesmaže (#1784)', async () => {
  vi.setSystemTime(new Date('2026-08-12T14:00:00Z'))
  const today = sessionDateIso()
  vi.mocked(fetchReplayInputs).mockResolvedValueOnce({ ...makeInputs(), date: today })
  const socket = makeSocket()
  const { result } = renderHook(() => useDayData('ES', '20260716', today, 'intraday', socket))
  await act(async () => {
    await vi.advanceTimersByTimeAsync(0)
  })

  // Rekonciliace se spustí před spánkem, odpověď dorazí až po probuzení
  let resolveLate: (inputs: ReplayInputs) => void = () => {}
  vi.mocked(fetchReplayInputs).mockReturnValueOnce(
    new Promise<ReplayInputs>((resolve) => {
      resolveLate = resolve
    }),
  )
  act(() => socket.reopen())
  vi.setSystemTime(new Date('2026-08-12T19:00:00Z'))
  act(() => socket.wake())
  await act(async () => {
    resolveLate({ ...makeInputs(), date: today })
    await vi.advanceTimersByTimeAsync(0)
  })
  expect(result.current.waking).not.toBeNull()
})

test('probuzení nad uzavřenou seancí data nezneplatní (#1784)', async () => {
  vi.setSystemTime(new Date('2026-08-12T14:00:00Z'))
  vi.mocked(fetchReplayInputs).mockResolvedValue(makeInputs()) // 16. 7. = uzavřená seance
  const socket = makeSocket()
  const { result } = renderHook(() =>
    useDayData('ES', '20260716', '2026-07-16', 'intraday', socket),
  )
  await act(async () => {
    await vi.advanceTimersByTimeAsync(0)
  })
  act(() => socket.wake())
  expect(result.current.waking).toBeNull()
})

test('živá minuta z WS nese mid pro P/C v prémiích (#835)', async () => {
  vi.mocked(fetchReplayInputs).mockResolvedValue(makeInputs())
  const socket = makeSocket()
  const { result } = renderHook(() =>
    useDayData('ES', '20260716', '2026-07-16', 'intraday', socket),
  )
  await act(async () => {
    await vi.advanceTimersByTimeAsync(0)
  })

  await act(async () => {
    // Engine `mid` posílá jako aditivní pole (#469); mapování ho dřív
    // zahazovalo, takže každá živá minuta měla mid = 0 a prémiový P/C
    // ukazoval $0, dokud se zobrazovala minuta z WS místo z /replay
    socket.emit('snapshot.ES.20260716', {
      ts_min: '2026-07-16T15:01:00Z',
      rows: [
        { strike: 7600, right: 'C', oi: 100, volume: 30, delta: 0.5, mid: 12.5 },
        { strike: 7600, right: 'P', oi: 200, volume: 12, delta: -0.4, mid: 8.25 },
      ],
    })
    await vi.advanceTimersByTimeAsync(500)
  })

  const rows = result.current.day.profileByMinute!.rowsAt(1)
  const row = rows.find((r) => r.strike === 7600)!
  expect(row.callMid).toBe(12.5)
  expect(row.putMid).toBe(8.25)
})

test('živá minuta s volume null (tasty fallback) nezaloží referenci nulou (#1602)', async () => {
  // Strike 7610 se poprvé objeví za fallbacku (volume null), pak z IBKR s denním
  // kumulativem 500 — přírůstek musí být 0, ne 500, a fallback minuta nese
  // volumeMissing (#1067) a v panelu mezeru (#1635), ne objem 0
  vi.mocked(fetchReplayInputs).mockResolvedValue(makeInputs())
  const socket = makeSocket()
  const { result } = renderHook(() =>
    useDayData('ES', '20260716', '2026-07-16', 'intraday', socket),
  )
  await act(async () => {
    await vi.advanceTimersByTimeAsync(0)
  })
  await act(async () => {
    socket.emit('snapshot.ES.20260716', {
      ts_min: '2026-07-16T15:01:00Z',
      rows: [{ strike: 7610, right: 'C', oi: 100, volume: null, delta: 0.5 }],
    })
    await vi.advanceTimersByTimeAsync(500)
  })
  await act(async () => {
    socket.emit('snapshot.ES.20260716', {
      ts_min: '2026-07-16T15:02:00Z',
      rows: [{ strike: 7610, right: 'C', oi: 100, volume: 500, delta: 0.5 }],
    })
    await vi.advanceTimersByTimeAsync(500)
  })
  expect(result.current.day.panels.optVolCall).toEqual([0, null, 0])
  expect(result.current.day.profileByMinute!.rowsAt(1)[0].volumeMissing).toBe(true)
})

test('opožděná minuta jiné seance se do dne nevsune (#1602)', async () => {
  // Seance 16. 7. = [15. 7. 22:00 UTC, 16. 7. 22:00 UTC) v letním čase: minuta
  // staré seance by jinak dala průběžné maximum z cizího kumulativu
  vi.mocked(fetchReplayInputs).mockResolvedValue(makeInputs())
  const socket = makeSocket()
  const { result } = renderHook(() =>
    useDayData('ES', '20260716', '2026-07-16', 'intraday', socket),
  )
  await act(async () => {
    await vi.advanceTimersByTimeAsync(0)
  })
  await act(async () => {
    for (const ts of ['2026-07-15T21:59:00Z', '2026-07-16T22:00:00Z']) {
      socket.emit('snapshot.ES.20260716', {
        ts_min: ts,
        rows: [{ strike: 7600, right: 'C', oi: 100, volume: 9000, delta: 0.5 }],
      })
    }
    socket.emit('snapshot.ES.20260716', {
      ts_min: '2026-07-16T15:01:00Z',
      rows: [{ strike: 7600, right: 'C', oi: 100, volume: 30, delta: 0.5 }],
    })
    await vi.advanceTimersByTimeAsync(500)
  })
  expect(result.current.day.grid.minutes).toBe(2)
  expect(result.current.day.panels.optVolCall).toEqual([0, 20])
})

test('živý WS flow s cum_delta null je mezera, zdroj se nese (#1588)', async () => {
  vi.mocked(fetchReplayInputs).mockResolvedValue(makeInputs())
  const socket = makeSocket()
  const { result } = renderHook(() =>
    useDayData('ES', '20260716', '2026-07-16', 'intraday', socket),
  )
  await act(async () => {
    await vi.advanceTimersByTimeAsync(0)
  })
  await act(async () => {
    socket.emit('snapshot.ES.20260716', {
      ts_min: '2026-07-16T15:01:00Z',
      rows: [{ strike: 7600, right: 'C', oi: 100, volume: 30, delta: 0.5 }],
    })
    socket.emit('flow.ES', {
      ts_min: '2026-07-16T15:01:00Z',
      flow_delta: null,
      cum_delta: null,
      source: 'aggressor',
    })
    await vi.advanceTimersByTimeAsync(500)
  })
  expect(result.current.day.panels.cumDelta.at(-1)).toBeNull()
  expect(result.current.day.panels.cumDeltaMidpoint?.at(-1)).toBe(false)
})

// ── Rekonstruované minuty (#617) ───────────────────────────────────

test('assembleReplayDay vypíše rekonstruované minuty; měřené ne', async () => {
  const { assembleReplayDay } = await import('./loader')
  const inputs = makeInputs()
  inputs.minutes = [
    '2026-07-16T15:00:00.000Z',
    '2026-07-16T15:01:00.000Z',
    '2026-07-16T15:02:00.000Z',
  ]
  inputs.minuteCapacity = 3
  inputs.snapshotMinutes = [true, true, true]
  inputs.oiLowMinutes = [false, false, false]
  // Prostřední minuta doplněná backfillem, krajní změřené
  inputs.bars = [
    { tsIso: '2026-07-16T15:00:00.000Z', close: 7600, volume: 1 },
    { tsIso: '2026-07-16T15:01:00.000Z', close: 7601, volume: 1, reconstructed: true },
    { tsIso: '2026-07-16T15:02:00.000Z', close: 7602, volume: 1 },
  ]

  const day = assembleReplayDay(inputs)

  // Bez tohohle by doplněná minuta v grafu splynula s měřenou (ADR-0024 dodatek)
  expect(day.reconstructedIso).toEqual(['2026-07-16T15:01:00.000Z'])
})

test('den bez rekonstrukce má prázdný seznam (#617)', async () => {
  const { assembleReplayDay } = await import('./loader')
  const day = assembleReplayDay(makeInputs())
  expect(day.reconstructedIso).toEqual([])
})

test('rekonstruovaná minuta MIMO osu snapshotů se taky ohlásí (#617)', async () => {
  const { assembleReplayDay } = await import('./loader')
  const inputs = makeInputs()
  // Osa vzniká ze snapshotů opcí a začíná v 15:00. Doplněná minuta z večerního
  // otevření Globexu na ní není — přesto o ní uživatel musí vědět, jinak by
  // se ztratila tiše. To byl reálný stav při prvním nasazení #617: všech 119
  // doplněných minut leželo mimo osu a banner mlčel.
  inputs.bars = [
    { tsIso: '2026-07-15T22:00:00.000Z', close: 7590, volume: 1, reconstructed: true },
    { tsIso: '2026-07-16T15:00:00.000Z', close: 7600.5, volume: 1000 },
  ]

  const day = assembleReplayDay(inputs)

  expect(day.minutes).not.toContain('2026-07-15T22:00:00.000Z') // opravdu mimo osu
  expect(day.reconstructedIso).toEqual(['2026-07-15T22:00:00.000Z'])
})

test('flush předá ladder a printvol; pozdější flush téže minuty přírůstek nesmaže (#1273)', async () => {
  vi.mocked(fetchReplayInputs).mockResolvedValue(makeInputs())
  const socket = makeSocket()
  const { result } = renderHook(() =>
    useDayData('ES', '20260716', '2026-07-16', 'intraday', socket),
  )
  await act(async () => {
    await vi.advanceTimersByTimeAsync(0)
  })

  const ts = '2026-07-16T15:01:00Z'
  await act(async () => {
    socket.emit('snapshot.ES.20260716', {
      ts_min: ts,
      rows: [{ strike: 7600, right: 'C', oi: 100, volume: 30, delta: 0.5 }],
    })
    socket.emit('ladder.ES.20260716', {
      ts_min: ts,
      call_strikes: [7600],
      call_shares: [1],
      put_strikes: [],
      put_shares: [],
    })
    socket.emit('printvol.ES.20260716', {
      ts_min: ts,
      rows: [{ strike: 7600, right: 'C', volume_delta: 20, printed: 12, structured: 8 }],
    })
    await vi.advanceTimersByTimeAsync(500)
  })
  const callPrinted = () => {
    const raw = result.current.day.raw!
    return raw.callPrinted![
      raw.strikes.indexOf(7600) * (raw.callPrinted!.length / raw.strikes.length) + 1
    ]
  }
  expect(result.current.day.ladder?.[1]?.callStrikes).toEqual([7600])
  expect(callPrinted()).toBe(12)

  // Levels téže minuty dorazí až po debounce → druhý flush bez printVol
  await act(async () => {
    socket.emit('levels.ES.20260716', { ts_min: ts, flip: 7596, call_wall: 7650, put_wall: 7500 })
    await vi.advanceTimersByTimeAsync(500)
  })
  expect(callPrinted()).toBe(12)
  expect(result.current.day.ladder?.[1]?.callStrikes).toEqual([7600])
})

test('měřič výkonu: flush minuty a sestavení dne se počítají deterministicky (#1409)', async () => {
  resetPerf()
  setPerfEnabled(true)
  try {
    vi.mocked(fetchReplayInputs).mockResolvedValue(makeInputs())
    const socket = makeSocket()
    renderHook(() => useDayData('ES', '20260716', '2026-07-16', 'intraday', socket))
    await act(async () => {
      await vi.advanceTimersByTimeAsync(0) // úvodní fetch
    })
    const loaded = perfCounters()
    expect(loaded.minuteFlush).toBeUndefined()

    await act(async () => {
      socket.emit('snapshot.ES.20260716', {
        ts_min: '2026-07-16T15:01:00Z',
        rows: [{ strike: 7600, right: 'C', oi: 100, volume: 30, delta: 0.5 }],
      })
      await vi.advanceTimersByTimeAsync(500) // debounce flush
    })
    const after = perfCounters()
    expect(after.minuteFlush).toBe(1)
    // Nová minuta = jedno nové sestavení dne
    expect(after.dayBuild).toBe((loaded.dayBuild ?? 0) + 1)
  } finally {
    setPerfEnabled(false)
    resetPerf()
  }
})

test('dataSymbol: první render po přepnutí nese data předchozího symbolu (#1409)', async () => {
  // Měřič výkonu ukončí span přepnutí symbolu až nad daty nového symbolu;
  // App.tsx porovná dataSymbol se symbolem, tady je důvod, proč musí
  const nq = { ...makeInputs(), symbol: 'NQ' }
  let resolveNq: (inputs: ReplayInputs) => void = () => {}
  vi.mocked(fetchReplayInputs).mockImplementation((symbol) =>
    symbol === 'NQ'
      ? new Promise<ReplayInputs>((resolve) => {
          resolveNq = resolve
        })
      : Promise.resolve(makeInputs()),
  )
  const seen: Array<[string, string | null]> = []
  const { rerender } = renderHook(
    ({ symbol }: { symbol: string }) => {
      const result = useDayData(symbol, '20260716', '2026-07-16', 'intraday', makeSocket())
      seen.push([symbol, result.dataSymbol])
      return result
    },
    { initialProps: { symbol: 'ES' } },
  )
  await act(async () => {
    await vi.advanceTimersByTimeAsync(0)
  })
  expect(seen.at(-1)).toEqual(['ES', 'ES'])

  seen.length = 0
  rerender({ symbol: 'NQ' })
  await act(async () => {
    await vi.advanceTimersByTimeAsync(0)
  })
  expect(seen[0]).toEqual(['NQ', 'ES']) // stará data ještě jeden render
  expect(seen.at(-1)).toEqual(['NQ', null]) // placeholder, než dorazí fetch

  await act(async () => {
    resolveNq(nq)
    await vi.advanceTimersByTimeAsync(0)
  })
  expect(seen.at(-1)).toEqual(['NQ', 'NQ'])
})
