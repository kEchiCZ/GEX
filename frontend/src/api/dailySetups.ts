/** Denní setupy „Slabý závěr“ (#2113, #2127, ADR-0064 bod 1): klient `GET /daily-setups` a texty záložky.

Odpověď nese ES i NQ naráz a není vázaná na zobrazený instrument. Součty karty v1, karet
tří pravidel v2 i srovnání skupin počítá server čistými funkcemi enginu; tady se nic nesčítá,
jen se čísla a stavy převádějí na text. Tvar zrcadlí `api/src/gexlens_api/daily_setup_routes.py`. */
import { API_BASE } from '../config'

export interface DailySetupStatus {
  /** `running` / `waiting` / `halted` (kódy v ADMIN-MANUAL kap. 5). */
  status: string
  reason: string | null
  detail: string | null
  /** Čas poslední vyhodnocené minuty. */
  evaluated_to: string | null
  updated_at: string | null
}

export interface DailySetupIncompleteDay {
  day: string
  minutes: number
  excluded: number
}

export interface DailySetupRoll {
  /** null = výchozí kontrakt záznamu, ne přepnutí. */
  old_contract: string | null
  new_contract: string
  detected_at: string | null
  boundary_ts: string | null
  gap: number | null
  excluded_minutes: number
  verified_through: string | null
  /** null = ověřování běží, hranice a mezera jsou prozatímní. */
  verified_at: string | null
  halt_reason: string | null
}

export interface DailySetupSharpe {
  sharpe: number
  error: number
  t: number
}

/** Karta řady: jen z uzavřených dnů; `trades` jsou uzavřené obchody. */
export interface DailySetupCard {
  trades: number
  unfilled: number
  win_rate: number | null
  sum_r: number
  mean_r: number | null
  sum_usd: number
  days: number
  max_drawdown: number
  worst_day: number | null
  sharpe: DailySetupSharpe | null
}

export type CheckpointState = 'open' | 'collapse' | 'proven' | 'rejected'

export interface DailySetupCheckpoint {
  day: string
  sessions: number
  /** false = v bodě se hodnotí jen kolaps. */
  verdict: boolean
  /** null = bod ještě nenastal, nebo řada dostala konečný stav v dřívějším bodě. */
  state: CheckpointState | null
}

export interface DailySetupSeries {
  variant: string
  definition: number
  card: DailySetupCard
  open_trades: number
  pending_signals: number
  /** Hodnota řady na konci posledního uzavřeného dne, otevřený obchod oceněný závěrem. */
  value_usd: number | null
  /** Měřítko: držení 1 mikra za stejné období. */
  hold_usd: number | null
  measured_sharpe: number
  checkpoints: DailySetupCheckpoint[]
}

/** Stav podmínky pravidla v2 u signálu; obchod v1 se stavem „platí“ pravidlo vzalo, se stavem
„neplatí“ vynechalo. */
export type ConditionState = 'holds' | 'fails' | 'no_data'

/** Pořadí skupin srovnání: vzalo, vynechalo, bez dat. */
export const CONDITION_STATES: ConditionState[] = ['holds', 'fails', 'no_data']

/** Skupina srovnání: uzavřené obchody v1 s daným stavem podmínky u signálu. */
export interface DailySetupGroup {
  trades: number
  sum_r: number
  mean_r: number | null
}

/** Karta pravidla v2: metriky karty v1 jen přes obchody, které pravidlo vzalo. Popis bez
verdiktu: nenese neprovedené signály, Sharpe z měření ani kontrolní body. */
export interface DailySetupRule {
  /** `v2_gamma` / `v2_put_wall` / `v2_max_pain`. */
  variant: string
  definition: number
  card: Omit<DailySetupCard, 'unfilled'>
  open_trades: number
  /** Hodnota řady pravidla na konci posledního uzavřeného dne; mimo jeho obchody se nemění. */
  value_usd: number | null
  /** Měřítko držení 1 mikra za stejné období, stejné jako u karty v1. */
  hold_usd: number | null
  comparison: Record<ConditionState, DailySetupGroup>
}

/** Stav jedné podmínky u signálu, jak ho úloha zapsala při uzavření dne signálu. */
export interface DailySetupCondition {
  variant: string
  definition: number
  /** `holds` / `fails` / `no_data`. */
  state: string
  /** Kód důvodu, jen u stavu `no_data`. */
  reason: string | null
  /** Přečtené hodnoty ve skutečných cenách kontraktu; null = žádný řádek se nepřečetl. */
  values: Record<string, number | null> | null
  /** Štítek přečteného řádku úrovní nebo logu. */
  row_ts: string | null
  /** Čas přečtení archivu OI (max pain dne s časem uzavření). */
  read_at: string | null
}

export interface DailySetupPositioning {
  /** Závěr dne signálu ve skutečné ceně kontraktu, ne v upravené ceně knihovny. */
  close: number
  rules: DailySetupCondition[]
}

export interface DailySetupTradeRoll {
  ts: string | null
  gap: number
}

export interface DailySetupTrade {
  variant: string
  definition: number
  symbol: string
  signal_day: string
  decided_at: string | null
  ibs: number
  atr: number
  stop: number
  /** `pending` / `open` / `closed` / `unfilled`. */
  status: string
  /** U neprovedeného signálu vstupní minuta, ne vstup. */
  entry_ts: string | null
  /** U neprovedeného signálu open vstupní minuty (jen u důvodu `stop`). */
  entry: number | null
  cost: number | null
  exit_ts: string | null
  exit: number | null
  /** Obchod: stop / rule / time; neprovedený signál: late / missing / stop. */
  reason: string | null
  rolls: DailySetupTradeRoll[]
  usd: number | null
  r: number | null
  /** true = náhled neuzavřeného dne: může se změnit a do karty nevstupuje. */
  provisional: boolean
  /** Stav podmínek pravidel v2 u signálu; chybí, když je API starší než záložka (#2127). */
  positioning?: DailySetupPositioning
}

export interface DailySetupSymbol {
  symbol: string
  micro: string
  point_usd: number
  /** Text chyby vadného záznamu; symbol má pak jen `status` a prázdné řady. */
  error: string | null
  /** null = úloha o symbolu ještě nic nezapsala. */
  status: DailySetupStatus | null
  closed_day: string | null
  days: number
  incomplete_days: DailySetupIncompleteDay[]
  missing_days: string[]
  rolls: DailySetupRoll[]
  series: DailySetupSeries[]
  /** Karty tří pravidel v2; chybí, když je API starší než záložka (#2127). */
  rules?: DailySetupRule[]
  trades: DailySetupTrade[]
}

export interface DailySetupsPayload {
  /** false = tabulky záznamu na tomto stroji nejsou (úloha enginu ještě neběžela). */
  recorded: boolean
  measurement_start: string
  symbols: DailySetupSymbol[]
}

/** Záznam denních setupů; null = server ho nedodal (chyba se ukáže, nic se nedopočítává). */
export async function fetchDailySetups(): Promise<DailySetupsPayload | null> {
  try {
    const response = await fetch(`${API_BASE}/daily-setups`)
    if (!response.ok) return null
    const payload = (await response.json()) as Partial<DailySetupsPayload> | null
    if (!payload || typeof payload.recorded !== 'boolean' || !Array.isArray(payload.symbols)) {
      return null
    }
    return payload as DailySetupsPayload
  } catch {
    return null
  }
}

// ── formát ───────────────────────────────────────────────────────────────────

/** Obchodní den ze serveru („2026-11-27“ → „27. 11. 2026“), bez závislosti na zóně prohlížeče. */
export function formatDay(iso: string): string {
  const [year, month, day] = iso.split('-').map(Number)
  return `${day}. ${month}. ${year}`
}

/** Okamžik v čase prohlížeče („30. 11. 2026 0:00“); null nebo vadná hodnota = „—“. */
export function formatMinute(iso: string | null): string {
  if (iso === null) return '—'
  const date = new Date(iso)
  if (Number.isNaN(date.getTime())) return '—'
  const minutes = String(date.getMinutes()).padStart(2, '0')
  const day = `${date.getDate()}. ${date.getMonth() + 1}. ${date.getFullYear()}`
  return `${day} ${date.getHours()}:${minutes}`
}

export function formatPrice(value: number | null): string {
  return value === null ? '—' : value.toFixed(2)
}

/** Číslo se znaménkem; nula (i zaokrouhlená) bez znaménka, ať nevypadá jako zisk. */
export function formatSigned(value: number | null, digits = 2): string {
  if (value === null) return '—'
  const text = value.toFixed(digits)
  if (Number(text) === 0) return (0).toFixed(digits)
  return value > 0 ? `+${text}` : text
}

/** USD se znaménkem na centy („+21.28 $“). */
export function formatUsd(value: number | null): string {
  return value === null ? '—' : `${formatSigned(value)} $`
}

export function formatSharpe(sharpe: DailySetupSharpe | null): string {
  if (sharpe === null) return '—'
  return `${sharpe.sharpe.toFixed(2)} ± ${sharpe.error.toFixed(2)}`
}

/** Total GEX se znaménkem a řádem („+1.50 mld“); podmínka čte jen jeho znaménko. */
export function formatGex(value: number | null): string {
  if (value === null) return '—'
  const abs = Math.abs(value)
  if (abs >= 1e9) return `${formatSigned(value / 1e9)} mld`
  if (abs >= 1e6) return `${formatSigned(value / 1e6)} mil.`
  return formatSigned(value, 0)
}

// ── stav symbolu ─────────────────────────────────────────────────────────────

export type StatusTone = 'none' | 'running' | 'waiting' | 'halted'

export interface StatusText {
  tone: StatusTone
  /** Krátký stav: „běží“, „čeká: …“, „stojí: …“. */
  label: string
  /** Podrobnost z úlohy (chyba čtení historie, důvod stání); null = žádná. */
  detail: string | null
  /** Co z toho plyne pro pokračování záznamu; null = nic k doplnění. */
  note: string | null
}

const WAIT_REASON_LABELS: Record<string, string> = {
  no_pipeline: 'pipeline symbolu neběží, neví se, který kontrakt se měří',
  no_contract: 'pipeline nezná expiraci svého front kontraktu',
  startup_backfill: 'běží startovní doplnění barů',
  roll_verification: 'ověření přepnutí kontraktu (historie z IBKR)',
}

export function formatIbs(value: number): string {
  // Tři místa: signál žádá IBS pod 0,2 a 0,196 by se na dvě místa ukázalo jako 0.20
  return value.toFixed(3)
}

/** Stojící záznam se sám nerozjede (rozhodnutí vlastníka 26. 12. 2026, ADR-0064 bod 5). */
export const HALTED_ROLL_NOTE =
  'Záznam se sám nerozjede. Rozjede ho jen session na výzvu vlastníka, po dohledání příčiny.'

const HALTED_ERROR_NOTE =
  'Úloha vyhodnocení při dalším běhu zkusí znovu; dokud chyba trvá, záznam stojí.'

export function statusText(status: DailySetupStatus | null, unreadable = false): StatusText {
  if (status === null && unreadable) {
    // Chyba symbolu bez stavu: API stav nepřečetlo, neznamená to „úloha nic nezapsala“
    return { tone: 'halted', label: 'stav symbolu nejde přečíst', detail: null, note: null }
  }
  if (status === null) {
    return {
      tone: 'none',
      label: 'úloha o symbolu ještě nic nezapsala',
      detail: null,
      note: null,
    }
  }
  const reason = status.reason
  if (status.status === 'running') {
    return { tone: 'running', label: 'běží', detail: status.detail, note: null }
  }
  if (status.status === 'waiting') {
    const text = reason === null ? 'důvod neuveden' : (WAIT_REASON_LABELS[reason] ?? reason)
    return { tone: 'waiting', label: `čeká: ${text}`, detail: status.detail, note: null }
  }
  if (status.status === 'halted') {
    if (reason === 'roll') {
      return {
        tone: 'halted',
        label: 'stojí: přepnutí kontraktu nejde vyhodnotit',
        detail: status.detail,
        note: HALTED_ROLL_NOTE,
      }
    }
    if (reason === 'error') {
      return {
        tone: 'halted',
        label: 'stojí: vyhodnocení symbolu spadlo',
        detail: status.detail,
        note: HALTED_ERROR_NOTE,
      }
    }
    return {
      tone: 'halted',
      label: `stojí: ${reason ?? 'důvod neuveden'}`,
      detail: status.detail,
      note: null,
    }
  }
  // Stav, který tato verze UI nezná: ukázat kód, nic nedomýšlet
  return {
    tone: 'waiting',
    label: reason === null ? status.status : `${status.status}: ${reason}`,
    detail: status.detail,
    note: null,
  }
}

// ── knihovna obchodů ─────────────────────────────────────────────────────────

const TRADE_STATUS_LABELS: Record<string, string> = {
  pending: 'čeká na vstup',
  open: 'otevřený',
  closed: 'uzavřený',
  unfilled: 'neprovedený',
}

export function tradeStatusLabel(trade: DailySetupTrade): string {
  return TRADE_STATUS_LABELS[trade.status] ?? trade.status
}

const EXIT_REASON_LABELS: Record<string, string> = {
  stop: 'stop',
  rule: 'pravidlo',
  time: 'čas',
}

const UNFILLED_REASON_LABELS: Record<string, string> = {
  late: 'pozdní rozhodnutí',
  missing: 'vstupní minuta chybí',
  stop: 'open na stopu nebo pod ním',
}

/** Důvod výstupu obchodu nebo důvod, proč signál nevstoupil; „—“ bez důvodu. */
export function tradeReasonLabel(trade: DailySetupTrade): string {
  if (trade.reason === null) return '—'
  const labels = trade.status === 'unfilled' ? UNFILLED_REASON_LABELS : EXIT_REASON_LABELS
  return labels[trade.reason] ?? trade.reason
}

/** Buňka Vstup: u obchodu čas a cena, u signálu bez vstupu jen vstupní minuta (a její open). */
export function tradeEntryText(trade: DailySetupTrade): string {
  if (trade.status === 'open' || trade.status === 'closed') {
    return `${formatMinute(trade.entry_ts)} · ${formatPrice(trade.entry)}`
  }
  if (trade.entry_ts === null) return '—'
  const open = trade.entry === null ? '' : ` · open ${formatPrice(trade.entry)}`
  return `vstupní minuta ${formatMinute(trade.entry_ts)}${open}`
}

export function tradeExitText(trade: DailySetupTrade): string {
  if (trade.exit_ts === null && trade.exit === null) return '—'
  return `${formatMinute(trade.exit_ts)} · ${formatPrice(trade.exit)}`
}

/** Přepnutí kontraktu uvnitř obchodu („roll +63.50 b“); prázdné bez rollu. */
export function tradeRollsText(trade: DailySetupTrade): string {
  return trade.rolls.map((roll) => `roll ${formatSigned(roll.gap)} b`).join(', ')
}

// ── pravidla v2: stav podmínek u signálu a srovnání skupin (#2127) ───────────

const RULE_LABELS: Record<string, string> = {
  v2_gamma: 'kladný gamma režim řetězu dalšího dne',
  v2_put_wall: 'závěr nad put wall dne',
  v2_max_pain: 'max pain dalšího dne nad závěrem',
}

const RULE_SHORT_LABELS: Record<string, string> = {
  v2_gamma: 'gamma',
  v2_put_wall: 'put wall',
  v2_max_pain: 'max pain',
}

/** Podmínka pravidla slovy; pravidlo, které UI nezná, se ukáže kódem. */
export function ruleLabel(variant: string): string {
  return RULE_LABELS[variant] ?? variant
}

export function ruleShortLabel(variant: string): string {
  return RULE_SHORT_LABELS[variant] ?? variant
}

const CONDITION_STATE_LABELS: Record<string, string> = {
  holds: 'platí',
  fails: 'neplatí',
  no_data: 'bez dat',
}

/** Skupina srovnání podle stavu podmínky u signálu. */
export const GROUP_LABELS: Record<ConditionState, string> = {
  holds: 'vzalo',
  fails: 'vynechalo',
  no_data: 'bez dat',
}

/** Důvody stavu „bez dat“ slovy definice v2 (`docs/research/2039-denni-setup-slaby-zaver-v2.md`). */
const NO_DATA_REASON_LABELS: Record<string, string> = {
  no_chain: 'řetěz se nesleduje',
  no_partition: 'bez partice dne',
  no_row: 'žádný řádek před časem čtení',
  stale: 'řádek starší než 15 minut',
  empty_profile: 'prázdný profil',
  no_level: 'řádek bez úrovně',
  no_archive: 'archiv OI řetěz nenese',
  roll: 'hranice rollu mezi řádkem a závěrem',
}

/** Stav podmínky slovy, u „bez dat“ s důvodem; neznámý kód se ukáže doslova. */
export function conditionStateText(condition: DailySetupCondition): string {
  if (condition.state !== 'no_data') {
    return CONDITION_STATE_LABELS[condition.state] ?? condition.state
  }
  const reason = condition.reason
  const text = reason === null ? 'důvod neuveden' : (NO_DATA_REASON_LABELS[reason] ?? reason)
  return `bez dat: ${text}`
}

/** Přečtené hodnoty podmínky (skutečné ceny kontraktu); prázdné, když se nic nepřečetlo. */
export function conditionValuesText(condition: DailySetupCondition): string {
  const values = condition.values
  if (values === null) return ''
  if (condition.variant === 'v2_gamma') {
    // Chybějící flip nejsou chybějící data: režim pak určí znaménko total GEX
    const flip = values.flip ?? null
    const flipText = flip === null ? 'flip není' : `flip ${formatPrice(flip)}`
    return `${flipText}, total GEX ${formatGex(values.total_gex ?? null)}`
  }
  if (condition.variant === 'v2_put_wall') return `put wall ${formatPrice(values.put_wall ?? null)}`
  if (condition.variant === 'v2_max_pain') return `max pain ${formatPrice(values.max_pain ?? null)}`
  return Object.entries(values)
    .map(([name, value]) => `${name} ${value === null ? '—' : value}`)
    .join(', ')
}

/** Z čeho a z kdy stav je: štítek přečteného řádku, nebo čas přečtení archivu OI. */
export function conditionSourceText(condition: DailySetupCondition): string {
  if (condition.row_ts !== null) return `řádek ${formatMinute(condition.row_ts)}`
  if (condition.read_at !== null) return `archiv OI čten ${formatMinute(condition.read_at)}`
  return ''
}

// ── kontrolní body ───────────────────────────────────────────────────────────

const CHECKPOINT_STATE_LABELS: Record<CheckpointState, string> = {
  open: 'otevřené',
  collapse: 'kolaps',
  proven: 'kladná hrana doložena',
  rejected: 'výkon z měření zamítnut',
}

/** Stav řady v kontrolním bodě; `closedDay` = poslední uzavřený den symbolu. */
export function checkpointStateLabel(
  checkpoint: DailySetupCheckpoint,
  closedDay: string | null,
): string {
  if (checkpoint.state !== null) return CHECKPOINT_STATE_LABELS[checkpoint.state]
  // ISO dny jdou porovnat jako text
  if (closedDay === null || closedDay < checkpoint.day) return 'ještě nenastal'
  return 'nehodnotí se (konečný stav padl dřív)'
}

// ── tooltipy (odrážky a \n, vzor ivRankTooltip) ──────────────────────────────

export const MEASURED_ONLY_TOOLTIP = [
  'Denní setup je jen měřený (ADR-0064, ADR-0038):',
  '• stop je vždy nad rozpočtem rizika, proto není obchodovatelný setup',
  '• bez upozornění, bez stádií a brány, nepočítá se do brzd',
  '• součty se nemíchají se souhrnem Přehledu ani s Knihovnou',
  '• USD jsou skutečné za 1 mikro kontrakt po nákladech, ne ×10',
].join('\n')

export const STATUS_TOOLTIP = [
  'Stav záznamu symbolu:',
  '• běží = úloha enginu symbol sleduje; den vyhodnotí po jeho skončení',
  '• minuty neuzavřeného dne prochází jen s čekajícím signálem nebo otevřeným obchodem, nejvýš po 5 minutách',
  '• čeká = úloha zatím nemá, co potřebuje; pokračuje sama, až to bude',
  '• stojí kvůli přepnutí kontraktu = sám se nerozjede, rozjede ho jen session na výzvu vlastníka',
  '• stojí kvůli chybě = úloha to zkouší znovu při každém běhu',
  '• vyhodnoceno do = poslední minuta, kterou úloha prošla; bez signálu a obchodu je to konec posledního uzavřeného dne',
].join('\n')

export const TRADES_TOOLTIP = [
  'Obchody karty:',
  '• počet = uzavřené obchody z uzavřených dnů',
  '• neprovedený signál není obchod a do součtů nevstupuje',
  '• otevřený obchod a čekající signál jsou vypsané zvlášť',
].join('\n')

export const R_TOOLTIP = [
  'R uzavřených obchodů:',
  '• R = USD obchodu po nákladech / riziko od vstupu ke stopu',
  '• Σ R je součet, Ø R průměr na obchod',
].join('\n')

export const VALUE_TOOLTIP = [
  'Hodnota řady na konci posledního uzavřeného dne:',
  '• USD za 1 mikro po nákladech od začátku měření',
  '• otevřený obchod je oceněný závěrem dne',
  '• uzavřené = jen součet uzavřených obchodů',
].join('\n')

export const HOLD_TOOLTIP = [
  'Měřítko držení:',
  '• 1 mikro držené od začátku měření do posledního uzavřeného dne',
  '• stejné období a stejné bary jako řada setupu',
  '• bez nákladů',
].join('\n')

export const DRAWDOWN_TOOLTIP = [
  'Z denní řady (všechny obchodní dny, otevřený obchod oceněný závěrem):',
  '• největší propad = nejhlubší pokles pod dosavadní vrchol, vrchol se počítá od nuly',
  '• nejhorší den = největší denní ztráta',
].join('\n')

/** `measuredSharpe` null = karta pravidla v2: Sharpe z měření ani verdikt nemá. */
export function sharpeTooltip(
  sharpe: DailySetupSharpe | null,
  measuredSharpe: number | null,
): string {
  return [
    'Roční Sharpe denní řady:',
    '• průměr / směrodatná odchylka denních změn × √252',
    '• ± je směrodatná chyba odhadu',
    sharpe === null
      ? '• zatím nejde spočítat (řada bez rozptylu nebo kratší než 2 dny)'
      : `• t = ${sharpe.t.toFixed(2)}`,
    measuredSharpe === null
      ? '• pravidlo v2 nemá Sharpe z měření ani verdikt, číslo je popis'
      : `• Sharpe z měření do 25. 11. 2026: ${measuredSharpe.toFixed(2)}`,
    '• se Sharpe setupů v Přehledu nejde srovnat (jiná denní řada)',
  ].join('\n')
}

export const CHECKPOINTS_TOOLTIP = [
  'Kontrolní body řady (závazné je datum):',
  '• kolaps = t pod −1,96, hodnotí se v každém bodě',
  '• doloženo / zamítnuto se hodnotí jen v bodech s verdiktem',
  '• stav je výpočet z denní řady; jako verdikt platí, až má každá výhrada k datům zapsanou příčinu',
  '• žádný verdikt není svolení obchodovat',
].join('\n')

export const PRICES_TOOLTIP = [
  'Ceny v knihovně:',
  '• jsou upravené o mezery přepnutí kontraktu, jak je drží záznam',
  '• od prvního přepnutí kontraktu se proto od cen v grafu liší o součet mezer',
  '• dokud přepnutí není ověřené, hranice a mezera jsou prozatímní',
].join('\n')

export const PROVISIONAL_TOOLTIP = [
  'Náhled neuzavřeného dne:',
  '• řádek se do uzavření dne může změnit',
  '• do karty nevstupuje, karta je jen z uzavřených dnů',
].join('\n')

export const UNFILLED_TOOLTIP = [
  'Neprovedený signál:',
  '• pozdní rozhodnutí = den signálu se uzavřel až ve vstupní minutě nebo po ní',
  '• vstupní minuta chybí = minuta vstupu není v datech nebo je vyřazená',
  '• open na stopu nebo pod ním = vstupní minuta otevřela na stopu nebo níž',
  '• čas ve sloupci Vstup je vstupní minuta, ne vstup',
].join('\n')

export const EXIT_TOOLTIP = [
  'Důvod výstupu:',
  '• stop = minimum minuty na stopu nebo pod ním (stop je 2,5× denní ATR pod závěrem dne signálu)',
  '• pravidlo = open po dni s IBS nad 0,5',
  '• čas = open po druhém dni s barem od vstupu',
].join('\n')

export function usdTooltip(trade: DailySetupTrade, micro: string): string {
  return [
    `USD za 1 ${micro} po nákladech:`,
    trade.cost === null ? '• náklad obchodu záznam nenese' : `• náklad ${trade.cost.toFixed(2)} $`,
    '• R = USD / riziko od vstupu ke stopu',
    '• jen u uzavřeného obchodu',
  ].join('\n')
}

export const CAVEATS_TOOLTIP = [
  'Výhrady k datům:',
  '• bar s příznakem = den, kterému chybějí nebo byly vyřazeny minuty',
  '• den bez baru = obchodní den bez použitelných minut',
  '• patří sem i dny historie pro ATR před začátkem měření',
].join('\n')

// ── tooltipy pravidel v2 (#2127) ─────────────────────────────────────────────

export const RULES_TOOLTIP = [
  'Pravidla v2 (výběry z obchodů v1):',
  '• pravidlo vezme obchod v1, jen když jeho podmínka u signálu platí',
  '• obchod pravidla je tentýž obchod jako ve v1: stejný vstup, stop, výstup i náklad',
  '• stav podmínky se zapisuje při uzavření dne signálu a později se nemění',
  '• karty jsou popis: pravidla nemají verdikt ani kontrolní body',
  '• žádné pravidlo není svolení obchodovat',
].join('\n')

const RULE_TOOLTIPS: Record<string, string[]> = {
  v2_gamma: [
    '• čte úrovně řetězu s expirací další obchodní den ke konci obchodování dne signálu',
    '• platí, když je závěr dne na flipu nebo nad ním; bez flipu, když je total GEX kladný',
    '• přečtený řádek smí být nejvýš 15 minut starý, jinak je stav bez dat',
  ],
  v2_put_wall: [
    '• čte put wall řetězu dne signálu před US openem (9:30 ET)',
    '• platí, když je závěr dne nad put wall; závěr přesně na zdi neplatí',
    '• přečtený řádek smí být nejvýš 15 minut starý, jinak je stav bez dat',
  ],
  v2_max_pain: [
    '• čte max pain řetězu s expirací další obchodní den',
    '• běžně z archivu OI ve chvíli, kdy úloha den uzavírá',
    '• den, který skončil před prvním během úlohy (zpětný dopočet od 27. 11. 2026): z minutového logu ke konci obchodování',
    '• platí, když je max pain nad závěrem dne',
  ],
}

export function ruleTooltip(variant: string): string {
  return [
    `${variant}: ${ruleLabel(variant)}`,
    ...(RULE_TOOLTIPS[variant] ?? []),
    '• karta počítá jen obchody v1, které pravidlo vzalo',
  ].join('\n')
}

export const RULE_TRADES_TOOLTIP = [
  'Obchody pravidla:',
  '• uzavřené obchody v1, u jejichž signálu podmínka platila',
  '• otevřený obchod, který pravidlo vzalo, je vypsaný zvlášť',
  '• neprovedený signál není obchod žádného pravidla',
].join('\n')

export const RULE_VALUE_TOOLTIP = [
  'Hodnota řady pravidla na konci posledního uzavřeného dne:',
  '• jen obchody, které pravidlo vzalo; v ostatních dnech se nemění',
  '• otevřený obchod je oceněný závěrem dne',
  '• uzavřené = jen součet uzavřených obchodů, které pravidlo vzalo',
  '• USD za 1 mikro po nákladech',
].join('\n')

export const COMPARISON_TOOLTIP = [
  'Srovnání uzavřených obchodů v1 podle stavu podmínky u signálu:',
  '• vzalo = podmínka platila',
  '• vynechalo = podmínka neplatila',
  '• bez dat = podmínku nešlo vyhodnotit; pravidlo obchod nevzalo, mezi vynechané ale nepatří',
  '• počty tří skupin dávají dohromady počet obchodů karty v1',
  '• otevřený obchod výsledek nemá, do skupiny přibude po uzavření',
  '• neprovedený signál není obchod a není v žádné skupině',
  '• je to popis, ne kritérium',
].join('\n')

/** Tooltip buňky se stavem podmínek: plný výpis s hodnotami a tím, z čeho se četlo. */
export function positioningTooltip(positioning: DailySetupPositioning): string {
  return [
    'Stav podmínek pravidel v2 u signálu:',
    `• závěr dne signálu ${formatPrice(positioning.close)}`,
    ...positioning.rules.map((condition) => {
      const parts = [conditionValuesText(condition), conditionSourceText(condition)].filter(
        (part) => part !== '',
      )
      const detail = parts.length > 0 ? ` (${parts.join('; ')})` : ''
      return `• ${condition.variant}: ${conditionStateText(condition)}${detail}`
    }),
    '• závěr a úrovně jsou ve skutečných cenách kontraktu, ostatní sloupce v cenách upravených o mezery přepnutí',
    '• zapsáno při uzavření dne signálu, později se nemění',
  ].join('\n')
}
