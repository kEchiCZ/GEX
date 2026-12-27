/** Denní setupy „Slabý závěr“ (#2113, ADR-0064 bod 1): klient `GET /daily-setups` a texty záložky.

Odpověď nese ES i NQ naráz a není vázaná na zobrazený instrument. Součty karty počítá
server čistými funkcemi enginu; tady se nic nesčítá, jen se čísla a stavy převádějí na text.
Tvar zrcadlí `api/src/gexlens_api/daily_setup_routes.py`. */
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

export function sharpeTooltip(series: DailySetupSeries): string {
  const sharpe = series.card.sharpe
  return [
    'Roční Sharpe denní řady:',
    '• průměr / směrodatná odchylka denních změn × √252',
    '• ± je směrodatná chyba odhadu',
    sharpe === null
      ? '• zatím nejde spočítat (řada bez rozptylu nebo kratší než 2 dny)'
      : `• t = ${sharpe.t.toFixed(2)}`,
    `• Sharpe z měření do 25. 11. 2026: ${series.measured_sharpe.toFixed(2)}`,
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
