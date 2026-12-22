/** Načtení denního replay balíku (SPEC kap. 6 /replay) a příprava dat v paměti.

Balík se stahuje při načtení; přetáčení dne je pak čisté krájení polí v paměti
(AC issue #27: žádný fetch per frame). Snapshot matice chodí jako base64
Arrow IPC stream — dekóduje ji apache-arrow.

Živý provoz (#127): místo přenačítání celého balíku každou minutu se z WS kanálů
připojuje JEN nová minuta — `decodeBundle` → `ReplayInputs`, `appendMinute` přidá
minutu, `assembleReplayDay` z inputs poskládá `ReplayDay`. `buildReplayDay` je
složení obou (drží zpětně kompatibilní API i testy).
*/
import { tableFromIPC } from 'apache-arrow'
import { API_BASE } from '../config'
import { perfEnd, perfStart } from '../perf/meter'
import type { PanelSeries } from '../components/BottomPanels'
import type { HeatmapGrid } from '../heatmap/grid'
import { buildModeGrid } from '../heatmap/modes'
import type { RawDay } from '../heatmap/modes'
import { maxPainAt } from '../heatmap/maxpain'
import {
  LEVEL_COLORS,
  OI_WALL_DASH,
  OI_WALL_WEAK,
  SECONDARY_WALL_DASH,
  WALL_DOM_WEAK,
  lastLevelValue,
} from '../heatmap/overlays'
import type { LevelLine, OverlayData, PriceBar } from '../heatmap/overlays'
import { envelopeEdgeSuffix } from '../instrument/envelope'
import type { ProfileRow } from '../profile/bars'

/** Profilové řádky per minuta počítané LÍNĚ (#142).

Zobrazuje se vždy jen jedna minuta, ale předpočítání celého dne alokovalo
`minuty × strikes` objektů při každém appendu — po `maxPain` a popiscích os to byl
největší zbylý náklad uzavření minuty (a držel desítky MB). Řádky se proto počítají
na vyžádání a cachují per minuta. */
export interface ProfileSource {
  readonly length: number
  /** Řádky dané minuty; mimo rozsah prázdné pole. */
  rowsAt(minuteIdx: number): ProfileRow[]
}

/** Obalí hotová data (Daily pohled, testy) do `ProfileSource`. */
export function profileSourceOf(rows: ProfileRow[][]): ProfileSource {
  return { length: rows.length, rowsAt: (minuteIdx) => rows[minuteIdx] ?? [] }
}

/** Dyn GEX profil minuty (ADR-0009, #203): NetGEX $/bod na cenové mřížce. */
export interface GexProfileRow {
  tsIso: string
  gridStart: number
  gridStep: number
  values: number[]
}

/** Modelované Dyn GEX pole (ADR-0009 fáze 2): budoucí sloupce s klesajícím τ.
Sloupec `k` odpovídá času colStart + k·colStepMin minut; drží se jen poslední stav. */
export interface GexFieldRow {
  tsIso: string
  gridStart: number
  gridStep: number
  colStartIso: string
  colStepMin: number
  colCount: number
  /** Sloupce za sebou: values[colIdx · gridLen + i], gridLen = values.length / colCount. */
  values: number[]
}

export interface ReplayDay {
  symbol: string
  expiry: string
  date: string
  minutes: string[] // ISO timestampy minut (osa X)
  grid: HeatmapGrid // celý den (výchozí OI mód, normalizace p99)
  /** Surová snapshot matice — přepínání módů/škál lokálně (SPEC 4.3). */
  raw: RawDay
  /** Surová matice s OI nahrazeným FA odhadem (#232, řada oiest). OI složky
  nesou OI_est, volume/vega zůstávají měřené. Minuty bez FA řad nese
  `oiGapMinutes` jako mezeru — i celý den bez FA (ADR-0057 bod 4, #1632);
  null jen u dne bez matice (Daily, prázdný den). */
  rawFa: RawDay | null
  overlays: OverlayData // celý den
  panels: PanelSeries // celý den
  /** Profilové řádky per minuta (líné — krájení bez přepočtu celého dne). */
  profileByMinute: ProfileSource
  /** `minuteIdx` minut, jejichž bar je zatím provizorní (ADR-0005). Živá svíčka
  ze spotu je pro ně přesnější, takže jim v grafu ustupuje až finální bar. */
  provisionalMinutes: number[]
  /** ISO minuty doplněné backfillem z dxFeed Candle (#617), vzestupně.
  Doplněná minuta má cenu a objem, ale žádný tok — v UI se musí odlišit. */
  reconstructedIso: string[]
  /** ISO minuty s barem z tisků tastytrade za výpadku barů IBKR (#1772), vzestupně.
  Bar je změřený živě, ale jiným zdrojem než IBKR — zdroj musí být vidět (ADR-0025). */
  tastyBarsIso: string[]
  /** Dyn GEX profil per minuta (ADR-0009); null = minuta profil nemá. */
  gexProfile: (GexProfileRow | null)[]
  /** Modelované pole budoucích sloupců (ADR-0009 fáze 2); null = bez pole. */
  gexField: GexFieldRow | null
  /** FA varianta Dyn GEX profilu (#232, řada gexprofilefa); null = bez FA řady. */
  gexProfileFa: (GexProfileRow | null)[] | null
  /** FA varianta modelovaného pole (#232, řada gexfieldfa). */
  gexFieldFa: GexFieldRow | null
  /** GEX žebřík per minuta (#244); null = minuta žebřík nemá. */
  ladder: (LadderMinuteRow | null)[]
  /** Denní součty z API `?resolution=daily` (#1206); undefined = plný balík,
  Daily si je sečte z minutových panelů. */
  dailyTotals?: DailyTotals
}

/** Součty dne z API pro Daily pohled (#1206) — stejné vzorce jako `ensureDerived`. */
export interface DailyTotals {
  tsIso: string
  vol: number
  optVolCall: number
  optVolPut: number
  deltaFlowCall: number
  deltaFlowPut: number
  evoOiCall: number
  evoOiPut: number
  cumDelta: number | null
  /** Minuty seance bez tisků (NULL, ADR-0057 bod 3); 0 = den bez mezer nebo starší API. */
  cumDeltaGapMinutes: number
  /** CVD podkladu z konce obchodování (#1633); null = den bez CVD. */
  futuresCvd: number | null
  bar: { open: number; high: number; low: number; close: number } | null
}

/** GEX žebřík minuty (#244): významné striky per strana s podílem na síle. */
export interface LadderMinuteRow {
  tsIso: string
  callStrikes: number[]
  callShares: number[]
  putStrikes: number[]
  putShares: number[]
}

/** Hodnota `source` u minut doplněných backfillem (#617) — musí sedět s enginem
(`storage/parquet_store.BAR_SOURCE_RECONSTRUCTED`). */
export const BAR_SOURCE_RECONSTRUCTED = 'tasty_candle'
/** Bar minuty z tisků tastytrade za výpadku barů IBKR (#1772) — musí sedět s enginem
(`storage/parquet_store.BAR_SOURCE_TASTY_TRADES`). */
export const BAR_SOURCE_TASTY_TRADES = 'tasty_trades'

const LEVEL_KEYS = ['flip', 'centroid', 'call_wall', 'put_wall', 'call_wall_2', 'put_wall_2', 'call_wall_dom', 'put_wall_dom', 'call_wall_2_dom', 'put_wall_2_dom', 'fa_flip', 'fa_call_wall', 'fa_put_wall', 'oi_call_wall', 'oi_put_wall', 'oi_call_share', 'oi_put_share', 'band_lo', 'band_hi'] as const // prettier-ignore

interface BarInput {
  tsIso: string
  open?: number
  high?: number
  low?: number
  close: number
  volume: number
  /** `false` = provizorní bar rozdělané minuty (ADR-0005); chybí-li, bere se jako finální. */
  final?: boolean
  /** Minuta doplněná backfillem z dxFeed Candle po pozdním startu (#617).
  Doplněná minuta NENÍ změřená — nese cenu a objem, ale žádný tok (CumΔ). */
  reconstructed?: boolean
  /** Bar z tisků tastytrade za výpadku barů IBKR (#1772): změřený, ale jiným zdrojem. */
  fromTasty?: boolean
}
interface LevelsInput {
  tsIso: string
  values: Record<string, number | null>
}
interface FlowInput {
  tsIso: string
  /** null = mezera trade větve (ADR-0057 bod 3): minutu nic neměřilo. */
  cum_delta: number | null
  /** CVD podkladu (#829); chybí/null = minuta bez dat (běh bez tasty větve). */
  futures_cvd?: number | null
  /** Zdroj znaménka (ADR-0057 bod 8): `aggressor` = tisky od burzy, jinak
  (midpoint, NULL u partic před #615) midpoint test s obráceným znaménkem (#1018). */
  source?: string | null
}

/** Zdroj znaménka CumΔ z tisků od burzy (ADR-0057) — musí sedět s enginem
(`compute/cumdelta.SOURCE_AGGRESSOR`). */
export const CUMDELTA_SOURCE_AGGRESSOR = 'aggressor'

interface OiPrevInput {
  strike: number
  right: string
  oi: number
}

/** Zaokrouhlí počet minut na kapacitu matic (#515): rezerva po 64 sloupcích,
vždy aspoň 1 volný sloupec, aby živý den nerealokoval hned první append. */
export function minuteCapacityFor(minutes: number): number {
  return Math.ceil((minutes + 1) / 64) * 64
}

/** Cache odvozených řad per minuta (#515): sloupce 0..upTo-1 jsou platné,
zbytek dopočítá `assembleReplayDay` jen pro nové/dotčené minuty. Master pole
žijí v cache — ven se vždy vrací kopie, aby starší snímky dne nedržely
odkaz na pole, které další append prodlouží. */
type MatrixKey =
  | 'callOi'
  | 'putOi'
  | 'callOiEst'
  | 'putOiEst'
  | 'callVolume'
  | 'putVolume'
  | 'callVolumeKnown'
  | 'putVolumeKnown'
  | 'callDelta'
  | 'putDelta'
  | 'callVega'
  | 'putVega'
  | 'callMid'
  | 'putMid'
  | 'staleAge'
  | 'callPrinted'
  | 'putPrinted'
  | 'callStructured'
  | 'putStructured'

interface DerivedSeriesCache {
  upTo: number
  maxPain: (number | null)[]
  /** null = strana minuty bez měřeného objemu (#1635). */
  optVolCall: (number | null)[]
  optVolPut: (number | null)[]
  deltaFlowCall: (number | null)[]
  deltaFlowPut: (number | null)[]
  evoOiCall: number[]
  evoOiPut: number[]
}

/** Rozložený vstup dne — matice per-strike + řádky barů/levels/flow. Roste přes append. */
export interface ReplayInputs {
  symbol: string
  expiry: string
  date: string
  minutes: string[]
  /** Stride matic (#515): index = strikeIdx * minuteCapacity + minuteIdx.
   *
   * Kapacitní rezerva (bloky po 64) dovoluje připojit živou minutu bez
   * realokace a překopírování celého dne. INVARIANT: buňky se sloupcem
   * ≥ minutes.length jsou nulové — redukce přes celé pole (Σ OI) se na to
   * spoléhají. */
  minuteCapacity: number
  /** Memoizace odvozených řad (#515) — mutuje se in-place v assemble;
   * append jen stáhne `upTo` na první dotčený sloupec. */
  derived?: DerivedSeriesCache
  /** Paralelně k `minutes`: měla minuta opční snapshot? (#459)
   *
   * Osa X je sjednocení minut ze snapshotů a barů, takže po výpadku sběru
   * existují sloupce, kde máme jen cenu. Matice tam nesou nuly a ty NEJSOU
   * měření — kdo z nich počítá přírůstky nebo profil, musí je přeskočit. */
  snapshotMinutes: boolean[]
  /** Paralelně k `minutes`: minuta má snapshot, ale ŽÁDNÝ řádek nenese objem
   * (#1067). Tak vypadá řetěz z tastytrade fallbacku (#614) — dxFeed denní
   * objem v sémantice IBKR nedodává. Matice `callVolume`/`putVolume` tam nesou
   * nuly a ty NEJSOU měření: profil je nesmí popsat jako objem 0. */
  volumeMissing: boolean[]
  strikes: number[]
  callOi: Float32Array
  putOi: Float32Array
  /** FA odhad OI (#232): kopie měřených matic s buňkami přepsanými řadou
   * oiest. Drží se VŽDY (i bez odhadu — pak jsou identické), aby append
   * nemusel větvit tvar; které minuty odhad opravdu mají, říká `faMinutes`. */
  callOiEst: Float32Array
  putOiEst: Float32Array
  /** ISO minuty s FA řadami (oiest, levelsfa, gexprofilefa). Engine je píše
   * každou minutu, kdy FA běží — i bez rozdílu proti měření (levelsfa,
   * gexprofilefa), takže chybějící minuta je mezera FA (mezera tisků, FA
   * vypnutá do kalibrace, řetěz po settle), ne „odhad = měření“ (ADR-0057
   * bod 4, #1632). */
  faMinutes: Set<string>
  callVolume: Float32Array
  putVolume: Float32Array
  /** 1 = buňka nese měřený objem, 0 = řádek chybí nebo má volume NULL (#1602).
   * Nula v `callVolume`/`putVolume` tam není měření — přírůstkové panely ji
   * nesmí vzít za referenci, jinak by první minuta s objemem nesla celý
   * denní kumulativ. */
  callVolumeKnown: Float32Array
  putVolumeKnown: Float32Array
  callDelta: Float32Array
  putDelta: Float32Array
  callVega: Float32Array
  putVega: Float32Array
  /** Midpoint (bid+ask)/2 per buňka (#469); 0 = kotace chybí. */
  callMid: Float32Array
  putMid: Float32Array
  staleAge: Float32Array
  /** Podíl objemu mimo tisk (#1007): kumulativní tisky TimeAndSale a zbytek
   * bez tisku (spready, bloky) per buňka od začátku dne. NaN = od některé
   * minuty neznámé (trade větev neběžela) — nula by tvrdila 100 % strukturu. */
  callPrinted: Float32Array
  putPrinted: Float32Array
  callStructured: Float32Array
  putStructured: Float32Array
  hasPrintVol: boolean
  bars: BarInput[]
  levels: LevelsInput[]
  flow: FlowInput[]
  oiPrev: OiPrevInput[]
  /** Denní OI dneška vč. striků mimo snapshoty (#849) — široký archiv z tasty
  (#828). Nese JEN OI: kotace, greeks ani volume pro tyhle striky neexistují. */
  oiToday: OiPrevInput[]
  gexProfile: GexProfileRow[]
  /** Modelované pole (ADR-0009 fáze 2) — jen poslední stav, starší se zahazuje. */
  gexField: GexFieldRow | null
  /** FA varianta Dyn GEX profilů/pole (#232) — prázdné = engine FA nepočítá. */
  gexProfileFa: GexProfileRow[]
  gexFieldFa: GexFieldRow | null
  /** GEX žebřík per minuta (#244). */
  ladder: LadderMinuteRow[]
  /** Denní součty z `?resolution=daily` (#1206); undefined u plného balíku. */
  dailyTotals?: DailyTotals
  /** Klíče `minuta|strike|strana`, pro které OI není k dispozici (#465).
   *
   * Množina místo pole: profil se na ni ptá per řádek při každém překreslení,
   * takže lineární hledání by bylo O(strikes × chybějících) na minutu. */
  oiMissing: Set<string>
  /** Klíče `minuta|strike|strana` s OI doplněným z tasty Summary (#664) —
   * hodnota je měřená, jen z druhého feedu; množina drží původ čísla. */
  oiFilled: Set<string>
  /** Minuty, kde nadpoloviční část řetězu běží bez OI (#664): flip a spol.
   * tam stojí na řídké páteři (typicky 0DTE ráno do publikace CME) a kreslí
   * se ztlumeně. `null` = minuta bez snapshotů (nelze posoudit). */
  oiLowMinutes: (boolean | null)[]
  /** ISO minuty s příznakem catch_up (#518, ADR-0024): první sweep po startu
   * enginu uprostřed dne. Kumulativy v nich dohánějí celou dobu výpadku, takže
   * přírůstkové odvozeniny je čtou jako první měřenou minutu dne, ne jako
   * minutový obchod. */
  catchUpMinutes: Set<string>
}

/** Klíč do `ReplayInputs.oiMissing` — sjednocený tvar pro decode i append. */
export function oiMissingKey(tsIso: string, strike: number, right: string): string {
  return `${tsIso}|${strike}|${right}`
}

/** Práh podílu kontraktů bez OI, nad kterým je minuta „řídká" (#664).
 *
 * 12. 8. běžel 0DTE flip celý den na 4 kontraktech ze 160 a od reference se
 * lišil o ~50 b — nadpoloviční díra znamená, že flip není rovnocenná úroveň. */
export const OI_LOW_THRESHOLD = 0.5

/** Jedna živá minuta z WS kanálů (#127) — snapshot řez + volitelně bar/levels/flow. */
export interface LiveMinuteRow {
  strike: number
  right: 'C' | 'P'
  oi: number
  /** Kumulativní denní objem; null = kotace bez objemu (řetěz z tasty fallbacku, #1067). */
  volume: number | null
  delta: number
  /** Vega pro VEX módy (#201) — starší engine pole neposílá. */
  vega?: number
  stale_age?: number
  /** Midpoint (bid+ask)/2 pro P/C v prémiích (#469); null/chybí = bez kotace. */
  mid?: number | null
}
export interface LiveMinute {
  tsIso: string
  rows: LiveMinuteRow[]
  /** Catch-up minuta (#518): první sweep po startu enginu uprostřed dne. */
  catchUp?: boolean
  bar?: {
    open?: number
    high?: number
    low?: number
    close: number
    volume?: number
    /** `false` = provizorní bar rozdělané minuty (ADR-0005). */
    final?: boolean
  }
  levels?: Record<string, number | null>
  flow?: { cum_delta: number | null; futures_cvd?: number | null; source?: string | null }
  /** Dyn GEX profil minuty z WS kanálu gexprofile.* (ADR-0009). */
  gexProfile?: { grid_start: number; grid_step: number; values: number[] }
  /** OI odhady minuty z WS kanálu oiest.* (#232) — jen strany lišící se od měření. */
  oiEst?: Array<{ strike: number; right: 'C' | 'P'; oi_est: number }>
  /** Rozklad přírůstku objemu minuty z WS kanálu printvol.* (#1007). */
  printVol?: Array<{
    strike: number
    right: 'C' | 'P'
    volume_delta: number
    printed: number | null
    structured: number | null
  }>
  /** FA Dyn GEX profil minuty z WS kanálu gexprofilefa.* (#232). */
  gexProfileFa?: { grid_start: number; grid_step: number; values: number[] }
  /** GEX žebřík minuty z WS kanálu ladder.* (#244). */
  ladder?: {
    call_strikes: number[]
    call_shares: number[]
    put_strikes: number[]
    put_shares: number[]
  }
  /** Modelované pole z WS kanálu gexfield.* (ADR-0009 fáze 2). */
  gexField?: {
    grid_start: number
    grid_step: number
    col_start: string
    col_step_min: number
    col_count: number
    values: number[]
  }
  /** FA modelované pole z WS kanálu gexfieldfa.* (#232). */
  gexFieldFa?: {
    grid_start: number
    grid_step: number
    col_start: string
    col_step_min: number
    col_count: number
    values: number[]
  }
}

export interface ReplayBundle {
  symbol: string
  expiry: string
  date: string
  snapshots_arrow_base64: string
  levels: Array<Record<string, unknown>>
  /** Sekundární zdi (ADR-0008, #92) — starší API pole neposílá. */
  levels2?: Array<Record<string, unknown>>
  /** Dominance zdí (ADR-0010, #223) — starší API pole neposílá. */
  walldom?: Array<Record<string, unknown>>
  /** Obálka striků levels (#1940) — starší API pole neposílá, dny před ní ji nemají. */
  levelsband?: Array<Record<string, unknown>>
  oiwalls?: Array<Record<string, unknown>>
  /** Flow-adjusted levels (ADR-0011, #222) — starší API pole neposílá. */
  levelsfa?: Array<Record<string, unknown>>
  /** GEX žebřík (#244) — starší API pole neposílá. */
  ladder?: Array<Record<string, unknown>>
  /** Striky bez OI (#465) — v běžný den prázdné, starší API klíč neposílá. */
  oimissing?: Array<Record<string, unknown>>
  /** Striky s OI z tasty Summary (#664) — bez fillu prázdné, starší API klíč neposílá. */
  oifilled?: Array<Record<string, unknown>>
  /** Catch-up minuty (#518, ADR-0024) — v běžný den prázdné, starší API klíč neposílá. */
  catchup?: Array<Record<string, unknown>>
  /** Dyn GEX profily (ADR-0009, #203) — starší API pole neposílá. */
  gexprofile?: Array<Record<string, unknown>>
  /** Modelované pole (ADR-0009 fáze 2) — starší API klíč neposílá. */
  gexfield?: Array<Record<string, unknown>>
  /** OI odhad z toku (#232) — jen strany lišící se od měřeného OI. */
  oiest?: Array<Record<string, unknown>>
  /** FA varianta Dyn GEX profilů/pole (#232) — starší API klíče neposílá. */
  gexprofilefa?: Array<Record<string, unknown>>
  gexfieldfa?: Array<Record<string, unknown>>
  flow: Array<Record<string, unknown>>
  bars: Array<Record<string, unknown>>
  /** Podíl objemu mimo tisk (#1007) — starší API klíč neposílá. */
  printvol?: Array<Record<string, unknown>>
  /** OI téže expirace z předchozího archivovaného dne (ΔOI vs. včera). */
  oi_prev?: Array<{ strike: number; right: string; oi: number }>
  oi_today?: Array<{ strike: number; right: string; oi: number }>
  /** Denní součty (#1206) — jen u `?resolution=daily`. */
  daily?: {
    ts_min: string
    vol: number
    opt_vol_call: number
    opt_vol_put: number
    delta_flow_call: number
    delta_flow_put: number
    evo_oi_call: number
    evo_oi_put: number
    cum_delta: number | null
    cum_delta_gap_minutes?: number
    futures_cvd?: number | null
    bar: { open: number; high: number; low: number; close: number } | null
  }
}

/** Rozlišení balíku: `daily` = jen poslední minuta + denní součty (#1206). */
export type ReplayResolution = 'full' | 'daily'

export interface DayListing {
  date: string
  expiry: string
}

/** Seznam uložených dnů instrumentu (pro Daily pohled) — s expirací per den. */
export async function fetchDays(symbol: string): Promise<DayListing[]> {
  const response = await fetch(`${API_BASE}/instruments/${symbol}/days`)
  if (!response.ok) {
    throw new Error(`Seznam dnů ${symbol} selhal: HTTP ${response.status}`)
  }
  const payload = (await response.json()) as { days: DayListing[] }
  return payload.days
}

/** Verze obsahu Daily balíku `?resolution=daily` v jeho URL (#1602) — totéž
 * číslo jako `DAILY_BUNDLE_VERSION` v API (`api/src/gexlens_api/main.py`,
 * shodu hlídá pytest).
 *
 * Uzavřený den jde s `Cache-Control: immutable` na rok a prohlížeč ho drží
 * podle URL — po změně obsahu (součty `daily_totals`, `cum_delta`, řady) by
 * Daily dál ukazoval staré hodnoty. Zvedni při každé takové změně; API odpoví
 * `immutable` jen na svou verzi. 2 = přírůstky proti průběžnému maximu,
 * 3 = `daily.futures_cvd` z konce obchodování (#1633). */
export const DAILY_BUNDLE_VERSION = 3

async function fetchBundle(
  symbol: string,
  expiry: string,
  date: string,
  resolution: ReplayResolution = 'full',
): Promise<ReplayBundle> {
  const query = resolution === 'daily' ? `?resolution=daily&v=${DAILY_BUNDLE_VERSION}` : ''
  const response = await fetch(`${API_BASE}/replay/${symbol}/${expiry}/${date}${query}`)
  if (!response.ok) {
    throw new Error(`Replay ${symbol}/${expiry}/${date} selhal: HTTP ${response.status}`)
  }
  return (await response.json()) as ReplayBundle
}

export async function fetchReplay(
  symbol: string,
  expiry: string,
  date: string,
  options: { resolution?: ReplayResolution } = {},
): Promise<ReplayDay> {
  return assembleReplayDay(
    decodeBundle(await fetchBundle(symbol, expiry, date, options.resolution ?? 'full')),
  )
}

/** Rozložený vstup dne z /replay (pro živý append). */
export async function fetchReplayInputs(
  symbol: string,
  expiry: string,
  date: string,
): Promise<ReplayInputs> {
  // Fáze načtení dne pro měřič výkonu (#1409): fetch → dekódování
  const fetchStart = perfStart()
  const bundle = await fetchBundle(symbol, expiry, date)
  perfEnd('dayFetch', fetchStart)
  const decodeStart = perfStart()
  const inputs = decodeBundle(bundle)
  perfEnd('dayDecode', decodeStart)
  return inputs
}

/** Kanonický klíč minuty: Arrow vrací timestamp jako epoch (ms), JSON jako ISO string. */
export function canonicalTs(value: unknown): string {
  if (typeof value === 'number' || typeof value === 'bigint') {
    return new Date(Number(value)).toISOString()
  }
  if (value instanceof Date) return value.toISOString()
  const text = String(value)
  const asNumber = Number(text)
  if (Number.isFinite(asNumber) && !text.includes('-')) {
    return new Date(asNumber).toISOString()
  }
  const parsed = new Date(text)
  return Number.isNaN(parsed.getTime()) ? text : parsed.toISOString()
}

function base64ToBytes(base64: string): Uint8Array {
  const binary = atob(base64)
  const bytes = new Uint8Array(binary.length)
  for (let index = 0; index < binary.length; index += 1) {
    bytes[index] = binary.charCodeAt(index)
  }
  return bytes
}

function numOrNull(value: unknown): number | null {
  return typeof value === 'number' && Number.isFinite(value) ? value : null
}

/** Řádky profilové řady z bundle → GexProfileRow[] (gexprofile i gexprofilefa). */
function decodeProfileRows(rows: Array<Record<string, unknown>> | undefined): GexProfileRow[] {
  return (rows ?? [])
    .map((row) => ({
      tsIso: canonicalTs(row.ts_min),
      gridStart: Number(row.grid_start),
      gridStep: Number(row.grid_step),
      values: Array.isArray(row.values) ? (row.values as number[]).map(Number) : [],
    }))
    .filter((row) => row.values.length > 0 && Number.isFinite(row.gridStart))
}

/** Poslední řádek řady pole → GexFieldRow (gexfield i gexfieldfa, #232). */
function decodeFieldRows(rows: Array<Record<string, unknown>> | undefined): GexFieldRow | null {
  const fieldRaw = (rows ?? []).at(-1)
  const fieldValues =
    fieldRaw && Array.isArray(fieldRaw.values) ? (fieldRaw.values as number[]).map(Number) : []
  const fieldColCount = fieldRaw ? Number(fieldRaw.col_count) : 0
  return fieldRaw && fieldColCount > 0 && fieldValues.length % fieldColCount === 0 && fieldValues.length > 0 // prettier-ignore
    ? {
        tsIso: canonicalTs(fieldRaw.ts_min),
        gridStart: Number(fieldRaw.grid_start),
        gridStep: Number(fieldRaw.grid_step),
        colStartIso: canonicalTs(fieldRaw.col_start),
        colStepMin: Number(fieldRaw.col_step_min),
        colCount: fieldColCount,
        values: fieldValues,
      }
    : null
}

/** Klíč aktuální wall-clock minuty (UTC) — detekce rozdělané minuty v bundle (#158). */
function currentMinuteIso(now: Date): string {
  const minute = new Date(now)
  minute.setUTCSeconds(0, 0)
  return minute.toISOString()
}

/** Dekóduje /replay balík na rozložený vstup (Arrow matice + řádky barů/levels/flow).

`now` je injektovatelný kvůli testům; default = skutečný čas. */
export function decodeBundle(bundle: ReplayBundle, now: Date = new Date()): ReplayInputs {
  const table = tableFromIPC(base64ToBytes(bundle.snapshots_arrow_base64))
  const tsColumn = table.getChild('ts_min')
  const strikeColumn = table.getChild('strike')
  const rightColumn = table.getChild('right')
  const volumeColumn = table.getChild('volume')
  const oiColumn = table.getChild('oi')
  const deltaColumn = table.getChild('delta')
  const staleColumn = table.getChild('stale_age')
  const vegaColumn = table.getChild('vega') // VEX módy (#201)
  const bidColumn = table.getChild('bid') // P/C v prémiích (#469)
  const askColumn = table.getChild('ask')
  if (!tsColumn || !strikeColumn || !rightColumn) {
    throw new Error('Replay balík: snapshot tabulka nemá očekávané sloupce')
  }

  // Osa X = sjednocení minut ze snapshotů a barů (#459). Backfill barů po
  // výpadku (#225) doplní cenu i pro minuty, kdy opční sweep neběžel; kdyby se
  // osa stavěla jen ze snapshotů, ty bary by se zahodily a graf by 46minutovou
  // díru vykreslil jako spojitý průběh. Řadí se podle času, ne podle pořadí
  // řádků — backfillovaná minuta patří doprostřed, ne na konec.
  const snapshotTs = new Set<string>()
  const strikeSet = new Set<number>()
  // Kontraktů (řádků) per minuta — jmenovatel podílu chybějícího OI (#664);
  // sjednocení striků přes den by ranní užší pásmo podhodnotilo
  const rowsByTs = new Map<string, number>()
  const rowCount = table.numRows
  for (let row = 0; row < rowCount; row += 1) {
    const ts = canonicalTs(tsColumn.get(row))
    snapshotTs.add(ts)
    rowsByTs.set(ts, (rowsByTs.get(ts) ?? 0) + 1)
    strikeSet.add(Number(strikeColumn.get(row)))
  }
  const barTs = bundle.bars.map((bar) => canonicalTs(bar.ts_min))
  const minuteKeys = [...new Set([...snapshotTs, ...barTs])].sort()
  const minuteIndex = new Map(minuteKeys.map((ts, index) => [ts, index]))
  const snapshotMinutes = minuteKeys.map((ts) => snapshotTs.has(ts))
  const strikes = [...strikeSet].sort((a, b) => a - b)
  const strikeIndex = new Map(strikes.map((strike, index) => [strike, index]))
  const minutes = minuteKeys.length
  // Kapacitní rezerva (#515): živé appendy zapisují nové sloupce in-place
  const capacity = minuteCapacityFor(minutes)
  const size = capacity * strikes.length

  const callOi = new Float32Array(size)
  const putOi = new Float32Array(size)
  const callVolume = new Float32Array(size)
  const putVolume = new Float32Array(size)
  const callVolumeKnown = new Float32Array(size)
  const putVolumeKnown = new Float32Array(size)
  const callDelta = new Float32Array(size)
  const putDelta = new Float32Array(size)
  const callVega = new Float32Array(size)
  const putVega = new Float32Array(size)
  const callMid = new Float32Array(size)
  const putMid = new Float32Array(size)
  const staleAge = new Float32Array(size)
  const callPrinted = new Float32Array(size)
  const putPrinted = new Float32Array(size)
  const callStructured = new Float32Array(size)
  const putStructured = new Float32Array(size)
  // Minuty, kde alespoň jeden řádek objem nese (#1067) — doplněk = fallback
  const volumeSeen = new Array<boolean>(minutes).fill(false)

  for (let row = 0; row < rowCount; row += 1) {
    const minuteIdx = minuteIndex.get(canonicalTs(tsColumn.get(row)))!
    const strikeIdx = strikeIndex.get(Number(strikeColumn.get(row)))!
    const index = strikeIdx * capacity + minuteIdx
    const right = String(rightColumn.get(row)) as 'C' | 'P'
    const oi = Number(oiColumn?.get(row) ?? 0) || 0
    const rawVolume = volumeColumn?.get(row)
    const volumeKnown =
      rawVolume !== null && rawVolume !== undefined && Number.isFinite(Number(rawVolume))
    if (volumeKnown) volumeSeen[minuteIdx] = true
    const volume = Number(rawVolume ?? 0) || 0
    const delta = Number(deltaColumn?.get(row) ?? 0) || 0
    const vega = Number(vegaColumn?.get(row) ?? 0) || 0
    const bid = Number(bidColumn?.get(row) ?? 0) || 0
    const ask = Number(askColumn?.get(row) ?? 0) || 0
    const mid = bid > 0 && ask > 0 ? (bid + ask) / 2 : 0
    if (right === 'C') {
      callOi[index] = oi
      callVolume[index] = volume
      callVolumeKnown[index] = volumeKnown ? 1 : 0
      callDelta[index] = delta
      callVega[index] = vega
      callMid[index] = mid
    } else {
      putOi[index] = oi
      putVolume[index] = volume
      putVolumeKnown[index] = volumeKnown ? 1 : 0
      putDelta[index] = delta
      putVega[index] = vega
      putMid[index] = mid
    }
    staleAge[index] = Math.max(staleAge[index], Number(staleColumn?.get(row) ?? 0) || 0)
  }

  // Parquet finalitu nenese (ADR-0005), ale bar AKTUÁLNÍ wall-clock minuty je
  // s jistotou provizorní (engine ho upsertuje v :54 rozdělané minuty). Bez
  // označení by po refreshi uprostřed minuty svíčka zmrzla až do dalšího cyklu,
  // přestože spot ticky tečou hned — provizorní minutě spot svíčka přebírá (#158).
  const liveMinuteIso = currentMinuteIso(now)
  const bars: BarInput[] = bundle.bars.map((bar) => {
    const open = Number(bar.open)
    const high = Number(bar.high)
    const low = Number(bar.low)
    const tsIso = canonicalTs(bar.ts_min)
    return {
      tsIso,
      close: Number(bar.close),
      volume: Number(bar.volume) || 0,
      open: Number.isFinite(open) ? open : undefined,
      high: Number.isFinite(high) ? high : undefined,
      low: Number.isFinite(low) ? low : undefined,
      final: tsIso !== liveMinuteIso,
      reconstructed: bar.source === BAR_SOURCE_RECONSTRUCTED,
      fromTasty: bar.source === BAR_SOURCE_TASTY_TRADES,
    }
  })
  // Levels + sekundární zdi (vlastní řada levels2, ADR-0008) sloučené per minuta
  const levelsByTs = new Map<string, LevelsInput>()
  for (const row of bundle.levels) {
    const tsIso = canonicalTs(row.ts_min)
    levelsByTs.set(tsIso, {
      tsIso,
      values: Object.fromEntries(LEVEL_KEYS.map((key) => [key, numOrNull(row[key])])),
    })
  }
  for (const row of bundle.levels2 ?? []) {
    const tsIso = canonicalTs(row.ts_min)
    const entry = levelsByTs.get(tsIso) ?? {
      tsIso,
      values: Object.fromEntries(LEVEL_KEYS.map((key) => [key, null])),
    }
    entry.values.call_wall_2 = numOrNull(row.call_wall_2)
    entry.values.put_wall_2 = numOrNull(row.put_wall_2)
    levelsByTs.set(tsIso, entry)
  }
  // OI zdi (#851) — vlastní řada, merge per minuta jako levels2. Jiná
  // veličina než gamma zdi: maximum otevřeného zájmu, ne maximum NetGEX.
  for (const row of bundle.oiwalls ?? []) {
    const tsIso = canonicalTs(row.ts_min)
    const entry = levelsByTs.get(tsIso) ?? {
      tsIso,
      values: Object.fromEntries(LEVEL_KEYS.map((key) => [key, null])),
    }
    entry.values.oi_call_wall = numOrNull(row.oi_call_wall)
    entry.values.oi_put_wall = numOrNull(row.oi_put_wall)
    entry.values.oi_call_share = numOrNull(row.oi_call_share)
    entry.values.oi_put_share = numOrNull(row.oi_put_share)
    levelsByTs.set(tsIso, entry)
  }

  // Dominance zdí (ADR-0010, #223) — vlastní řada, merge per minuta jako levels2
  for (const row of bundle.walldom ?? []) {
    const tsIso = canonicalTs(row.ts_min)
    const entry = levelsByTs.get(tsIso) ?? {
      tsIso,
      values: Object.fromEntries(LEVEL_KEYS.map((key) => [key, null])),
    }
    entry.values.call_wall_dom = numOrNull(row.call_wall_dom)
    entry.values.put_wall_dom = numOrNull(row.put_wall_dom)
    entry.values.call_wall_2_dom = numOrNull(row.call_wall_2_dom)
    entry.values.put_wall_2_dom = numOrNull(row.put_wall_2_dom)
    levelsByTs.set(tsIso, entry)
  }
  // Obálka striků (#1940) — vlastní řada, merge per minuta jako levels2
  for (const row of bundle.levelsband ?? []) {
    const tsIso = canonicalTs(row.ts_min)
    const entry = levelsByTs.get(tsIso) ?? {
      tsIso,
      values: Object.fromEntries(LEVEL_KEYS.map((key) => [key, null])),
    }
    entry.values.band_lo = numOrNull(row.band_lo)
    entry.values.band_hi = numOrNull(row.band_hi)
    levelsByTs.set(tsIso, entry)
  }
  // Flow-adjusted levels (ADR-0011, #222) — vlastní řada, klíče s prefixem fa_
  for (const row of bundle.levelsfa ?? []) {
    const tsIso = canonicalTs(row.ts_min)
    const entry = levelsByTs.get(tsIso) ?? {
      tsIso,
      values: Object.fromEntries(LEVEL_KEYS.map((key) => [key, null])),
    }
    entry.values.fa_flip = numOrNull(row.flip)
    entry.values.fa_call_wall = numOrNull(row.call_wall)
    entry.values.fa_put_wall = numOrNull(row.put_wall)
    levelsByTs.set(tsIso, entry)
  }
  const levels = [...levelsByTs.values()]
  const flow: FlowInput[] = bundle.flow.map((row) => ({
    tsIso: canonicalTs(row.ts_min),
    cum_delta: numOrNull(row.cum_delta),
    futures_cvd: numOrNull(row.futures_cvd),
    source: row.source == null ? null : String(row.source),
  }))

  // Dyn GEX profily (ADR-0009) — starší API klíč neposílá; FA varianta (#232)
  const gexProfile = decodeProfileRows(bundle.gexprofile)
  const gexProfileFa = decodeProfileRows(bundle.gexprofilefa)

  // GEX žebřík (#244) — starší API klíč neposílá
  const ladderRows: LadderMinuteRow[] = (bundle.ladder ?? []).map((row) => ({
    tsIso: canonicalTs(row.ts_min),
    callStrikes: Array.isArray(row.call_strikes) ? (row.call_strikes as number[]).map(Number) : [],
    callShares: Array.isArray(row.call_shares) ? (row.call_shares as number[]).map(Number) : [],
    putStrikes: Array.isArray(row.put_strikes) ? (row.put_strikes as number[]).map(Number) : [],
    putShares: Array.isArray(row.put_shares) ? (row.put_shares as number[]).map(Number) : [],
  }))

  // Striky bez OI (#465) — v běžný den řada neexistuje a množina zůstane prázdná
  const oiMissing = new Set<string>(
    (bundle.oimissing ?? []).map((row) =>
      oiMissingKey(canonicalTs(row.ts_min), Number(row.strike), String(row.right)),
    ),
  )
  // Striky s OI z tasty Summary (#664) — v oiMissing nejsou (hodnota je měřená)
  const oiFilled = new Set<string>(
    (bundle.oifilled ?? []).map((row) =>
      oiMissingKey(canonicalTs(row.ts_min), Number(row.strike), String(row.right)),
    ),
  )
  // Minuty s řídkou OI páteří (#664): podíl kontraktů bez OI nad prahem.
  // Tasty fill díry zmenšuje sám od sebe — doplněné řádky v oimissing nejsou.
  const missingByTs = new Map<string, number>()
  for (const row of bundle.oimissing ?? []) {
    const ts = canonicalTs(row.ts_min)
    missingByTs.set(ts, (missingByTs.get(ts) ?? 0) + 1)
  }
  const oiLowMinutes: (boolean | null)[] = minuteKeys.map((ts) => {
    const total = rowsByTs.get(ts) ?? 0
    if (total === 0) return null
    return (missingByTs.get(ts) ?? 0) / total > OI_LOW_THRESHOLD
  })

  // Catch-up minuty (#518) — v běžný den řada neexistuje a množina zůstane prázdná
  const catchUpMinutes = new Set<string>(
    (bundle.catchup ?? []).map((row) => canonicalTs(row.ts_min)),
  )

  // Modelované pole (ADR-0009 fáze 2) — partice drží jen poslední stav
  const gexField = decodeFieldRows(bundle.gexfield)
  const gexFieldFa = decodeFieldRows(bundle.gexfieldfa)

  // FA odhad OI (#232): kopie měřených matic s buňkami přepsanými řadou oiest.
  // Měřené matice zůstávají NEDOTČENÉ — měřený režim musí být bit-identický
  // s chováním bez FA vrstvy.
  const callOiEst = callOi.slice()
  const putOiEst = putOi.slice()
  // Podíl objemu mimo tisk (#1007): přírůstky per minuta → kumulativ per
  // buňka. Minuta bez rozkladu (NULL) otráví kumulativ NaN od ní dál —
  // od té chvíle nejde říct, kolik z objemu vytisklo trade.
  const printvolRows = bundle.printvol ?? []
  accumulatePrintVol(
    printvolRows.map((row) => ({
      minuteIdx: minuteIndex.get(canonicalTs(row.ts_min)),
      strikeIdx: strikeIndex.get(Number(row.strike)),
      right: String(row.right) === 'C' ? ('C' as const) : ('P' as const),
      printed: row.printed == null ? null : Number(row.printed),
      structured: row.structured == null ? null : Number(row.structured),
    })),
    { callPrinted, putPrinted, callStructured, putStructured },
    strikes.length,
    capacity,
    minuteKeys.length,
  )
  // Minuty s FA řadami (#1632): levelsfa a gexprofilefa mají jeden řádek na
  // minutu, oiest statisíce — jeho minuty se berou ve smyčce přepisu odhadu
  const faMinutes = new Set<string>(
    [...(bundle.levelsfa ?? []), ...(bundle.gexprofilefa ?? [])].map((row) =>
      canonicalTs(row.ts_min),
    ),
  )
  const oiestRows = bundle.oiest ?? []
  for (const row of oiestRows) {
    const minuteIdx = minuteIndex.get(canonicalTs(row.ts_min))
    const strikeIdx = strikeIndex.get(Number(row.strike))
    const est = Number(row.oi_est)
    if (minuteIdx === undefined || strikeIdx === undefined || !Number.isFinite(est)) continue
    faMinutes.add(minuteKeys[minuteIdx])
    const index = strikeIdx * capacity + minuteIdx
    if (String(row.right) === 'C') callOiEst[index] = est
    else putOiEst[index] = est
  }

  return {
    symbol: bundle.symbol,
    expiry: bundle.expiry,
    date: bundle.date,
    minutes: minuteKeys,
    minuteCapacity: capacity,
    snapshotMinutes,
    volumeMissing: snapshotMinutes.map((has, index) => has && !volumeSeen[index]),
    strikes,
    callOi,
    putOi,
    callOiEst,
    putOiEst,
    faMinutes,
    callPrinted,
    putPrinted,
    callStructured,
    putStructured,
    hasPrintVol: printvolRows.length > 0,
    callVolume,
    putVolume,
    callVolumeKnown,
    putVolumeKnown,
    callDelta,
    putDelta,
    callVega,
    putVega,
    callMid,
    putMid,
    staleAge,
    bars,
    levels,
    flow,
    oiToday: (bundle.oi_today ?? []).map((row) => ({
      strike: Number(row.strike),
      right: String(row.right),
      oi: Number(row.oi) || 0,
    })),
    oiPrev: (bundle.oi_prev ?? []).map((row) => ({
      strike: Number(row.strike),
      right: String(row.right),
      oi: Number(row.oi) || 0,
    })),
    gexProfile,
    gexField,
    gexProfileFa,
    gexFieldFa,
    ladder: ladderRows,
    dailyTotals: bundle.daily
      ? {
          tsIso: canonicalTs(bundle.daily.ts_min),
          vol: Number(bundle.daily.vol) || 0,
          optVolCall: Number(bundle.daily.opt_vol_call) || 0,
          optVolPut: Number(bundle.daily.opt_vol_put) || 0,
          deltaFlowCall: Number(bundle.daily.delta_flow_call) || 0,
          deltaFlowPut: Number(bundle.daily.delta_flow_put) || 0,
          evoOiCall: Number(bundle.daily.evo_oi_call) || 0,
          evoOiPut: Number(bundle.daily.evo_oi_put) || 0,
          cumDelta: numOrNull(bundle.daily.cum_delta),
          cumDeltaGapMinutes: Number(bundle.daily.cum_delta_gap_minutes) || 0,
          futuresCvd: numOrNull(bundle.daily.futures_cvd),
          bar: bundle.daily.bar
            ? {
                open: Number(bundle.daily.bar.open),
                high: Number(bundle.daily.bar.high),
                low: Number(bundle.daily.bar.low),
                close: Number(bundle.daily.bar.close),
              }
            : null,
        }
      : undefined,
    oiMissing,
    oiFilled,
    oiLowMinutes,
    catchUpMinutes,
  }
}

function upsertRow<T extends { tsIso: string }>(rows: T[], row: T): T[] {
  const idx = rows.findIndex((existing) => existing.tsIso === row.tsIso)
  if (idx === -1) return [...rows, row]
  const copy = rows.slice()
  copy[idx] = row
  return copy
}

/** Připojí (nebo přepíše poslední) minutu do rozloženého vstupu — realokuje matice. */
export function appendMinute(inputs: ReplayInputs, minute: LiveMinute): ReplayInputs {
  const tsIso = canonicalTs(minute.tsIso)
  const existingIdx = inputs.minutes.indexOf(tsIso)
  const isAppend = existingIdx === -1
  const oldMinutes = inputs.minutes.length
  // Nová minuta patří tam, kam ji řadí čas — po #459 může osa nést bar-only
  // minuty, takže „vždycky na konec" už neplatí. Běžný živý případ (novější než
  // vše ostatní) vyjde na konec i tak, jen se k němu dojde přes hledání.
  const insertAt = isAppend ? inputs.minutes.findIndex((existing) => existing > tsIso) : existingIdx
  const targetMinute = isAppend && insertAt === -1 ? oldMinutes : insertAt
  const newMinutes = isAppend
    ? [...inputs.minutes.slice(0, targetMinute), tsIso, ...inputs.minutes.slice(targetMinute)]
    : inputs.minutes
  const newMinuteCount = newMinutes.length
  const snapshotMinutes = isAppend
    ? [
        ...inputs.snapshotMinutes.slice(0, targetMinute),
        minute.rows.length > 0,
        ...inputs.snapshotMinutes.slice(targetMinute),
      ]
    : inputs.snapshotMinutes.map((has, index) =>
        index === targetMinute ? has || minute.rows.length > 0 : has,
      )
  // Objem chybí, když minuta má řádky, ale žádný ho nenese (#1067)
  const minuteVolumeMissing =
    minute.rows.length > 0 &&
    !minute.rows.some((row) => row.volume !== null && Number.isFinite(row.volume))
  const volumeMissing = isAppend
    ? [
        ...inputs.volumeMissing.slice(0, targetMinute),
        minuteVolumeMissing,
        ...inputs.volumeMissing.slice(targetMinute),
      ]
    : inputs.volumeMissing.map((missing, index) =>
        index === targetMinute ? minuteVolumeMissing : missing,
      )
  // Živá minuta oimissing řadu nenese (WS ji neposílá) — stejně jako plný
  // build bez záznamů: minuta se snapshoty = false, bar-only = null. Případnou
  // ranní díru doplní zpětně refetch bundle; živou poctivost nese OI badge
  // ze status kanálu (#664)
  const oiLowMinutes = isAppend
    ? [
        ...inputs.oiLowMinutes.slice(0, targetMinute),
        minute.rows.length > 0 ? false : null,
        ...inputs.oiLowMinutes.slice(targetMinute),
      ]
    : inputs.oiLowMinutes.map((low, index) =>
        index === targetMinute && low === null && minute.rows.length > 0 ? false : low,
      )

  const strikeSet = new Set(inputs.strikes)
  for (const row of minute.rows) strikeSet.add(row.strike)
  const strikesChanged = strikeSet.size !== inputs.strikes.length
  const newStrikes = strikesChanged ? [...strikeSet].sort((a, b) => a - b) : inputs.strikes
  const strikeCount = newStrikes.length
  const newStrikeIndex = new Map(newStrikes.map((strike, index) => [strike, index]))

  // Fast path (#515): běžný živý případ — nový sloupec na konec osy, nebo
  // přepis existujícího, beze změny striků a s volnou kapacitou. Zapisuje se
  // IN-PLACE do stávajících matic: dotkne se jen buněk sloupce `targetMinute`
  // a zápis je idempotentní (tytéž hodnoty, staleAge přes max), takže případné
  // opakování state updateru nad týmž prev nic nerozbije. Starší snímky dne
  // připojený sloupec nevidí — jejich `minutes` ho neobsahují. Vsunutí
  // DOPROSTŘED osy (opožděný bar, #459) jde vždy pomalou cestou: posun
  // sloupců není idempotentní.
  const fastPath =
    !strikesChanged &&
    newMinuteCount <= inputs.minuteCapacity &&
    (!isAppend || targetMinute === oldMinutes)
  const capacity = fastPath ? inputs.minuteCapacity : minuteCapacityFor(newMinuteCount)

  const matrix = (key: MatrixKey): Float32Array => {
    if (fastPath) return inputs[key]
    const fresh = new Float32Array(strikeCount * capacity)
    const old = inputs[key]
    // Blokový přenos po řádcích striků: segment před vloženým sloupcem a
    // (jen při vsunutí) segment za ním — memcpy místo skalární smyčky
    const headLen = isAppend ? targetMinute : oldMinutes
    for (let oldStrikeIdx = 0; oldStrikeIdx < inputs.strikes.length; oldStrikeIdx += 1) {
      const src = oldStrikeIdx * inputs.minuteCapacity
      const dst = newStrikeIndex.get(inputs.strikes[oldStrikeIdx])! * capacity
      fresh.set(old.subarray(src, src + headLen), dst)
      if (isAppend && targetMinute < oldMinutes) {
        fresh.set(old.subarray(src + targetMinute, src + oldMinutes), dst + targetMinute + 1)
      }
    }
    return fresh
  }
  const callOi = matrix('callOi')
  const putOi = matrix('putOi')
  const callOiEst = matrix('callOiEst')
  const putOiEst = matrix('putOiEst')
  const callVolume = matrix('callVolume')
  const putVolume = matrix('putVolume')
  const callVolumeKnown = matrix('callVolumeKnown')
  const putVolumeKnown = matrix('putVolumeKnown')
  const callDelta = matrix('callDelta')
  const putDelta = matrix('putDelta')
  const callVega = matrix('callVega')
  const putVega = matrix('putVega')
  const callMid = matrix('callMid')
  const putMid = matrix('putMid')
  const staleAge = matrix('staleAge')
  const callPrinted = matrix('callPrinted')
  const putPrinted = matrix('putPrinted')
  const callStructured = matrix('callStructured')
  const putStructured = matrix('putStructured')

  // Nová minuta ze snapshot řezu; odhad = měření, dokud ho oiest nepřepíše
  for (const row of minute.rows) {
    const to = newStrikeIndex.get(row.strike)! * capacity + targetMinute
    const volumeKnown = row.volume !== null && Number.isFinite(row.volume) ? 1 : 0
    if (row.right === 'C') {
      callOi[to] = row.oi
      callOiEst[to] = row.oi
      callVolume[to] = row.volume ?? 0
      callVolumeKnown[to] = volumeKnown
      callDelta[to] = row.delta
      callVega[to] = row.vega ?? 0
      callMid[to] = row.mid ?? 0
    } else {
      putOi[to] = row.oi
      putOiEst[to] = row.oi
      putVolume[to] = row.volume ?? 0
      putVolumeKnown[to] = volumeKnown
      putDelta[to] = row.delta
      putVega[to] = row.vega ?? 0
      putMid[to] = row.mid ?? 0
    }
    staleAge[to] = Math.max(staleAge[to], row.stale_age ?? 0)
  }
  // Podíl objemu mimo tisk (#1007): kumulativ = předchozí sloupec + přírůstek
  // minuty; sloupec bez řádku dědí předchozí. Vsunutí zpětné minuty (ne
  // append) kumulativ dál nepřepočítává — vzácné a příští balík to srovná.
  // Přepočet jen pro nový sloupec nebo minutu nesoucí printVol: kanály jedné
  // minuty chodí ve 2–4 flushích a pozdější flush bez printVol (levels, flow,
  // finální bar) by jinak přírůstek minuty smazal (#1273).
  if (isAppend || minute.printVol !== undefined) {
    for (let strikeIdx = 0; strikeIdx < strikeCount; strikeIdx += 1) {
      const to = strikeIdx * capacity + targetMinute
      const from = targetMinute > 0 ? to - 1 : -1
      callPrinted[to] = from >= 0 ? callPrinted[from] : 0
      putPrinted[to] = from >= 0 ? putPrinted[from] : 0
      callStructured[to] = from >= 0 ? callStructured[from] : 0
      putStructured[to] = from >= 0 ? putStructured[from] : 0
    }
  }
  for (const row of minute.printVol ?? []) {
    const strikeIdx = newStrikeIndex.get(row.strike)
    if (strikeIdx === undefined) continue
    const to = strikeIdx * capacity + targetMinute
    const printed = row.right === 'C' ? callPrinted : putPrinted
    const structured = row.right === 'C' ? callStructured : putStructured
    if (row.printed === null || row.structured === null) {
      printed[to] = Number.NaN
      structured[to] = Number.NaN
    } else {
      printed[to] += row.printed
      structured[to] += row.structured
    }
  }
  // OI odhady minuty z kanálu oiest.* (#232) — jen strany lišící se od měření
  for (const row of minute.oiEst ?? []) {
    const strikeIdx = newStrikeIndex.get(row.strike)
    if (strikeIdx === undefined || !Number.isFinite(row.oi_est)) continue
    const to = strikeIdx * capacity + targetMinute
    if (row.right === 'C') callOiEst[to] = row.oi_est
    else putOiEst[to] = row.oi_est
  }

  // Cache odvozených řad (#515): platný zůstává prefix před dotčeným sloupcem.
  // Kopie (ne sdílené pole) — suffix dopočítaný nad novým stavem nesmí zpětně
  // přepsat řady, které si drží starší snímek dne.
  const derivedUpTo = Math.min(inputs.derived?.upTo ?? 0, targetMinute)
  const derived =
    fastPath && inputs.derived
      ? {
          upTo: derivedUpTo,
          maxPain: inputs.derived.maxPain.slice(0, derivedUpTo),
          optVolCall: inputs.derived.optVolCall.slice(0, derivedUpTo),
          optVolPut: inputs.derived.optVolPut.slice(0, derivedUpTo),
          deltaFlowCall: inputs.derived.deltaFlowCall.slice(0, derivedUpTo),
          deltaFlowPut: inputs.derived.deltaFlowPut.slice(0, derivedUpTo),
          evoOiCall: inputs.derived.evoOiCall.slice(0, derivedUpTo),
          evoOiPut: inputs.derived.evoOiPut.slice(0, derivedUpTo),
        }
      : undefined

  const bars = minute.bar
    ? upsertRow(inputs.bars, { tsIso, ...minute.bar, volume: minute.bar.volume ?? 0 })
    : inputs.bars
  const levels = minute.levels
    ? upsertRow(inputs.levels, {
        tsIso,
        values: Object.fromEntries(LEVEL_KEYS.map((key) => [key, minute.levels?.[key] ?? null])),
      })
    : inputs.levels
  // Rozprostřením, ne výčtem: výčet zahazoval futures_cvd a linka CVD podkladu
  // živě stála na hodnotě z posledního fetche až do hodinového refetche (#1578)
  const flow = minute.flow ? upsertRow(inputs.flow, { ...minute.flow, tsIso }) : inputs.flow
  const gexProfile = minute.gexProfile
    ? upsertRow(inputs.gexProfile, {
        tsIso,
        gridStart: minute.gexProfile.grid_start,
        gridStep: minute.gexProfile.grid_step,
        values: minute.gexProfile.values,
      })
    : inputs.gexProfile
  const gexProfileFa = minute.gexProfileFa
    ? upsertRow(inputs.gexProfileFa, {
        tsIso,
        gridStart: minute.gexProfileFa.grid_start,
        gridStep: minute.gexProfileFa.grid_step,
        values: minute.gexProfileFa.values,
      })
    : inputs.gexProfileFa
  const ladder = minute.ladder
    ? upsertRow(inputs.ladder, {
        tsIso,
        callStrikes: minute.ladder.call_strikes,
        callShares: minute.ladder.call_shares,
        putStrikes: minute.ladder.put_strikes,
        putShares: minute.ladder.put_shares,
      })
    : inputs.ladder
  // Modelované pole: nová minuta prostě nahradí staré (jen poslední stav)
  const gexField = minute.gexField
    ? {
        tsIso,
        gridStart: minute.gexField.grid_start,
        gridStep: minute.gexField.grid_step,
        colStartIso: minute.gexField.col_start,
        colStepMin: minute.gexField.col_step_min,
        colCount: minute.gexField.col_count,
        values: minute.gexField.values,
      }
    : inputs.gexField
  const gexFieldFa = minute.gexFieldFa
    ? {
        tsIso,
        gridStart: minute.gexFieldFa.grid_start,
        gridStep: minute.gexFieldFa.grid_step,
        colStartIso: minute.gexFieldFa.col_start,
        colStepMin: minute.gexFieldFa.col_step_min,
        colCount: minute.gexFieldFa.col_count,
        values: minute.gexFieldFa.values,
      }
    : inputs.gexFieldFa

  // Catch-up minuta z WS (#518): první živý sweep po restartu enginu se musí
  // označit i bez refetche balíku — jinak by Opt Vol/Δ Flow vykreslily skok
  // kumulativu jako obří bar až do hodinové rekonciliace
  const catchUpMinutes = minute.catchUp
    ? new Set(inputs.catchUpMinutes).add(tsIso)
    : inputs.catchUpMinutes
  // FA řady minuty (#1632): kanály oiest, levelsfa (klíče fa_ v levels)
  // a gexprofilefa chodí po snímku — dokud nedorazí, je minuta FA mezera
  const minuteHasFa =
    (minute.oiEst?.length ?? 0) > 0 ||
    minute.gexProfileFa !== undefined ||
    (minute.levels !== undefined && 'fa_flip' in minute.levels)
  const faMinutes =
    minuteHasFa && !inputs.faMinutes.has(tsIso)
      ? new Set(inputs.faMinutes).add(tsIso)
      : inputs.faMinutes

  // Chybějící OI chodí zatím jen v /replay balíku, ne po WS — živě příchozí
  // minuta množinu nemění, ale musí ji propustit dál (jinak by ji append
  // zahodil a šrafování by po první živé minutě zmizelo)
  return {
    ...inputs,
    catchUpMinutes,
    minutes: newMinutes,
    minuteCapacity: capacity,
    derived,
    snapshotMinutes,
    volumeMissing,
    oiLowMinutes,
    strikes: newStrikes,
    callOi,
    putOi,
    callOiEst,
    putOiEst,
    faMinutes,
    callPrinted,
    putPrinted,
    callStructured,
    putStructured,
    hasPrintVol: inputs.hasPrintVol || (minute.printVol?.length ?? 0) > 0,
    callVolume,
    putVolume,
    callVolumeKnown,
    putVolumeKnown,
    callDelta,
    putDelta,
    callVega,
    putVega,
    callMid,
    putMid,
    staleAge,
    bars,
    levels,
    flow,
    gexProfile,
    gexField,
    gexProfileFa,
    gexFieldFa,
    ladder,
  }
}

/** Poskládá `ReplayDay` (grid/overlays/panels/profil) z rozloženého vstupu. */
export function assembleReplayDay(inputs: ReplayInputs): ReplayDay {
  const t0 = perfStart()
  const day = assembleDay(inputs)
  perfEnd('dayBuild', t0) // měřič výkonu (#1409): sestavení dne
  return day
}

function assembleDay(inputs: ReplayInputs): ReplayDay {
  const { strikes } = inputs
  const minuteKeys = inputs.minutes
  const minutes = minuteKeys.length
  const minuteIndex = new Map(minuteKeys.map((ts, index) => [ts, index]))

  // Overlaye: cena z barů
  const price: PriceBar[] = []
  const provisionalMinutes: number[] = []
  const reconstructedIso: string[] = []
  const tastyBarsIso: string[] = []
  let previousClose = Number.NaN
  // Bary se řadí podle osy, ne podle pořadí příchodu (#459): dozadu doplněná
  // minuta (backfill, opožděný bar) by jinak skončila na konci pole a `up` by
  // se počítalo vůči špatnému sousedovi — svíčka by dostala obrácenou barvu
  // Rekonstrukce (#617) se sbírá ZE VŠECH barů, ne jen z těch na ose. Osa vzniká
  // ze snapshotů opcí, které začínají později než Globex — doplněné minuty
  // z večerního otevření by na ní nebyly a banner by o nich mlčel. Přesně ta
  // tichá ztráta, kterou má #617 řešit: doplněno ≠ změřeno, a musí to být vidět.
  for (const bar of inputs.bars) {
    if (bar.reconstructed) reconstructedIso.push(bar.tsIso)
    if (bar.fromTasty) tastyBarsIso.push(bar.tsIso)
  }
  reconstructedIso.sort()
  tastyBarsIso.sort()

  const orderedBars = [...inputs.bars].sort(
    (a, b) => (minuteIndex.get(a.tsIso) ?? -1) - (minuteIndex.get(b.tsIso) ?? -1),
  )
  for (const bar of orderedBars) {
    const minuteIdx = minuteIndex.get(bar.tsIso)
    if (minuteIdx !== undefined && Number.isFinite(bar.close)) {
      price.push({
        minuteIdx,
        close: bar.close,
        up: !(bar.close < previousClose),
        open: bar.open,
        high: bar.high,
        low: bar.low,
      })
      if (bar.final === false) provisionalMinutes.push(minuteIdx)
      previousClose = bar.close
    }
  }
  const levelSeries = (key: string): (number | null)[] => {
    const series: (number | null)[] = Array.from({ length: minutes }, () => null)
    for (const row of inputs.levels) {
      const minuteIdx = minuteIndex.get(row.tsIso)
      if (minuteIdx !== undefined) series[minuteIdx] = row.values[key] ?? null
    }
    return series
  }

  const spotSeries: (number | null)[] = Array.from({ length: minutes }, () => null)
  for (const bar of price) spotSeries[bar.minuteIdx] = bar.close
  const raw: RawDay = {
    minutes,
    stride: inputs.minuteCapacity,
    strikes,
    callOi: inputs.callOi,
    putOi: inputs.putOi,
    callVolume: inputs.callVolume,
    putVolume: inputs.putVolume,
    callVolumeKnown: inputs.callVolumeKnown,
    putVolumeKnown: inputs.putVolumeKnown,
    snapshotMinutes: inputs.snapshotMinutes,
    callVega: inputs.callVega,
    putVega: inputs.putVega,
    spotSeries,
    staleAge: inputs.staleAge,
    ...(inputs.hasPrintVol
      ? {
          callPrinted: inputs.callPrinted,
          putPrinted: inputs.putPrinted,
          callStructured: inputs.callStructured,
          putStructured: inputs.putStructured,
        }
      : {}),
  }
  const grid = buildModeGrid(raw, 'oi', 'linear')
  // FA zdroj (#232): tatáž matice s OI_est místo měřeného OI — módy heatmapy
  // se nad ní přepínají stejně. Minuta bez FA řad je mezera, ne tichý přechod
  // na měřené OI (ADR-0057 bod 4, #1632) — i celý den bez FA (FA vypnutá do
  // kalibrace z tisků, den před FA vrstvou)
  const rawFa: RawDay = {
    ...raw,
    callOi: inputs.callOiEst,
    putOi: inputs.putOiEst,
    // Minuta bez snímku (díra ve sběru, #459) má nuly v obou maticích — mezera
    // FA je jen minuta se snímkem bez FA řad. Den bez FA řad má mezeru celý,
    // i v minutách bez snímku: `every` pak znamená „den bez FA“ (badge v App)
    oiGapMinutes: minuteKeys.map(
      (ts, minuteIdx) =>
        inputs.faMinutes.size === 0 ||
        (inputs.snapshotMinutes[minuteIdx] !== false && !inputs.faMinutes.has(ts)),
    ),
  }

  // Minuta bez snapshotu nese v maticích nuly, ne měření (#459) — Max Pain z
  // nulového OI by ukázal libovolný strike, takže se v díře nekreslí vůbec
  const hasSnapshot = (minuteIdx: number): boolean => inputs.snapshotMinutes[minuteIdx] !== false
  // Catch-up minuta (#518) přírůstek nekreslí — její kumulativy dohánějí celou
  // dobu výpadku, ne jednu minutu obchodů; referenci přírůstků jen posune
  const isCatchUp = (minuteIdx: number): boolean => inputs.catchUpMinutes.has(minuteKeys[minuteIdx])
  // Rozdělaná minuta na živé hraně (#1635): engine po cyklu pošle provizorní bar
  // další minuty dřív než její snapshot — objem se ještě neměřil, ale není to
  // mezera; po finálním baru bez snapshotu se sloupec přepočte jako díra (#459)
  const provisionalIso = new Set(inputs.bars.filter((bar) => bar.final === false).map((bar) => bar.tsIso)) // prettier-ignore
  const isPending = (minuteIdx: number): boolean =>
    !hasSnapshot(minuteIdx) && provisionalIso.has(minuteKeys[minuteIdx])
  // Časová díra (#1774, A+): minuta se snapshotem, které nepředchází snapshot
  // minuty − 1 (zamrzlý proces, ztracená minuta). Před prvním snapshotem dne
  // stav není a restart (catch-up) začíná prázdný — díru nedávají
  const firstSnapshot = minuteKeys.findIndex((_, minuteIdx) => hasSnapshot(minuteIdx))
  const isTimeGap = (minuteIdx: number): boolean =>
    firstSnapshot >= 0 &&
    minuteIdx > firstSnapshot &&
    hasSnapshot(minuteIdx) &&
    !isCatchUp(minuteIdx) &&
    !(
      hasSnapshot(minuteIdx - 1) &&
      Date.parse(minuteKeys[minuteIdx]) - Date.parse(minuteKeys[minuteIdx - 1]) === 60_000
    )
  // Odvozené řady per minuta (#515): dopočítají se jen sloupce od poslední
  // změny (append/přepis živé minuty = 1 sloupec) a memoizují se na inputs
  const series = ensureDerived(inputs, hasSnapshot, isCatchUp, isPending, isTimeGap)
  const maxPain = series.maxPain.slice(0, minutes)

  // Flip na řídké OI páteři (#664): minuty s nadpoloviční dírou v OI se kreslí
  // ztlumeně a je-li řídká i poslední měřená minuta, cenovka nese varování —
  // flip z pár kontraktů není rovnocenná úroveň (12. 8.: 0DTE ~50 b vedle)
  const lastLowOi = ((): boolean => {
    for (let idx = inputs.oiLowMinutes.length - 1; idx >= 0; idx -= 1) {
      const low = inputs.oiLowMinutes[idx]
      if (low !== null) return low
    }
    return false
  })()
  // Zeď nebo flip u okraje obálky striků (#1940 C): úroveň do 25 b od krajního
  // striku může být největší jen proto, že obálka useknula striky za ní
  const bandLo = levelSeries('band_lo')
  const bandHi = levelSeries('band_hi')
  const edgeSuffix = (key: string): string => envelopeEdgeSuffix(levelSeries(key), bandLo, bandHi)
  const flipSuffix = `${lastLowOi ? ' ⚠ řídké OI' : ''}${edgeSuffix('flip')}` || undefined
  const levels: LevelLine[] = [
    { name: 'flip', color: LEVEL_COLORS.flip, series: levelSeries('flip'), weak: inputs.oiLowMinutes, labelSuffix: flipSuffix }, // prettier-ignore
    { name: 'centroid', color: LEVEL_COLORS.centroid, series: levelSeries('centroid') },
    { name: 'max_pain', color: LEVEL_COLORS.max_pain, series: maxPain },
    // Flow-adjusted levels (ADR-0011, #222): ODHAD z ranního OI + klasifikovaného
    // toku — čárkovaně (vizuální signál „model, ne měření"), přepínač „FA levels"
    { name: 'fa_flip', color: 'rgba(232,193,75,0.75)', dash: [8, 4], series: levelSeries('fa_flip') }, // prettier-ignore
    { name: 'fa_call_wall', color: 'rgba(62,207,142,0.75)', dash: [8, 4], series: levelSeries('fa_call_wall') }, // prettier-ignore
    { name: 'fa_put_wall', color: 'rgba(240,97,109,0.75)', dash: [8, 4], series: levelSeries('fa_put_wall') }, // prettier-ignore
  ]
  // Dominance zdí (ADR-0010, #223): slabá zeď (pod prahem) se kreslí ztlumeně,
  // cenovka primární zdi nese aktuální dominanci v %
  const weakFlags = (domKey: string): (boolean | null)[] =>
    levelSeries(domKey).map((dom) => (dom === null ? null : dom < WALL_DOM_WEAK))
  const domSuffix = (domKey: string): string | undefined => {
    const dom = lastLevelValue(levelSeries(domKey))
    return dom === null ? undefined : ` · ${Math.round(dom * 100)} %`
  }
  const wallSuffix = (wallKey: string): string | undefined =>
    `${domSuffix(`${wallKey}_dom`) ?? ''}${edgeSuffix(wallKey)}` || undefined
  // Podíl OI zdi na své straně (#851) — nízké číslo = plochý profil, „zeď"
  // je jen nejvyšší z mnoha srovnatelných striků
  const shareSuffix = (key: string): string | undefined => {
    const share = lastLevelValue(levelSeries(key))
    return share === null ? undefined : ` · OI ${Math.round(share * 100)} %`
  }
  // Podíl outright objemu na striku zdi (#1007). Hypotéza: zeď postavená
  // z tisků (outright) drží dealer jako plnou pozici, zeď ze spreadů má gammu
  // částečně vykompenzovanou. Kalibrace 8. 10. 2026 (#1019) neprůkazná —
  // jen informace, žádné ztlumení do přeměření.
  const outrightSuffix = (wallKey: string, side: 'C' | 'P'): string => {
    if (!inputs.hasPrintVol) return ''
    const series = levelSeries(wallKey)
    for (let minuteIdx = series.length - 1; minuteIdx >= 0; minuteIdx -= 1) {
      const value = series[minuteIdx]
      if (value === null) continue
      const strikeIdx = strikes.indexOf(value)
      if (strikeIdx < 0) return ''
      const share = outrightShareAt(
        side === 'C' ? inputs.callPrinted : inputs.putPrinted,
        side === 'C' ? inputs.callStructured : inputs.putStructured,
        strikeIdx * inputs.minuteCapacity + minuteIdx,
      )
      return share === null ? '' : ` · ${Math.round(share * 100)} % outright`
    }
    return ''
  }
  const oiWallSuffix = (shareKey: string, wallKey: string, side: 'C' | 'P') =>
    `${shareSuffix(shareKey) ?? ''}${outrightSuffix(wallKey, side)}` || undefined
  // Slabá OI zeď se NEKRESLÍ (#851): pod prahem je profil plochý a „zeď" je
  // jen nejvyšší z mnoha srovnatelných striků — čára, o kterou se cena nemá
  // důvod opřít, by graf jen zahustila. Minuty pod prahem padnou na null,
  // takže se linka přeruší přesně tam, kde zeď ztratila váhu.
  const strongOnly = (wallKey: string, shareKey: string): (number | null)[] => {
    const shares = levelSeries(shareKey)
    return levelSeries(wallKey).map((value, idx) => {
      const share = shares[idx]
      return share !== null && share >= OI_WALL_WEAK ? value : null
    })
  }
  const walls: LevelLine[] = [
    { name: 'call_wall', color: LEVEL_COLORS.call_wall, series: levelSeries('call_wall'), weak: weakFlags('call_wall_dom'), labelSuffix: wallSuffix('call_wall') }, // prettier-ignore
    { name: 'put_wall', color: LEVEL_COLORS.put_wall, series: levelSeries('put_wall'), weak: weakFlags('put_wall_dom'), labelSuffix: wallSuffix('put_wall') }, // prettier-ignore
    // Sekundární zdi (ADR-0008): App je podle přepínače spáruje s primární
    // po úrovních, nebo zahodí; kreslí se tečkovaně a bez cenovky
    { name: 'call_wall_2', color: LEVEL_COLORS.call_wall_2, dash: SECONDARY_WALL_DASH, series: levelSeries('call_wall_2'), weak: weakFlags('call_wall_2_dom') }, // prettier-ignore
    { name: 'put_wall_2', color: LEVEL_COLORS.put_wall_2, dash: SECONDARY_WALL_DASH, series: levelSeries('put_wall_2'), weak: weakFlags('put_wall_2_dom') }, // prettier-ignore
    // OI zdi (#851): NEJSOU dopočítané z gammy — jsou to maxima otevřeného
    // zájmu, tedy jiná veličina (magnet k expiraci vs. hedging teď). Kreslí
    // se tečkovaně a nesou podíl na OI své strany, aby šlo poznat, jestli je
    // to koncentrovaná úroveň, nebo jen nejvyšší z mnoha srovnatelných.
    { name: 'oi_call_wall', color: LEVEL_COLORS.oi_call_wall, dash: OI_WALL_DASH, series: strongOnly('oi_call_wall', 'oi_call_share'), labelSuffix: oiWallSuffix('oi_call_share', 'oi_call_wall', 'C') }, // prettier-ignore
    { name: 'oi_put_wall', color: LEVEL_COLORS.oi_put_wall, dash: OI_WALL_DASH, series: strongOnly('oi_put_wall', 'oi_put_share'), labelSuffix: oiWallSuffix('oi_put_share', 'oi_put_wall', 'P') }, // prettier-ignore
  ]
  const overlays: OverlayData = {
    price,
    levels,
    walls,
    sessions: [],
    timestamp: minuteKeys.at(-1) ?? inputs.date,
  }

  const vol = Array.from({ length: minutes }, () => 0)
  for (const bar of inputs.bars) {
    const minuteIdx = minuteIndex.get(bar.tsIso)
    if (minuteIdx !== undefined) vol[minuteIdx] = bar.volume
  }
  // Panelové řady z memoizované cache (#515) — kopie, aby si snímek dne
  // držel stabilní pole i poté, co je další append prodlouží
  const optVolCall = series.optVolCall.slice(0, minutes)
  const optVolPut = series.optVolPut.slice(0, minutes)
  // Evo OI (#573): Σ OI přes striky per minuta; minuty bez snapshotu drží
  // předchozí hodnotu (schod) — nula by lhala „pozice zmizely"
  const evoOiCall = series.evoOiCall.slice(0, minutes)
  const evoOiPut = series.evoOiPut.slice(0, minutes)
  const deltaFlowCall = series.deltaFlowCall.slice(0, minutes)
  const deltaFlowPut = series.deltaFlowPut.slice(0, minutes)
  // CumΔ je kumulativní: v díře ve sběru (minuta bez flow řádku, #459) držíme
  // poslední stav. Nula by tvrdila, že se tok vynuloval a zase vrátil — plochý
  // úsek říká „nevíme o přírůstku", což je stav, ve kterém jsme opravdu byli.
  // Řádek s cum_delta NULL je mezera trade větve (ADR-0057 bod 3): minuta je
  // null a panel přes ni nekreslí spojnici; další měřený řádek pokračuje od
  // poslední měřené úrovně (engine ji nese sám).
  const cumDelta: (number | null)[] = Array.from({ length: minutes }, () => 0)
  const cumDeltaByMinute = new Map<number, FlowInput>()
  // CVD podkladu (#829) drží stejnou logiku děr, ale null zůstává null:
  // linka se přeruší místo aby předstírala vyrovnaný tok. Řádek s futures_cvd
  // NULL je mezera (výpadek streamu tasty, #2077) jako u CumΔ
  const futuresCvd: (number | null)[] = Array.from({ length: minutes }, () => null)
  const cvdByMinute = new Map<number, number | null>()
  for (const row of inputs.flow) {
    const minuteIdx = minuteIndex.get(row.tsIso)
    if (minuteIdx !== undefined) {
      cumDeltaByMinute.set(minuteIdx, row)
      cvdByMinute.set(minuteIdx, row.futures_cvd ?? null)
    }
  }
  // Zdroj znaménka per minuta (ADR-0057 bod 8): minuta před prvním řádkem
  // přebírá zdroj prvního řádku, díra ve sběru zdroj posledního; den bez
  // flow řádku midpoint není (nic se neměřilo, legenda by lhala)
  const cumDeltaMidpoint: boolean[] = Array.from({ length: minutes }, () => false)
  let lastCumDelta: number | null = 0
  const firstFlow = inputs.flow[0]
  let lastMidpoint =
    firstFlow !== undefined && (firstFlow.source ?? null) !== CUMDELTA_SOURCE_AGGRESSOR
  let lastCvd: number | null = null
  for (let minuteIdx = 0; minuteIdx < minutes; minuteIdx += 1) {
    const row = cumDeltaByMinute.get(minuteIdx)
    if (row !== undefined) {
      lastCumDelta = row.cum_delta
      lastMidpoint = (row.source ?? null) !== CUMDELTA_SOURCE_AGGRESSOR
    }
    cumDelta[minuteIdx] = lastCumDelta
    cumDeltaMidpoint[minuteIdx] = lastMidpoint
    const cvd = cvdByMinute.get(minuteIdx)
    if (cvd !== undefined) lastCvd = cvd
    futuresCvd[minuteIdx] = lastCvd
  }

  // ΔOI vs. předchozí archivovaný den téže expirace (null = není srovnání)
  const prevOi = new Map<string, number>()
  for (const row of inputs.oiPrev) prevOi.set(`${row.strike}|${row.right}`, row.oi)
  const totalOiToday =
    inputs.callOi.reduce((sum, value) => sum + value, 0) +
    inputs.putOi.reduce((sum, value) => sum + value, 0)
  const oiChangeReady = prevOi.size > 0 && totalOiToday > 0

  // Řádky profilu se počítají až při dotazu na konkrétní minutu a cachují se (#142)
  const profileCache = new Map<number, ProfileRow[]>()
  const profileByMinute: ProfileSource = {
    length: minutes,
    rowsAt(minuteIdx: number): ProfileRow[] {
      if (minuteIdx < 0 || minuteIdx >= minutes) return []
      // Minuta bez snapshotu (#459): profil z nul by ukázal prázdné pruhy jako
      // měření, že v celém řetězu není žádné OI
      if (!hasSnapshot(minuteIdx)) return []
      const cached = profileCache.get(minuteIdx)
      if (cached) return cached
      const spotAtMinute = price.find((bar) => bar.minuteIdx === minuteIdx)?.close ?? Number.NaN
      const rows: ProfileRow[] = strikes.map((strike, strikeIdx) => {
        const index = strikeIdx * inputs.minuteCapacity + minuteIdx
        const callAbsDelta = Math.abs(inputs.callDelta[index])
        const putAbsDelta = Math.abs(inputs.putDelta[index])
        return {
          strike,
          callVolComponent: inputs.callVolume[index] * callAbsDelta,
          callOiComponent: inputs.callOi[index] * callAbsDelta,
          putVolComponent: inputs.putVolume[index] * putAbsDelta,
          putOiComponent: inputs.putOi[index] * putAbsDelta,
          callVolume: inputs.callVolume[index],
          putVolume: inputs.putVolume[index],
          callOi: inputs.callOi[index],
          putOi: inputs.putOi[index],
          distanceFromSpot: Number.isFinite(spotAtMinute) ? strike - spotAtMinute : 0,
          callOiChange: oiChangeReady
            ? inputs.callOi[index] - (prevOi.get(`${strike}|C`) ?? 0)
            : null,
          putOiChange: oiChangeReady
            ? inputs.putOi[index] - (prevOi.get(`${strike}|P`) ?? 0)
            : null,
          staleAge: inputs.staleAge[index],
          // Midpoint pro P/C v prémiích (#469); 0 = kotace chybí
          callMid: inputs.callMid[index],
          putMid: inputs.putMid[index],
          // Bez dat ≠ nula (#465): panel to kreslí šrafovaně
          // Podíl objemu mimo tisk (#1007): NaN = neznámé → null, panel nedělí
          callPrinted: inputs.hasPrintVol ? finiteOrNull(inputs.callPrinted[index]) : null,
          callStructured: inputs.hasPrintVol ? finiteOrNull(inputs.callStructured[index]) : null,
          putPrinted: inputs.hasPrintVol ? finiteOrNull(inputs.putPrinted[index]) : null,
          putStructured: inputs.hasPrintVol ? finiteOrNull(inputs.putStructured[index]) : null,
          callOiMissing: inputs.oiMissing.has(oiMissingKey(minuteKeys[minuteIdx], strike, 'C')),
          putOiMissing: inputs.oiMissing.has(oiMissingKey(minuteKeys[minuteIdx], strike, 'P')),
          // Objem minuty není k dispozici (#1067) — panel ho nepopíše jako 0
          volumeMissing: inputs.volumeMissing[minuteIdx] ?? false,
        }
      })
      // Striky mimo snapshot grid (#849): široký OI z tasty (#828). Nesou
      // JEN denní OI — kotace, greeks a volume pro ně neexistují, takže
      // `archiveOnly` říká UI, ať je odliší místo aby prázdno vypadalo jako
      // naměřená nula (týž princip jako oiMissing, #465).
      const archive = new Map<number, { call: number; put: number }>()
      for (const row of inputs.oiToday) {
        const entry = archive.get(row.strike) ?? { call: 0, put: 0 }
        if (row.right === 'C') entry.call = row.oi
        else entry.put = row.oi
        archive.set(row.strike, entry)
      }
      // Strike může být v gridu (měřil se někdy během dne), ale v TÉHLE minutě
      // mít OI = 0, protože ho snapshot nepokryl. OI je přitom denní hodnota,
      // takže archiv je pak pravda — bez toho počítá P/C přes stovky striků
      // s nulou a ukáže opak reality (naměřeno 0,66 místo 2,92).
      const known = new Set(strikes)
      for (const row of rows) {
        const arch = archive.get(row.strike)
        if (!arch) continue
        if (row.callOi === 0 && arch.call > 0) row.callOi = arch.call
        if (row.putOi === 0 && arch.put > 0) row.putOi = arch.put
      }
      const extra = new Map<number, { call: number; put: number }>()
      for (const [strike, oi] of archive) {
        if (known.has(strike)) continue
        extra.set(strike, oi)
      }
      for (const [strike, oi] of extra) {
        rows.push({
          strike,
          callVolComponent: 0,
          callOiComponent: 0,
          putVolComponent: 0,
          putOiComponent: 0,
          callVolume: 0,
          putVolume: 0,
          callOi: oi.call,
          putOi: oi.put,
          distanceFromSpot: Number.isFinite(spotAtMinute) ? strike - spotAtMinute : 0,
          callOiChange: null,
          putOiChange: null,
          staleAge: 0,
          archiveOnly: true,
        })
      }
      rows.sort((a, b) => a.strike - b.strike)
      profileCache.set(minuteIdx, rows)
      return rows
    },
  }

  // Dyn GEX profil per minuta (ADR-0009) — sparse pole indexované minuteIdx
  const gexProfile: (GexProfileRow | null)[] = Array.from({ length: minutes }, () => null)
  for (const row of inputs.gexProfile) {
    const minuteIdx = minuteIndex.get(row.tsIso)
    if (minuteIdx !== undefined) gexProfile[minuteIdx] = row
  }
  // FA varianta (#232) — stejný sparse tvar; bez řady zůstává null
  let gexProfileFa: (GexProfileRow | null)[] | null = null
  if (inputs.gexProfileFa.length > 0) {
    gexProfileFa = Array.from({ length: minutes }, () => null)
    for (const row of inputs.gexProfileFa) {
      const minuteIdx = minuteIndex.get(row.tsIso)
      if (minuteIdx !== undefined) gexProfileFa[minuteIdx] = row
    }
  }

  // GEX žebřík per minuta (#244) — stejný sparse vzor jako gexProfile
  const ladder: (LadderMinuteRow | null)[] = Array.from({ length: minutes }, () => null)
  for (const row of inputs.ladder) {
    const minuteIdx = minuteIndex.get(row.tsIso)
    if (minuteIdx !== undefined) ladder[minuteIdx] = row
  }

  // Popisek „od HH:MM" pro CumΔ (#518, ADR-0024): je-li PRVNÍ měřená minuta
  // dne catch-up, den nezačíná od začátku seance — tok před startem enginu
  // rekonstruovat nelze a panel to musí přiznat
  const firstMeasuredIdx = inputs.snapshotMinutes.findIndex((has) => has)
  const cumDeltaFromIso =
    firstMeasuredIdx >= 0 && isCatchUp(firstMeasuredIdx) ? minuteKeys[firstMeasuredIdx] : null

  return {
    symbol: inputs.symbol,
    expiry: inputs.expiry,
    date: inputs.date,
    minutes: minuteKeys,
    grid,
    raw,
    rawFa,
    overlays,
    panels: { vol, optVolCall, optVolPut, cumDelta, cumDeltaMidpoint, futuresCvd, deltaFlowCall, deltaFlowPut, evoOiCall, evoOiPut, cumDeltaFromIso }, // prettier-ignore
    profileByMinute,
    provisionalMinutes,
    reconstructedIso,
    tastyBarsIso,
    gexProfile,
    gexField: inputs.gexField,
    gexProfileFa,
    gexFieldFa: inputs.gexFieldFa,
    ladder,
    dailyTotals: inputs.dailyTotals,
  }
}

/** Sestaví den v paměti z /replay balíku (exportováno kvůli testům). */
export function buildReplayDay(bundle: ReplayBundle): ReplayDay {
  return assembleReplayDay(decodeBundle(bundle))
}

/** Stav přírůstků strany přes sloupce `0..upTo-1`: průběžné maximum kumulativního
 * volume per strike (#1602) a kotva časové díry (#1774, A+); NaN = strike zatím
 * objem nenesl, resp. nečeká. Buňka bez objemu (maska 0: řádek chybí, NULL
 * z tasty fallbacku, minuta bez snapshotu) stav nemění. Catch-up minuta (#518)
 * i minuta po mezeře v objemu (#1632) maximum posouvají stejně jako ostatní
 * buňky s objemem — přírůstek jen nekreslí; catch-up kotvy smaže (nový proces
 * začíná prázdný). */
function volumeState(
  volume: Float32Array,
  known: Float32Array,
  strikeCount: number,
  stride: number,
  upTo: number,
  timeGap: readonly boolean[],
  catchUp: readonly boolean[],
): { reference: Float64Array; anchors: Float64Array } {
  const reference = new Float64Array(strikeCount).fill(Number.NaN)
  const anchors = new Float64Array(strikeCount).fill(Number.NaN)
  for (let strikeIdx = 0; strikeIdx < strikeCount; strikeIdx += 1) {
    const row = strikeIdx * stride
    for (let minuteIdx = 0; minuteIdx < upTo; minuteIdx += 1) {
      if (catchUp[minuteIdx]) anchors[strikeIdx] = Number.NaN
      if (known[row + minuteIdx] === 0) continue
      const value = volume[row + minuteIdx]
      volumeIncrement(reference, strikeIdx, value)
      gapBlocks(anchors, strikeIdx, value, timeGap[minuteIdx])
    }
  }
  return { reference, anchors }
}

/** Kotva časové díry buňky s objemem (#1774, A+); true = přírůstek se nekreslí.
 * Sloupec po díře kotvu založí (první sweep po probuzení nese objem z cache),
 * další sloupce čekají, dokud objem kotvu nepřeroste — první změna jen posune
 * referenci. Totéž pravidlo má engine `SessionVolumes.add` a replay
 * `option_flows`; engine kotví až v prvním cyklu s bary (#1346), panel
 * v prvním snímku po díře. */
function gapBlocks(anchors: Float64Array, strikeIdx: number, value: number, gap: boolean): boolean {
  if (gap) {
    anchors[strikeIdx] = value
    return true
  }
  const anchor = anchors[strikeIdx]
  if (Number.isNaN(anchor)) return false
  if (value > anchor) anchors[strikeIdx] = Number.NaN
  return true
}

/** Přírůstek kumulativního volume buňky proti průběžnému maximu strike a jeho
 * posun (#1602) — týž vzorec jako API `volume_increments`. Denní kumulativ
 * v seanci jen roste, IBKR ho ale kmitá (862 ↔ 863) a propadá (pauza Globexu):
 * pokles i návrat k maximu dají 0, první výskyt strike jen založí stav. */
function volumeIncrement(reference: Float64Array, strikeIdx: number, value: number): number {
  const max = reference[strikeIdx]
  if (Number.isNaN(max)) {
    reference[strikeIdx] = value
    return 0
  }
  if (value <= max) return 0
  reference[strikeIdx] = value
  return value - max
}

/** Dopočet odvozených řad per minuta s memoizací na `inputs.derived` (#515).

Sloupce 0..upTo-1 jsou z minulého skládání platné (append je nezměnil), takže
se počítá jen zbytek — v běžném živém provozu JEDEN sloupec místo celého dne.
Sémantika sloupců je shodná s původními celodenními průchody:

* Max Pain — argmin per sloupec, minuta bez snapshotu null (#459)
* OptVol / Δ Flow — přírůstky kumulativního volume proti průběžnému maximu
  strike (#1602) jen z buněk s objemem, takže díra ve sběru (#459), NULL ani
  chybějící strike nepřidají celý kumulativ; catch-up minuta (#518) referenci
  jen posune; Δ Flow vážené |delta| (SPEC 4.6)
* Minuta po mezeře v objemu (#1632, rozhodnutí B 21. 10.) — per strike a
  strana: buňka, jejíž strike v předchozí minutě osy objem nenesl (maska 0:
  NULL z tasty fallbacku, díra ve sběru #459, strike mimo pásmo), nese
  přírůstek celé mezery, ne minuty obchodů. Kreslí se jako 0 a referenci jen
  posune, stejně jako catch-up; řada [100, NULL, 130, 150] dá 0, null, 0, 20.
  Daily (API `daily_totals`) objem mezery dál počítá, součet dne se nemění.
* Časová díra (#1774, Rozhodnuto 12. 11.: A+) — minuta se snapshotem, které
  nepředchází snapshot minuty − 1 (zamrzlý proces, ztracená minuta; sloupce
  díry jsou jen bary z backfillu). První sweep po probuzení nese objem z cache,
  čerstvý přijde až dalším sweepem ATM a křídel (ES 6. 11. 15:12 Σ 47 981,
  15:14 Σ 14 467). Sloupec díry nekreslí nic a per strike a strana založí
  kotvu; strike pak nekreslí, dokud objem kotvu nepřeroste, první změna jen
  posune referenci. Catch-up (restart) díru nedává a kotvy maže. Stav kotev se
  stejně jako maximum přepočte z platného prefixu, takže memo `upTo` platí dál.
* Minuta bez měřeného objemu (#1635) — žádný strike strany objem nenese (tasty
  fallback, díra ve sběru #459): strana minuty je null, ne 0. Panel ji kreslí
  jako mezeru s „—“, tichá minuta bez obchodů zůstává 0 (SPEC 3.7). Rozdělaná
  minuta (provizorní bar bez snapshotu, `isPending`) je 0: snapshot teprve přijde.
* Evo OI (#573) — Σ OI přes striky; minuta bez snapshotu drží schod

Cache se mutuje in-place — je to čistá memoizace (výsledek téhož vstupu),
opakované volání nad týmž stavem je no-op. */
function ensureDerived(
  inputs: ReplayInputs,
  hasSnapshot: (minuteIdx: number) => boolean,
  isCatchUp: (minuteIdx: number) => boolean,
  isPending: (minuteIdx: number) => boolean,
  isTimeGap: (minuteIdx: number) => boolean,
): DerivedSeriesCache {
  const minutes = inputs.minutes.length
  const stride = inputs.minuteCapacity
  const strikeCount = inputs.strikes.length
  const cache: DerivedSeriesCache = inputs.derived ?? {
    upTo: 0,
    maxPain: [],
    optVolCall: [],
    optVolPut: [],
    deltaFlowCall: [],
    deltaFlowPut: [],
    evoOiCall: [],
    evoOiPut: [],
  }
  if (cache.upTo >= minutes) return cache // platná cache: bez průchodu prefixem
  const timeGap = Array.from({ length: minutes }, (_, minuteIdx) => isTimeGap(minuteIdx))
  const catchUp = Array.from({ length: minutes }, (_, minuteIdx) => isCatchUp(minuteIdx))
  // Reference přírůstků a kotvy časové díry do prvního počítaného sloupce:
  // průchod platným prefixem stojí O(striky × minuty), řádově jako skládání gridu
  const { reference: callReference, anchors: callAnchors } = volumeState(
    inputs.callVolume,
    inputs.callVolumeKnown,
    strikeCount,
    stride,
    cache.upTo,
    timeGap,
    catchUp,
  )
  const { reference: putReference, anchors: putAnchors } = volumeState(
    inputs.putVolume,
    inputs.putVolumeKnown,
    strikeCount,
    stride,
    cache.upTo,
    timeGap,
    catchUp,
  )
  for (let minuteIdx = cache.upTo; minuteIdx < minutes; minuteIdx += 1) {
    const snapshot = hasSnapshot(minuteIdx)
    cache.maxPain[minuteIdx] = snapshot
      ? maxPainAt(
          inputs.strikes,
          (strikeIdx) => inputs.callOi[strikeIdx * stride + minuteIdx],
          (strikeIdx) => inputs.putOi[strikeIdx * stride + minuteIdx],
        )
      : null
    if (snapshot) {
      let call = 0
      let put = 0
      for (let strikeIdx = 0; strikeIdx < strikeCount; strikeIdx += 1) {
        const index = strikeIdx * stride + minuteIdx
        call += inputs.callOi[index]
        put += inputs.putOi[index]
      }
      cache.evoOiCall[minuteIdx] = call
      cache.evoOiPut[minuteIdx] = put
    } else {
      cache.evoOiCall[minuteIdx] = minuteIdx > 0 ? cache.evoOiCall[minuteIdx - 1] : 0
      cache.evoOiPut[minuteIdx] = minuteIdx > 0 ? cache.evoOiPut[minuteIdx - 1] : 0
    }
    const counted = !catchUp[minuteIdx]
    if (catchUp[minuteIdx]) {
      callAnchors.fill(Number.NaN)
      putAnchors.fill(Number.NaN)
    }
    const gap = timeGap[minuteIdx]
    let optVolCall = 0
    let optVolPut = 0
    let deltaFlowCall = 0
    let deltaFlowPut = 0
    let callMeasured = false
    let putMeasured = false
    for (let strikeIdx = 0; strikeIdx < strikeCount; strikeIdx += 1) {
      const index = strikeIdx * stride + minuteIdx
      // Minuta po mezeře v objemu (#1632): předchozí sloupec téhož striku bez
      // objemu. Minuta 0 dne předchůdce nemá — reference je tam NaN a první
      // výskyt dá 0 i tak (index − 1 by četl cizí řádek matice)
      if (inputs.callVolumeKnown[index] !== 0) {
        callMeasured = true
        const callIncrement = volumeIncrement(callReference, strikeIdx, inputs.callVolume[index])
        const callAfterGap = minuteIdx > 0 && inputs.callVolumeKnown[index - 1] === 0
        const callWaiting = gapBlocks(callAnchors, strikeIdx, inputs.callVolume[index], gap)
        if (counted && !callAfterGap && !callWaiting && callIncrement > 0) {
          optVolCall += callIncrement
          deltaFlowCall += callIncrement * Math.abs(inputs.callDelta[index])
        }
      }
      if (inputs.putVolumeKnown[index] !== 0) {
        putMeasured = true
        const putIncrement = volumeIncrement(putReference, strikeIdx, inputs.putVolume[index])
        const putAfterGap = minuteIdx > 0 && inputs.putVolumeKnown[index - 1] === 0
        const putWaiting = gapBlocks(putAnchors, strikeIdx, inputs.putVolume[index], gap)
        if (counted && !putAfterGap && !putWaiting && putIncrement > 0) {
          optVolPut += putIncrement
          deltaFlowPut += putIncrement * Math.abs(inputs.putDelta[index])
        }
      }
    }
    const pending = isPending(minuteIdx)
    cache.optVolCall[minuteIdx] = callMeasured || pending ? optVolCall : null
    cache.optVolPut[minuteIdx] = putMeasured || pending ? optVolPut : null
    cache.deltaFlowCall[minuteIdx] = callMeasured || pending ? deltaFlowCall : null
    cache.deltaFlowPut[minuteIdx] = putMeasured || pending ? deltaFlowPut : null
  }
  cache.upTo = minutes
  inputs.derived = cache
  return cache
}

/** Σ OI přes striky per minuta (#573); minuta bez snapshotu = předchozí hodnota. */
export function oiTotalSeries(
  oi: Float32Array,
  minutes: number,
  strikeCount: number,
  hasSnapshot: (minuteIdx: number) => boolean,
): number[] {
  const series = Array.from({ length: minutes }, () => 0)
  for (let minuteIdx = 0; minuteIdx < minutes; minuteIdx += 1) {
    if (!hasSnapshot(minuteIdx)) {
      series[minuteIdx] = minuteIdx > 0 ? series[minuteIdx - 1] : 0
      continue
    }
    let total = 0
    for (let strikeIdx = 0; strikeIdx < strikeCount; strikeIdx += 1) {
      total += oi[strikeIdx * minutes + minuteIdx]
    }
    series[minuteIdx] = total
  }
  return series
}

function finiteOrNull(value: number): number | null {
  return Number.isFinite(value) ? value : null
}

/** Kumulativ podílu objemu mimo tisk (#1007) z minutových přírůstků.

Řádky jsou řídké (jen minuty s přírůstkem objemu). Pro každou buňku
(strike × strana) jde kumulativ po sloupcích: sloupec bez řádku dědí
předchozí hodnotu, řádek s NULL (trade větev neběžela) nastaví NaN a ten se
dědí dál — od té minuty se podíl nedá poctivě říct. */
export function accumulatePrintVol(
  rows: Array<{
    minuteIdx: number | undefined
    strikeIdx: number | undefined
    right: 'C' | 'P'
    printed: number | null
    structured: number | null
  }>,
  target: {
    callPrinted: Float32Array
    putPrinted: Float32Array
    callStructured: Float32Array
    putStructured: Float32Array
  },
  strikeCount: number,
  capacity: number,
  minuteCount: number,
): void {
  // přírůstky per buňka; NaN = neznámý
  const incPrinted = new Float32Array(strikeCount * capacity * 2)
  const incStructured = new Float32Array(strikeCount * capacity * 2)
  for (const row of rows) {
    if (row.minuteIdx === undefined || row.strikeIdx === undefined) continue
    const cell = (row.right === 'C' ? 0 : strikeCount) * capacity + row.strikeIdx * capacity
    const at = cell + row.minuteIdx
    if (row.printed === null || row.structured === null) {
      incPrinted[at] = Number.NaN
      incStructured[at] = Number.NaN
    } else {
      incPrinted[at] += row.printed
      incStructured[at] += row.structured
    }
  }
  for (let side = 0; side < 2; side += 1) {
    const printed = side === 0 ? target.callPrinted : target.putPrinted
    const structured = side === 0 ? target.callStructured : target.putStructured
    for (let strikeIdx = 0; strikeIdx < strikeCount; strikeIdx += 1) {
      const base = strikeIdx * capacity
      const incBase = side * strikeCount * capacity + base
      let cumPrinted = 0
      let cumStructured = 0
      for (let minuteIdx = 0; minuteIdx < minuteCount; minuteIdx += 1) {
        cumPrinted += incPrinted[incBase + minuteIdx]
        cumStructured += incStructured[incBase + minuteIdx]
        printed[base + minuteIdx] = cumPrinted
        structured[base + minuteIdx] = cumStructured
      }
    }
  }
}

/** Podíl tisků na objemu buňky (#1007): printed / (printed + structured) v 0–1;
null = rozklad chybí (NaN) nebo nulový objem. Sdílí ho loader (OI zdi) i App (žebřík). */
export function outrightShareAt(
  printed: Float32Array | undefined,
  structured: Float32Array | undefined,
  index: number,
): number | null {
  if (!printed || !structured) return null
  const p = printed[index]
  const st = structured[index]
  if (!Number.isFinite(p) || !Number.isFinite(st)) return null
  const total = p + st
  return total > 0 ? Math.min(1, Math.max(0, p / total)) : null
}
