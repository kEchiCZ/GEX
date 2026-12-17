/** Ranní briefing (#674): plán dne na jedné obrazovce před US openem.

Čistá kompozice existujících dat (žádný nový výpočet): režim gammy + úrovně,
včerejší settle + overnight rozsah, dnešní odpad gammy (#576), Forward GEX
útesy týdne (#519), makro kalendář dne, ΔOI přes noc, stav sentimentu per
instrument. Tlačítko ☀ předvyplní ranní plán deníku (#673).
*/
import { Fragment, useCallback, useEffect, useMemo, useRef, useState } from 'react'
import type { ReactNode } from 'react'
import {
  VOL_BUCKET_LABELS,
  barsRange,
  briefingToPlanText,
  fetchBars,
  fetchCandlesByTimeframe,
  fetchCliffPrevious,
  fetchCliffToday,
  fetchEmRespectSummary,
  fetchIvRankLatest,
  fetchLevelsSeries,
  fetchOiDelta,
  fetchStoredVerdict,
  fetchTypicalReactions,
  fetchVolRegimeLatest,
  gammaRegimeLabel,
  IVR_PRIMARY_HIDDEN_BY,
  ivRankPrimary,
  ivRankTooltip,
  premiumLabel,
  premiumReading,
  premiumTooltip,
  latestLevels,
  previousSessionRange,
  usOpenMs,
  verdictCard,
} from '../api/briefing'
import type { BarRow, CliffPrevious, CliffToday, EmRespectSummary, IvRankRow, LevelsRow, OiDeltaSummary, RangeSummary, StoredVerdictResult, VolRegimeRow } from '../api/briefing' // prettier-ignore
import { fetchTendency } from '../api/tendency'
import { VERDICT_LABELS, newsExpectations, turnLevels, verdictSummary } from '../instrument/daysummary' // prettier-ignore
import type { TypicalReaction } from '../instrument/daysummary'
import { computeReferenceLevels } from '../instrument/referencelevels'
import type { ExpectedMove } from '../instrument/expectedmove'
import { categoryGlyph, fetchSentimentState, fetchUpcoming, isHighImpact } from '../api/news'
import type { NewsRow, SentimentStateInfo } from '../api/news'
import { useGexForward } from '../hooks/useGexForward'
import { fetchScenarios } from '../api/scenarios'
import {
  OPTION_PLAN_ACCOUNT_KEY,
  OPTION_PLAN_MAX_LOSS_KEY,
  OPTION_PLAN_SCENARIO_SYMBOL,
  accountValueSet,
  fetchOptionPlans,
} from '../api/optionPlans'
import type { OptionPlanRow, OptionPlansResult } from '../api/optionPlans'
import { fetchSettings } from '../api/settings'
import { contractCode, nextContractCode, shortDate } from '../api/calendar'
import type { ExpiryPhase } from '../api/calendar'
import { API_BASE } from '../config'
import { apiWrite } from '../api/write'
import { useCanWrite } from '../state/role'
import { useExpiryCalendar } from './ExpiryPhaseChip'
import { symbolRoot } from '../instrument/ticker'
import { magnetGlyph, magnetLevel, magnetSentence } from '../instrument/magnet'
import { expiryCountdown, expirySettleUtc } from '../instrument/expiry'
import { morningChecklist } from '../instrument/morningcheck'
import { MorningChecklistCard } from './MorningChecklistCard'
import { CoachWatchCard } from './CoachWatchCard'
import type { Scenario } from '../api/scenarios'
import { ScenarioCard } from './ScenarioCard'
import { OptionPlanCard } from './OptionPlanCard'
import { TIMEFRAME_LABELS, assessTrends, directionLabel } from '../instrument/trend'
import type { Candle, TimeframeKey } from '../instrument/trend'
import { previousTradingSessionIso, sessionDateIso } from '../instrument/tz'
import { useAppState } from '../state/AppState'

const REFRESH_MS = 60_000
/** Instrumenty se stavem sentimentu — per symbol od ADR-0026. */
const SENTIMENT_SYMBOLS = ['ES', 'NQ'] as const
/** Tooltip verdiktu dne — odrážky a odřádkování (vzor `ivRankTooltip`). */
const VERDICT_TOOLTIP = [
  'Verdikt dne = hlasování s pevnými vahami (ADR-0035 §3), heuristika:',
  '• počítá a ukládá ho engine pro každou obchodní seanci a symbol (#1595)',
  '• Briefing ukazuje uložený řádek — nic nepočítá ani neposílá',
  '• od US openu je zmrazený; vyhodnotí se proti pohybu open → settle (Stats, #1091)',
  '• každý hlas níže nese důvod; „bez dat" = složka nehlasovala',
].join('\n')

function formatCountdown(msLeft: number): string {
  if (msLeft <= 0) return 'US seance běží'
  const minutes = Math.floor(msLeft / 60_000)
  const hours = Math.floor(minutes / 60)
  return hours > 0 ? `US open za ${hours} h ${minutes % 60} min` : `US open za ${minutes} min`
}

function formatSigned(value: number): string {
  const rounded = Math.round(value)
  return `${rounded >= 0 ? '+' : ''}${rounded.toLocaleString('cs-CZ')}`
}

/** Scénáře dne (#1173): otevřené (termín ≥ dnes) a poslední vyhodnocené.

Pod scénářem NQ je plán opce QQQ, který z něj vznikl (F5a #1746, Rozhodnuto 18. 11. Q2 A,
upřesněno 19. 11. na C): u otevřeného scénáře celá karta, u vyhodnoceného jeden řádek, který jde
rozbalit na celou kartu. Nejnovější plán, jehož scénář tu není (smazaný, starší, nenačtené
scénáře), se ukáže zvlášť sbalený, nezmizí. Plány, Settings a u NQ i scénáře se načtou
znovu jen po alertu plánu přes WS (`planAlertKey`; s plánem v 9:15 vzniká i scénář), polling ne
(Q1 B). Ze scénáře ES plán nevzniká (#1790). */
function ScenarioBlock({ symbol, planAlertKey }: { symbol: string; planAlertKey: string }) {
  const [rows, setRows] = useState<Scenario[]>([])
  const planned = symbol === OPTION_PLAN_SCENARIO_SYMBOL
  const planKey = planned ? planAlertKey : ''
  const [plans, setPlans] = useState<{ result: OptionPlansResult; loadedAt: number } | null>(null)
  // null = Settings se nenačetly; hodnoty účtu se jen testují, nezobrazují
  const [accountMissing, setAccountMissing] = useState<boolean | null>(false)
  useEffect(() => {
    let cancelled = false
    void fetchScenarios(symbol, 20).then((items) => {
      if (!cancelled) setRows(items)
    })
    return () => {
      cancelled = true
    }
  }, [symbol, planKey])
  useEffect(() => {
    if (!planned) return
    let cancelled = false
    void fetchOptionPlans(10).then((result) => {
      if (!cancelled) setPlans({ result, loadedAt: Date.now() })
    })
    fetchSettings()
      .then((values) => {
        if (cancelled) return
        const set =
          accountValueSet(values[OPTION_PLAN_ACCOUNT_KEY]) &&
          accountValueSet(values[OPTION_PLAN_MAX_LOSS_KEY])
        setAccountMissing(!set)
      })
      .catch(() => {
        if (!cancelled) setAccountMissing(null)
      })
    return () => {
      cancelled = true
    }
  }, [planned, planKey])
  const open = rows.filter((row) => row.evaluated_at === null)
  const recent = rows.filter((row) => row.evaluated_at !== null).slice(0, 3)
  const planList = planned && plans?.result.ok ? plans.result.plans : []
  const newest = planList[0]
  const card = (plan: OptionPlanRow, compact: boolean) => (
    <OptionPlanCard
      plan={plan}
      compact={compact}
      accountMissing={accountMissing}
      loadedAt={plans?.loadedAt ?? null}
    />
  )
  const planOf = (scenario: Scenario) => {
    const plan = planList.find((item) => item.scenario_id === scenario.id)
    return plan ? card(plan, scenario.evaluated_at !== null) : null
  }
  const shown = new Set([...open, ...recent].map((row) => row.id))
  const orphan =
    newest && !shown.has(newest.scenario_id) ? (
      <>
        <p className="muted" data-testid="option-plan-orphan">
          Plán opce QQQ ke scénáři #{newest.scenario_id}, který tu není (smazaný, starší, nebo se
          scénáře nenačetly):
        </p>
        {card(newest, true)}
      </>
    ) : null
  const planNote = planned ? (
    plans !== null && !plans.result.ok ? (
      <p className="option-plan-error" role="alert" data-testid="option-plan-list-error">
        Plány opce QQQ se nenačetly: {plans.result.error}
      </p>
    ) : null
  ) : (
    <p className="muted" data-testid="option-plan-other-symbol">
      Plán opce QQQ vzniká zatím jen ze scénáře dne {OPTION_PLAN_SCENARIO_SYMBOL}. Ze scénáře{' '}
      {symbol} nevzniká, výběr instrumentů je zadání #1790.
    </p>
  )
  if (open.length === 0 && recent.length === 0) {
    return (
      <>
        <p className="muted">
          Žádný scénář. Automatický scénář dne vzniká z verdiktu dne ~15 minut před US openem (jen
          při verdiktu long/short a existující úrovni obratu ve směru; #1173). Vlastní cestu
          nakresli na živém grafu (šipka/freehand) a ulož ji tlačítkem ✎ Scénář — po termínu se
          vyhodnotí sama.
        </p>
        {orphan}
        {planNote}
      </>
    )
  }
  return (
    <>
      {open.map((row) => (
        <Fragment key={row.id}>
          <ScenarioCard scenario={row} />
          {planOf(row)}
        </Fragment>
      ))}
      {recent.length > 0 && <p className="muted">Poslední vyhodnocené</p>}
      {recent.map((row) => (
        <Fragment key={row.id}>
          <ScenarioCard scenario={row} compact />
          {planOf(row)}
        </Fragment>
      ))}
      {orphan}
      {planNote}
    </>
  )
}

/** Karta „Expirační týden" (#1189): jen v roll/OPEX/expiry/post fázi — co se
děje a co to znamená pro obchodování (článek 15. 9. 2026, ADR-0039). */
/** Roll týden (#1217, varianta C): denní 0DTE do pátku běží na dobíhajícím
kontraktu, který v řetězu nového frontu není — aplikace u něj ukáže jen
heatmapu. Pinovaný ticker (`ESU6`, #1191) dá celý řetěz, zdi i cenu v jeho rámci. */
export function PinnedContractHint({
  root,
  code,
  next,
}: {
  root: string
  code: string
  next: string
}) {
  const ticker = `${root}${code}`
  const [state, setState] = useState<'idle' | 'busy' | 'added' | 'exists' | 'error'>('idle')
  const write = useCanWrite()
  const add = async () => {
    setState('busy')
    try {
      const response = await apiWrite(`${API_BASE}/watchlist`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ symbol: ticker }),
      })
      setState(response.status === 409 ? 'exists' : response.ok ? 'added' : 'error')
    } catch {
      setState('error')
    }
  }
  return (
    <li data-testid="pinned-contract-hint">
      <b>0DTE tohoto týdne:</b> denní expirace do pátku běží na dobíhajícím {code} — v řetězu {next}{' '}
      nejsou, u tickeru {root} tak mají jen heatmapu bez zdí a úrovní. Zdi a cenu v jeho rámci dá
      pinovaný ticker <code>{ticker}</code>.{' '}
      {state === 'added' ? (
        <span>Přidáno do watchlistu — engine ho založí do minuty.</span>
      ) : state === 'exists' ? (
        <span>Už je ve watchlistu.</span>
      ) : state === 'error' ? (
        <span role="alert">Přidání selhalo — zkus to v sidebaru.</span>
      ) : (
        <button
          type="button"
          className="chip"
          onClick={() => void add()}
          disabled={state === 'busy' || !write.canWrite}
          title={write.title}
        >
          Přidat {ticker}
        </button>
      )}
    </li>
  )
}

function ExpiryWeekCard() {
  const calendar = useExpiryCalendar()
  const { symbol } = useAppState()
  if (calendar === null || calendar.phase === 'normal') return null
  const code = contractCode(calendar.quarterly_expiry)
  const next = nextContractCode(code)
  const expiry = shortDate(calendar.quarterly_expiry)
  const soq = new Date(calendar.soq_ts).toLocaleTimeString([], {
    hour: '2-digit',
    minute: '2-digit',
  })
  const headline: Record<ExpiryPhase, string> = {
    normal: '',
    roll: `Roll proběhl ${shortDate(calendar.roll_date)}: front kontrakt je ${next}, ${code} dobíhá s tenkým objemem. Aplikace jede na ${next}.`,
    opex_week: `Kvartální expirace ${code} v pátek ${expiry} ráno (SOQ ${soq}). Do pátku je cena tažená hedgingem dealerů, ne náladou.`,
    expiry_day: `Dnes SOQ ${soq}: futures ${code} a kvartální opce se vypořádají z otevíracích cen indexu. Odpoledne pinning k velkým strikům, na close rebalance S&P.`,
    post_opex: `Týden po kvartální expiraci (${expiry}): bez opční podpory, sezónně slabý — nálada se do ceny propisuje až teď.`,
  }
  return (
    <section className="briefing-card briefing-expiry" aria-label="Expirační týden">
      <h3>⌛ Expirační týden</h3>
      <p>{headline[calendar.phase]}</p>
      <ul className="muted">
        <li>
          <b>Scénář A (špatná nálada):</b> pod flipem short gamma — vzduchové kapsy, ostré odrazy
          bez pokračování; ITM puty rolované níž = další prodej futures (vanna zhoršuje). Po SOQ
          dealeři zavírají short hedge → možný odraz, ale put wall zmizí.
        </li>
        <li>
          <b>Scénář B (dobrá nálada):</b> nad flipem long gamma — lepení ke strikům, stlačená
          realizovaná volatilita, drift nahoru; po pátku sedativum přestane působit (vol
          re-expansion).
        </li>
        <li>
          <b>Co sledovat:</b> flip a put wall (zlom režimu), dno negativní zóny, kde trh v pátek
          zavře vůči flipu; Forward GEX ukazuje strukturu po expiraci. Sentiment v OPEX týdnu ber
          jako šum.
        </li>
        <li>
          VIX expirace st {shortDate(calendar.vix_expiry)} ráno · roll{' '}
          {shortDate(calendar.roll_date)} · SOQ pá {expiry} {soq}.
        </li>
        {(calendar.phase === 'roll' || calendar.phase === 'opex_week') && (
          <PinnedContractHint root={symbolRoot(symbol)} code={code} next={next} />
        )}
      </ul>
    </section>
  )
}

function Card({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section className="briefing-card" aria-label={title}>
      <h3>{title}</h3>
      {children}
    </section>
  )
}

export function BriefingView({ expectedMove = null }: { expectedMove?: ExpectedMove | null }) {
  const { symbol, selectedExpiry, setJournalDraft, setView, regimeInfo, status, alerts } =
    useAppState()
  // Poslední alert plánu opce (vznik, přecenění, živý přechod, výsledek) obnoví kartu plánu
  const planAlertKey = useMemo(() => {
    const last = [...alerts].reverse().find((alert) => alert.kind.startsWith('option_plan_'))
    return last ? `${last.kind}|${last.ts}|${last.event ?? ''}` : ''
  }, [alerts])
  const dateIso = sessionDateIso()
  // „Včerejšek“ = předchozí obchodní seance z kalendáře (#1596)
  const prevDate = useMemo(() => previousTradingSessionIso(dateIso), [dateIso])

  const [bars, setBars] = useState<RangeSummary | null>(null)
  const [overnight, setOvernight] = useState<RangeSummary | null>(null)
  // Předchozí obchodní seance: PDH/PDL a PDC = close k settle (#1596)
  const [prevDay, setPrevDay] = useState<RangeSummary | null>(null)
  // Surové bary pro referenční úrovně shrnutí (#1090): ONH/ONL, VWAP
  const [todayBars, setTodayBars] = useState<BarRow[]>([])
  const [tendencyBand, setTendencyBand] = useState<string | null>(null)
  const [typical, setTypical] = useState<TypicalReaction[]>([])
  const [levels, setLevels] = useState<LevelsRow | null>(null)
  const [cliff, setCliff] = useState<CliffToday | null>(null)
  // Útes minulé seance (#1241): ranní checklist
  const [prevCliff, setPrevCliff] = useState<CliffPrevious | null>(null)
  const [oiDelta, setOiDelta] = useState<OiDeltaSummary | null>(null)
  const [upcoming, setUpcoming] = useState<NewsRow[]>([])
  const [sentiments, setSentiments] = useState<Array<[string, SentimentStateInfo | null]>>([])
  // Karta Volatilita (#873): vol režim (ADR-0028) + statistika EM respect (#872)
  const [volRegime, setVolRegime] = useState<VolRegimeRow | null>(null)
  const [emRespect, setEmRespect] = useState<EmRespectSummary | null>(null)
  const [ivRank, setIvRank] = useState<IvRankRow[]>([])
  // Trend napříč timeframy (#1089): svíčky W/D/4h/1h/15m z /candles
  const [candles, setCandles] = useState<Partial<Record<TimeframeKey, Candle[]>> | null>(null)
  // Uložený verdikt dne (#1595) s klíčem symbol|seance — odpověď jiného symbolu se neukáže
  const [storedVerdict, setStoredVerdict] = useState<{ key: string; result: StoredVerdictResult } | null>(null) // prettier-ignore
  // Klíč posledního dotazu: pozdní odpověď předchozího symbolu nebo seance se zahodí
  const verdictKeyRef = useRef('')
  const [now, setNow] = useState(() => Date.now())
  const forward = useGexForward(symbol, true)

  const reload = useCallback(() => {
    const openMs = usOpenMs(dateIso)
    void fetchBars(symbol, dateIso).then((rows) => {
      setBars(barsRange(rows))
      setOvernight(barsRange(rows, openMs))
      setTodayBars(rows)
    })
    void fetchBars(symbol, prevDate).then((rows) =>
      setPrevDay(previousSessionRange(rows, prevDate)),
    )
    // Tendence (#350) a typická reakce zpráv (#1090) pro ranní checklist a zprávy dne
    void fetchTendency(symbol).then((rows) =>
      setTendencyBand(rows.length > 0 ? rows[rows.length - 1].band : null),
    )
    void fetchTypicalReactions(symbol).then(setTypical)
    if (selectedExpiry) {
      void fetchLevelsSeries(symbol, selectedExpiry, dateIso).then((rows) =>
        setLevels(latestLevels(rows)),
      )
      void fetchOiDelta(symbol, selectedExpiry).then(setOiDelta)
    }
    void fetchCliffToday(symbol).then(setCliff)
    void fetchCliffPrevious(symbol).then(setPrevCliff)
    void fetchVolRegimeLatest(symbol).then(setVolRegime)
    void fetchEmRespectSummary(symbol).then(setEmRespect)
    void fetchIvRankLatest(symbol).then(setIvRank)
    void fetchCandlesByTimeframe(symbol).then(setCandles)
    // Verdikt dne počítá a ukládá engine (#1595) — Briefing čte uložený řádek seance
    const verdictKey = `${symbol}|${dateIso}`
    verdictKeyRef.current = verdictKey
    void fetchStoredVerdict(symbol, dateIso).then((result) => {
      if (verdictKeyRef.current === verdictKey) setStoredVerdict({ key: verdictKey, result })
    })
    // Týdenní horizont (#830): bez něj nejde poznat, jestli je dnešek
    // klidný den, nebo den před velkým tiskem — a to mění čtení positioningu
    void fetchUpcoming(24 * 7).then(setUpcoming)
    void Promise.all(
      SENTIMENT_SYMBOLS.map(async (sym) => [sym, await fetchSentimentState(sym)] as const),
    ).then((pairs) => setSentiments(pairs.map(([sym, info]) => [sym, info])))
  }, [symbol, selectedExpiry, dateIso, prevDate])

  useEffect(() => {
    reload()
    const timer = window.setInterval(reload, REFRESH_MS)
    return () => window.clearInterval(timer)
  }, [reload])
  // „Teď" je nástěnné, ne per symbol — tiká vlastním intervalem ve stejné
  // kadenci jako obnova dat; render ani reload na Date.now nesahají (#1123)
  useEffect(() => {
    const timer = window.setInterval(() => setNow(Date.now()), REFRESH_MS)
    return () => window.clearInterval(timer)
  }, [])
  // US open (#1595): karta i plán přepnou na zmrazený verdikt hned, ne až dalším
  // tikem à 60 s; +5 s — stráž enginu pustí poslední zápis jen před 9:30:00 ET
  useEffect(() => {
    const msToOpen = usOpenMs(dateIso) + 5_000 - Date.now()
    if (msToOpen <= 0 || msToOpen > 86_400_000) return
    const timer = window.setTimeout(() => {
      setNow(Date.now())
      reload()
    }, msToOpen)
    return () => window.clearTimeout(timer)
  }, [dateIso, reload])

  const regime = useMemo(() => gammaRegimeLabel(levels, bars?.last ?? null), [levels, bars])
  // Čtení trendu shora dolů (#1089): null, dokud svíčky nedorazí
  const trend = useMemo(() => (candles === null ? null : assessTrends(candles)), [candles])

  // Makro dne: jen dnešní seance, významné (importance ≥ 2) napřed
  const todayEvents = useMemo(() => {
    const dayPrefix = dateIso
    return upcoming
      .filter((row) => row.ts_event.slice(0, 10) === dayPrefix)
      .sort(
        (a, b) => (b.importance ?? 1) - (a.importance ?? 1) || a.ts_event.localeCompare(b.ts_event),
      ) // prettier-ignore
      .slice(0, 8)
      .sort((a, b) => a.ts_event.localeCompare(b.ts_event))
  }, [upcoming, dateIso])

  // Výhled na týden (#830): nejbližší High-impact události PO dnešku —
  // odpovídá na „kde v týdnu leží těžiště rizika"
  const weekAhead = useMemo(() => {
    return upcoming
      .filter((row) => row.ts_event.slice(0, 10) > dateIso && isHighImpact(row))
      .sort((a, b) => a.ts_event.localeCompare(b.ts_event))
      .slice(0, 4)
  }, [upcoming, dateIso])

  // Volatility box (#873): EM z App (bez brány Traders mode), vol režim z API
  const planEm = useMemo(
    () =>
      expectedMove
        ? { em: expectedMove.em, anchor: expectedMove.anchor, preOpen: expectedMove.preOpen }
        : null,
    [expectedMove],
  )

  // Magnet úrovně (#1223): z posledních levels + režimu badge + poslední ceny
  const magnet = useMemo(() => {
    const spot = todayBars.at(-1)?.close ?? null
    return magnetLevel({
      spot,
      regime: regimeInfo.state,
      flip: levels?.flip ?? regimeInfo.measuredFlip,
      putWall: levels?.put_wall ?? null,
      callWall: levels?.call_wall ?? null,
      centroid: levels?.centroid ?? null,
    })
  }, [todayBars, regimeInfo.state, regimeInfo.measuredFlip, levels])
  // Shrnutí dne (#1090, ADR-0035): úrovně obratu, zprávy s reakcí, uložený verdikt enginu
  const reference = useMemo(
    () =>
      todayBars.length > 0 || prevDay !== null
        ? computeReferenceLevels({ todayBars, prevDay, usOpenMs: usOpenMs(dateIso), nowMs: now }) // prettier-ignore
        : null,
    [todayBars, prevDay, dateIso, now],
  )
  const dailyEma20 = trend?.byTimeframe.find((row) => row.tf === 'D')?.ema?.ema20 ?? null
  const levelsForTurn = useMemo(
    () => turnLevels({ price: bars?.last ?? null, levels, reference, em: planEm, dailyEma20 }),
    [bars, levels, reference, planEm, dailyEma20],
  )
  const newsToday = useMemo(
    () => newsExpectations(todayEvents, typical, usOpenMs(dateIso), now),
    [todayEvents, typical, dateIso, now],
  )
  const verdict = verdictCard({
    dateIso,
    symbol,
    pipelineSymbols: status.symbols,
    stored: storedVerdict?.key === `${symbol}|${dateIso}` ? storedVerdict.result : null,
    nowMs: now,
  })

  const createPlan = () => {
    setJournalDraft({
      tsRef: new Date().toISOString(),
      text: briefingToPlanText({
        symbol,
        regime,
        levels,
        overnight,
        prevDay,
        cliff,
        vol: volRegime,
        em: planEm,
        trend,
        verdict,
        turnLevels: levelsForTurn,
        news: newsToday,
      }),
    })
    setView('journal')
  }

  const checklist = useMemo(() => {
    const settle = selectedExpiry ? expirySettleUtc(selectedExpiry, symbol) : null
    return morningChecklist({
      prevCliffShare: prevCliff?.cliff_share ?? null,
      prevCliffOpex: prevCliff?.is_opex ?? false,
      mapState: status.map_state?.[symbol] ?? null,
      trend,
      price: bars?.last ?? null,
      prevClose: prevDay?.last ?? null,
      flip: levels?.flip ?? null,
      callWall: levels?.call_wall ?? null,
      putWall: levels?.put_wall ?? null,
      callWallDom: levels?.call_wall_dom ?? null,
      putWallDom: levels?.put_wall_dom ?? null,
      tendencyBand,
      minutesToExpiry: settle ? Math.round((settle.getTime() - now) / 60_000) : null,
    })
  }, [prevCliff, status.map_state, symbol, trend, bars, prevDay, levels, tendencyBand, selectedExpiry, now]) // prettier-ignore

  const fmt = (value: number | null | undefined) =>
    value === null || value === undefined ? '—' : String(value)

  return (
    <main className="briefing-view" aria-label="Ranní briefing">
      <header className="briefing-header">
        <h2>
          ☀ Ranní briefing · {symbol} · {dateIso.split('-').reverse().join('.')}
        </h2>
        <span className="chip">{formatCountdown(usOpenMs(dateIso) - now)}</span>
        <button className="chip" onClick={createPlan} title="Otevře Deník s kostrou ranního plánu">
          ☀ Založit ranní plán do deníku
        </button>
      </header>

      <div className="briefing-grid">
        {/* Shrnutí dne (#1090, ADR-0035): trend a směr, úrovně obratu, zprávy dne
        s očekávanou reakcí, verdikt dne s vypsanými důvody. Verdikt počítá
        a ukládá engine (#1595), Briefing ukazuje uložený řádek; vyhodnocuje se (#1091). */}
        {/* Kouč (#1201): pravidla a okna dne před openem */}
        {/* Ranní checklist (#1241): útes, trend, zeď + dominance, gap, tendence, riziko */}
        <MorningChecklistCard items={checklist} />
        <CoachWatchCard symbol={symbol} />
        {/* Expirační týden (#1189): jen v roll/OPEX/SOQ/post fázi */}
        <ExpiryWeekCard />
        <Card title="Scénář dne">
          <ScenarioBlock symbol={symbol} planAlertKey={planAlertKey} />
        </Card>
        <section className="briefing-card briefing-summary" aria-label="Shrnutí dne">
          <h3>Shrnutí dne</h3>
          <div className="briefing-summary-grid">
            <div>
              <h4>Trend a směr</h4>
              <p data-testid="summary-trend">
                {trend === null ? 'Svíčky trendu se načítají.' : trend.reading}
              </p>
              {magnet && (
                <p className="briefing-magnet" data-testid="summary-magnet">
                  {magnetGlyph(magnet)}{' '}
                  {magnetSentence(
                    magnet,
                    regimeInfo.state,
                    selectedExpiry ? expiryCountdown(selectedExpiry, new Date(), symbol) : null,
                  )}
                </p>
              )}
              <h4>Verdikt dne</h4>
              {verdict.row === null ? (
                <p
                  className="muted"
                  data-testid="summary-verdict"
                  role={verdict.kind === 'error' ? 'alert' : undefined}
                  title={VERDICT_TOOLTIP}
                >
                  {verdict.message}
                </p>
              ) : (
                <>
                  <p
                    className={`briefing-verdict verdict-${verdict.row.verdict}`}
                    data-testid="summary-verdict"
                    title={VERDICT_TOOLTIP}
                  >
                    {VERDICT_LABELS[verdict.row.verdict]}
                  </p>
                  <p className="muted" data-testid="summary-verdict-text">
                    {verdictSummary(verdict.row.verdict, verdict.row.score)}
                  </p>
                  <p className="muted" data-testid="summary-verdict-state">
                    {verdict.message}
                  </p>
                  <ul className="briefing-list briefing-votes">
                    {verdict.row.votes.map((vote) => (
                      <li key={vote.name}>
                        <span
                          className={
                            vote.vote > 0 ? 'trend-up' : vote.vote < 0 ? 'trend-down' : 'muted'
                          }
                        >
                          {vote.vote > 0 ? `+${vote.vote}` : vote.vote}
                        </span>{' '}
                        {vote.reason}
                      </li>
                    ))}
                  </ul>
                </>
              )}
            </div>
            <div>
              <h4>Úrovně obratu</h4>
              {levelsForTurn.length === 0 ? (
                <p className="muted">Bez ceny a úrovní zatím nic.</p>
              ) : (
                <ul className="briefing-list" data-testid="summary-levels">
                  {levelsForTurn.slice(0, 8).map((level) => (
                    <li key={`${level.label}-${level.price}`} title={level.note}>
                      <span className={level.role === 'odpor' ? 'trend-down' : 'trend-up'}>
                        {level.price}
                      </span>{' '}
                      {level.label} · {level.role}
                      {level.confluence.length > 0 ? (
                        <span className="muted">
                          {' '}
                          · konfluence: {level.confluence.slice(0, 3).join(', ')}
                          {level.confluence.length > 3 ? ` +${level.confluence.length - 3}` : ''}
                        </span>
                      ) : null}
                    </li>
                  ))}
                </ul>
              )}
            </div>
            <div>
              <h4>Zprávy dne</h4>
              {newsToday.length === 0 ? (
                <p className="muted">Dnes žádné plánované eventy.</p>
              ) : (
                <ul className="briefing-list" data-testid="summary-news">
                  {newsToday.slice(0, 6).map((item) => (
                    <li key={item.row.id}>
                      <strong>{item.timeLabel}</strong> {categoryGlyph(item.row.category)}{' '}
                      {item.row.title}
                      {item.highImpact ? ' ❗' : ''}
                      {item.beforeOpen ? <span className="muted"> · před US openem</span> : null}
                      <br />
                      <span className="muted">
                        {item.direction} · {item.magnitude}
                      </span>
                    </li>
                  ))}
                </ul>
              )}
            </div>
          </div>
        </section>

        {/* Trend napříč timeframy (#1089): vyšší TF určuje směr, nižší načasování.
        Struktura (HH/HL vs. LH/LL) a EMA20/50 per TF; bez dostatku svíček se
        nic nedosazuje — řádek říká „málo dat". */}
        <Card title="Trend">
          {trend === null ? (
            <p className="muted">Svíčky trendu se načítají.</p>
          ) : (
            <>
              <p className="briefing-em" data-testid="trend-reading">
                {trend.reading}
              </p>
              <table className="briefing-table briefing-trend-table">
                <tbody>
                  {trend.byTimeframe.map((row) => (
                    <tr key={row.tf} data-testid={`trend-row-${row.tf}`}>
                      <td>{TIMEFRAME_LABELS[row.tf]}</td>
                      <td className={row.direction ? `trend-${row.direction}` : 'muted'}>
                        {directionLabel(row.direction)}
                        {row.strength === 'strong' ? ' ●' : row.strength === 'weak' ? ' ○' : ''}
                      </td>
                      <td className="muted trend-note">{row.note}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
              <p className="muted trend-legend">
                ● struktura i EMA souhlasí · ○ jen jedna z nich · vyšší TF (týden, den) určuje směr,
                nižší načasování
              </p>
            </>
          )}
        </Card>

        <Card title="Režim a úrovně">
          <p className="briefing-em">{regime}</p>
          {levels ? (
            <table className="briefing-table">
              <tbody>
                <tr>
                  <td>Flip</td>
                  <td>{fmt(levels.flip)}</td>
                </tr>
                <tr>
                  <td>Call wall</td>
                  <td>{fmt(levels.call_wall)}</td>
                </tr>
                <tr>
                  <td>Put wall</td>
                  <td>{fmt(levels.put_wall)}</td>
                </tr>
                <tr>
                  <td>Těžiště</td>
                  <td>{fmt(levels.centroid)}</td>
                </tr>
              </tbody>
            </table>
          ) : (
            <p className="muted">Levels dnešní seance zatím nejsou.</p>
          )}
        </Card>

        {/* Volatilita (#873, D1): vědomé potvrzení volatilitního kontextu před
        seancí. Hodnoty vedle sebe, ŽÁDNÉ slévání do jedné nálepky; bez dat se
        říká proč — nikdy se nedosazuje „normal" (zásada ADR-0028). */}
        <Card title="Volatilita">
          <table className="briefing-table">
            <tbody>
              <tr>
                <td>Režim (rozsah)</td>
                <td data-testid="vol-bucket">
                  {volRegime
                    ? `${VOL_BUCKET_LABELS[volRegime.bucket] ?? volRegime.bucket} · p${Math.round(volRegime.percentile * 100)} (${volRegime.sample} seancí)`
                    : 'bez dat — málo vzorků, nebo engine ještě nepočítal'}
                </td>
              </tr>
              <tr>
                <td>Expected move</td>
                <td data-testid="vol-em">
                  {planEm
                    ? `±${planEm.em.toFixed(1)} b (${((100 * planEm.em) / planEm.anchor).toFixed(2)} % spotu)${planEm.preOpen ? ' · pre-open odhad, openem se zamkne' : ' · zamknuto openem'}`
                    : 'bez straddlu — čeká na kotace ATM'}
                </td>
              </tr>
              <tr>
                <td>IV percentil</td>
                <td data-testid="vol-ivr" title={ivRankTooltip(ivRank)}>
                  {(() => {
                    // Primárně percentil z řady ibkr (rozhodnutí 26. 8.);
                    // rank a tasty kontrola žijí v tooltipu
                    const primary = ivRankPrimary(ivRank)
                    if (IVR_PRIMARY_HIDDEN_BY !== null) {
                      return `— dočasně skrytý (#${IVR_PRIMARY_HIDDEN_BY}), důvod v tooltipu`
                    }
                    if (primary === null) {
                      return 'bez dat — řada se plní po settle (backfill rok zpět)'
                    }
                    return `p${Math.round((primary.iv_percentile ?? 0) * 100)} · IV ${(100 * primary.iv).toFixed(1)} % (${primary.sample} dnů)`
                  })()}
                </td>
              </tr>
              <tr>
                {/* „×“ v popisku matlo (metrika je ROZDÍL percentilů) — 27. 8. */}
                <td>Prémie (IV − HV)</td>
                <td
                  data-testid="vol-premium"
                  title={(() => {
                    const reading = premiumReading(ivRank, volRegime)
                    return reading ? premiumTooltip(reading) : undefined
                  })()}
                >
                  {(() => {
                    // Rich/cheap (#875, D5): spread implied − realized percentilu.
                    // Bez IVR nebo vol režimu žádný default — poctivé „bez dat"
                    const reading = premiumReading(ivRank, volRegime)
                    if (reading) return premiumLabel(reading)
                    return IVR_PRIMARY_HIDDEN_BY !== null
                      ? `— IV percentil je dočasně skrytý (#${IVR_PRIMARY_HIDDEN_BY})`
                      : 'bez dat — potřebuje IV percentil i vol režim'
                  })()}
                </td>
              </tr>
              <tr>
                <td>EM drží</td>
                <td data-testid="vol-emrespect">
                  {emRespect
                    ? `close uvnitř pásma ${Math.round(100 * emRespect.close_in_band_share)} % dnů (n=${emRespect.n}/${emRespect.window_days} d)`
                    : 'statistika se teprve sbírá (#872)'}
                </td>
              </tr>
            </tbody>
          </table>
        </Card>

        <Card title="Včera a overnight">
          <table className="briefing-table">
            <tbody>
              <tr>
                <td>
                  Včerejší settle
                  {` (${prevDate.slice(5).split('-').reverse().join('.')}.)`}
                </td>
                <td>{fmt(prevDay?.last)}</td>
              </tr>
              <tr>
                <td>Včerejší rozsah</td>
                <td>{prevDay ? `${prevDay.low} – ${prevDay.high}` : '—'}</td>
              </tr>
              <tr>
                <td>Overnight rozsah</td>
                <td>{overnight ? `${overnight.low} – ${overnight.high}` : '—'}</td>
              </tr>
              <tr>
                <td>Aktuální cena</td>
                <td>{fmt(bars?.last)}</td>
              </tr>
            </tbody>
          </table>
        </Card>

        <Card title="Gamma dnes a přes týden">
          {cliff?.cliff_share != null ? (
            <p className="briefing-em">
              Dnes odpadá ~{Math.round(cliff.cliff_share * 100)} % gammy
              {cliff.is_opex ? ' — OPEX!' : ''}
            </p>
          ) : (
            <p className="muted">Odpad gammy se spočítá po ranním OI archivu.</p>
          )}
          {forward.length > 1 && (
            <table className="briefing-table">
              <tbody>
                {forward.slice(1).map((block) => (
                  <tr key={block.day}>
                    <td>po {block.day.slice(5).split('-').reverse().join('.')}.</td>
                    <td>
                      {block.droppedShare !== null
                        ? `−${Math.round(block.droppedShare * 100)} % gammy`
                        : '—'}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </Card>

        <Card title="Makro kalendář dne">
          {todayEvents.length === 0 ? (
            <p className="muted">Dnes žádné plánované eventy v kalendáři.</p>
          ) : (
            <ul className="briefing-list">
              {todayEvents.map((row) => (
                <li key={row.id}>
                  <span className="muted">
                    {new Date(row.ts_event).toLocaleTimeString([], {
                      hour: '2-digit',
                      minute: '2-digit',
                    })}
                  </span>{' '}
                  {categoryGlyph(row.category)} {row.title}
                  {(row.importance ?? 1) >= 3 ? ' ❗' : ''}
                </li>
              ))}
            </ul>
          )}
        </Card>

        <Card title="Výhled na týden">
          {weekAhead.length === 0 ? (
            <p className="muted">Do konce týdne nic s vysokým dopadem.</p>
          ) : (
            <ul className="briefing-list" data-testid="briefing-week-ahead">
              {weekAhead.map((row) => {
                const at = new Date(row.ts_event)
                const days = Math.round((at.getTime() - now) / 86_400_000)
                return (
                  <li key={row.id}>
                    <span className="muted">
                      {at.toLocaleDateString([], {
                        weekday: 'short',
                        day: 'numeric',
                        month: 'numeric',
                      })}{' '}
                      {at.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })}
                    </span>{' '}
                    {categoryGlyph(row.category)} {row.title} ❗
                    <span className="muted">{days <= 0 ? ' · dnes' : ` · za ${days} d`}</span>
                  </li>
                )
              })}
            </ul>
          )}
        </Card>

        <Card title="ΔOI přes noc">
          {oiDelta?.days?.previous ? (
            <>
              <p>
                Call {formatSigned(oiDelta.call_delta ?? 0)} · Put{' '}
                {formatSigned(oiDelta.put_delta ?? 0)}{' '}
                <span className="muted">
                  ({oiDelta.days.previous.slice(5)} → {oiDelta.days.current.slice(5)})
                </span>
              </p>
              <ul className="briefing-list">
                {(oiDelta.movers ?? []).slice(0, 5).map((row) => (
                  <li key={`${row.strike}${row.right}`}>
                    {row.strike} {row.right} {formatSigned(row.delta)}{' '}
                    <span className="muted">(OI {Math.round(row.oi).toLocaleString('cs-CZ')})</span>
                  </li>
                ))}
              </ul>
            </>
          ) : (
            <p className="muted">ΔOI bude po ranním OI archivu (srovnání dvou dnů).</p>
          )}
        </Card>

        <Card title="Sentiment">
          {sentiments.length === 0 ? (
            <p className="muted">Stav sentimentu není k dispozici.</p>
          ) : (
            <ul className="briefing-list">
              {sentiments.map(([sym, info]) => (
                <li key={sym}>
                  <strong>{sym}</strong>:{' '}
                  {info ? (
                    <>
                      {info.state}
                      {info.unconfirmed ? ' (nepotvrzený, dnešní průběh)' : ''}
                    </>
                  ) : (
                    <span className="muted">bez dat</span>
                  )}
                </li>
              ))}
            </ul>
          )}
        </Card>
      </div>
    </main>
  )
}
