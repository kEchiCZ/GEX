/** Testy playbacku (issue #27): krájení v paměti, rychlosti, live doraz, Arrow loader. */
import { act, fireEvent, render, renderHook, screen } from '@testing-library/react'
import { tableFromArrays, tableToIPC } from 'apache-arrow'
import { afterEach, beforeEach, expect, test, vi } from 'vitest'
import { BottomPanels } from '../components/BottomPanels'
import type { PanelSeries } from '../components/BottomPanels'
import { PlaybackBar } from '../components/PlaybackBar'
import { demoGrid } from '../heatmap/demo'
import { buildGexGrid, currentFaField, profileAt } from '../heatmap/gexmode'
import { buildModeGrid } from '../heatmap/modes'
import { cvdLineSegments } from '../panels/geometry'
import { CrosshairProvider } from '../state/Crosshair'
import {
  appendMinute,
  assembleReplayDay,
  buildReplayDay,
  DAILY_BUNDLE_VERSION,
  decodeBundle,
  fetchReplay,
  oiTotalSeries,
} from './loader'
import type { LiveMinute, ReplayDay } from './loader'
import { accumulatePrintVol, outrightShareAt } from './loader'
import { sliceGrid, sliceOverlays, slicePanels, sliceSeries } from './slice'
import { usePlayback, TICK_MS } from './usePlayback'
import type { OverlayData } from '../heatmap/overlays'

// ── Krájení v paměti (AC: bez fetch per frame) ─────────────────────

test('sliceGrid vynuluje buňky po pozici, osy zůstávají', () => {
  const full = demoGrid(10, 4)
  const sliced = sliceGrid(full, 3)

  expect(sliced.minutes).toBe(10)
  expect(sliced.strikes).toEqual(full.strikes)
  const index = (strikeIdx: number, minuteIdx: number) => strikeIdx * 10 + minuteIdx
  expect(sliced.layers.call![index(2, 3)]).toBe(full.layers.call![index(2, 3)])
  expect(sliced.layers.call![index(2, 4)]).toBe(0) // po pozici prázdno
  expect(full.layers.call![index(2, 4)]).not.toBe(0) // původní data netknutá
})

test('sliceSeries a slicePanels drží délku (stabilní osa X)', () => {
  expect(sliceSeries([1, 2, 3, 4], 1)).toEqual([1, 2, 0, 0])
  const panels = slicePanels(
    {
      vol: [1, 2, 3],
      optVolCall: [1, 1, 1],
      optVolPut: [2, 2, 2],
      cumDelta: [5, -5, 9],
      deltaFlowCall: [1, 2, 3],
      deltaFlowPut: [3, 2, 1],
    },
    0,
  )
  expect(panels.vol).toEqual([1, 0, 0])
  // Cum Δ po pozici null (#1588): plocha končí na pozici, nula by kreslila vyrovnaný tok
  expect(panels.cumDelta).toEqual([5, null, null])
})

test('slicePanels nese CVD podkladu (po pozici null) a Evo OI — žádná řada nevypadne (#1578)', () => {
  // Required: nové volitelné pole PanelSeries bez doplnění sem neprojde tsc -b,
  // a když ho slicePanels vynechá, spadne porovnání klíčů. Sentiment se k řadám
  // přidává až v App.tsx po krájení, proto tu není.
  const full: Required<Omit<PanelSeries, 'sentiment' | 'sentimentCandles'>> = {
    vol: [1, 2, 3, 4],
    optVolCall: [1, 1, 1, 1],
    optVolPut: [2, 2, 2, 2],
    cumDelta: [5, null, 9, 12],
    cumDeltaMidpoint: [true, true, true, true],
    cumDeltaGapMinutes: [3, 3, 3, 3],
    futuresCvd: [null, 100, -20, -50],
    deltaFlowCall: [1, 2, 3, 4],
    deltaFlowPut: [4, 3, 2, 1],
    evoOiCall: [10, 11, 12, 13],
    evoOiPut: [20, 21, 22, 23],
    cumDeltaFromIso: '2026-07-16T15:00:00.000Z',
  }
  const sliced = slicePanels(full, 2)

  expect(Object.keys(sliced).sort()).toEqual(Object.keys(full).sort())
  // Po pozici null, ne 0: linka CVD končí na pozici, nepropadne k nule;
  // díra před první hodnotou zůstává díra
  expect(sliced.futuresCvd).toEqual([null, 100, -20, null])
  const cvdSegments = cvdLineSegments(sliced.futuresCvd ?? [], 400, 80)
  expect(cvdSegments).toHaveLength(1)
  expect(cvdSegments[0].split(' ')).toHaveLength(2)
  // Evo OI se v playbacku kreslí jen s neprázdnou řadou — dřív zmizel celý panel
  // Evo OI je úroveň: po pozici null, schod končí na pozici (#1591), ne nula
  expect(sliced.evoOiCall).toEqual([10, 11, 12, null])
  expect(sliced.evoOiPut).toEqual([20, 21, 22, null])
  // Cum Δ s mezerou (#1588): mezera zůstává, po pozici null
  expect(sliced.cumDelta).toEqual([5, null, 9, null])
  // Look-ahead: zdroj a mezery po pozici playback neprozradí
  expect(sliced.cumDeltaMidpoint).toEqual([true, true, true, false])
  expect(sliced.cumDeltaGapMinutes).toEqual([3, 3, 3, 0])
  expect(sliced.cumDeltaFromIso).toBe('2026-07-16T15:00:00.000Z')
  expect(full.futuresCvd).toEqual([null, 100, -20, -50]) // původní data netknutá
})

test('sliceOverlays usekne cenu a levels po pozici', () => {
  const overlays: OverlayData = {
    price: [
      { minuteIdx: 0, close: 7600, up: true },
      { minuteIdx: 2, close: 7610, up: true },
    ],
    levels: [{ name: 'flip', color: '#fff', series: [7590, 7595, 7600] }],
    sessions: [
      { minuteIdx: 1, label: 'London' },
      { minuteIdx: 2, label: 'NY' },
    ],
  }
  const sliced = sliceOverlays(overlays, 1)
  expect(sliced.price).toHaveLength(1)
  expect(sliced.levels?.[0].series).toEqual([7590, 7595, null])
  expect(sliced.sessions).toHaveLength(1)
})

// ── usePlayback ────────────────────────────────────────────────────

beforeEach(() => vi.useFakeTimers())
afterEach(() => vi.useRealTimers())

test('start na live konci; play od pozice postupuje rychlostí; doraz = live', () => {
  const { result } = renderHook(() => usePlayback(100))
  expect(result.current.position).toBe(99)
  expect(result.current.isLive).toBe(true)

  act(() => result.current.seek(10))
  expect(result.current.isLive).toBe(false)

  act(() => result.current.setSpeed(5))
  act(() => result.current.play())
  act(() => vi.advanceTimersByTime(TICK_MS * 3))
  expect(result.current.position).toBe(25) // 10 + 3×5

  act(() => result.current.setSpeed(20))
  act(() => vi.advanceTimersByTime(TICK_MS * 4))
  expect(result.current.position).toBe(99) // doraz vpravo
  expect(result.current.isLive).toBe(true)
  expect(result.current.playing).toBe(false) // na dorazu se přehrávání zastaví
})

test('goLive vrací okamžitě na konec dne', () => {
  const { result } = renderHook(() => usePlayback(50))
  act(() => result.current.seek(5))
  act(() => result.current.goLive())
  expect(result.current.position).toBe(49)
  expect(result.current.isLive).toBe(true)
})

// ── PlaybackBar ────────────────────────────────────────────────────

function BarHarness() {
  const playback = usePlayback(100)
  return <PlaybackBar playback={playback} />
}

test('slider přetáčí, rychlosti se přepínají, live chip svítí na konci', () => {
  render(<BarHarness />)
  const slider = screen.getByLabelText('Pozice dne') as HTMLInputElement
  expect(slider.value).toBe('99')
  expect(screen.getByLabelText('Návrat na live').className).toContain('active')

  fireEvent.change(slider, { target: { value: '40' } })
  expect(slider.value).toBe('40')
  expect(screen.getByLabelText('Návrat na live').className).not.toContain('active')

  fireEvent.click(screen.getByRole('button', { name: '20×' }))
  expect(screen.getByRole('button', { name: '20×' }).className).toContain('active')

  fireEvent.click(screen.getByLabelText('Návrat na live'))
  expect(slider.value).toBe('99')
})

// ── Replay loader (Arrow round-trip) ───────────────────────────────

test('buildReplayDay dekóduje Arrow snapshoty a poskládá den', () => {
  const table = tableFromArrays({
    ts_min: [
      '2026-07-16T15:00:00Z',
      '2026-07-16T15:00:00Z',
      '2026-07-16T15:01:00Z',
      '2026-07-16T15:01:00Z',
    ],
    strike: Float64Array.from([7600, 7600, 7600, 7600]),
    right: ['C', 'P', 'C', 'P'],
    volume: Float64Array.from([10, 5, 30, 12]),
    oi: Float64Array.from([100, 200, 100, 200]),
    delta: Float64Array.from([0.5, -0.4, 0.5, -0.4]),
    // Minuta 1 nese zmrzlou call kotaci (ADR-0015) — musí se dostat do profilu
    stale_age: Float64Array.from([0, 0, 54_000, 0]),
  })
  const base64 = btoa(String.fromCharCode(...tableToIPC(table, 'stream')))

  const day = buildReplayDay({
    symbol: 'ES',
    expiry: '20260716',
    date: '2026-07-16',
    snapshots_arrow_base64: base64,
    levels: [
      {
        ts_min: '2026-07-16T15:00:00Z',
        flip: 7595.0,
        call_wall: 7650.0,
        put_wall: 7500.0,
        centroid: 7598.0,
      },
    ],
    flow: [
      { ts_min: '2026-07-16T15:00:00Z', flow_delta: 50, cum_delta: 50 },
      { ts_min: '2026-07-16T15:01:00Z', flow_delta: -20, cum_delta: 30 },
    ],
    bars: [
      { ts_min: '2026-07-16T15:00:00Z', close: 7600.5, volume: 1000 },
      { ts_min: '2026-07-16T15:01:00Z', close: 7601.5, volume: 1200 },
    ],
    oi_prev: [
      { strike: 7600, right: 'C', oi: 80 },
      { strike: 7600, right: 'P', oi: 250 },
    ],
  })

  expect(day.minutes).toHaveLength(2)
  expect(day.grid.strikes).toEqual([7600])
  // OI vrstvy normalizované p99 (max 200) → call 0.5, put 1.0
  expect(day.grid.layers.call![0]).toBeCloseTo(0.5)
  expect(day.grid.layers.put![0]).toBeCloseTo(1.0)
  // Panely: OptVol = kladný přírůstek volume (30-10=20 call, 12-5=7 put v minutě 1)
  expect(day.panels.optVolCall).toEqual([0, 20])
  expect(day.panels.optVolPut).toEqual([0, 7])
  expect(day.panels.cumDelta).toEqual([50, 30])
  expect(day.panels.vol).toEqual([1000, 1200])
  // Levels řada: minuta 0 hodnota, minuta 1 null
  expect(day.overlays.levels?.[0].series).toEqual([7595, null])
  // ΔOI vs. včera: dnešní OI (C 100, P 200) − včerejší (C 80, P 250)
  const row = day.profileByMinute.rowsAt(0)[0]
  expect(row.callOiChange).toBe(20)
  expect(row.putOiChange).toBe(-50)
  // Profil per minuta: combined komponenty s |delta| vahou
  expect(day.profileByMinute.rowsAt(1)[0].callVolComponent).toBeCloseTo(30 * 0.5)
  expect(day.profileByMinute.rowsAt(1)[0].putOiComponent).toBeCloseTo(200 * 0.4)
  expect(day.profileByMinute.rowsAt(1)[0].distanceFromSpot).toBeCloseTo(7600 - 7601.5)
  // Stáří kotace se propisuje do profilu (ADR-0015) — panel z něj ztlumuje řádky.
  // Buňka bere maximum obou stran, takže zmrzlá call strana označí celý strike.
  expect(day.profileByMinute.rowsAt(0)[0].staleAge).toBe(0)
  expect(day.profileByMinute.rowsAt(1)[0].staleAge).toBe(54_000)
})

test('FA zdroj (#232): oiest přepisuje odhad, měřený režim je bit-identický', () => {
  const table = tableFromArrays({
    ts_min: [
      '2026-07-16T15:00:00Z',
      '2026-07-16T15:00:00Z',
      '2026-07-16T15:01:00Z',
      '2026-07-16T15:01:00Z',
    ],
    strike: Float64Array.from([7600, 7600, 7600, 7600]),
    right: ['C', 'P', 'C', 'P'],
    volume: Float64Array.from([10, 5, 30, 12]),
    oi: Float64Array.from([100, 200, 100, 200]),
    delta: Float64Array.from([0.5, -0.4, 0.5, -0.4]),
    stale_age: Float64Array.from([0, 0, 0, 0]),
  })
  const common = {
    symbol: 'ES',
    expiry: '20260716',
    date: '2026-07-16',
    snapshots_arrow_base64: btoa(String.fromCharCode(...tableToIPC(table, 'stream'))),
    levels: [],
    flow: [],
    bars: [],
  }
  const withoutFa = decodeBundle({ ...common })
  const withFa = decodeBundle({
    ...common,
    oiest: [{ ts_min: '2026-07-16T15:01:00Z', strike: 7600, right: 'C', oi_est: 140 }],
    gexprofilefa: [
      { ts_min: '2026-07-16T15:00:00Z', grid_start: 7590, grid_step: 5, values: [1, 2] },
    ],
  })

  // REGRES: měřené matice jsou bit-identické s během bez FA řad
  expect([...withFa.callOi]).toEqual([...withoutFa.callOi])
  expect([...withFa.putOi]).toEqual([...withoutFa.putOi])
  // Odhad: přepsaná jen buňka z oiest (index = strikeIdx·minutes + minuteIdx)
  // FA minuty = minuty s FA řadami (oiest, gexprofilefa, levelsfa)
  expect([...withFa.faMinutes].sort()).toEqual([
    '2026-07-16T15:00:00.000Z',
    '2026-07-16T15:01:00.000Z',
  ])
  expect(withoutFa.faMinutes.size).toBe(0)
  expect(withFa.callOiEst[1]).toBe(140)
  expect(withFa.callOiEst[0]).toBe(withFa.callOi[0])
  expect([...withFa.putOiEst]).toEqual([...withFa.putOi])

  const day = assembleReplayDay(withFa)
  const dayWithout = assembleReplayDay(withoutFa)
  // Den bez FA řad: FA matice existuje, ale všechny minuty se snímkem jsou
  // mezera — ne tichý přechod na měřené OI (ADR-0057 bod 4, #1632)
  expect(dayWithout.rawFa?.oiGapMinutes).toEqual([true, true])
  expect(day.rawFa).not.toBeNull()
  expect(day.rawFa!.oiGapMinutes).toEqual([false, false])
  expect(day.rawFa!.callOi[1]).toBe(140)
  expect(day.raw.callOi[1]).toBe(100) // měřená vrstva odhad nevidí
  // Měřený grid (výchozí OI mód) se FA řadou nemění — bit-identita
  expect([...day.grid.layers.call!]).toEqual([...dayWithout.grid.layers.call!])
  expect([...day.grid.layers.put!]).toEqual([...dayWithout.grid.layers.put!])
  // FA Dyn GEX profil jede vedle měřeného
  expect(day.gexProfileFa?.[0]?.values).toEqual([1, 2])
  expect(day.gexProfile[0]).toBeNull()

  // Živý append: oiest minuty přepíše odhad, měření nechá
  const appended = appendMinute(withFa, {
    tsIso: '2026-07-16T15:02:00Z',
    rows: [
      { strike: 7600, right: 'C', oi: 100, volume: 40, delta: 0.5 },
      { strike: 7600, right: 'P', oi: 200, volume: 20, delta: -0.4 },
    ],
    oiEst: [{ strike: 7600, right: 'C', oi_est: 150 }],
  })
  expect(appended.callOi[2]).toBe(100)
  expect(appended.callOiEst[2]).toBe(150)
  expect(appended.putOiEst[2]).toBe(200) // bez odhadu = měření
  expect(appended.callOiEst[1]).toBe(140) // starší odhad přenos přežil
  expect(appended.faMinutes.has('2026-07-16T15:02:00.000Z')).toBe(true)
})

test('FA při mezeře: minuta se snímkem bez FA řad je mezera, ne měřené OI (#1632)', () => {
  // Minuty 0 a 2 mají FA řady, minuta 1 ne (mezera tisků pod v6: engine FA
  // vrstvu nepíše); minuta 3 je jen bar (díra ve sběru, #459)
  const cells: Cell[] = [0, 1, 2].flatMap((minuteIdx) => [
    {
      ts: minuteIso(minuteIdx),
      strike: 7600,
      right: 'C' as const,
      volume: 10,
      oi: 100,
      delta: 0.5,
    },
    {
      ts: minuteIso(minuteIdx),
      strike: 7600,
      right: 'P' as const,
      volume: 5,
      oi: 200,
      delta: -0.4,
    },
  ])
  const bars = Array.from({ length: 4 }, (_, minuteIdx) => ({
    ...BARS[0],
    ts_min: minuteIso(minuteIdx),
  }))
  const profile = (minuteIdx: number) => ({
    ts_min: minuteIso(minuteIdx),
    grid_start: 7590,
    grid_step: 5,
    values: [minuteIdx + 1, minuteIdx + 2],
  })
  const inputs = decodeBundle({
    ...bundleFor(cells, bars, [], []),
    levelsfa: [0, 2].map((minuteIdx) => ({ ts_min: minuteIso(minuteIdx), flip: 7580 })),
    gexprofilefa: [profile(0), profile(2)],
    gexprofile: [0, 1, 2].map(profile),
  })
  const day = assembleReplayDay(inputs)
  expect(day.rawFa!.oiGapMinutes).toEqual([false, true, false, false])
  // OI módy nad FA maticí: minuta 1 prázdná, objemové módy beze změny
  const faGrid = buildModeGrid(day.rawFa!, 'oi', 'linear')
  const measuredGrid = buildModeGrid(day.raw, 'oi', 'linear')
  expect(faGrid.layers.call![1]).toBe(0)
  expect(faGrid.layers.call![0]).toBeGreaterThan(0)
  expect(measuredGrid.layers.call![1]).toBeGreaterThan(0)
  const faVol = buildModeGrid(day.rawFa!, 'vol_signed', 'linear')
  expect([...faVol.layers.signed!]).toEqual([...buildModeGrid(day.raw, 'vol_signed', 'linear').layers.signed!]) // prettier-ignore
  // GEX křivka profilu: přes FA mezeru se FA profil nedrží, přes díru ve sběru ano
  const gaps = day.rawFa!.oiGapMinutes
  expect(profileAt(day.gexProfileFa!, 1, gaps)).toBeNull()
  expect(profileAt(day.gexProfileFa!, 2, gaps)?.values).toEqual([3, 4])
  expect(profileAt(day.gexProfileFa!, 3, gaps)?.values).toEqual([3, 4])
  // Měřený profil drží jako dřív
  expect(profileAt(day.gexProfile, 3)?.values).toEqual([3, 4])
  // Dyn GEX podklad z FA profilů: sloupec mezery prázdný, ne poslední profil
  const under = buildGexGrid(day.gexProfileFa!, day.raw.strikes, 4, 'linear', 'per_point', gaps)
  expect(under.layers.signed![1]).toBe(0)
  expect(under.layers.signed![0]).not.toBe(0)
  expect(under.layers.signed![3]).toBe(under.layers.signed![2])
  // Modelované FA pole starší než měřené = FA teď v mezeře → projekce bez něj
  const field = (tsIso: string) => ({
    tsIso,
    gridStart: 7590,
    gridStep: 5,
    colStartIso: tsIso,
    colStepMin: 1,
    colCount: 1,
    values: [1, 2],
  })
  expect(currentFaField(field(minuteIso(2)), field(minuteIso(2)))?.tsIso).toBe(minuteIso(2))
  expect(currentFaField(field(minuteIso(2)), field(minuteIso(0)))).toBeNull()
  expect(currentFaField(null, field(minuteIso(0)))?.tsIso).toBe(minuteIso(0))
  expect(currentFaField(field(minuteIso(2)), null)).toBeNull()
  // Živě: snímek minuty 4 bez FA je mezera, dokud FA řady nedorazí
  const live = appendMinute(inputs, {
    tsIso: minuteIso(4),
    rows: [{ strike: 7600, right: 'C', oi: 100, volume: 12, delta: 0.5 }],
  })
  expect(assembleReplayDay(live).rawFa!.oiGapMinutes?.[4]).toBe(true)
  const withFa = appendMinute(live, {
    tsIso: minuteIso(4),
    rows: [],
    levels: { fa_flip: 7581, fa_call_wall: null, fa_put_wall: null },
  })
  expect(assembleReplayDay(withFa).rawFa!.oiGapMinutes?.[4]).toBe(false)
})

test('walldom řada: slabé úseky zdi + dominance v cenovce (ADR-0010, #223)', () => {
  const table = tableFromArrays({
    ts_min: ['2026-07-16T15:00:00Z', '2026-07-16T15:01:00Z'],
    strike: Float64Array.from([7600, 7600]),
    right: ['C', 'C'],
    volume: Float64Array.from([10, 20]),
    oi: Float64Array.from([100, 100]),
    delta: Float64Array.from([0.5, 0.5]),
    stale_age: Float64Array.from([0, 0]),
  })
  const day = buildReplayDay({
    symbol: 'ES',
    expiry: '20260716',
    date: '2026-07-16',
    snapshots_arrow_base64: btoa(String.fromCharCode(...tableToIPC(table, 'stream'))),
    levels: [
      { ts_min: '2026-07-16T15:00:00Z', call_wall: 7650, put_wall: 7500 },
      { ts_min: '2026-07-16T15:01:00Z', call_wall: 7650, put_wall: 7500 },
    ],
    walldom: [
      { ts_min: '2026-07-16T15:00:00Z', call_wall_dom: 0.08, put_wall_dom: 0.5 },
      { ts_min: '2026-07-16T15:01:00Z', call_wall_dom: 0.34, put_wall_dom: 0.5 },
    ],
    flow: [],
    bars: [],
  })

  const callWall = day.overlays.walls?.find((line) => line.name === 'call_wall')
  // Minuta 0 pod prahem 0.15 → slabý úsek; minuta 1 nad prahem
  expect(callWall?.weak).toEqual([true, false])
  // Cenovka nese poslední dominanci v %
  expect(callWall?.labelSuffix).toBe(' · 34 %')
  const putWall = day.overlays.walls?.find((line) => line.name === 'put_wall')
  expect(putWall?.weak).toEqual([false, false])
  expect(putWall?.labelSuffix).toBe(' · 50 %')
})

test('levelsfa řada: fa_* linie čárkovaně vedle měřených (ADR-0011, #222)', () => {
  const table = tableFromArrays({
    ts_min: ['2026-07-16T15:00:00Z'],
    strike: Float64Array.from([7600]),
    right: ['C'],
    volume: Float64Array.from([10]),
    oi: Float64Array.from([100]),
    delta: Float64Array.from([0.5]),
    stale_age: Float64Array.from([0]),
  })
  const day = buildReplayDay({
    symbol: 'ES',
    expiry: '20260716',
    date: '2026-07-16',
    snapshots_arrow_base64: btoa(String.fromCharCode(...tableToIPC(table, 'stream'))),
    levels: [{ ts_min: '2026-07-16T15:00:00Z', flip: 7595, call_wall: 7650, put_wall: 7500 }],
    levelsfa: [{ ts_min: '2026-07-16T15:00:00Z', flip: 7580, call_wall: 7640, put_wall: 7510 }],
    flow: [],
    bars: [],
  })
  const faFlip = day.overlays.levels?.find((line) => line.name === 'fa_flip')
  expect(faFlip?.series).toEqual([7580])
  expect(faFlip?.dash).toBeDefined() // odhad se kreslí čárkovaně
  expect(day.overlays.levels?.find((line) => line.name === 'fa_call_wall')?.series).toEqual([7640])
  expect(day.overlays.levels?.find((line) => line.name === 'flip')?.series).toEqual([7595])
})

test('ladder řada: žebřík per minuta z bundle (#244)', () => {
  const table = tableFromArrays({
    ts_min: ['2026-07-16T15:00:00Z', '2026-07-16T15:01:00Z'],
    strike: Float64Array.from([7600, 7600]),
    right: ['C', 'C'],
    volume: Float64Array.from([10, 20]),
    oi: Float64Array.from([100, 100]),
    delta: Float64Array.from([0.5, 0.5]),
    stale_age: Float64Array.from([0, 0]),
  })
  const day = buildReplayDay({
    symbol: 'ES',
    expiry: '20260716',
    date: '2026-07-16',
    snapshots_arrow_base64: btoa(String.fromCharCode(...tableToIPC(table, 'stream'))),
    levels: [],
    ladder: [
      {
        ts_min: '2026-07-16T15:01:00Z',
        call_strikes: [7650, 7700],
        call_shares: [0.4, 0.2],
        put_strikes: [7500],
        put_shares: [0.55],
      },
    ],
    flow: [],
    bars: [],
  })
  expect(day.ladder[0]).toBeNull() // minuta bez žebříku
  expect(day.ladder[1]).toMatchObject({
    callStrikes: [7650, 7700],
    callShares: [0.4, 0.2],
    putStrikes: [7500],
    putShares: [0.55],
  })
})

test('bez walldom řady (starší API) zůstávají zdi bez slabých úseků', () => {
  const table = tableFromArrays({
    ts_min: ['2026-07-16T15:00:00Z'],
    strike: Float64Array.from([7600]),
    right: ['C'],
    volume: Float64Array.from([10]),
    oi: Float64Array.from([100]),
    delta: Float64Array.from([0.5]),
    stale_age: Float64Array.from([0]),
  })
  const day = buildReplayDay({
    symbol: 'ES',
    expiry: '20260716',
    date: '2026-07-16',
    snapshots_arrow_base64: btoa(String.fromCharCode(...tableToIPC(table, 'stream'))),
    levels: [{ ts_min: '2026-07-16T15:00:00Z', call_wall: 7650 }],
    flow: [],
    bars: [],
  })
  const callWall = day.overlays.walls?.find((line) => line.name === 'call_wall')
  expect(callWall?.weak).toEqual([null]) // dominance neznámá → plný styl
  expect(callWall?.labelSuffix).toBeUndefined()
})

// ── Inkrementální append (#127): append == plný build ───────────────

type Cell = {
  ts: string
  strike: number
  right: 'C' | 'P'
  volume: number
  oi: number
  delta: number
}

const M0 = '2026-07-16T15:00:00Z'
const M1 = '2026-07-16T15:01:00Z'
const CELLS: Cell[] = [
  { ts: M0, strike: 7600, right: 'C', volume: 10, oi: 100, delta: 0.5 },
  { ts: M0, strike: 7600, right: 'P', volume: 5, oi: 200, delta: -0.4 },
  { ts: M0, strike: 7610, right: 'C', volume: 8, oi: 80, delta: 0.4 },
  { ts: M0, strike: 7610, right: 'P', volume: 3, oi: 90, delta: -0.3 },
  { ts: M1, strike: 7600, right: 'C', volume: 30, oi: 100, delta: 0.5 },
  { ts: M1, strike: 7600, right: 'P', volume: 12, oi: 200, delta: -0.4 },
  { ts: M1, strike: 7610, right: 'C', volume: 20, oi: 80, delta: 0.45 },
  { ts: M1, strike: 7610, right: 'P', volume: 6, oi: 90, delta: -0.3 },
]
const BARS = [
  { ts_min: M0, open: 7600, high: 7601, low: 7599, close: 7600.5, volume: 1000 },
  { ts_min: M1, open: 7600.5, high: 7603, low: 7600, close: 7602, volume: 1300 },
]
const LEVELS = [
  { ts_min: M0, flip: 7595, centroid: 7598, call_wall: 7650, put_wall: 7500 },
  { ts_min: M1, flip: 7596, centroid: 7599, call_wall: 7655, put_wall: 7505 },
]
const FLOW = [
  { ts_min: M0, flow_delta: 50, cum_delta: 50 },
  { ts_min: M1, flow_delta: -20, cum_delta: 30 },
]

function bundleFor(cells: Cell[], bars: typeof BARS, levels: typeof LEVELS, flow: typeof FLOW) {
  const table = tableFromArrays({
    ts_min: cells.map((c) => c.ts),
    strike: Float64Array.from(cells.map((c) => c.strike)),
    right: cells.map((c) => c.right),
    volume: Float64Array.from(cells.map((c) => c.volume)),
    oi: Float64Array.from(cells.map((c) => c.oi)),
    delta: Float64Array.from(cells.map((c) => c.delta)),
    stale_age: Float64Array.from(cells.map(() => 0)),
  })
  return {
    symbol: 'ES',
    expiry: '20260716',
    date: '2026-07-16',
    snapshots_arrow_base64: btoa(String.fromCharCode(...tableToIPC(table, 'stream'))),
    levels,
    flow,
    bars,
  }
}

/** Porovnatelný tvar dne (typed arrays → obyčejná pole). */
function normalize(day: ReplayDay) {
  return {
    minutes: day.minutes,
    strikes: day.raw.strikes,
    call: Array.from(day.grid.layers.call ?? []),
    put: Array.from(day.grid.layers.put ?? []),
    signed: Array.from(day.grid.layers.signed ?? []),
    callOi: Array.from(day.raw.callOi),
    putOi: Array.from(day.raw.putOi),
    panels: day.panels,
    price: day.overlays.price,
    levels: day.overlays.levels,
    walls: day.overlays.walls,
    provisionalMinutes: day.provisionalMinutes,
    // Líný profil (#142) se pro porovnání zmaterializuje přes všechny minuty
    profile: Array.from({ length: day.profileByMinute.length }, (_, minuteIdx) =>
      day.profileByMinute.rowsAt(minuteIdx),
    ),
  }
}

test('appendMinute dá identický výsledek jako plný build (#127)', () => {
  const full = buildReplayDay(bundleFor(CELLS, BARS, LEVELS, FLOW))

  const firstMinute = decodeBundle(
    bundleFor(
      CELLS.filter((c) => c.ts === M0),
      [BARS[0]],
      [LEVELS[0]],
      [FLOW[0]],
    ),
  )
  const secondMinute: LiveMinute = {
    tsIso: M1,
    rows: CELLS.filter((c) => c.ts === M1).map((c) => ({
      strike: c.strike,
      right: c.right,
      oi: c.oi,
      volume: c.volume,
      delta: c.delta,
    })),
    bar: { open: 7600.5, high: 7603, low: 7600, close: 7602, volume: 1300 },
    levels: { flip: 7596, centroid: 7599, call_wall: 7655, put_wall: 7505 },
    flow: { cum_delta: 30 },
  }
  const incremental = assembleReplayDay(appendMinute(firstMinute, secondMinute))

  expect(normalize(incremental)).toEqual(normalize(full))
})

test('appendMinute nese CVD podkladu z WS, ne hodnotu z posledního fetche (#1578)', () => {
  const flowWithCvd = [
    { ts_min: M0, flow_delta: 50, cum_delta: 50, futures_cvd: 1200 },
    { ts_min: M1, flow_delta: -20, cum_delta: 30, futures_cvd: -340 },
  ]
  const full = buildReplayDay(bundleFor(CELLS, BARS, LEVELS, flowWithCvd))
  const firstMinute = decodeBundle(
    bundleFor(
      CELLS.filter((c) => c.ts === M0),
      [BARS[0]],
      [LEVELS[0]],
      [flowWithCvd[0]],
    ),
  )
  // Kanál flow.{sym} chodí ve vlastním flushi, bez řezu snapshotu (vzor #1273)
  const withRows = appendMinute(firstMinute, {
    tsIso: M1,
    rows: CELLS.filter((c) => c.ts === M1).map((c) => ({
      strike: c.strike,
      right: c.right,
      oi: c.oi,
      volume: c.volume,
      delta: c.delta,
    })),
    bar: { open: 7600.5, high: 7603, low: 7600, close: 7602, volume: 1300 },
    levels: { flip: 7596, centroid: 7599, call_wall: 7655, put_wall: 7505 },
  })
  const withFlow = appendMinute(withRows, {
    tsIso: M1,
    rows: [],
    flow: { cum_delta: 30, futures_cvd: -340 },
  })
  const incremental = assembleReplayDay(withFlow)

  // Dřív se futures_cvd při appendu zahodilo a díra se držela hodnotou 1200
  // z fetche — linka CVD živě stála až do hodinového refetche
  expect(incremental.panels.futuresCvd).toEqual([1200, -340])
  expect(normalize(incremental)).toEqual(normalize(full))
})

test('řádek flow s futures_cvd NULL je mezera linky CVD, ne držená hodnota (#2077)', () => {
  const flowWithGap = [
    { ts_min: M0, flow_delta: 50, cum_delta: 50, futures_cvd: 1200 },
    { ts_min: M1, flow_delta: -20, cum_delta: 30, futures_cvd: null },
  ]
  const day = buildReplayDay(bundleFor(CELLS, BARS, LEVELS, flowWithGap))

  // Minuta výpadku streamu tasty se nekreslí; další měřený řádek navazuje sám
  expect(day.panels.futuresCvd).toEqual([1200, null])
})

test('striky bez OI se dekódují do profilu jako chybějící, ne jako nula (#465)', () => {
  const bundle = {
    ...bundleFor(CELLS, BARS, LEVELS, FLOW),
    oimissing: [{ ts_min: M1, strike: 7610, right: 'C' }],
  }
  const day = buildReplayDay(bundle)

  const minute1 = day.profileByMinute.rowsAt(1)
  const strike7610 = minute1.find((row) => row.strike === 7610)!
  expect(strike7610.callOiMissing).toBe(true)
  expect(strike7610.putOiMissing).toBe(false) // put stranu nikdo neoznačil

  // Jiná minuta téhož striku je změřená — příznak je per minuta, ne per strike
  expect(day.profileByMinute.rowsAt(0).find((row) => row.strike === 7610)!.callOiMissing).toBe(
    false,
  )
  // Ostatní striky zůstávají beze změny
  expect(minute1.find((row) => row.strike === 7600)!.callOiMissing).toBe(false)
})

test('bez klíče oimissing (starší API) není nic označené (#465)', () => {
  const day = buildReplayDay(bundleFor(CELLS, BARS, LEVELS, FLOW))

  expect(
    day.profileByMinute.rowsAt(1).every((row) => !row.callOiMissing && !row.putOiMissing),
  ).toBe(true)
})

// ── Flip na řídké OI páteři + tasty fill (#664) ─

test('minuta s nadpoloviční dírou v OI ztlumí flip a označí cenovku (#664)', () => {
  // M1: 3 ze 4 kontraktů bez OI (75 % > práh 50 %) → řídká; M0 plná
  const bundle = {
    ...bundleFor(CELLS, BARS, LEVELS, FLOW),
    oimissing: [
      { ts_min: M1, strike: 7600, right: 'C' },
      { ts_min: M1, strike: 7600, right: 'P' },
      { ts_min: M1, strike: 7610, right: 'C' },
    ],
  }
  const day = buildReplayDay(bundle)

  const flip = day.overlays.levels!.find((line) => line.name === 'flip')!
  expect(flip.weak).toEqual([false, true])
  // Poslední měřená minuta je řídká → cenovka nese varování
  expect(flip.labelSuffix).toContain('OI')
})

test('plné OI: flip bez ztlumení i varování (#664)', () => {
  const day = buildReplayDay(bundleFor(CELLS, BARS, LEVELS, FLOW))

  const flip = day.overlays.levels!.find((line) => line.name === 'flip')!
  expect(flip.weak).toEqual([false, false])
  expect(flip.labelSuffix).toBeUndefined()
})

test('řada oifilled se dekóduje do vlastní množiny (#664)', () => {
  const bundle = {
    ...bundleFor(CELLS, BARS, LEVELS, FLOW),
    oifilled: [{ ts_min: M1, strike: 7610, right: 'C' }],
  }
  const inputs = decodeBundle(bundle)

  expect(inputs.oiFilled.has('2026-07-16T15:01:00.000Z|7610|C')).toBe(true)
  // Doplněná hodnota je měřená — do řídkosti se nepočítá
  expect(inputs.oiLowMinutes).toEqual([false, false])
})

// ── Catch-up minuta po startu enginu uprostřed dne (#518, ADR-0024) ─

test('catch-up minuta neprodukuje skokový přírůstek (#518)', () => {
  // Restart enginu: M0 je poslední minuta před výpadkem, M1 první sweep po
  // startu — jeho kumulativy dohánějí celou dobu výpadku
  const bundle = { ...bundleFor(CELLS, BARS, LEVELS, FLOW), catchup: [{ ts_min: M1 }] }
  const day = buildReplayDay(bundle)

  // Bez flagu by M1 dostala přírůstek 32 call / 10 put (kladné diffy kumulativů
  // obou striků) — s ním je první měřenou minutou dne a skok se nekreslí jako obchod
  expect(day.panels.optVolCall).toEqual([0, 0])
  expect(day.panels.optVolPut).toEqual([0, 0])
  expect(day.panels.deltaFlowCall).toEqual([0, 0])
  expect(day.panels.deltaFlowPut).toEqual([0, 0])
  // CumΔ řadu flag nemění — tu počítá engine sám od svého startu
  expect(day.panels.cumDelta).toEqual([50, 30])
})

test('minuta PO catch-up už počítá přírůstek proti ní (#518)', () => {
  // Start uprostřed dne: M0 je catch-up (první měřená minuta), M1 běžná —
  // kumulativy catch-up minuty už jsou správné, diff proti nim je poctivý
  const bundle = { ...bundleFor(CELLS, BARS, LEVELS, FLOW), catchup: [{ ts_min: M0 }] }
  const day = buildReplayDay(bundle)

  expect(day.panels.optVolCall).toEqual([0, 20 + 12])
  expect(day.panels.optVolPut).toEqual([0, 7 + 3])
})

test('CumΔ nese „od HH:MM", když den nezačíná od začátku seance (#518)', () => {
  // První měřená minuta dne je catch-up → měření začalo až startem enginu
  const withCatch = buildReplayDay({
    ...bundleFor(CELLS, BARS, LEVELS, FLOW),
    catchup: [{ ts_min: M0 }],
  })
  expect(withCatch.panels.cumDeltaFromIso).toBe(M0.replace('Z', '.000Z'))

  // Restart uprostřed dne (den začal normálně) ani běžný den popisek nemají
  const restarted = buildReplayDay({
    ...bundleFor(CELLS, BARS, LEVELS, FLOW),
    catchup: [{ ts_min: M1 }],
  })
  expect(restarted.panels.cumDeltaFromIso).toBeNull()
  expect(buildReplayDay(bundleFor(CELLS, BARS, LEVELS, FLOW)).panels.cumDeltaFromIso).toBeNull()
})

test('panel Cum Δ zobrazí popisek startu měření, bez něj nic (#518)', () => {
  const series: PanelSeries = {
    vol: [0, 0],
    optVolCall: [0, 0],
    optVolPut: [0, 0],
    cumDelta: [5, 9],
    deltaFlowCall: [0, 0],
    deltaFlowPut: [0, 0],
    cumDeltaFromIso: M0,
  }
  const visible = {
    vol: false,
    optVol: false,
    delta: true,
    deltaFlow: false,
    evoOi: false,
    sentiment: false,
  }
  const { unmount } = render(
    <CrosshairProvider>
      <BottomPanels data={series} visible={visible} />
    </CrosshairProvider>,
  )
  expect(screen.getByTestId('cumdelta-from').textContent).toContain('· od ')
  unmount()

  render(
    <CrosshairProvider>
      <BottomPanels data={{ ...series, cumDeltaFromIso: null }} visible={visible} />
    </CrosshairProvider>,
  )
  expect(screen.queryByTestId('cumdelta-from')).toBeNull()
})

test('živá catch-up minuta z WS neprodukuje špic (#518)', () => {
  const start = decodeBundle(
    bundleFor(
      CELLS.filter((c) => c.ts === M0),
      [BARS[0]],
      [LEVELS[0]],
      [FLOW[0]],
    ),
  )
  const catchUpMinute: LiveMinute = {
    tsIso: M1,
    catchUp: true, // aditivní klíč snapshot kanálu po restartu enginu
    rows: CELLS.filter((c) => c.ts === M1).map((c) => ({
      strike: c.strike,
      right: c.right,
      oi: c.oi,
      volume: c.volume,
      delta: c.delta,
    })),
    flow: { cum_delta: 30 },
  }
  const day = assembleReplayDay(appendMinute(start, catchUpMinute))

  expect(day.panels.optVolCall).toEqual([0, 0])
  expect(day.panels.deltaFlowPut).toEqual([0, 0])
})

// ── Díra ve sběru: osa X ze sjednocení snapshotů a barů (#459) ─────

/** M1 = minuta, kdy sweep neproběhl: bar backfill dotáhl, snapshot chybí. */
const MID = '2026-07-16T15:02:00Z'
const CELLS_WITH_GAP: Cell[] = [
  ...CELLS.filter((c) => c.ts === M0),
  // M1 chybí — sweep neproběhl; snapshot je až o minutu později
  { ts: MID, strike: 7600, right: 'C', volume: 30, oi: 100, delta: 0.5 },
  { ts: MID, strike: 7600, right: 'P', volume: 12, oi: 200, delta: -0.4 },
  { ts: MID, strike: 7610, right: 'C', volume: 20, oi: 80, delta: 0.45 },
  { ts: MID, strike: 7610, right: 'P', volume: 6, oi: 90, delta: -0.3 },
]
const BARS_WITH_GAP = [
  ...BARS,
  { ts_min: MID, open: 7602, high: 7605, low: 7601, close: 7604, volume: 900 },
]
// Engine v díře nezapsal ani levels, ani flow
const LEVELS_WITH_GAP = [
  LEVELS[0],
  { ts_min: MID, flip: 7596, centroid: 7599, call_wall: 7655, put_wall: 7505 },
]
const FLOW_WITH_GAP = [FLOW[0], { ts_min: MID, flow_delta: -20, cum_delta: 30 }]

test('backfillovaná svíčka bez snapshotu dostane vlastní sloupec osy (#459)', () => {
  const day = buildReplayDay(
    bundleFor(CELLS_WITH_GAP, BARS_WITH_GAP, LEVELS_WITH_GAP, FLOW_WITH_GAP),
  )

  // Osa nese i minutu, kde máme jen cenu — bez toho by svíčky navazovaly
  // a 1minutová díra by vypadala jako spojitý průběh
  expect(day.minutes).toEqual([M0, M1, MID].map((ts) => ts.replace('Z', '.000Z')))
  expect(day.overlays.price!.map((bar) => bar.minuteIdx)).toEqual([0, 1, 2])
  expect(day.overlays.price!.map((bar) => bar.close)).toEqual([7600.5, 7602, 7604])
})

test('sloupec bez snapshotu se nevydává za měření (#459)', () => {
  const day = buildReplayDay(
    bundleFor(CELLS_WITH_GAP, BARS_WITH_GAP, LEVELS_WITH_GAP, FLOW_WITH_GAP),
  )
  const gapIdx = 1

  // Profil z nul by tvrdil, že v celém řetězu není žádné OI
  expect(day.profileByMinute.rowsAt(gapIdx)).toEqual([])
  // Max Pain z nulového OI ukáže libovolný strike → v díře se nekreslí
  const maxPain = day.overlays.levels!.find((line) => line.name === 'max_pain')!
  expect(maxPain.series[gapIdx]).toBeNull()
  // Levels tam engine nezapsal → přerušení linie, ne dokreslený soused
  const flip = day.overlays.levels!.find((line) => line.name === 'flip')!
  expect(flip.series[gapIdx]).toBeNull()
})

test('přírůstkové panely nepočítají přes díru ve sběru (#459, #1632)', () => {
  const day = buildReplayDay(
    bundleFor(CELLS_WITH_GAP, BARS_WITH_GAP, LEVELS_WITH_GAP, FLOW_WITH_GAP),
  )

  // Bez přeskočení díry by OptVol v MID vyskočil na celé kumulativní volume
  // (30+20 = 50) — falešný špic po každém výpadku. Přírůstek přes díru (22
  // proti M0) nese objem celé díry, ne minuty obchodů: minuta po mezeře
  // v objemu se kreslí jako 0 a referenci jen posune (#1632, rozhodnutí B)
  expect(day.panels.optVolCall[1]).toBeNull() // díra nic nenaměřila = mezera (#1635)
  expect(day.panels.optVolCall[2]).toBe(0)
  expect(day.panels.deltaFlowCall[1]).toBeNull()
  expect(day.panels.deltaFlowCall[2]).toBe(0)
  // CumΔ je kumulativní: v díře drží poslední známou hodnotu, nepropadá na nulu
  expect(day.panels.cumDelta).toEqual([50, 50, 30])
})

test('append vsune minutu doprostřed osy a dá identický den jako plný build (#459)', () => {
  // Bar dorazí dřív než snapshot (#135), takže bar-only minuta vznikne v ose
  // a teprve pak přijde její snapshot — nová minuta se musí zařadit podle času
  const full = buildReplayDay(
    bundleFor(CELLS_WITH_GAP, BARS_WITH_GAP, LEVELS_WITH_GAP, FLOW_WITH_GAP),
  )

  const start = decodeBundle(
    bundleFor(
      CELLS_WITH_GAP.filter((c) => c.ts === M0),
      [BARS[0], BARS_WITH_GAP[2]], // M0 + MID: minuta M1 v ose ještě chybí
      [LEVELS[0]],
      [FLOW[0]],
    ),
  )
  expect(start.minutes).toEqual([M0, MID].map((ts) => ts.replace('Z', '.000Z')))

  // Dozadu doplněná minuta M1 (jen bar) — patří mezi M0 a MID
  const gapMinute: LiveMinute = {
    tsIso: M1,
    rows: [], // sweep neproběhl — jen cena z backfillu
    bar: { open: 7600.5, high: 7603, low: 7600, close: 7602, volume: 1300 },
  }
  const withGap = appendMinute(start, gapMinute)
  expect(withGap.minutes).toEqual([M0, M1, MID].map((ts) => ts.replace('Z', '.000Z')))
  // MID zatím zná jen svůj bar — snapshot dorazí až dalším WS příchodem
  expect(withGap.snapshotMinutes).toEqual([true, false, false])

  // Snapshot MID se nesmí přenosem buněk posunout na cizí sloupec
  const midSnapshot: LiveMinute = {
    tsIso: MID,
    rows: CELLS_WITH_GAP.filter((c) => c.ts === MID).map((c) => ({
      strike: c.strike,
      right: c.right,
      oi: c.oi,
      volume: c.volume,
      delta: c.delta,
    })),
    bar: { open: 7602, high: 7605, low: 7601, close: 7604, volume: 900 },
    levels: { flip: 7596, centroid: 7599, call_wall: 7655, put_wall: 7505 },
    flow: { cum_delta: 30 },
  }
  const incremental = assembleReplayDay(appendMinute(withGap, midSnapshot))

  expect(normalize(incremental)).toEqual(normalize(full))
})

test('bar aktuální wall-clock minuty je po dekódování bundle provizorní (#158)', () => {
  const bundle = bundleFor(CELLS, BARS, LEVELS, FLOW)
  // Reload uprostřed minuty M1: bar M1 je s jistotou rozdělaný → provizorní,
  // spot svíčka ho smí přebíjet; starší minuty zůstávají finální
  const during = decodeBundle(bundle, new Date('2026-07-16T15:01:31Z'))
  expect(during.bars.map((bar) => bar.final)).toEqual([true, false])
  const day = assembleReplayDay(during)
  expect(day.provisionalMinutes).toEqual([1])

  // Reload po uzavření minuty (jiná wall-clock minuta) → všechny bary finální
  const after = decodeBundle(bundle, new Date('2026-07-16T15:02:10Z'))
  expect(after.bars.map((bar) => bar.final)).toEqual([true, true])
  expect(assembleReplayDay(after).provisionalMinutes).toEqual([])
})

test('append == plný build přes 120 minut s rozšiřující se strike osou (#157)', () => {
  // Dlouhá sekvence z review #132: strike osa náhodně roste oběma směry,
  // řezy mají díry — append musí dát identický den jako plný build,
  // včetně panels, profilu a provisionalMinutes.
  let seed = 0x132132
  const random = () => {
    seed = (seed * 1103515245 + 12345) & 0x7fffffff
    return seed / 0x7fffffff
  }
  const minutes = 120
  const isoOf = (minuteIdx: number) =>
    new Date(Date.UTC(2026, 6, 16, 13, 30 + minuteIdx)).toISOString()
  // btoa přes spread by na velkém Arrow IPC přetekl stack — skládat po chunkách
  const base64Of = (bytes: Uint8Array): string => {
    let binary = ''
    for (let index = 0; index < bytes.length; index += 8192) {
      binary += String.fromCharCode(...bytes.subarray(index, index + 8192))
    }
    return btoa(binary)
  }

  let low = 7600
  let high = 7620
  const allCells: Cell[] = []
  const perMinute: Array<{ ts: string; rows: Cell[] }> = []
  const bars: typeof BARS = []
  const levels: typeof LEVELS = []
  const flow: typeof FLOW = []
  let cumDelta = 0
  for (let minuteIdx = 0; minuteIdx < minutes; minuteIdx += 1) {
    const ts = isoOf(minuteIdx)
    if (random() < 0.15) low -= 5
    if (random() < 0.15) high += 5
    const rows: Cell[] = []
    for (let strike = low; strike <= high; strike += 5) {
      for (const right of ['C', 'P'] as const) {
        if (random() < 0.1) continue // díra v řezu
        rows.push({
          ts,
          strike,
          right,
          volume: Math.floor(random() * 500),
          oi: Math.floor(random() * 10000),
          delta: (right === 'C' ? 1 : -1) * random(),
        })
      }
    }
    const close = 7610 + Math.round((random() - 0.5) * 20)
    cumDelta += Math.round((random() - 0.5) * 100)
    allCells.push(...rows)
    bars.push({ ts_min: ts, open: close - 1, high: close + 2, low: close - 3, close, volume: 100 + minuteIdx }) // prettier-ignore
    levels.push({ ts_min: ts, flip: 7600, centroid: 7605, call_wall: high, put_wall: low })
    flow.push({ ts_min: ts, flow_delta: 0, cum_delta: cumDelta })
    perMinute.push({ ts, rows })
  }

  const bundleOf = (cells: Cell[], b: typeof BARS, l: typeof LEVELS, f: typeof FLOW) => {
    const table = tableFromArrays({
      ts_min: cells.map((c) => c.ts),
      strike: Float64Array.from(cells.map((c) => c.strike)),
      right: cells.map((c) => c.right),
      volume: Float64Array.from(cells.map((c) => c.volume)),
      oi: Float64Array.from(cells.map((c) => c.oi)),
      delta: Float64Array.from(cells.map((c) => c.delta)),
      stale_age: Float64Array.from(cells.map(() => 0)),
    })
    return {
      symbol: 'ES',
      expiry: '20260716',
      date: '2026-07-16',
      snapshots_arrow_base64: base64Of(tableToIPC(table, 'stream')),
      levels: l,
      flow: f,
      bars: b,
    }
  }

  const full = buildReplayDay(bundleOf(allCells, bars, levels, flow))

  let inputs = decodeBundle(bundleOf(perMinute[0].rows, [bars[0]], [levels[0]], [flow[0]]))
  for (let minuteIdx = 1; minuteIdx < minutes; minuteIdx += 1) {
    const bar = bars[minuteIdx]
    inputs = appendMinute(inputs, {
      tsIso: perMinute[minuteIdx].ts,
      rows: perMinute[minuteIdx].rows.map((c) => ({
        strike: c.strike,
        right: c.right,
        oi: c.oi,
        volume: c.volume,
        delta: c.delta,
      })),
      bar: { open: bar.open, high: bar.high, low: bar.low, close: bar.close, volume: bar.volume, final: true }, // prettier-ignore
      levels: levels[minuteIdx] as unknown as Record<string, number | null>,
      flow: { cum_delta: flow[minuteIdx].cum_delta },
    })
  }
  const incremental = assembleReplayDay(inputs)
  expect(normalize(incremental)).toEqual(normalize(full))
})

test('Dyn GEX profil: decode z bundle + WS append per minuta (ADR-0009)', () => {
  const withProfile = {
    ...bundleFor(CELLS, BARS, LEVELS, FLOW),
    gexprofile: [{ ts_min: M0, grid_start: 7600, grid_step: 5, values: [10.5, -3.5] }],
  }
  const inputs = decodeBundle(withProfile)
  expect(inputs.gexProfile).toHaveLength(1)
  const day = assembleReplayDay(inputs)
  expect(day.gexProfile[0]).toMatchObject({ gridStart: 7600, gridStep: 5, values: [10.5, -3.5] })
  expect(day.gexProfile[1]).toBeNull() // druhá minuta profil nemá

  // WS append doplní profil druhé minuty (upsert dle tsIso)
  const appended = appendMinute(inputs, {
    tsIso: M1,
    rows: [],
    gexProfile: { grid_start: 7595, grid_step: 5, values: [1, 2, 3] },
  })
  const day2 = assembleReplayDay(appended)
  expect(day2.gexProfile[1]).toMatchObject({ gridStart: 7595, values: [1, 2, 3] })

  // Starší API bez klíče gexprofile → prázdné pole, nic nepadá
  const legacy = assembleReplayDay(decodeBundle(bundleFor(CELLS, BARS, LEVELS, FLOW)))
  expect(legacy.gexProfile.every((row) => row === null)).toBe(true)
})

test('Dyn GEX pole: decode z bundle + WS nahrazuje starší stav (ADR-0009 fáze 2)', () => {
  const withField = {
    ...bundleFor(CELLS, BARS, LEVELS, FLOW),
    gexfield: [
      {
        ts_min: M0,
        grid_start: 7600,
        grid_step: 5,
        col_start: M1,
        col_step_min: 10,
        col_count: 2,
        values: [1, 2, 3, 4], // 2 sloupce × mřížka délky 2
      },
    ],
  }
  const day = assembleReplayDay(decodeBundle(withField))
  expect(day.gexField).toMatchObject({
    gridStart: 7600,
    colStepMin: 10,
    colCount: 2,
    values: [1, 2, 3, 4],
  })

  // WS append: nová minuta pole prostě nahradí (drží se jen poslední stav)
  const appended = appendMinute(decodeBundle(withField), {
    tsIso: M1,
    rows: [],
    gexField: {
      grid_start: 7595,
      grid_step: 5,
      col_start: M1,
      col_step_min: 10,
      col_count: 1,
      values: [9, 8],
    },
  })
  expect(appended.gexField).toMatchObject({ gridStart: 7595, colCount: 1, values: [9, 8] })

  // Nekonzistentní pole (délka nedělitelná počtem sloupců) se zahodí
  const broken = {
    ...bundleFor(CELLS, BARS, LEVELS, FLOW),
    gexfield: [{ ts_min: M0, grid_start: 7600, grid_step: 5, col_start: M1, col_step_min: 10, col_count: 3, values: [1, 2, 3, 4] }], // prettier-ignore
  }
  expect(decodeBundle(broken).gexField).toBeNull()
  // Starší API bez klíče gexfield → null, nic nepadá
  expect(decodeBundle(bundleFor(CELLS, BARS, LEVELS, FLOW)).gexField).toBeNull()
})

test('appendMinute přidá nový strike (posun osy) beze ztráty starých buněk (#127)', () => {
  const firstMinute = decodeBundle(
    bundleFor(
      CELLS.filter((c) => c.ts === M0),
      [BARS[0]],
      [LEVELS[0]],
      [FLOW[0]],
    ),
  )
  // Nová minuta přinese strike 7620 navíc → osa strikes se rozšíří
  const withNewStrike: LiveMinute = {
    tsIso: M1,
    rows: [
      { strike: 7600, right: 'C', oi: 100, volume: 30, delta: 0.5 },
      { strike: 7620, right: 'C', oi: 40, volume: 15, delta: 0.6 },
    ],
    bar: { close: 7602, volume: 1300 },
  }
  const inputs = appendMinute(firstMinute, withNewStrike)
  expect(inputs.strikes).toEqual([7600, 7610, 7620])
  expect(inputs.minutes).toHaveLength(2)
  const day = assembleReplayDay(inputs)
  // Matice mají kapacitní stride (#515) — index = strikeIdx * stride + minuteIdx
  const stride = day.raw.stride ?? day.raw.minutes
  // Stará buňka 7610 C v minutě 0 zůstala (strikeIdx 1, minuteIdx 0)
  expect(day.raw.callOi[1 * stride + 0]).toBe(80)
  // Nový strike 7620 C v minutě 1 (strikeIdx 2, minuteIdx 1)
  expect(day.raw.callOi[2 * stride + 1]).toBe(40)
})

test('appendMinute (#515): živý append i přepis jedou in-place, bez realokace matic', () => {
  const inputs = decodeBundle(
    bundleFor(
      CELLS.filter((c) => c.ts === M0),
      [BARS[0]],
      [LEVELS[0]],
      [FLOW[0]],
    ),
  )
  const matrixBefore = inputs.callOi
  const appended = appendMinute(inputs, {
    tsIso: M1,
    rows: [{ strike: 7600, right: 'C', oi: 100, volume: 30, delta: 0.5 }],
  })
  expect(appended.callOi).toBe(matrixBefore) // tatáž matice, žádná kopie dne
  expect(appended.minuteCapacity).toBe(inputs.minuteCapacity)
  // Přepis existující minuty (WS flush) — taky in-place
  const overwritten = appendMinute(appended, {
    tsIso: M1,
    rows: [{ strike: 7600, right: 'C', oi: 100, volume: 35, delta: 0.5 }],
  })
  expect(overwritten.callOi).toBe(matrixBefore)
  // Nový strike osu mění → pomalá cesta s novými maticemi
  const withNewStrike = appendMinute(overwritten, {
    tsIso: '2026-07-16T15:02:00Z',
    rows: [{ strike: 7620, right: 'C', oi: 40, volume: 15, delta: 0.6 }],
  })
  expect(withNewStrike.callOi).not.toBe(matrixBefore)
})

test('appendMinute (#515): překročení kapacity → růst matic a správné hodnoty', () => {
  let inputs = decodeBundle(
    bundleFor(
      CELLS.filter((c) => c.ts === M0),
      [BARS[0]],
      [LEVELS[0]],
      [FLOW[0]],
    ),
  )
  const capacity = inputs.minuteCapacity
  const isoAt = (i: number): string =>
    new Date(Date.parse(M0) + i * 60_000).toISOString().replace('.000Z', 'Z')
  // Dojede přesně za hranici kapacity (osa startuje s 1 minutou)
  for (let i = 1; i <= capacity; i += 1) {
    inputs = appendMinute(inputs, {
      tsIso: isoAt(i),
      rows: [{ strike: 7600, right: 'C', oi: 100 + i, volume: 10 + i, delta: 0.5 }],
    })
  }
  expect(inputs.minutes).toHaveLength(capacity + 1)
  expect(inputs.minuteCapacity).toBeGreaterThan(capacity)
  const day = assembleReplayDay(inputs)
  const stride = day.raw.stride ?? day.raw.minutes
  // Poslední minuta nese poslední zapsané OI, první minuta původní data
  expect(day.raw.callOi[0 * stride + capacity]).toBe(100 + capacity)
  expect(day.raw.callOi[0 * stride + 0]).toBe(100)
  // Odvozeniny jedou přes celou (prodlouženou) osu
  expect(day.panels.evoOiCall!).toHaveLength(capacity + 1)
  expect(day.panels.evoOiCall!.at(-1)).toBe(100 + capacity)
  expect(day.panels.optVolCall.at(-1)).toBe(1) // volume roste o 1 na minutu
})

test('assembleReplayDay (#515): přepis starší minuty invaliduje cache odvozenin', () => {
  const first = decodeBundle(bundleFor(CELLS, BARS, LEVELS, FLOW))
  const day1 = assembleReplayDay(first) // naplní cache odvozenin
  expect(day1.panels.optVolCall).toEqual([0, 32]) // (30−10) + (20−8)
  // Přepis minuty 0: nižší výchozí volume 7600 C → přírůstek minuty 1 vzroste
  const overwritten = appendMinute(first, {
    tsIso: M0,
    rows: [{ strike: 7600, right: 'C', oi: 100, volume: 2, delta: 0.5 }],
  })
  const day2 = assembleReplayDay(overwritten)
  expect(day2.panels.optVolCall).toEqual([0, 40]) // (30−2) + (20−8)
  // Plný přepočet bez cache dá totéž — cache nesmí změnit výsledek
  const fresh = assembleReplayDay({ ...overwritten, derived: undefined })
  expect(day2.panels).toEqual(fresh.panels)
  expect(day2.overlays.levels?.find((l) => l.name === 'max_pain')?.series).toEqual(
    fresh.overlays.levels?.find((l) => l.name === 'max_pain')?.series,
  )
  // Snímek dne z doby před přepisem drží původní řady (kopie, ne sdílené pole)
  expect(day1.panels.optVolCall).toEqual([0, 32])
})

test('oiTotalSeries: Σ přes striky per minuta, minuta bez snapshotu drží schod (#573)', () => {
  // 2 striky × 3 minuty; minuta 1 bez snapshotu — nesmí spadnout na nulu
  const oi = Float32Array.from([100, 0, 120, 50, 0, 40]) // strike0: [100,0,120], strike1: [50,0,40]
  const series = oiTotalSeries(oi, 3, 2, (minuteIdx) => minuteIdx !== 1)
  expect(series).toEqual([150, 150, 160])
})

test('accumulatePrintVol (#1007): kumulativ per buňka, díra dědí, NULL otráví NaN', () => {
  const capacity = 4
  const target = {
    callPrinted: new Float32Array(1 * capacity),
    putPrinted: new Float32Array(1 * capacity),
    callStructured: new Float32Array(1 * capacity),
    putStructured: new Float32Array(1 * capacity),
  }
  accumulatePrintVol(
    [
      { minuteIdx: 0, strikeIdx: 0, right: 'C', printed: 5, structured: 1 },
      { minuteIdx: 2, strikeIdx: 0, right: 'C', printed: 3, structured: 2 },
      { minuteIdx: 1, strikeIdx: 0, right: 'P', printed: null, structured: null },
      { minuteIdx: 2, strikeIdx: 0, right: 'P', printed: 7, structured: 0 },
      // neznámý strike/minuta se přeskočí
      { minuteIdx: undefined, strikeIdx: 0, right: 'C', printed: 99, structured: 99 },
    ],
    target,
    1,
    capacity,
    3,
  )
  expect(Array.from(target.callPrinted.subarray(0, 3))).toEqual([5, 5, 8])
  expect(Array.from(target.callStructured.subarray(0, 3))).toEqual([1, 1, 3])
  expect(target.putPrinted[0]).toBe(0)
  expect(Number.isNaN(target.putPrinted[1])).toBe(true)
  expect(Number.isNaN(target.putPrinted[2])).toBe(true) // NaN se dědí i přes další řádek
})

test('appendMinute: pozdější flush téže minuty bez printVol přírůstek nesmaže (#1273)', () => {
  const printed = (inputs: ReturnType<typeof decodeBundle>, strike: number, ts: string) => {
    const at =
      inputs.strikes.indexOf(strike) * inputs.minuteCapacity +
      inputs.minutes.indexOf(new Date(ts).toISOString())
    return [inputs.callPrinted[at], inputs.callStructured[at]]
  }
  const start = decodeBundle({
    ...bundleFor(
      CELLS.filter((c) => c.ts === M0),
      [BARS[0]],
      [LEVELS[0]],
      [FLOW[0]],
    ),
    printvol: [{ ts_min: M0, strike: 7600, right: 'C', printed: 5, structured: 1 }],
  })
  // Kanály minuty M1 chodí ve více flushích: snapshot + printVol, pak levels,
  // pak finální bar předchozí minuty M0 (ADR-0005)
  const withPrintVol = appendMinute(start, {
    tsIso: M1,
    rows: CELLS.filter((c) => c.ts === M1).map((c) => ({
      strike: c.strike,
      right: c.right,
      oi: c.oi,
      volume: c.volume,
      delta: c.delta,
    })),
    printVol: [{ strike: 7600, right: 'C', volume_delta: 4, printed: 3, structured: 1 }],
  })
  expect(printed(withPrintVol, 7600, M1)).toEqual([8, 2])

  const withLevels = appendMinute(withPrintVol, {
    tsIso: M1,
    rows: [],
    levels: { flip: 7596, centroid: 7599, call_wall: 7655, put_wall: 7505 },
  })
  const withFinalBar = appendMinute(withLevels, {
    tsIso: M0,
    rows: [],
    bar: { open: 7600, high: 7601, low: 7599, close: 7600.5, volume: 1000 },
  })
  expect(printed(withFinalBar, 7600, M0)).toEqual([5, 1])
  expect(printed(withFinalBar, 7600, M1)).toEqual([8, 2])

  // Opakovaný printVol téže minuty je idempotentní (přepočet od předchozího sloupce)
  const repeated = appendMinute(withFinalBar, {
    tsIso: M1,
    rows: [],
    printVol: [{ strike: 7600, right: 'C', volume_delta: 4, printed: 3, structured: 1 }],
  })
  expect(printed(repeated, 7600, M1)).toEqual([8, 2])
})

test('outrightShareAt (#1007): podíl tisků, NaN a nulový objem → null', () => {
  const printed = new Float32Array([60, Number.NaN, 0])
  const structured = new Float32Array([40, 1, 0])
  expect(outrightShareAt(printed, structured, 0)).toBeCloseTo(0.6)
  expect(outrightShareAt(printed, structured, 1)).toBeNull()
  expect(outrightShareAt(printed, structured, 2)).toBeNull()
  expect(outrightShareAt(undefined, structured, 0)).toBeNull()
})

test('minuta bez objemu (řetěz z tasty fallbacku) nese volumeMissing, ne nulu (#1067)', () => {
  // Minuta 0 z IBKR s objemem, minuta 1 z fallbacku: kotace jsou, objem NaN
  const table = tableFromArrays({
    ts_min: [
      '2026-07-16T15:00:00Z',
      '2026-07-16T15:00:00Z',
      '2026-07-16T15:01:00Z',
      '2026-07-16T15:01:00Z',
    ],
    strike: Float64Array.from([7600, 7600, 7600, 7600]),
    right: ['C', 'P', 'C', 'P'],
    volume: Float64Array.from([10, 5, Number.NaN, Number.NaN]),
    oi: Float64Array.from([100, 200, 100, 200]),
    delta: Float64Array.from([0.5, -0.4, 0.5, -0.4]),
    stale_age: Float64Array.from([0, 0, 0, 0]),
  })
  const bundle = {
    symbol: 'ES',
    expiry: '20260716',
    date: '2026-07-16',
    snapshots_arrow_base64: btoa(String.fromCharCode(...tableToIPC(table, 'stream'))),
    levels: [],
    flow: [],
    bars: [],
  }
  const inputs = decodeBundle(bundle)
  expect(inputs.volumeMissing).toEqual([false, true])
  // Matice nese technickou nulu, ale řádek profilu ji přizná jako chybějící
  expect(inputs.callVolume[1]).toBe(0)
  const day = buildReplayDay(bundle)
  expect(day.profileByMinute.rowsAt(0)[0].volumeMissing).toBe(false)
  expect(day.profileByMinute.rowsAt(1)[0].volumeMissing).toBe(true)

  // Živá minuta z WS: objem null = fallback; s číslem = měření
  const live = appendMinute(inputs, {
    tsIso: '2026-07-16T15:02:00Z',
    rows: [
      { strike: 7600, right: 'C', oi: 100, volume: null, delta: 0.5 },
      { strike: 7600, right: 'P', oi: 200, volume: null, delta: -0.4 },
    ],
  })
  expect(live.volumeMissing).toEqual([false, true, true])
  expect(live.callVolume[2]).toBe(0)
  const recovered = appendMinute(live, {
    tsIso: '2026-07-16T15:03:00Z',
    rows: [{ strike: 7600, right: 'C', oi: 100, volume: 44, delta: 0.5 }],
  })
  expect(recovered.volumeMissing).toEqual([false, true, true, false])
  expect(recovered.callVolume[3]).toBe(44)
})

// ── Přírůstek proti průběžnému maximu (#1602) ─────────────────────────

/** Řady z #1602 — stejné jako `VOLUME_SERIES` v `api/tests/test_api.py`
 * (parita s API `volume_increments`): propad a návrat k maximu, kmitání IBKR
 * o 1 kontrakt, NULL uprostřed seance, první výskyt až v průběhu seance.
 * `null` = řádek s volume NULL (tasty fallback). Výjimky z parity: minuta po
 * mezeře v objemu je v panelu 0 (#1632, B), Daily v API ji dál počítá
 * ([100, NULL, 130] tam dá 0, 0, 30); minuta bez měřeného objemu je v panelu
 * mezera null, ne 0 (#1635). */
const VOLUME_SERIES: [(number | null)[], (number | null)[]][] = [
  [
    [1000, 800, 760, 1000, 1010],
    [0, 0, 0, 0, 10],
  ],
  [
    [862, 863, 862, 863, 864],
    [0, 1, 0, 0, 1],
  ],
  [
    [100, null, 130, 150],
    [0, null, 0, 20],
  ],
  [
    [null, null, 500, 510],
    [null, null, 0, 10],
  ],
]

const minuteIso = (minuteIdx: number): string =>
  new Date(Date.parse(M0) + minuteIdx * 60_000).toISOString().replace('.000Z', 'Z')

/** Balík jednoho striku 7600: `undefined` = řádek v minutě chybí, `null` = volume NULL. */
function volumeBundle(call: (number | null | undefined)[], put: (number | null | undefined)[]) {
  const cells: Cell[] = []
  const minutes = Math.max(call.length, put.length)
  for (let minuteIdx = 0; minuteIdx < minutes; minuteIdx += 1) {
    for (const [right, series] of [
      ['C', call],
      ['P', put],
    ] as const) {
      const volume = series[minuteIdx]
      if (volume === undefined) continue
      cells.push({
        ts: minuteIso(minuteIdx),
        strike: 7600,
        right,
        volume: volume ?? Number.NaN,
        oi: 100,
        delta: right === 'C' ? 0.5 : -0.4,
      })
    }
  }
  const bars = Array.from({ length: minutes }, (_, minuteIdx) => ({
    ...BARS[0],
    ts_min: minuteIso(minuteIdx),
  }))
  return bundleFor(cells, bars, [], [])
}

test.each(VOLUME_SERIES)(
  'Opt Vol a Δ Flow proti průběžnému maximu, ne poslední hodnotě (#1602): %j',
  (series, expected) => {
    const day = buildReplayDay(volumeBundle(series, series))
    expect(day.panels.optVolCall).toEqual(expected)
    expect(day.panels.optVolPut).toEqual(expected)
    const scaled = (factor: number) => expected.map((v) => (v === null ? null : v * factor))
    expect(day.panels.deltaFlowCall).toEqual(scaled(0.5))
    expect(
      day.panels.deltaFlowPut.map((v) => (v === null ? null : Math.round(v * 1e6) / 1e6)),
    ).toEqual(scaled(0.4))
  },
)

test('chybějící řádek ani NULL uprostřed seance nepřidají celý kumulativ (#1602, #1632)', () => {
  // Call: řádek v minutě 1 chybí; put: NULL v minutě 2. Před #1602 minuta po
  // mezeře nesla celý denní kumulativ (130, resp. 310), před #1632 přírůstek
  // celé mezery (30, resp. 5); teď je 0 a další minuta počítá proti 130 / 310.
  // Strana bez měřeného objemu v minutě je mezera null (#1635), call v minutě 4
  // chybí stejně jako v minutě 1
  const day = buildReplayDay(volumeBundle([100, undefined, 130, 131], [300, 305, null, 310, 312]))
  expect(day.panels.optVolCall).toEqual([0, null, 0, 1, null])
  expect(day.panels.optVolPut).toEqual([0, 5, null, 0, 2])
})

test('minuta po mezeře v objemu je v panelu 0, per strike (#1632)', () => {
  // ES 2. 10.: po 3 h tasty fallbacku nesla minuta 19:18 UTC C 44 243 / P 49 343
  // — objem celé mezery v jedné minutě. Pravidlo je per strike: strike 7600 má
  // mezeru, 7650 ne — jeho přírůstek ve stejné minutě se počítá dál.
  const cells: Cell[] = []
  const series: Record<number, (number | null)[]> = {
    7600: [100, null, 130, 150],
    7650: [200, 210, 230, 231],
  }
  for (const [strike, values] of Object.entries(series)) {
    values.forEach((volume, minuteIdx) => {
      cells.push({
        ts: minuteIso(minuteIdx),
        strike: Number(strike),
        right: 'C',
        volume: volume ?? Number.NaN,
        oi: 100,
        delta: 0.5,
      })
    })
  }
  const bars = Array.from({ length: 4 }, (_, minuteIdx) => ({
    ...BARS[0],
    ts_min: minuteIso(minuteIdx),
  }))
  const day = buildReplayDay(bundleFor(cells, bars, [], []))
  expect(day.panels.optVolCall).toEqual([0, 10, 20, 21])
  expect(day.panels.deltaFlowCall).toEqual([0, 5, 10, 10.5])
})

test('minuta bez snapshotu (díra ve sběru #459) je mezera i pro objem (#1632, #1774)', () => {
  // Minuta 1 má jen bar (opční sweep neběžel): maska objemu 0 → mezera null
  // (#1635), minuta 2 je první po časové díře a kreslí 0 (kotva 130), minuta 3
  // je první změna po díře a jen posune referenci (A+)
  const cells: Cell[] = [100, 130, 150].map((volume, i) => ({
    ts: minuteIso([0, 2, 3][i]),
    strike: 7600,
    right: 'C' as const,
    volume,
    oi: 100,
    delta: 0.5,
  }))
  const bars = Array.from({ length: 4 }, (_, minuteIdx) => ({
    ...BARS[0],
    ts_min: minuteIso(minuteIdx),
  }))
  const day = buildReplayDay(bundleFor(cells, bars, [], []))
  expect(day.panels.optVolCall).toEqual([0, null, 0, 0])
})

test('rozdělaná minuta na živé hraně není mezera, finální díra ano (#1635)', () => {
  // Engine po cyklu minuty 1 pošle provizorní bar minuty 2 dřív než její snapshot
  let inputs = decodeBundle(volumeBundle([1000, 1010], [800, 805]))
  inputs = appendMinute(inputs, {
    tsIso: minuteIso(2),
    rows: [],
    bar: { close: 7000, volume: 3, final: false },
  })
  const live = assembleReplayDay(inputs)
  expect(live.panels.optVolCall).toEqual([0, 10, 0])
  // 0, ne null: koš TF s rozdělanou minutou tak nese součet měřených minut
  // (`sumMeasured`), ne mezeru, dokud minuta neskončí
  expect(live.panels.deltaFlowPut.at(-1)).toBe(0)
  // Bar se uzavře a snapshot nepřijde (opční sweep neběžel) → díra (#459)
  const closed = appendMinute(inputs, {
    tsIso: minuteIso(2),
    rows: [],
    bar: { close: 7000, volume: 3, final: true },
  })
  expect(assembleReplayDay(closed).panels.optVolCall).toEqual([0, 10, null])
})

test('catch-up minuta referenci jen posune (#518, #1602)', () => {
  // Minuta 2 je catch-up: dohání výpadek (1000 → 1500), přírůstek se nekreslí,
  // ale další minuta počítá proti 1500; propad pod maximum nic nepřidá
  const day = buildReplayDay({
    ...volumeBundle([1000, 1010, 1500, 1490, 1520], []),
    catchup: [{ ts_min: minuteIso(2) }],
  })
  expect(day.panels.optVolCall).toEqual([0, 10, 0, 0, 20])
})

/** Buňky call striků po minutách osy; minuta bez řádku v `series` = jen bar (backfill). */
function gapCells(series: Record<number, Record<number, number>>): Cell[] {
  const cells: Cell[] = []
  for (const [strike, values] of Object.entries(series)) {
    for (const [minuteIdx, volume] of Object.entries(values)) {
      cells.push({
        ts: minuteIso(Number(minuteIdx)),
        strike: Number(strike),
        right: 'C',
        volume,
        oi: 100,
        delta: 0.5,
      })
    }
  }
  return cells
}

const barsAt = (minuteIdxs: number[]) =>
  minuteIdxs.map((minuteIdx) => ({ ...BARS[0], ts_min: minuteIso(minuteIdx) }))

test('časová díra po spánku: objem z cache ani první čerstvý se nekreslí (#1774, A+)', () => {
  // ES 6. 11.: spánek 08:55–15:11, sloupce díry jsou jen bary z backfillu. První
  // sweep po probuzení (minuta 5) nese objem z cache, ATM přinese čerstvý objem
  // v minutě 6, křídlo až dalším sweepem křídel v minutě 8 — dřív 15:12 Σ 47 981
  const cells = gapCells({
    7600: { 0: 240, 1: 251, 5: 251, 6: 4717, 7: 4720, 8: 4731, 9: 4735 },
    7700: { 0: 100, 1: 100, 5: 100, 6: 100, 7: 100, 8: 180, 9: 185 },
  })
  const day = buildReplayDay(bundleFor(cells, barsAt([...Array(10).keys()]), [], []))
  expect(day.panels.optVolCall).toEqual([0, 11, null, null, null, 0, 0, 3, 11, 9])
  expect(day.panels.deltaFlowCall).toEqual([0, 5.5, null, null, null, 0, 0, 1.5, 5.5, 4.5])
})

test('ztracená minuta bez baru (skok osy) je časová díra (#1774, A+)', () => {
  // 10. 11. 20:41 vypadla i s barem: minuta 3 nese dvě minuty a jen založí kotvu,
  // minuta 4 je první změna a jen posune referenci, minuta 5 se měří
  const cells = gapCells({ 7600: { 0: 100, 1: 110, 3: 130, 4: 150, 5: 160 } })
  const day = buildReplayDay(bundleFor(cells, barsAt([0, 1, 3, 4, 5]), [], []))
  expect(day.panels.optVolCall).toEqual([0, 10, 0, 0, 10])
})

test('restart po díře (catch-up) jen posune referenci, kotvu nezakládá (#1774, #518)', () => {
  // Engine po restartu začíná prázdný: catch-up se nekreslí, další minuta už ano
  const cells = gapCells({ 7600: { 0: 100, 1: 110, 4: 400, 5: 410 } })
  const day = buildReplayDay({
    ...bundleFor(cells, barsAt([...Array(6).keys()]), [], []),
    catchup: [{ ts_min: minuteIso(4) }],
  })
  expect(day.panels.optVolCall).toEqual([0, 10, null, null, 0, 10])
})

test('živý append přes časovou díru dá totéž jako plný build (#1774, #515)', () => {
  // Kotvy se jako maximum přepočtou z platného prefixu cache odvozenin
  const values: Record<number, number> = { 0: 100, 1: 110, 4: 110, 5: 140, 6: 150, 7: 151 }
  const full = buildReplayDay(bundleFor(gapCells({ 7600: values }), barsAt([0, 1, 4, 5, 6, 7]), [], [])) // prettier-ignore
  let inputs = decodeBundle(bundleFor(gapCells({ 7600: { 0: 100 } }), barsAt([0]), [], []))
  for (const minuteIdx of [1, 4, 5, 6, 7]) {
    inputs = appendMinute(inputs, {
      tsIso: minuteIso(minuteIdx),
      rows: [{ strike: 7600, right: 'C', oi: 100, volume: values[minuteIdx], delta: 0.5 }],
    })
    assembleReplayDay(inputs) // naplní cache odvozenin po každé minutě
  }
  const live = assembleReplayDay(inputs)
  expect(live.panels.optVolCall).toEqual([0, 10, 0, 0, 10, 1])
  expect(live.panels.optVolCall).toEqual(full.panels.optVolCall)
})

test('pozdní snapshot sloupce jen s barem časovou díru zruší (#1774, #515)', () => {
  // Bar minuty 2 přijde dřív než její snapshot (#135): minuta 3 je do jeho
  // příchodu po časové díře; pozdní snapshot sloupec 2 doplní a cache se přepočte
  const values = [100, 110, 120, 130]
  const full = buildReplayDay(volumeBundle(values, []))
  let inputs = decodeBundle(volumeBundle(values.slice(0, 2), []))
  inputs = appendMinute(inputs, { tsIso: minuteIso(2), rows: [], bar: { close: 7000, volume: 3 } })
  assembleReplayDay(inputs)
  const row = (minuteIdx: number) => ({
    strike: 7600,
    right: 'C' as const,
    oi: 100,
    volume: values[minuteIdx],
    delta: 0.5,
  })
  inputs = appendMinute(inputs, { tsIso: minuteIso(3), rows: [row(3)] })
  expect(assembleReplayDay(inputs).panels.optVolCall).toEqual([0, 10, null, 0])
  inputs = appendMinute(inputs, { tsIso: minuteIso(2), rows: [row(2)] })
  const live = assembleReplayDay(inputs)
  expect(live.panels.optVolCall).toEqual([0, 10, 10, 10])
  expect(live.panels.optVolCall).toEqual(full.panels.optVolCall)
})

test('živý append a přepis starší minuty dají totéž jako plný build (#515, #1602)', () => {
  const call = [1000, 800, 760, 1000, 1010]
  const put = [862, 863, 862, 863, 864]
  const full = buildReplayDay(volumeBundle(call, put))
  let inputs = decodeBundle(volumeBundle(call.slice(0, 1), put.slice(0, 1)))
  for (let minuteIdx = 1; minuteIdx < call.length; minuteIdx += 1) {
    inputs = appendMinute(inputs, {
      tsIso: minuteIso(minuteIdx),
      rows: [
        { strike: 7600, right: 'C', oi: 100, volume: call[minuteIdx], delta: 0.5 },
        { strike: 7600, right: 'P', oi: 100, volume: put[minuteIdx], delta: -0.4 },
      ],
    })
    assembleReplayDay(inputs) // naplní cache odvozenin po každé minutě
  }
  const live = assembleReplayDay(inputs)
  expect(live.panels.optVolCall).toEqual(full.panels.optVolCall)
  expect(live.panels.optVolPut).toEqual(full.panels.optVolPut)
  // Živá minuta s volume null (fallback) referenci nemění a sama je mezera
  // (#1635); první minuta po ní je mezera v objemu (#1632) — 0, reference
  // 1012, další minuta +3
  const withNull = appendMinute(inputs, {
    tsIso: minuteIso(5),
    rows: [{ strike: 7600, right: 'C', oi: 100, volume: null, delta: 0.5 }],
  })
  assembleReplayDay(withNull) // memo: sloupec 6 se pak počítá sám nad cache
  const recovered = appendMinute(withNull, {
    tsIso: minuteIso(6),
    rows: [{ strike: 7600, right: 'C', oi: 100, volume: 1012, delta: 0.5 }],
  })
  assembleReplayDay(recovered)
  expect(recovered.derived?.upTo).toBe(7)
  const next = appendMinute(recovered, {
    tsIso: minuteIso(7),
    rows: [{ strike: 7600, right: 'C', oi: 100, volume: 1015, delta: 0.5 }],
  })
  // Cache po appendu drží prefix 0..6, dopočítá se jen nový sloupec
  expect(next.derived?.upTo).toBe(7)
  const liveDay = assembleReplayDay(next)
  expect(liveDay.panels.optVolCall.slice(5)).toEqual([null, 0, 3])
  expect(liveDay.panels).toEqual(assembleReplayDay({ ...next, derived: undefined }).panels)
  // Přepis starší minuty stáhne cache a reference se přepočte z prefixu:
  // minuta 1 nově 1005 → +5 v ní a minuta 4 počítá proti 1005, ne 1000
  const overwritten = appendMinute(inputs, {
    tsIso: minuteIso(1),
    rows: [{ strike: 7600, right: 'C', oi: 100, volume: 1005, delta: 0.5 }],
  })
  const day = assembleReplayDay(overwritten)
  expect(day.panels.optVolCall).toEqual([0, 5, 0, 0, 5])
  expect(day.panels).toEqual(assembleReplayDay({ ...overwritten, derived: undefined }).panels)
})

test('Daily balík nese verzi obsahu v URL, plný balík ne (#1602)', async () => {
  // Uzavřený den je v cache prohlížeče `immutable` podle URL — bez verze by
  // po změně vzorce zůstaly staré součty
  const fetchMock = vi.fn(
    async (url: string) =>
      ({
        ok: true,
        url,
        json: async () => bundleFor(CELLS, BARS, LEVELS, FLOW),
      }) as unknown as Response,
  )
  vi.stubGlobal('fetch', fetchMock)
  try {
    await fetchReplay('ES', '20260716', '2026-07-16', { resolution: 'daily' })
    await fetchReplay('ES', '20260716', '2026-07-16')
  } finally {
    vi.unstubAllGlobals()
  }
  const [daily, full] = fetchMock.mock.calls.map(([url]) => url)
  expect(
    daily.endsWith(`/replay/ES/20260716/2026-07-16?resolution=daily&v=${DAILY_BUNDLE_VERSION}`),
  ).toBe(true)
  expect(full.endsWith('/replay/ES/20260716/2026-07-16')).toBe(true)
})

// ── Cum Δ s mezerou a zdrojem znaménka (ADR-0057 body 3 a 8, #1588) ──

test('flow s cum_delta NULL je mezera, díra ve sběru drží stav, zdroj per minuta (#1588)', () => {
  const MID2 = '2026-07-16T15:02:00Z'
  const M3 = '2026-07-16T15:03:00Z'
  const bars = [...BARS, { ...BARS[1], ts_min: MID2 }, { ...BARS[1], ts_min: M3 }]
  const bundle = bundleFor(CELLS, bars, LEVELS, [])
  const flow = [
    { ts_min: M0, flow_delta: 50, cum_delta: 50, source: 'midpoint' },
    // M1: trade větev neběžela (NULL), MID2: řádek chybí (díra ve sběru, #459)
    { ts_min: M1, flow_delta: null, cum_delta: null, source: 'aggressor' },
    { ts_min: M3, flow_delta: 20, cum_delta: 70, source: 'aggressor' },
  ]
  const day = buildReplayDay({ ...bundle, flow })
  expect(day.panels.cumDelta).toEqual([50, null, null, 70])
  expect(day.panels.cumDeltaMidpoint).toEqual([true, false, false, false])

  // Živý append z WS: null zůstane mezerou, zdroj se nese
  const live = appendMinute(decodeBundle({ ...bundle, flow: flow.slice(0, 1) }), {
    tsIso: M1,
    rows: [],
    flow: { cum_delta: null, source: 'aggressor' },
  })
  const liveDay = assembleReplayDay(live)
  expect(liveDay.panels.cumDelta.slice(0, 2)).toEqual([50, null])
  expect(liveDay.panels.cumDeltaMidpoint?.slice(0, 2)).toEqual([true, false])
})
