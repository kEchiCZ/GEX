/** Denní dataset: /replay balík z API, fallback na demo data (API/engine neběží).

Timeframe 'daily' skládá sloupec za každý uložený den (seznam z /instruments/…/days,
každý den má vlastní expiraci — 0DTE řetěz).
*/
import { useEffect, useMemo, useRef, useState } from 'react'
import type { PanelSeries } from '../components/BottomPanels'
import type { LiveSocket, ChannelData } from '../api/ws'
import { demoGrid, demoOverlays, demoPanels, demoProfile } from '../heatmap/demo'
import type { HeatmapGrid } from '../heatmap/grid'
import type { RawDay } from '../heatmap/modes'
import type { OverlayData, PriceBar } from '../heatmap/overlays'
import type { ProfileRow } from '../profile/bars'
import { autoSessions } from '../instrument/sessions'
import { buildDailyDay } from './daily'
import {
  appendMinute,
  assembleReplayDay,
  fetchDays,
  fetchReplay,
  fetchReplayInputs,
} from './loader'
import { bundleCacheKey, getCachedBundle, storeCachedBundle } from './bundleCache'
import { sessionBoundsUtc, sessionDateIso } from '../instrument/tz'
import { perfBegin, perfEnd, perfStart } from '../perf/meter'
import type { GexFieldRow, GexProfileRow, LadderMinuteRow, LiveMinute, LiveMinuteRow, ProfileSource, ReplayDay, ReplayInputs } from './loader' // prettier-ignore

/** Daily pohled: strop stažených dnů (retence snapshotů je 14 dní, R4). */
const DAILY_MAX_DAYS = 14

/** Plný refetch balíku je jen HODINOVÁ pojistka — živě jede append z WS kanálů (#127). */
const LIVE_RECONCILE_MS = 3_600_000
/** Debounce sběru WS kanálů jedné minuty (engine je pošle v rámci ~1 s). */
const APPEND_DEBOUNCE_MS = 400

/** Kanonický klíč minuty — sjednotí `ts`/`ts_min` napříč kanály (ISO s .000Z). */
function minuteKey(value: unknown): string {
  const date = new Date(String(value))
  return Number.isNaN(date.getTime()) ? String(value) : date.toISOString()
}

function numOrNull(value: unknown): number | null {
  return typeof value === 'number' && Number.isFinite(value) ? value : null
}

/** Svíčka odvozená ze živého spotu (#128): rozdělaná minuta, nebo záloha uzavřené
minuty, které ještě nedorazil skutečný bar z price kanálu (#143). */
interface SpotBar {
  minuteIso: string
  open: number
  high: number
  low: number
  close: number
}

/** Strop držených spot svíček — jen pojistka proti neomezenému růstu; minuty
s finálním barem uklízí efekt níž. Při výpadku SAMOTNÉHO price kanálu (WS drží,
reconnect-refetch nenastane) drží zálohy až hodinu do rekonciliace (#159). */
const SPOT_BARS_KEEP = 60

/** Čas na začátek minuty (UTC) — sladí spot ts s klíči minut (ts_min). */
function floorMinuteIso(value: unknown): string {
  const date = new Date(String(value))
  if (Number.isNaN(date.getTime())) return String(value)
  date.setUTCSeconds(0, 0)
  return date.toISOString()
}

function toPriceBar(spot: SpotBar, minuteIdx: number, previousClose: number): PriceBar {
  return {
    minuteIdx,
    open: spot.open,
    high: spot.high,
    low: spot.low,
    close: spot.close,
    // Stejná sémantika jako statické bary: směr vůči close předchozí svíčky,
    // bez ní vůči vlastnímu open (#159) — jinak živá svíčka po uzavření mění barvu
    up: Number.isNaN(previousClose) ? spot.close >= spot.open : !(spot.close < previousClose),
  }
}

/** Popisek minuty na časové ose (lokální HH:MM).

Formátovač se drží jeden sdílený a hotové popisky se cachují per ISO: `toLocaleTimeString`
staví nový `Intl.DateTimeFormat` při každém volání a přepočítával se celý den při každém
appendu minuty — přes 120 minut to byla většina nákladu skládání dne (#142). */
const MINUTE_FORMATTER = new Intl.DateTimeFormat(undefined, { hour: 'numeric', minute: '2-digit' })
const minuteLabelCache = new Map<string, string>()
/** Strop cache — přes noc/přepínání dnů by jinak rostla bez omezení. */
const MINUTE_LABEL_CACHE_MAX = 5000

export function minuteLabel(iso: string): string {
  const cached = minuteLabelCache.get(iso)
  if (cached !== undefined) return cached
  const parsed = new Date(iso)
  const label = Number.isNaN(parsed.getTime()) ? iso : MINUTE_FORMATTER.format(parsed)
  if (minuteLabelCache.size >= MINUTE_LABEL_CACHE_MAX) minuteLabelCache.clear()
  minuteLabelCache.set(iso, label)
  return label
}

/** Živá (dynamická) vrstva ceny — vše, co se mění sub-sekundově ze spot kanálu.
Drží se MIMO `DayData`, aby statická data zůstala identitou stabilní i při 5 ticích/s
a nepřekreslovala statickou vrstvu overlaye (#141). */
export interface LiveOverlay {
  /** Svíčky ze spotu, které nejsou v `overlays.price` — rozdělaná minuta + zálohy (#143). */
  bars: PriceBar[]
  /** Popisky minut za koncem gridu; index = `minuteIdx - grid.minutes`. */
  labels: string[]
  /** ISO časy minut za koncem gridu (paralelně k `labels`) — zarovnání košů
  náběžné hrany na wall-clock (#584). */
  minutesIso: string[]
}

/** Sdílená prázdná vrstva — stabilní identita pro dny bez živého spotu. */
export const EMPTY_LIVE: LiveOverlay = { bars: [], labels: [], minutesIso: [] }

/** Rozdělí spot svíčky na živou vrstvu: zálohy uzavřených minut bez skutečného baru
(#143) a rozdělané minuty za koncem gridu (náběžná hrana, #128). */
function splitSpotBars(day: ReplayDay, spotBars: SpotBar[]): LiveOverlay {
  if (spotBars.length === 0) return EMPTY_LIVE
  const minuteIndex = new Map(day.minutes.map((iso, index) => [iso, index]))
  // Provizorní bar (ADR-0005) minutu nepokrývá — rozdělaná svíčka ze spotu je živější.
  // Minuta s FINÁLNÍM barem se tu přeskočí: spot záloha končí příchodem baru
  // (#143), samotný snapshot nestačí. Stav `spotBars` se neprořezává
  // (bounded SPOT_BARS_KEEP), filtr je jen tady (#1123).
  const provisional = new Set(day.provisionalMinutes)
  const covered = new Set(
    (day.overlays.price ?? [])
      .map((bar) => bar.minuteIdx)
      .filter((minuteIdx) => !provisional.has(minuteIdx)),
  )
  const lastMinute = day.minutes.at(-1)
  // Close nejbližší statické svíčky PŘED danou minutou (směr/barva svíčky, #159)
  const priceBars = day.overlays.price ?? []
  const closeBefore = (minuteIdx: number): number => {
    for (let index = priceBars.length - 1; index >= 0; index -= 1) {
      if (priceBars[index].minuteIdx < minuteIdx) return priceBars[index].close
    }
    return Number.NaN
  }
  const bars: PriceBar[] = []
  const labels: string[] = []
  const edgeIso: string[] = []
  for (const spot of [...spotBars].sort((a, b) => (a.minuteIso < b.minuteIso ? -1 : 1))) {
    const existingIdx = minuteIndex.get(spot.minuteIso)
    if (existingIdx !== undefined) {
      // Uzavřená minuta bez skutečného baru → záložní svíčka ze spotu
      if (!covered.has(existingIdx)) {
        bars.push(toPriceBar(spot, existingIdx, bars.at(-1)?.close ?? closeBefore(existingIdx)))
      }
    } else if (lastMinute === undefined || spot.minuteIso > lastMinute) {
      // Minuta za posledními daty (rozdělaná, nebo čeká na snapshot) → náběžná hrana
      const minuteIdx = day.grid.minutes + labels.length
      bars.push(toPriceBar(spot, minuteIdx, bars.at(-1)?.close ?? closeBefore(minuteIdx)))
      labels.push(minuteLabel(spot.minuteIso))
      edgeIso.push(spot.minuteIso)
    }
  }
  return bars.length === 0 ? EMPTY_LIVE : { bars, labels, minutesIso: edgeIso }
}

export interface DayData {
  /** `blank` = data se načítají nebo API je nedostupné (#1355) — prázdná plocha
  bez smyšlených svíček; `demo` jen když pro symbol data opravdu nejsou. */
  source: 'replay' | 'demo' | 'blank'
  grid: HeatmapGrid
  /** Surová snapshot matice (přepínání módů/škál) — jen intraday replay. */
  raw: RawDay | null
  overlays: OverlayData
  panels: PanelSeries
  profileByMinute: ProfileSource | null // demo má jediný statický profil
  demoProfileRows: ProfileRow[] | null
  spotSeries: (number | null)[]
  /** Popisky časové osy (HH:MM lokálního času) per minuta. */
  minuteLabels: string[]
  /** ISO čas poslední naměřené minuty — horizont projekce (ADR-0006). */
  lastMinuteIso: string | null
  /** ISO minuty doplněné backfillem z dxFeed Candle (#617) — vzestupně.
  Doplněná minuta nese cenu a objem, ale NEmá tok: CumΔ z ní rekonstruovat
  nejde. Musí být v UI vidět, jinak splyne s měřenou (ADR-0024 dodatek). */
  reconstructedIso: string[]
  /** ISO minuty s barem z tisků tastytrade za výpadku barů IBKR (#1772) — vzestupně. */
  tastyBarsIso: string[]
  /** ISO časy všech minut osy — zarovnávání externích řad (#204 plochy). */
  minutesIso: string[]
  /** Dyn GEX profil per minuta/koš (ADR-0009); null = bez profilů. */
  gexProfile: (GexProfileRow | null)[] | null
  /** Modelované pole budoucích sloupců (ADR-0009 fáze 2); null = bez pole. */
  gexField: GexFieldRow | null
  /** FA zdroj OI (#232): surová matice s OI_est a FA Dyn GEX; null = bez odhadu. */
  rawFa: RawDay | null
  gexProfileFa: (GexProfileRow | null)[] | null
  gexFieldFa: GexFieldRow | null
  /** GEX žebřík per minuta/koš (#244); null = bez žebříku (demo, Daily). */
  ladder: (LadderMinuteRow | null)[] | null
}

function demoDay(): DayData {
  const grid = demoGrid()
  const overlays = demoOverlays(grid)
  const spotSeries = Array.from({ length: grid.minutes }, (_, minuteIdx) => {
    const bar = overlays.price?.find((item) => item.minuteIdx === minuteIdx)
    return bar ? bar.close : null
  })
  // Demo den simuluje RTH 9:30–16:00 (390 minut)
  const minuteLabels = Array.from({ length: grid.minutes }, (_, minuteIdx) => {
    const total = 9 * 60 + 30 + minuteIdx
    const hours = Math.floor(total / 60)
    const mins = total % 60
    return `${hours}:${String(mins).padStart(2, '0')}`
  })
  return {
    source: 'demo',
    grid,
    raw: null,
    overlays,
    panels: demoPanels(grid.minutes),
    profileByMinute: null,
    demoProfileRows: demoProfile(grid),
    spotSeries,
    minuteLabels,
    reconstructedIso: [],
    tastyBarsIso: [],
    lastMinuteIso: null, // demo den není ukotvený v čase → bez projekce
    minutesIso: [],
    gexProfile: null,
    gexField: null,
    rawFa: null,
    gexProfileFa: null,
    gexFieldFa: null,
    ladder: null,
  }
}

/** Prázdný den (#1355): rozměry demo dne, ale bez heatmapy, svíček, úrovní
i panelů — kulisa grafu, dokud API neodpoví nebo když je nedostupné. Demo
data tu prosakovala do UI jako „pro NQ zatím nejsou uložená živá data“. */
function blankDay(): DayData {
  const demo = demoDay()
  const minutes = demo.grid.minutes
  const size = minutes * demo.grid.strikes.length
  const zeros = () => Array.from({ length: minutes }, () => 0)
  return {
    ...demo,
    source: 'blank',
    grid: {
      ...demo.grid,
      layers: { call: new Float32Array(size), put: new Float32Array(size) },
      staleAge: null,
    },
    overlays: {},
    panels: {
      vol: zeros(),
      optVolCall: zeros(),
      optVolPut: zeros(),
      cumDelta: zeros(),
      deltaFlowCall: zeros(),
      deltaFlowPut: zeros(),
    },
    demoProfileRows: null,
    spotSeries: Array.from({ length: minutes }, () => null),
  }
}

/** Stav načtení dne (#1355): `loading` do první odpovědi, `unavailable` při
chybě sítě nebo 5xx (API neběží / startuje), `empty` když API odpoví, že data
nejsou (404, prázdný den), `ready` s daty. */
export type DayAvailability = 'loading' | 'unavailable' | 'empty' | 'ready'

/** Odpověď API, která říká „data nejsou“ — ne „nevím, API nejede“. */
export function isNoDataError(error: unknown): boolean {
  return error instanceof Error && /HTTP 404\b/.test(error.message)
}

function replayToDay(day: ReplayDay): DayData {
  const spotSeries: (number | null)[] = Array.from({ length: day.grid.minutes }, () => null)
  for (const bar of day.overlays.price ?? []) {
    spotSeries[bar.minuteIdx] = bar.close
  }
  const minuteLabels = day.minutes.map(minuteLabel)
  return {
    source: 'replay',
    grid: day.grid,
    raw: day.raw,
    // Seance markery se generují automaticky z časů minut (pevné UTC časy burz)
    overlays: { ...day.overlays, sessions: autoSessions(day.minutes) },
    panels: day.panels,
    profileByMinute: day.profileByMinute,
    demoProfileRows: null,
    spotSeries,
    minuteLabels,
    lastMinuteIso: day.minutes.at(-1) ?? null,
    reconstructedIso: day.reconstructedIso,
    tastyBarsIso: day.tastyBarsIso,
    minutesIso: day.minutes,
    gexProfile: day.gexProfile,
    gexField: day.gexField,
    rawFa: day.rawFa,
    gexProfileFa: day.gexProfileFa,
    gexFieldFa: day.gexFieldFa,
    ladder: day.ladder,
  }
}

/** Po kolika selhaných obnovách po sobě se ukáže indikace stáří dat (#516). */
export const STALE_FAILURES_THRESHOLD = 2

/** Denní data rozdělená na statickou (`day`) a živou (`live`) část — viz #141. */
export interface DayFeed {
  day: DayData
  live: LiveOverlay
  /** Data se nedaří obnovit (#516): ≥ N selhání po sobě → banner se stářím.
  Null = obnovy fungují (nebo není co obnovovat — demo/daily). */
  staleData: { failures: number; lastMinuteIso: string | null; atMs: number } | null
  /** Zařízení spalo (#1784) a balík živého dne se po probuzení ještě nedočetl:
  zobrazený stav končí minutou `lastMinuteIso`. Null = aktuální (nebo daily). */
  waking: { lastMinuteIso: string | null } | null
  /** Daily pohled se skládá (#1206): kolik dnů z kolika už dorazilo. Null =
  hotovo nebo intraday. Do dokončení UI ukazuje progres, ne demo banner. */
  dailyProgress: { done: number; total: number } | null
  /** Stav načtení intradenního dne (#1355); Daily = `ready` (vlastní progres). */
  availability: DayAvailability
  /** Symbol, kterému patří zobrazená data; null = placeholder (načítání, demo).
  Po přepnutí symbolu drží ještě jeden render data předchozího — měřič výkonu
  (#1409) podle toho nepovažuje vykreslení starých dat za konec přepnutí. */
  dataSymbol: string | null
}

export function useDayData(
  symbol: string,
  expiry: string | null,
  date: string,
  timeframe: 'intraday' | 'daily',
  socket?: LiveSocket,
  /** Stav seznamu expirací (#1355): bez expirace z nedostupného API není demo. */
  expiriesState: 'loading' | 'unavailable' | 'ready' = 'ready',
): DayFeed {
  const fallback = useMemo(() => demoDay(), [])
  const blank = useMemo(() => blankDay(), [])
  // Výsledek posledního fetche dne bez dat (#1355) — rozhoduje mezi prázdnou
  // plochou (načítám / API nejede) a demem (data opravdu nejsou)
  const [missing, setMissing] = useState<'loading' | 'unavailable' | 'empty'>('loading')
  const [inputs, setInputs] = useState<ReplayInputs | null>(null)
  // Zrcadlo inputs pro rozhodování ve flushi mimo setState updater (#143: updater musí být čistý)
  const inputsRef = useRef<ReplayInputs | null>(null)
  useEffect(() => {
    inputsRef.current = inputs
  }, [inputs])
  const [daily, setDaily] = useState<DayData | null>(null)
  const [dailySymbol, setDailySymbol] = useState<string | null>(null)
  const [dailyProgress, setDailyProgress] = useState<{ done: number; total: number } | null>(null)
  // Selhané obnovy po sobě (#516) — banner „zobrazen stav z HH:MM" po prahu;
  // `atMs` = čas posledního selhání, ze kterého banner počítá stáří dat
  // (render nesmí sahat na Date.now, #1123)
  const [refreshFailures, setRefreshFailures] = useState({ count: 0, atMs: 0 })
  // Probuzení zařízení (#1784): čas probuzení, dokud balík živého dne nedočte
  // fetch spuštěný až po něm; dřívější fetch nese stav z doby před spánkem
  const [wokeAtMs, setWokeAtMs] = useState<number | null>(null)
  // Živý spot (#128, #143): rozdělaná svíčka aktuální minuty + záložní bary minut bez skutečného baru
  const [spotBars, setSpotBars] = useState<SpotBar[]>([])

  // Změna instrumentu/expirace: starý dataset nesmí přežít — ale návrat na
  // kešovaný klíč (#514) renderuje okamžitě z LRU místo demo + plného stažení.
  // Reset v efektu vědomě (#1123): čtyři stavy + ref sdílí jeden klíč a
  // odvozování při renderu by prošlo všemi updatery WS appendu; jedno
  // překreslení navíc při přepnutí symbolu je levnější než to riziko.
  useEffect(() => {
    const cached = expiry ? getCachedBundle(bundleCacheKey(symbol, expiry, date)) : null
    // eslint-disable-next-line react-hooks/set-state-in-effect -- reset per klíč, viz výše
    setInputs(cached)
    inputsRef.current = cached
    setDaily(null)
    setDailyProgress(null)
    setSpotBars([])
    setRefreshFailures({ count: 0, atMs: 0 })
    setWokeAtMs(null)
    setMissing('loading')
    if (import.meta.env.DEV) {
      console.debug(`[replay-cache #514] ${symbol}|${expiry}|${date}: ${cached ? 'hit — okamžitý render' : 'miss — plný fetch'}`) // prettier-ignore
    }
  }, [symbol, expiry, date])

  // Každý nový stav (fetch i WS append) se zrcadlí do cache — návrat na symbol
  // pak startuje z posledního známého stavu, ne ze stavu při odchodu z mountu
  useEffect(() => {
    // Identita balíku musí sedět na klíč — při přepnutí klíče tenhle efekt
    // běží ještě se STARÝMI inputs a nesmí je uložit pod nový klíč
    if (inputs && inputs.symbol === symbol && inputs.expiry === expiry && inputs.date === date) {
      storeCachedBundle(bundleCacheKey(symbol, expiry, date), inputs)
    }
  }, [inputs, symbol, expiry, date])

  const [retry, setRetry] = useState(0)
  // Hodinová pojistka: plný refetch srovná mezery / OI archiv / stale opravy (#127).
  const [reconcileTick, setReconcileTick] = useState(0)
  useEffect(() => {
    if (timeframe !== 'intraday') return
    const id = setInterval(() => setReconcileTick((n) => n + 1), LIVE_RECONCILE_MS)
    return () => clearInterval(id)
  }, [timeframe])
  // Probuzení zařízení (#1784): živý den do dočtení není aktuální. Dočtení
  // spustí `onReconnect` po otevření nového socketu — tedy až se síť vrátí;
  // uzavřená seance se nemění, tu probuzení nezneplatní
  useEffect(() => {
    if (!socket || timeframe !== 'intraday') return
    return socket.onWake(() => {
      if (date >= sessionDateIso()) setWokeAtMs(Date.now())
    })
  }, [socket, timeframe, date])

  // Úvodní / rekonciliační fetch celého balíku. Uzavřená seance (den před
  // dnešním obchodním dnem, #512) je immutable — kešovaný balík se znovu
  // nestahuje vůbec; živý den se z cache jen vykreslí a fetch ho DOROVNÁ
  // (minuty zmeškané bez WS subskripce jiného symbolu).
  useEffect(() => {
    if (!expiry || timeframe !== 'intraday') return
    const immutable = date < sessionDateIso()
    if (immutable && getCachedBundle(bundleCacheKey(symbol, expiry, date))) return
    let cancelled = false
    let timer: ReturnType<typeof setTimeout> | null = null
    const loadStart = perfStart() // měřič výkonu (#1409): načtení dne → vykreslení
    const startedMs = Date.now()
    fetchReplayInputs(symbol, expiry, date)
      .then((loaded) => {
        if (cancelled) return
        // Prázdný den (0 minut) nesmí přepsat poslední živý stav při přechodném výpadku
        if (loaded.minutes.length > 0) {
          perfBegin('dayLoad', loadStart)
          setInputs(loaded)
          setRefreshFailures({ count: 0, atMs: 0 })
          setWokeAtMs((woke) => (woke !== null && woke <= startedMs ? null : woke))
        } else {
          // Prázdná odpověď = neúspěšná obnova (#516) — počítá se a zkouší znovu
          const atMs = Date.now()
          setRefreshFailures((prev) => ({ count: prev.count + 1, atMs }))
          setMissing('empty')
          timer = setTimeout(() => setRetry((n) => n + 1), 30_000)
        }
      })
      .catch((error: unknown) => {
        // 404 = den (zatím) neexistuje, např. čerstvě přidaný ticker; chyba sítě
        // nebo 5xx = API neběží / startuje (#1355) — demo jen v prvním případě.
        // Nedostupné API se zkouší dřív (start API trvá desítky sekund).
        if (cancelled) return
        const atMs = Date.now()
        const noData = isNoDataError(error)
        setRefreshFailures((prev) => ({ count: prev.count + 1, atMs }))
        setMissing(noData ? 'empty' : 'unavailable')
        timer = setTimeout(() => setRetry((n) => n + 1), noData ? 30_000 : 5_000)
      })
    return () => {
      cancelled = true
      if (timer !== null) clearTimeout(timer)
    }
  }, [symbol, expiry, date, timeframe, retry, reconcileTick])

  // Živý append z WS kanálů (#127): snapshot/price/levels/flow → jedna minuta
  useEffect(() => {
    if (!socket || !expiry || timeframe !== 'intraday') return
    const pending = new Map<string, Partial<LiveMinute>>()
    let flushTimer: ReturnType<typeof setTimeout> | null = null

    const scheduleFlush = () => {
      if (flushTimer !== null) return
      flushTimer = setTimeout(() => {
        flushTimer = null
        if (pending.size === 0) return
        const current = inputsRef.current
        if (!current) return // balík ještě nedorazil — minuty počkají na další flush
        const flushStart = perfStart() // měřič výkonu (#1409)
        // Výběr minut i úklid `pending` MUSÍ být mimo setState updater: ten React
        // ve StrictMode volá dvakrát a druhý průběh by už minutu v `pending` nenašel,
        // takže by ji zahodil (chybějící svíčka i sloupec gridu, #143).
        const applied: LiveMinute[] = []
        const known = new Set(current.minutes)
        // Jen minuty seance zobrazeného dne (#1602): fronta přežije překlopení
        // dne v 17:00 CT a opožděná minuta staré seance by se vsunula na začátek
        // osy nového dne — její kumulativ volume by se stal průběžným maximem
        // a Opt Vol nového dne by stál na nule. Minuty další seance přinese
        // balík nového dne, který se po překlopení stahuje celý.
        const session = sessionBoundsUtc(current.date)
        for (const ts of [...pending.keys()].sort((a, b) => (a < b ? -1 : 1))) {
          const partial = pending.get(ts)!
          const tsMs = Date.parse(ts)
          if (tsMs < session.openMs || tsMs >= session.closeMs) {
            pending.delete(ts)
            continue
          }
          // Aplikuj minutu, když má snapshot řez (nová/aktualizace mřížky) NEBO už existuje
          // (dorazil jen bar/levels/flow k uzavřené minutě — jinak by svíčka chyběla, #133)
          // NEBO nese aspoň bar: osa X = sjednocení minut ze snapshotů a barů (#459),
          // takže bar-only minuta při výpadku opčního sběru dostane sloupec i živě (#503).
          if (partial.rows || known.has(ts) || partial.bar) {
            // Všechny kanály minuty rozprostřením, ne výčtem: ruční výčet tiše
            // zahazoval ladder (#244) a printVol (#1007) — žebřík i podíl
            // outright pak živě stály až do hodinového refetche (#1273)
            applied.push({ ...partial, tsIso: ts, rows: partial.rows ?? [] })
            pending.delete(ts)
            known.add(ts)
          }
        }
        if (applied.length === 0) return
        // `minuteFlush` = výběr minut; append (updater) React spočte buď hned,
        // nebo až v renderu — celý update do vykreslení měří span `minuteUpdate`
        perfEnd('minuteFlush', flushStart)
        perfBegin('minuteUpdate', flushStart)
        setInputs((prev) => {
          if (!prev) return prev
          let next = prev
          for (const minute of applied) next = appendMinute(next, minute)
          return next
        })
      }, APPEND_DEBOUNCE_MS)
    }
    const part = (ts: string): Partial<LiveMinute> => {
      const existing = pending.get(ts)
      if (existing) return existing
      const fresh: Partial<LiveMinute> = {}
      pending.set(ts, fresh)
      return fresh
    }

    const onSnapshot = (data: ChannelData) => {
      const raw = Array.isArray(data.rows) ? (data.rows as Record<string, unknown>[]) : []
      const entry = part(minuteKey(data.ts_min))
      // Catch-up minuta (#518): první sweep po restartu enginu — přírůstkové
      // panely ji nesmí číst jako minutový obchod (starší engine klíč neposílá)
      if (data.catch_up === true) entry.catchUp = true
      entry.rows = raw.map((row): LiveMinuteRow => ({
        strike: Number(row.strike),
        right: String(row.right) === 'C' ? 'C' : 'P',
        oi: Number(row.oi) || 0,
        // NULL = řetěz z tasty fallbacku bez objemu (#1067): nula by se stala
        // referencí přírůstků a první minuta IBKR by nesla celý kumulativ (#1602)
        volume:
          row.volume === null || row.volume === undefined || !Number.isFinite(Number(row.volume))
            ? null
            : Number(row.volume),
        delta: Number(row.delta) || 0,
        // Vega pro VEX módy (#201) — starší engine pole neposílá → 0
        vega: Number(row.vega) || 0,
        stale_age: Number(row.stale_age) || 0,
        // Midpoint pro P/C v prémiích (#469, #835): engine ho posílá jako
        // aditivní pole, ale mapování ho zahazovalo — každá živá minuta pak
        // měla mid = 0 a prémiový poměr ukazoval $0, dokud se zobrazovala
        // minuta z WS místo z /replay balíku
        mid: row.mid === null || row.mid === undefined ? null : Number(row.mid),
      }))
      scheduleFlush()
    }
    const onPrice = (data: ChannelData) => {
      const close = Number(data.close)
      if (!Number.isFinite(close)) return
      part(minuteKey(data.ts)).bar = {
        open: Number(data.open),
        high: Number(data.high),
        low: Number(data.low),
        close,
        volume: Number(data.volume) || 0,
        // Starší engine pole neposílá — chybějící hodnota znamená finální bar (ADR-0005)
        final: data.final !== false,
      }
      scheduleFlush()
    }
    const onLevels = (data: ChannelData) => {
      // Merge, ne replace — kanál levelsfa.* plní tutéž minutu (fa_ klíče)
      const entry = part(minuteKey(data.ts_min))
      entry.levels = {
        ...(entry.levels ?? {}),
        flip: numOrNull(data.flip),
        centroid: numOrNull(data.centroid),
        call_wall: numOrNull(data.call_wall),
        put_wall: numOrNull(data.put_wall),
        // Sekundární zdi (ADR-0008) — starší engine pole neposílá → null
        call_wall_2: numOrNull(data.call_wall_2),
        put_wall_2: numOrNull(data.put_wall_2),
        // Dominance zdí (ADR-0010, #223) — starší engine pole neposílá → null
        call_wall_dom: numOrNull(data.call_wall_dom),
        put_wall_dom: numOrNull(data.put_wall_dom),
        call_wall_2_dom: numOrNull(data.call_wall_2_dom),
        put_wall_2_dom: numOrNull(data.put_wall_2_dom),
        // Obálka striků (#1940) — starší engine pole neposílá → null
        band_lo: numOrNull(data.band_lo),
        band_hi: numOrNull(data.band_hi),
      }
      scheduleFlush()
    }
    // Flow-adjusted levels (ADR-0011, #222) — starší engine kanál neposílá
    const onLevelsFa = (data: ChannelData) => {
      const entry = part(minuteKey(data.ts_min))
      entry.levels = {
        ...(entry.levels ?? {}),
        fa_flip: numOrNull(data.flip),
        fa_call_wall: numOrNull(data.call_wall),
        fa_put_wall: numOrNull(data.put_wall),
      }
      scheduleFlush()
    }
    const onFlow = (data: ChannelData) => {
      part(minuteKey(data.ts_min)).flow = {
        // null = mezera trade větve (ADR-0057 bod 3), ne nula
        cum_delta: numOrNull(data.cum_delta),
        // CVD podkladu (#829) — starší engine pole neposílá, pak zůstává null
        futures_cvd: numOrNull(data.futures_cvd),
        // Zdroj znaménka (ADR-0057 bod 8) — starší engine pole neposílá
        source: data.source == null ? null : String(data.source),
      }
      scheduleFlush()
    }
    // GEX žebřík minuty (#244) — starší engine kanál neposílá
    const onLadder = (data: ChannelData) => {
      part(minuteKey(data.ts_min)).ladder = {
        call_strikes: Array.isArray(data.call_strikes) ? (data.call_strikes as number[]) : [],
        call_shares: Array.isArray(data.call_shares) ? (data.call_shares as number[]) : [],
        put_strikes: Array.isArray(data.put_strikes) ? (data.put_strikes as number[]) : [],
        put_shares: Array.isArray(data.put_shares) ? (data.put_shares as number[]) : [],
      }
      scheduleFlush()
    }
    // Dyn GEX profil minuty (ADR-0009) — starší engine kanál neposílá
    const onGexProfile = (data: ChannelData) => {
      if (!Array.isArray(data.values)) return
      part(minuteKey(data.ts_min)).gexProfile = {
        grid_start: Number(data.grid_start),
        grid_step: Number(data.grid_step),
        values: (data.values as unknown[]).map(Number),
      }
      scheduleFlush()
    }
    // OI odhady minuty (#232) — jen strany lišící se od měřeného OI
    const onOiEst = (data: ChannelData) => {
      const raw = Array.isArray(data.rows) ? (data.rows as Record<string, unknown>[]) : []
      part(minuteKey(data.ts_min)).oiEst = raw.map((row) => ({
        strike: Number(row.strike),
        right: String(row.right) === 'C' ? ('C' as const) : ('P' as const),
        oi_est: Number(row.oi_est) || 0,
      }))
      scheduleFlush()
    }
    // Rozklad přírůstku objemu minuty (#1007) — starší engine kanál neposílá
    const onPrintVol = (data: ChannelData) => {
      const raw = Array.isArray(data.rows) ? (data.rows as Record<string, unknown>[]) : []
      part(minuteKey(data.ts_min)).printVol = raw.map((row) => ({
        strike: Number(row.strike),
        right: String(row.right) === 'C' ? ('C' as const) : ('P' as const),
        volume_delta: Number(row.volume_delta) || 0,
        printed: row.printed == null ? null : Number(row.printed),
        structured: row.structured == null ? null : Number(row.structured),
      }))
      scheduleFlush()
    }
    // FA Dyn GEX profil minuty (#232) — starší engine kanál neposílá
    const onGexProfileFa = (data: ChannelData) => {
      if (!Array.isArray(data.values)) return
      part(minuteKey(data.ts_min)).gexProfileFa = {
        grid_start: Number(data.grid_start),
        grid_step: Number(data.grid_step),
        values: (data.values as unknown[]).map(Number),
      }
      scheduleFlush()
    }
    // FA modelované pole (#232) — jen poslední stav jako gexfield
    const onGexFieldFa = (data: ChannelData) => {
      const colCount = Number(data.col_count)
      if (!Array.isArray(data.values) || !Number.isFinite(colCount) || colCount <= 0) return
      part(minuteKey(data.ts_min)).gexFieldFa = {
        grid_start: Number(data.grid_start),
        grid_step: Number(data.grid_step),
        col_start: String(data.col_start),
        col_step_min: Number(data.col_step_min),
        col_count: colCount,
        values: (data.values as unknown[]).map(Number),
      }
      scheduleFlush()
    }
    // Modelované pole (ADR-0009 fáze 2) — jen poslední stav, starší se zahazuje
    const onGexField = (data: ChannelData) => {
      const colCount = Number(data.col_count)
      if (!Array.isArray(data.values) || !Number.isFinite(colCount) || colCount <= 0) return
      part(minuteKey(data.ts_min)).gexField = {
        grid_start: Number(data.grid_start),
        grid_step: Number(data.grid_step),
        col_start: String(data.col_start),
        col_step_min: Number(data.col_step_min),
        col_count: colCount,
        values: (data.values as unknown[]).map(Number),
      }
      scheduleFlush()
    }
    // Živý spot (#128): svíčky odvozené ze spotu — jen overlay, bez přepočtu gridu.
    // Minuty se drží i po uzavření, dokud pro ně nedorazí skutečný bar (#143).
    const onSpot = (data: ChannelData) => {
      const price = Number(data.price)
      if (!Number.isFinite(price)) return
      const minuteIso = floorMinuteIso(data.ts)
      setSpotBars((previous) => {
        const index = previous.findIndex((spot) => spot.minuteIso === minuteIso)
        if (index === -1) {
          const fresh: SpotBar = { minuteIso, open: price, high: price, low: price, close: price }
          return [...previous, fresh].slice(-SPOT_BARS_KEEP)
        }
        const existing = previous[index]
        // Tick beze změny OHLC nesmí přerenderovat graf (spot chodí 5×/s)
        if (existing.close === price && price <= existing.high && price >= existing.low) {
          return previous
        }
        const next = previous.slice()
        next[index] = {
          ...existing,
          high: Math.max(existing.high, price),
          low: Math.min(existing.low, price),
          close: price,
        }
        return next
      })
    }

    const snapshotCh = `snapshot.${symbol}.${expiry}`
    const priceCh = `price.${symbol}`
    const levelsCh = `levels.${symbol}.${expiry}`
    const levelsFaCh = `levelsfa.${symbol}.${expiry}`
    const flowCh = `flow.${symbol}`
    const spotCh = `spot.${symbol}`
    const gexProfileCh = `gexprofile.${symbol}.${expiry}`
    const gexFieldCh = `gexfield.${symbol}.${expiry}`
    const oiEstCh = `oiest.${symbol}.${expiry}`
    const gexProfileFaCh = `gexprofilefa.${symbol}.${expiry}`
    const gexFieldFaCh = `gexfieldfa.${symbol}.${expiry}`
    const ladderCh = `ladder.${symbol}.${expiry}`
    const printVolCh = `printvol.${symbol}.${expiry}`
    socket.subscribe(snapshotCh, onSnapshot)
    socket.subscribe(priceCh, onPrice)
    socket.subscribe(levelsCh, onLevels)
    socket.subscribe(levelsFaCh, onLevelsFa)
    socket.subscribe(flowCh, onFlow)
    socket.subscribe(spotCh, onSpot)
    socket.subscribe(gexProfileCh, onGexProfile)
    socket.subscribe(gexFieldCh, onGexField)
    socket.subscribe(oiEstCh, onOiEst)
    socket.subscribe(gexProfileFaCh, onGexProfileFa)
    socket.subscribe(gexFieldFaCh, onGexFieldFa)
    socket.subscribe(ladderCh, onLadder)
    socket.subscribe(printVolCh, onPrintVol)
    // Reconnect: dofetchni celý balík (mohli jsme zmeškat minuty)
    const offReconnect = socket.onReconnect(() => setReconcileTick((n) => n + 1))
    return () => {
      if (flushTimer !== null) clearTimeout(flushTimer)
      socket.unsubscribe(snapshotCh, onSnapshot)
      socket.unsubscribe(priceCh, onPrice)
      socket.unsubscribe(levelsCh, onLevels)
      socket.unsubscribe(levelsFaCh, onLevelsFa)
      socket.unsubscribe(flowCh, onFlow)
      socket.unsubscribe(spotCh, onSpot)
      socket.unsubscribe(gexProfileCh, onGexProfile)
      socket.unsubscribe(gexFieldCh, onGexField)
      socket.unsubscribe(oiEstCh, onOiEst)
      socket.unsubscribe(gexProfileFaCh, onGexProfileFa)
      socket.unsubscribe(gexFieldFaCh, onGexFieldFa)
      socket.unsubscribe(ladderCh, onLadder)
      socket.unsubscribe(printVolCh, onPrintVol)
      offReconnect()
    }
  }, [symbol, expiry, timeframe, socket])

  useEffect(() => {
    if (timeframe !== 'daily') return
    let cancelled = false
    fetchDays(symbol)
      .then(async (listing) => {
        const recent = listing.slice(-DAILY_MAX_DAYS)
        if (cancelled) return
        setDailyProgress({ done: 0, total: recent.length })
        // Dny SEKVENČNĚ, sloupec přibývá po každém dni (#1206): paralelní
        // stažení 14 × 20–40 MB balíků parsovalo stovky MB naráz, tab na
        // desítky sekund zamrzl a do konce ukazoval demo data. Mezi dny se
        // pouští event loop, aby prohlížeč stihl překreslit progres.
        const days: ReplayDay[] = []
        const missingDates: string[] = []
        for (const [index, entry] of recent.entries()) {
          try {
            // Jen poslední minuta + denní součty (#1206 fáze 2): stovky kB místo 20–40 MB
            const day = await fetchReplay(symbol, entry.expiry, entry.date, {
              resolution: 'daily',
            })
            if (day.grid.minutes > 0) {
              days.push(day)
            } else {
              // Den bez dat (#516): NEvynechat tiše — osa dostane šrafovaný sloupec
              missingDates.push(entry.date)
            }
          } catch {
            missingDates.push(entry.date)
          }
          if (cancelled) return
          setDailyProgress({ done: index + 1, total: recent.length })
          if (days.length > 0) {
            setDaily(buildDailyDay(days, missingDates))
            setDailySymbol(symbol)
          }
          await new Promise<void>((resolve) => setTimeout(resolve, 0))
          if (cancelled) return
        }
        setDailyProgress(null)
      })
      .catch(() => {
        // API neběží — zůstává demo dataset
        if (!cancelled) setDailyProgress(null)
      })
    return () => {
      cancelled = true
    }
  }, [symbol, timeframe])

  // Grid se skládá jen při změně dat (drahé). Statický den je identitou stabilní
  // napříč spot ticky — živé svíčky jdou zvlášť v `live` (#141).
  const baseReplay = useMemo(() => (inputs ? assembleReplayDay(inputs) : null), [inputs])
  const replayDay = useMemo(() => (baseReplay ? replayToDay(baseReplay) : null), [baseReplay])
  const live = useMemo(
    () => (baseReplay ? splitSpotBars(baseReplay, spotBars) : EMPTY_LIVE),
    [baseReplay, spotBars],
  )
  const staleData =
    timeframe === 'intraday' && inputs && refreshFailures.count >= STALE_FAILURES_THRESHOLD
      ? {
          failures: refreshFailures.count,
          lastMinuteIso: inputs.minutes.at(-1) ?? null,
          atMs: refreshFailures.atMs,
        }
      : null
  const waking =
    timeframe === 'intraday' && inputs && wokeAtMs !== null
      ? { lastMinuteIso: inputs.minutes.at(-1) ?? null }
      : null
  if (timeframe === 'daily') {
    return {
      day: daily ?? fallback,
      live: EMPTY_LIVE,
      staleData: null,
      waking: null,
      dailyProgress,
      availability: 'ready',
      dataSymbol: daily ? dailySymbol : null,
    }
  }
  const availability: DayAvailability = replayDay
    ? 'ready'
    : expiry
      ? missing
      : expiriesState === 'ready'
        ? 'empty'
        : expiriesState
  return {
    day: replayDay ?? (availability === 'empty' ? fallback : blank),
    live: replayDay ? live : EMPTY_LIVE,
    staleData,
    waking,
    dailyProgress: null,
    availability,
    dataSymbol: replayDay && inputs ? inputs.symbol : null,
  }
}
