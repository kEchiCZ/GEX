/** Kořenový layout aplikace (SPEC 7.1) s obrazovkami Graf / Dashboard / Settings…. */
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import './App.css'
import { alignSeriesToLabels, fetchNewsByIds, signalGateInfo } from './api/news'
import type { ChartNewsRow } from './api/news'
import { buildExpiryMarkers } from './heatmap/expiryMarkers'
import { dailyAxisLocator, sessionAxisLocator } from './heatmap/axisLocator'
import {
  buildNewsMarkers,
  closedDayMarkers,
  markerFromRows,
  newsBucketIndex,
  significantOnly,
} from './heatmap/newsMarkers'
import type { AxisSegment, NewsMarker, TimedNewsRow } from './heatmap/newsMarkers'
import { bucketStartsMs } from './heatmap/buckets'
import { useChartNews } from './hooks/useChartNews'
import { buildJournalMarkers } from './heatmap/journalMarkers'
import { fetchJournal } from './api/journal'
import type { JournalEntry } from './api/journal'
import { NewsMarkerDialog } from './components/NewsMarkerDialog'
import { buildSignalMarkers } from './heatmap/signalMarkers'
import { BriefingView } from './components/BriefingView'
import { JournalView } from './components/JournalView'
import { useSentimentState } from './hooks/useSentimentState'
import { useSentimentDaily } from './hooks/useSentimentDaily'
import { useSessionDate } from './hooks/useSessionDate'
import { alignPlaneProfiles, useGreekPlane } from './hooks/useGreekPlane'
import { dayLabel } from './replay/daily'
import { useAnnotations } from './annotations/useAnnotations'
import { NewsView } from './components/NewsView'
import { ReconstructedBanner } from './components/ReconstructedBanner'
import { ViewerBanner } from './components/ViewerBanner'
import { useCanWrite } from './state/role'
import { useNews } from './hooks/useNews'
import { TimeframeRow, TogglesRow } from './components/ControlRows'
import { Dashboard } from './components/Dashboard'
import { Heatmap } from './components/Heatmap'
import { InstrumentHeader } from './components/InstrumentHeader'
import { Sidebar } from './components/Sidebar'
import { StatusBar } from './components/StatusBar'
import { BottomPanels, PANEL_HEIGHT_MAX, PANEL_HEIGHT_MIN } from './components/BottomPanels'
import { BreakingNewsOverlay } from './components/BreakingNewsCard'
import type { PanelKey } from './components/BottomPanels'
import { PlaybackBar } from './components/PlaybackBar'
import { PaperTicketDialog } from './components/PaperTicketDialog'
import { usePaperAccount } from './hooks/usePaperAccount'
import { ScenarioDialog } from './components/ScenarioDialog'
import type { ScenarioDraft } from './components/ScenarioDialog'
import {
  annotationFromScenario,
  createScenario,
  fetchScenarios,
  pathFromAnnotation,
  targetsFromPath,
  uploadScenarioImage,
} from './api/scenarios'
import type { Scenario, ScenarioPathPoint } from './api/scenarios'
import { SettingsView } from './components/SettingsView'
import { SetupCard } from './components/SetupCard'
import { ChainView } from './components/ChainView'
import { SetupsView } from './components/SetupsView'
import { StatsView } from './components/StatsView'
import { StrikeProfile } from './components/StrikeProfile'
import { useSetups } from './hooks/useSetups'
import { buildGexGrid, currentFaField, profileAt, projectGexField } from './heatmap/gexmode'
import { planeUnits } from './heatmap/units'
import { extendDailyGrid, forwardBoundaries, forwardLabels, futureBlocks, projectDailyForward } from './heatmap/dailyforward' // prettier-ignore
import { useGexForward } from './hooks/useGexForward'
import { HEATMAP_MODES, HEATMAP_SCALES, buildModeGrid, scaleHintFor } from './heatmap/modes'
import type { HeatmapScale, MeasuredHeatmapMode } from './heatmap/modes'
import { projectGrid, projectionLabels, projectionLength } from './heatmap/projection'
import { expiryIsoDate, expirySettleUtc, sessionDateFor } from './instrument/expiry'
import { sessionBoundsUtc, sessionDateIso } from './instrument/tz'
import { EM_COLOR, EM_DASH, REF_COLOR, REF_DASH, SETUP_COLORS, VWAP_COLOR, resolveSecondaryWalls, visibleOverlays } from './heatmap/overlays' // prettier-ignore
import { computeExpectedMove, emUsage } from './instrument/expectedmove'
import { vwapSeriesForAxis } from './instrument/referencelevels'
import { decodeRange, encodeRange, followUpRange, panelWindowCumDelta, prePostWindows, rangeBuckets, rangeLabel, reactionWindow, windowProfileRows, windowVolumeNote, windowVolumes } from './instrument/rangeselect' // prettier-ignore
import { diffProfileRows } from './profile/diff'
import type { RangeSelection } from './instrument/rangeselect'
import { RANGE_PRESETS, presetDisabledReason, presetRange } from './instrument/rangepresets'
import type { RangePreset } from './instrument/rangepresets'
import { useReferenceLevels } from './hooks/useReferenceLevels'
import { useVolRegime } from './hooks/useVolRegime'
import { usOpenMs } from './api/briefing'
import type { LevelLine, PriceStyle } from './heatmap/overlays'
import { CHARM_PALETTE, DEFAULT_SIGNED_PALETTE, VANNA_PALETTE } from './heatmap/render'
import { DEFAULT_VIEW, ZOOM_MAX, ZOOM_MIN, visiblePriceRange } from './heatmap/view'
import type { ViewTransform } from './heatmap/view'
import { gexRegime, profileSignRegime, profileZeroNearest } from './instrument/regime'
import { settleWatchLevel } from './instrument/settlewatch'
import { pcrAt, pcrVolumeSeries } from './instrument/sentiment'
import { dataAgeMinutes, ohlcCoverage, STALE_AFTER_MINUTES } from './instrument/coverage'
import { priceTick } from './instrument/tick'
import {
  WALLS_MODES,
  centerSeries,
  dominantRidgeTrack,
  peakSeries,
  ridgeTracks,
  smoothSeries,
} from './heatmap/wallsModes'
import type { RidgePoint, WallsMode } from './heatmap/wallsModes'
import { projectedSessions } from './instrument/sessions'
import { aggregateDay, aggregateLive } from './replay/aggregate'
import { buildHistoryView } from './replay/history'
import { CUMDELTA_SOURCE_AGGRESSOR, outrightShareAt } from './replay/loader'
import { visibleCumDelta } from './panels/geometry'
import { useHistoryBars } from './hooks/useHistoryBars'
import { sliceGrid, sliceOverlays, slicePanels, sliceSeries } from './replay/slice'
import { useAggregateProfile } from './replay/useAggregateProfile'
import { EMPTY_LIVE, minuteLabel, useDayData } from './replay/useDayData'
import { useExpiryCalendar } from './components/ExpiryPhaseChip'
import { usePlayback } from './replay/usePlayback'
import { AppStateProvider, INTERVAL_MINUTES, useAppState } from './state/AppState'
import { CrosshairProvider } from './state/Crosshair'
import { clampedNumber, clampedNumberMap, oneOf, priceRangeMap, usePersistentState } from './state/persist' // prettier-ignore
import { CLEAN_VIEW_OFF, CLEAN_VIEW_TARGET, CLEAN_VIEW_TOGGLE_KEYS, CLEAN_VIEW_TOOLTIP, cleanViewLevels, revivedCleanView, snapshotCleanView } from './state/cleanView' // prettier-ignore
import type { CleanViewSettings, CleanViewState } from './state/cleanView'
import type { ActiveTool } from './annotations/model'
import { CONTOURS_MODES } from './heatmap/contours'
import { magnetLevel } from './instrument/magnet'
import type { ContoursMode } from './heatmap/contours'
import type { HeatmapStyle } from './heatmap/render'
import type { LiveSocket } from './api/ws'
import { perfBegin, perfFinish, setPerfView, useRenderTimer } from './perf/meter'

const ANNOTATION_TOOLS: Array<{ tool: ActiveTool; label: string }> = [
  { tool: null, label: 'Kurzor' },
  { tool: 'arrow', label: 'Šipka' },
  { tool: 'line', label: 'Linie' },
  { tool: 'freehand', label: 'Freehand' },
  { tool: 'eraser', label: 'Guma' },
]

/** Poslední ne-null hodnota řady do pozice (spot, walls pro dashboard). */
function lastWeakFlag(flags: (boolean | null)[]): boolean | null {
  for (let index = flags.length - 1; index >= 0; index -= 1) {
    if (flags[index] !== null) return flags[index]
  }
  return null
}

/** Poslední známá hodnota pojmenované linky úrovní/zdí (#1223). */
function lastLineValue(
  lines: { name: string; series: (number | null)[] }[] | null | undefined,
  name: string,
): number | null {
  const series = lines?.find((line) => line.name === name)?.series
  return series ? lastValue(series, series.length - 1) : null
}

function lastValue(series: (number | null)[] | undefined, position: number): number | null {
  if (!series) return null
  for (let index = Math.min(position, series.length - 1); index >= 0; index -= 1) {
    const value = series[index]
    if (value !== null) return value
  }
  return null
}

/** Jak dlouho visí hláška o nezdařeném prokliku z upozornění (#1290). */
const NEWS_FOCUS_ERROR_MS = 8000

/** Tooltip popisku měřené části okna Rozsah ⧉ (#1631, rozhodnutí B 27. 10.). */
const RANGE_VOLUME_NOTE_TITLE =
  'Hranice okna padla do minuty bez měřeného objemu (fallback tastytrade, díra ve sběru, vzdálená expirace bez objemu).\n' +
  '• Objem okna je spočítaný přesně jen pro měřenou část — objem mezery se nedá rozdělit na před a po hranici\n' +
  '• CumΔ okna se počítá z tisků a posun se ho netýká'

function MainContent() {
  const endRenderTimer = useRenderTimer('renderApp') // měřič výkonu (#1419)
  const {
    toggles,
    symbol,
    selectedExpiry,
    expiryFallback,
    view,
    setView,
    setJournalDraft,
    tradersMode,
    riskAccountUsd,
    riskPct,
    timeframe,
    interval,
    setPriceInfo,
    setRegimeInfo,
    setMagnetInfo,
    setSettleWatch,
    setOhlcCoverage,
    signalMode,
    underlayPlane,
    forwardRange,
    newsMarkerFilter,
    gexUnits,
    oiSource,
    socket,
    setToggle,
    newsFocus,
  } = useAppState()
  // Zprávy a sentiment (#288/#289) — jeden zdroj pro panel, sidebar i chip
  // Stav RiskOn/RiskOff (#295) — varovný badge šipek při unconfirmed změně
  const sentState = useSentimentState()
  // Volby grafu přežívají refresh (ADR-0007, #167); URL deep-link má přednost
  const [style, setStyle] = usePersistentState<HeatmapStyle>(
    'style',
    'gradient',
    oneOf(['gradient', 'blobs']),
  )
  // Default major+flip (#1222): kontury jsou od napojení do křivek čitelné a
  // patří k Dyn GEX ploše; persistovaná volba uživatele má přednost
  const [contours, setContours] = usePersistentState<ContoursMode>(
    'contours',
    'major+flip',
    oneOf(CONTOURS_MODES),
  )
  // Persistovaný 'dyn_gex' z dob módu spadne reviverem na 'oi' (#242)
  const [mode, setMode] = usePersistentState<MeasuredHeatmapMode>(
    'mode',
    'oi',
    oneOf(HEATMAP_MODES.map((item) => item.value)),
  )
  const [heatScale, setHeatScale] = usePersistentState<HeatmapScale>(
    'scale',
    'linear',
    oneOf(HEATMAP_SCALES.map((item) => item.value)),
  )
  // Pohled v záznamech měřiče výkonu (#1409): symbol, timeframe a Mode
  useEffect(() => {
    setPerfView({ symbol, timeframe: timeframe === 'daily' ? 'daily' : interval, mode })
  }, [symbol, timeframe, interval, mode])
  // Hint na škálu (#580): trvale zavíratelný (ADR-0007) — škála je uživatelova
  // volba, hint se nesmí vnucovat ani škálu tiše přepínat
  const [scaleHintState, setScaleHintState] = usePersistentState<'on' | 'dismissed'>(
    'scaleHint',
    'on',
    oneOf(['on', 'dismissed']),
  )
  const [wallsMode, setWallsMode] = usePersistentState<WallsMode>(
    'walls',
    'off',
    oneOf(WALLS_MODES.map((item) => item.value)),
  )
  const [annotationTool, setAnnotationTool] = useState<ActiveTool>(null)
  const [annotationColor, setAnnotationColor] = useState('#e8c14b')
  // Replay lišta je skrytá — aplikace jede defaultně live (přání uživatele)
  const [showReplay, setShowReplay] = useState(false)
  // Tažitelný předěl mezi grafem a pravým panelem (graf se přizpůsobí sám)
  const [profileWidth, setProfileWidth] = usePersistentState(
    'profileWidth',
    260,
    clampedNumber(180, 2000),
  )
  const dividerDragRef = useRef<{ x: number; width: number } | null>(null)
  // Tažitelný vodorovný předěl nad spodními panely — sdílená výška všech (#169)
  const [panelHeight, setPanelHeight] = usePersistentState(
    'panelHeight',
    84,
    clampedNumber(PANEL_HEIGHT_MIN, PANEL_HEIGHT_MAX),
  )
  // Individuální výšky per panel (#792) — mají přednost před sdílenou;
  // globální předěl je maže (jedno tažení = zase jednotná výška bloku)
  const [panelHeights, setPanelHeights] = usePersistentState<Record<string, number>>(
    'panelHeights',
    {},
    clampedNumberMap(PANEL_HEIGHT_MIN, PANEL_HEIGHT_MAX),
  )
  const onPanelHeightChange = useCallback(
    (key: PanelKey, next: number) =>
      setPanelHeights((previous) => ({
        ...previous,
        [key]: Math.min(PANEL_HEIGHT_MAX, Math.max(PANEL_HEIGHT_MIN, Math.round(next))),
      })),
    [setPanelHeights],
  )
  const panelDragRef = useRef<{ y: number; height: number } | null>(null)
  // Logická velikost heatmapy — pravý profil sdílí její Y měřítko
  const [heatSize, setHeatSize] = useState({ width: 1200, height: 640 })
  // Deep-link: ?price=line&opacity=60 (i pro automatizované snímky) přebíjí uložený stav
  const urlParams = new URLSearchParams(window.location.search)
  const urlOpacity = Number(urlParams.get('opacity'))
  const [priceStyle, setPriceStyle] = usePersistentState<PriceStyle>(
    'priceStyle',
    'candles',
    oneOf(['line', 'candles']),
    urlParams.get('price') === 'line' ? 'line' : null,
  )
  const [priceOpacity, setPriceOpacity] = usePersistentState(
    'priceOpacity',
    1,
    clampedNumber(0.1, 1),
    Number.isFinite(urlOpacity) && urlOpacity >= 10 && urlOpacity <= 100 ? urlOpacity / 100 : null,
  )
  // Preset „Čistý pohled" (#238): příznak + snímek voleb před zapnutím se
  // persistují spolu, ať druhé kliknutí vrací původní volby i po refreshi
  const [cleanView, setCleanView] = usePersistentState<CleanViewState>(
    'cleanView',
    CLEAN_VIEW_OFF,
    revivedCleanView(),
  )
  const applyCleanViewSettings = useCallback(
    (settings: CleanViewSettings) => {
      setWallsMode(settings.walls)
      setContours(settings.contours)
      setPriceStyle(settings.priceStyle)
      for (const key of CLEAN_VIEW_TOGGLE_KEYS) setToggle(key, settings.toggles[key])
    },
    [setWallsMode, setContours, setPriceStyle, setToggle],
  )
  const toggleCleanView = useCallback(() => {
    if (cleanView.active) {
      // Vypnutí = přesné vrácení snímku (reviver aktivní stav bez snímku nepustí)
      if (cleanView.snapshot) applyCleanViewSettings(cleanView.snapshot)
      setCleanView(CLEAN_VIEW_OFF)
      return
    }
    const snapshot = snapshotCleanView({ walls: wallsMode, contours, priceStyle, toggles })
    applyCleanViewSettings(CLEAN_VIEW_TARGET)
    setCleanView({ active: true, snapshot })
  }, [cleanView, applyCleanViewSettings, setCleanView, wallsMode, contours, priceStyle, toggles])

  // Denní dataset: /replay balík (jediný fetch), fallback demo (AC #27: bez fetch per frame).
  // `rawDay` je identitou stabilní napříč spot ticky, živá cena jde zvlášť v `live` (#141).
  // Obchodní den = Globex seance (#512): po 17:00 CT běží seance zítřka —
  // /replay pro ten den sešije večer na serveru. Hook se přes hranici seance
  // sám překlopí na nový den (#508), místo aby do reloadu ukazoval včerejšek.
  const today = useSessionDate()
  // Proběhlá expirace se čte jako replay svého posledního dne (#352) — bez
  // socketu: kanály price/spot/flow jsou per symbol a přilepily by dnešní
  // svíčky do historického dne.
  const viewDate = sessionDateFor(selectedExpiry, today)
  const isHistoricalExpiry = viewDate !== today
  // Ad-hoc pohled (#206): symbol bez expirací = engine ho teprve zakládá
  // (přes tastytrade, do ~10 s) — banner nesmí tvrdit „Demo data"
  const {
    expiries: knownExpiries,
    status: pipelineStatus,
    expiriesState,
    contractMultiplier,
  } = useAppState()
  const adhocLoading =
    knownExpiries.length === 0 && (pipelineStatus.tasty_adhoc?.includes(symbol) ?? false)
  // Sentiment per zobrazený den (#976) — proto až za `viewDate`. Feed posledních
  // zpráv graf nečte: markery mají vlastní načítání po seancích (#1290)
  const newsData = useNews(viewDate, { feed: false })
  const {
    day: rawDay,
    live,
    staleData,
    waking,
    dailyProgress,
    availability,
    dataSymbol,
  } = useDayData(
    symbol,
    selectedExpiry,
    viewDate,
    timeframe,
    isHistoricalExpiry ? undefined : socket,
    expiriesState,
  )
  // FA zdroj OI (#232): opt-in přepínač per symbol. Minuta bez FA řad je
  // mezera, ne tichý přechod na měřené (ADR-0057 bod 4, #1632) — i den bez
  // FA (vypnutá do kalibrace ρ, ADR-0061). Bez FA matice (Daily) jede měřené.
  const faActive = oiSource === 'fa' && rawDay.rawFa !== null
  // FA mezery 1m osy (minuta se snímkem bez FA řad) — podklad, pole a GEX
  // křivka profilu přes ně poslední FA profil nedrží
  const faGapMinutes = faActive ? rawDay.rawFa?.oiGapMinutes : undefined
  const faDayEmpty = !!faGapMinutes && faGapMinutes.length > 0 && faGapMinutes.every(Boolean)
  // Heatmap mód/škála: čistý přepočet ze surové matice (SPEC 4.3, bez fetch).
  // Dyn GEX už není mód — je to podkladová vrstva (#242), viz gexUnderDay níž.
  // Při FA zdroji se módy počítají nad maticí s OI_est (měřená zůstává netknutá).
  const modeDay = useMemo(() => {
    const raw = faActive ? rawDay.rawFa : rawDay.raw
    if (!raw) return rawDay
    if (!faActive && mode === 'oi' && heatScale === 'linear') return rawDay
    return { ...rawDay, grid: buildModeGrid(raw, mode, heatScale) }
  }, [rawDay, mode, heatScale, faActive])
  // Hint na škálu (#580): při dominanci jedné strany na Linear splývá slabší
  // struktura do tmy — √/Log ji vynoří, aniž by se s daty cokoli dělalo.
  // Počítá se nad 1m gridem (nezávislé na timeframe), jen když může být vidět.
  const scaleDominance = useMemo(
    () => scaleHintFor(modeDay.grid, heatScale, scaleHintState === 'dismissed'),
    [modeDay, heatScale, scaleHintState],
  )
  // Timeframe: agregace 1m dat do košů v paměti (Daily má sloupec = den, koše se nepoužijí)
  const bucketMinutes = timeframe === 'daily' ? 1 : INTERVAL_MINUTES[interval]
  const day = useMemo(() => aggregateDay(modeDay, bucketMinutes), [modeDay, bucketMinutes])
  // Svíčky přes hranici dne (#788): lazy historie z věčného archivu barů.
  // Jen cena — heatmapa/panely minulých dnů se nestaví (positioning per den
  // stojí na jiném 0DTE řetězu; rozhodnutí zadavatele). Daily má vlastní osu.
  const historyBars = useHistoryBars(symbol, viewDate)
  const historyView = useMemo(
    () => (timeframe === 'daily' ? null : buildHistoryView(historyBars.days, bucketMinutes)),
    [timeframe, historyBars.days, bucketMinutes],
  )
  // Zprávy pro markery po seancích (#1290): zobrazený den celý, historie z osy
  // líně po dnech; cache per datum, takže přepnutí ES↔NQ nic nestahuje
  const historyDates = useMemo(() => historyBars.days.map((item) => item.date), [historyBars.days])
  const chartNews = useChartNews({
    enabled: toggles.news && timeframe !== 'daily',
    viewDate,
    live: !isHistoricalExpiry,
    historyDates,
    socket: isHistoricalExpiry ? undefined : socket,
  })
  // Podkladová plocha (#242 → #204): gamma z /replay balíku; charm/vanna se
  // stahují a odebírají jen když jsou zobrazené (kanál per plocha)
  const greekPlane = useGreekPlane(
    symbol,
    selectedExpiry,
    viewDate,
    underlayPlane,
    isHistoricalExpiry ? undefined : socket,
  )
  const planeProfiles = useMemo(() => {
    if (underlayPlane === 'gex') {
      // FA zdroj (#232): Dyn GEX podklad z FA profilů (tentýž odhad jako
      // heatmapa a FA levels); charm/vanna FA variantu nemají. Den bez FA
      // profilů nemá podklad — ne měřený místo odhadu (#1632)
      return faActive ? rawDay.gexProfileFa : rawDay.gexProfile
    }
    if (underlayPlane === 'off') return null
    if (greekPlane.profiles.length === 0) return null
    return alignPlaneProfiles(greekPlane.profiles, rawDay.minutesIso)
  }, [underlayPlane, rawDay.gexProfile, rawDay.gexProfileFa, rawDay.minutesIso, greekPlane.profiles, faActive]) // prettier-ignore
  const planeField =
    underlayPlane === 'gex'
      ? faActive
        ? currentFaField(day.gexField, day.gexFieldFa)
        : day.gexField
      : greekPlane.field
  const planePalette =
    underlayPlane === 'charm'
      ? CHARM_PALETTE
      : underlayPlane === 'vanna'
        ? VANNA_PALETTE
        : DEFAULT_SIGNED_PALETTE
  // Modelované pole POD měřeným módem — průhledné buňky měřené vrstvy ukážou
  // pole, koncentrace ho překryjí. Stejná pipeline jako hlavní grid (agregace
  // košů, slice, projekce), aby rozměry seděly 1:1.
  // Jednotka plochy (#1401): GEX podle přepínače, Charm a Vanna v dolarové deltě
  const underlayUnits = underlayPlane === 'off' ? gexUnits : planeUnits(underlayPlane, gexUnits)
  const gexUnderDay = useMemo(() => {
    if (underlayPlane === 'off') return null
    // Daily umí zatím jen Dyn GEX (#572) — charm/vanna forward až po ověření čtení
    if (timeframe !== 'intraday' && underlayPlane !== 'gex') return null
    if (!planeProfiles || planeProfiles.every((row) => row === null)) return null
    const gaps = underlayPlane === 'gex' ? faGapMinutes : undefined
    const built = buildGexGrid(planeProfiles, rawDay.grid.strikes, rawDay.grid.minutes, heatScale, underlayUnits, gaps) // prettier-ignore
    return aggregateDay({ ...rawDay, grid: built }, bucketMinutes)
  }, [underlayPlane, timeframe, planeProfiles, rawDay, heatScale, underlayUnits, bucketMinutes, faGapMinutes]) // prettier-ignore

  const playback = usePlayback(day.grid.minutes)
  // Pozice playbacku je v KOŠÍCH aktuálního TF — na index 1m osy se mapuje
  // koncem koše (#507: PCR indexoval 1m řadu pozicí v koších a při TF > 1m
  // ukazoval hodnotu ze začátku dne)
  const playbackMinuteIdx = useMemo(() => {
    const length = rawDay.minutesIso.length
    if (length === 0) return 0
    if (playback.isLive) return length - 1
    return Math.min((playback.position + 1) * bucketMinutes - 1, length - 1)
  }, [rawDay.minutesIso.length, playback.isLive, playback.position, bucketMinutes])
  // Forward GEX (#572): bloky budoucích dnů — jen Daily + Dyn GEX podklad.
  // V replay (přetáčení) se projekce nekreslí (ADR-0006), guard níže.
  const forwardBlocksAll = useGexForward(
    symbol,
    timeframe === 'daily' && underlayPlane === 'gex' && toggles.projection,
  )
  const lastDailyDate = timeframe === 'daily' ? day.overlays.timestamp : ''
  const dailyForward = useMemo(() => {
    if (timeframe !== 'daily' || underlayPlane !== 'gex' || !toggles.projection) return []
    if (!playback.isLive || !lastDailyDate) return []
    // Pojistka proti staré ose: první forward den musí navazovat na poslední
    // naměřený sloupec (engine počítá od dnešní seance) — jinak by v ose
    // vznikla tichá díra
    if (!forwardBlocksAll.some((block) => block.day === lastDailyDate)) return []
    return futureBlocks(forwardBlocksAll, lastDailyDate, forwardRange)
  }, [timeframe, underlayPlane, toggles.projection, playback.isLive, lastDailyDate, forwardBlocksAll, forwardRange]) // prettier-ignore
  const dailyForwardMarkers = useMemo(
    () => (dailyForward.length > 0 ? forwardBoundaries(dailyForward, day.grid.minutes) : []),
    [dailyForward, day.grid],
  )
  // Živá vrstva (#141): svíčky ze spot kanálu agregované do stejných košů jako den.
  // Při přetáčení (ne-live) živá cena do grafu nepatří.
  const liveOverlay = useMemo(
    () =>
      playback.isLive
        ? aggregateLive(
            live,
            bucketMinutes,
            modeDay.grid.minutes,
            day.overlays.price ?? [],
            modeDay.minutesIso,
          )
        : EMPTY_LIVE,
    [live, bucketMinutes, modeDay.grid.minutes, modeDay.minutesIso, day.overlays.price, playback.isLive], // prettier-ignore
  )
  // Koše, které živá vrstva přebírá — jejich statická svíčka se vynechá (jinak dvojí kresba).
  // Klíč je primitivní: mění se jednou za koš, ne s každým tickem.
  const liveBucketKey = liveOverlay.bars.map((bar) => bar.minuteIdx).join(',')
  const staticPrice = useMemo(() => {
    const price = day.overlays.price
    if (!price || liveBucketKey === '') return price
    const taken = new Set(liveBucketKey.split(',').map(Number))
    return price.some((bar) => taken.has(bar.minuteIdx))
      ? price.filter((bar) => !taken.has(bar.minuteIdx))
      : price
  }, [day.overlays.price, liveBucketKey])
  const staticOverlays = useMemo(
    () =>
      staticPrice === day.overlays.price ? day.overlays : { ...day.overlays, price: staticPrice },
    [day.overlays, staticPrice],
  )

  // Demo den (#1096) je jen kulisa grafu, dokud nedorazí balík dne nebo když API
  // neběží — z jeho čísel se NESMÍ počítat nic, co hlavička ukazuje jako fakt
  // (cena, změna, gamma režim, settle watch). Živé ticky spotu jsou skutečné.
  const realDay = day.source === 'replay'
  // Hlavička: poslední cena + denní změna vs. otevření dne (živá cena má přednost)
  useEffect(() => {
    const spots = realDay ? day.spotSeries.filter((value): value is number => value !== null) : [] // prettier-ignore
    const last = liveOverlay.bars.at(-1)?.close ?? spots.at(-1) ?? null
    const open = spots[0] ?? null
    setPriceInfo({
      last,
      changePct: last !== null && open !== null && open !== 0 ? ((last - open) / open) * 100 : null,
    })
  }, [realDay, day.spotSeries, liveOverlay.bars, setPriceInfo])
  // GEX režim badge (#209): živý spot vůči flip zóně (měřený × dynamický flip).
  // Živé hodnoty, ne playback řez — badge je kontext „teď", stejně jako priceInfo.
  // Záměrně NEzvážený profil (#569): flip je cenová úroveň a nesmí záviset
  // na zobrazovací jednotce (P²/100 nuly nemění, ale interpolaci mezi uzly ano).
  useEffect(() => {
    if (!realDay) {
      // Demo den (#1096): žádný badge ani settle watch ze smyšlených úrovní
      setRegimeInfo({ state: null, measuredFlip: null, dynamicFlip: null, fromProfileSign: false })
      setSettleWatch(null)
      return
    }
    const spots = day.spotSeries.filter((value): value is number => value !== null)
    const liveSpot = liveOverlay.bars.at(-1)?.close ?? spots.at(-1) ?? null
    const flipSeries = day.overlays.levels?.find((line) => line.name === 'flip')?.series
    const measuredFlip = flipSeries ? lastValue(flipSeries, flipSeries.length - 1) : null
    const profiles = day.gexProfile ?? []
    let lastProfile = null
    for (let i = profiles.length - 1; i >= 0; i -= 1) {
      if (profiles[i]) {
        lastProfile = profiles[i]
        break
      }
    }
    const dynamicFlip =
      lastProfile && liveSpot !== null ? profileZeroNearest(lastProfile, liveSpot) : null
    // Bez obou flipů (#864): profil celý na jedné straně nuly — režim ze
    // znaménka profilu u spotu, jinak by badge zmizel právě v nejjednoznačnější situaci
    const flipState = gexRegime(liveSpot, measuredFlip, dynamicFlip)
    const signState =
      flipState === null && lastProfile && liveSpot !== null
        ? profileSignRegime(lastProfile, liveSpot)
        : null
    const regimeState = flipState ?? signState
    setRegimeInfo({
      state: regimeState,
      measuredFlip,
      dynamicFlip,
      fromProfileSign: flipState === null && signState !== null,
    })
    // Settle watch (#603): klíčová zeď dne (silné před slabými, pak nejbližší)
    const wallCandidates = (day.overlays.walls ?? []).map((line) => ({
      name: line.name,
      level: lastValue(line.series, line.series.length - 1) ?? Number.NaN,
      weak: line.weak ? (lastWeakFlag(line.weak) ?? null) : null,
    }))
    setSettleWatch(settleWatchLevel(wallCandidates, liveSpot))
    // Magnet úrovně (#1223): kam positioning tlačí/lepí cenu — z týchž řad
    setMagnetInfo(
      magnetLevel({
        spot: liveSpot,
        regime: regimeState,
        flip: measuredFlip ?? dynamicFlip,
        putWall: lastLineValue(day.overlays.walls, 'put_wall'),
        callWall: lastLineValue(day.overlays.walls, 'call_wall'),
        centroid: lastLineValue(day.overlays.levels, 'centroid'),
      }),
    )
  }, [realDay, day.spotSeries, day.overlays.levels, day.overlays.walls, day.gexProfile, liveOverlay.bars, setRegimeInfo, setSettleWatch, setMagnetInfo]) // prettier-ignore
  // Pokrytí OHLC do hlavičky (#470) — počítá se nad 1m osou, ne nad koši, aby
  // číslo znamenalo minuty dne bez ohledu na zvolený timeframe
  useEffect(() => {
    setOhlcCoverage(
      ohlcCoverage(
        rawDay.minutesIso,
        (rawDay.overlays.price ?? []).map((bar) => bar.minuteIdx),
      ),
    )
  }, [rawDay.minutesIso, rawDay.overlays.price, setOhlcCoverage])
  // Čas posledních dat grafu (#470): živá minuta má přednost před poslední naměřenou.
  // Tiká po 30 s, aby stáří stárlo samo — bez ticku by značka po zamrznutí sběru
  // ukazovala „čerstvo" tak dlouho, dokud nepřijde jiný render.
  const [stampNow, setStampNow] = useState(() => new Date())
  useEffect(() => {
    const timer = setInterval(() => setStampNow(new Date()), 30_000)
    return () => clearInterval(timer)
  }, [])
  const dataStamp = useMemo(() => {
    const iso = liveOverlay.minutesIso.at(-1) ?? rawDay.lastMinuteIso
    const ageMinutes = dataAgeMinutes(iso, stampNow)
    if (!iso || ageMinutes === null) return null
    return {
      label: minuteLabel(iso),
      ageMinutes,
      stale: ageMinutes >= STALE_AFTER_MINUTES,
    }
  }, [liveOverlay.minutesIso, rawDay.lastMinuteIso, stampNow])
  // Pohled grafu (pan/zoom os) — sdílený heatmapou a spodními panely (společná osa X)
  const [chartView, setChartView] = useState<ViewTransform>(DEFAULT_VIEW)
  // Zoom X per timeframe přežívá refresh i změnu instrumentu (#419);
  // reset pohledu (dvojklik/⟲) uložený zoom TF maže → návrat k fit-to-width
  const [chartZoom, setChartZoom] = usePersistentState<Record<string, number>>(
    'chartZoomX',
    {},
    clampedNumberMap(ZOOM_MIN, ZOOM_MAX),
  )
  const zoomKey = timeframe === 'daily' ? 'daily' : `intraday:${interval}`
  const savedZoomX = chartZoom[zoomKey] ?? null
  const persistZoomX = useCallback(
    (zoomX: number) => setChartZoom((previous) => ({ ...previous, [zoomKey]: zoomX })),
    [zoomKey, setChartZoom],
  )
  // Viditelné cenové pásmo osy Y per instrument (#422) — kotva na cenu, ne na
  // zoomY/offsetY, aby obnovení sedělo i po rozšíření obálky strikes
  const [chartYRange, setChartYRange] = usePersistentState<
    Record<string, { top: number; bottom: number }>
  >('chartYRange', {}, priceRangeMap())
  const yRangeKey = timeframe === 'daily' ? `daily:${symbol}` : symbol
  const savedYRange = chartYRange[yRangeKey] ?? null
  // Uložení pásma Y — volá se JEN z uživatelských gest (Heatmap onUserYRange,
  // drag pravé osy v profilu): tam pohled a grid vždy patří k sobě (#426)
  const storeYRange = useCallback(
    (range: { top: number; bottom: number }) =>
      setChartYRange((previous) => {
        const stored = previous[yRangeKey]
        if (
          stored &&
          Math.abs(stored.top - range.top) < 1e-9 &&
          Math.abs(stored.bottom - range.bottom) < 1e-9
        ) {
          return previous
        }
        return { ...previous, [yRangeKey]: range }
      }),
    [yRangeKey, setChartYRange],
  )
  // Reset pohledu (dvojklik/⟲): smaže uložený zoom X i pásmo Y → návrat k auto-fitu
  const clearSavedView = useCallback(() => {
    setChartZoom((previous) => {
      const rest = { ...previous }
      delete rest[zoomKey]
      return rest
    })
    setChartYRange((previous) => {
      const rest = { ...previous }
      delete rest[yRangeKey]
      return rest
    })
  }, [zoomKey, yRangeKey, setChartZoom, setChartYRange])
  // Cenové pásmo dne pro auto-fit osy Y (fit počítá Heatmap se svou skutečnou výškou)
  const fitRange = useMemo(() => {
    const bars = day.overlays.price ?? []
    if (bars.length === 0) return null
    return {
      low: Math.min(...bars.map((bar) => bar.low ?? bar.close)),
      high: Math.max(...bars.map((bar) => bar.high ?? bar.close)),
    }
  }, [day.overlays.price])
  // Anotace: persistence per instrument + den (SPEC 7.4)
  const annotationsState = useAnnotations(symbol, viewDate)
  // Scénář dne (#1173): jen na živém dni z poslední anotace; snímek si bere
  // z Heatmapy přes callback (ref, ne state — render nic nemění)
  const snapshotRef = useRef<((label: string) => Promise<Blob | null>) | null>(null)
  const onSnapshotReady = useCallback(
    (snapshot: ((label: string) => Promise<Blob | null>) | null) => {
      snapshotRef.current = snapshot
    },
    [],
  )
  const [scenarioDialog, setScenarioDialog] = useState<{
    annotationId: number
    path: ScenarioPathPoint[]
    entry: number
    targets: number[]
    // Snímek se pořizuje při kliknutí, PŘED otevřením dialogu — dialog graf
    // zmenší a snímek by byl pár desítek pixelů vysoký
    image: string | null
  } | null>(null)
  const [scenarioBusy, setScenarioBusy] = useState(false)
  // Paper účet (#1187 fáze 2): ticket nad grafem + čáry orderu v grafu
  const [paperTicket, setPaperTicket] = useState(false)
  const { account: paperAccount, refresh: refreshPaper } = usePaperAccount()
  const { priceInfo: paperSpot } = useAppState()
  // Strážce zápisu (#1853): kreslení, scénář a paper order v prohlížení vypnuté; zvolený
  // nástroj kreslení v prohlížení neplatí (graf dostane kurzor)
  const write = useCanWrite()
  const activeTool = write.canWrite ? annotationTool : null
  const [scenarioError, setScenarioError] = useState<string | null>(null)
  const [scenarioToast, setScenarioToast] = useState<string | null>(null)
  // Otevřené scénáře dne (auto i ruční) — kreslí se živě do heatmapy; obnova
  // à 60 s a po každém uložení. Jen živý den: v replay minulého dne nic.
  const [openScenarios, setOpenScenarios] = useState<Scenario[]>([])
  const [scenarioTick, setScenarioTick] = useState(0)
  useEffect(() => {
    if (isHistoricalExpiry) return
    let cancelled = false
    const load = () => {
      void fetchScenarios(symbol, 20).then((rows) => {
        if (cancelled) return
        const open = rows.filter((row) => row.evaluated_at === null && row.day === today)
        // Beze změny obsahu zůstává předchozí pole (#1530): duchové scénářů jsou
        // v závislostech statické vrstvy grafu a nová identita každou minutu
        // by ji zbytečně překreslovala
        setOpenScenarios((previous) =>
          JSON.stringify(previous) === JSON.stringify(open) ? previous : open,
        )
      })
    }
    load()
    const timer = window.setInterval(load, 60_000)
    return () => {
      cancelled = true
      window.clearInterval(timer)
    }
  }, [symbol, today, isHistoricalExpiry, scenarioTick])
  const scenarioGhosts = useMemo(
    () =>
      isHistoricalExpiry
        ? []
        : openScenarios
            .map((row) => annotationFromScenario(row, day.minutesIso))
            .filter((item): item is NonNullable<typeof item> => item !== null),
    [openScenarios, day.minutesIso, isHistoricalExpiry],
  )
  // Automatický scénář vzniká v enginu bez grafu — snímek dodá první otevřený
  // tab: jednou per id, až když je scénář vykreslený (ghost) a data živá
  const uploadedImagesRef = useRef<Set<number>>(new Set())
  useEffect(() => {
    // Stroj v prohlížení nezapisuje (#1853): snímek dodá tab na aktivním stroji
    if (!write.canWrite) return
    if (isHistoricalExpiry || day.source !== 'replay' || scenarioGhosts.length === 0) return
    const pending = openScenarios.find(
      (row) => row.source === 'auto' && !row.has_image && !uploadedImagesRef.current.has(row.id),
    )
    if (!pending) return
    uploadedImagesRef.current.add(pending.id)
    const timer = window.setTimeout(() => {
      void (async () => {
        const stamp = new Date().toLocaleString('cs-CZ', {
          day: '2-digit',
          month: '2-digit',
          hour: '2-digit',
          minute: '2-digit',
        })
        const blob = snapshotRef.current
          ? await snapshotRef.current(`GEXLens · ${symbol} · scénář #${pending.id} · ${stamp}`)
          : null
        if (!blob) return
        const buffer = new Uint8Array(await blob.arrayBuffer())
        let binary = ''
        for (const byte of buffer) binary += String.fromCharCode(byte)
        if (await uploadScenarioImage(pending.id, btoa(binary))) setScenarioTick((n) => n + 1)
      })()
    }, 1500) // po vykreslení ghostu (rAF) — snímek má cestu v sobě
    return () => window.clearTimeout(timer)
  }, [openScenarios, scenarioGhosts, isHistoricalExpiry, day.source, symbol, write.canWrite])
  // Ctrl+Z / Ctrl+Shift+Z nad kreslením (#590) — tlačítka ↶ ↷ dělají totéž
  const { undo: undoAnnotation, redo: redoAnnotation } = annotationsState
  const canWrite = write.canWrite
  useEffect(() => {
    // V prohlížení undo/redo nezapisuje (#1853): klávesa zůstane prohlížeči
    if (!canWrite) return
    const onKey = (event: KeyboardEvent) => {
      if (!(event.ctrlKey || event.metaKey) || event.key.toLowerCase() !== 'z') return
      const tag = (event.target as HTMLElement | null)?.tagName
      // V editovatelných polích si Ctrl+Z řeší prohlížeč sám
      if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT') return
      event.preventDefault()
      if (event.shiftKey) void redoAnnotation()
      else void undoAnnotation()
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [undoAnnotation, redoAnnotation, canWrite])

  // Přetáčení = synchronní krájení všech panelů v paměti
  const grid = useMemo(
    () => (playback.isLive ? day.grid : sliceGrid(day.grid, playback.position)),
    [day.grid, playback.isLive, playback.position],
  )
  // Projekce heatmapy do settle (ADR-0006): poslední naměřený sloupec držený
  // konstantní. Jen intraday a jen LIVE — Daily má sloupec = den; při přetáčení
  // by se projektoval vynulovaný sloupec za pozicí slice (#156).
  const projectedGrid = useMemo(() => {
    // Daily Forward (#572): měřené módy se neprojektují — osa dostane prázdné
    // sloupce budoucích dnů, model nese jen Dyn podklad (gexUnderGrid níže)
    if (timeframe === 'daily') {
      return dailyForward.length > 0 ? extendDailyGrid(grid, dailyForward.length) : grid
    }
    if (!toggles.projection || !selectedExpiry || !playback.isLive) {
      return grid
    }
    const extra = projectionLength(
      day.lastMinuteIso ?? undefined,
      expirySettleUtc(selectedExpiry, symbol),
      bucketMinutes,
    )
    return projectGrid(grid, extra)
  }, [grid, toggles.projection, timeframe, selectedExpiry, symbol, day.lastMinuteIso, bucketMinutes, playback.isLive, dailyForward]) // prettier-ignore
  // Měřič výkonu (#1409): efekt Heatmap s rastrem běží dřív než efekt rodiče,
  // takže tady je mřížka skutečných dat vykreslená — konec spanů načtení dne,
  // přepnutí symbolu a minutového updatu. Placeholder (načítání, demo) ani data
  // předchozího symbolu (první render po přepnutí, `projectedGrid` závisí na
  // symbolu) je neukončí.
  useEffect(() => {
    if (!realDay || dataSymbol !== symbol) return
    perfFinish('dayLoad')
    perfFinish('symbolSwitch')
    perfFinish('minuteUpdate')
  }, [projectedGrid, realDay, dataSymbol, symbol])
  // Dyn GEX podklad (#242): stejný slice + projekce jako hlavní grid — projekční
  // zóna nese modelované budoucí sloupce (ADR-0009 fáze 2)
  const gexUnderGrid = useMemo(() => {
    if (!gexUnderDay || !planeProfiles) return null
    const sliced = playback.isLive
      ? gexUnderDay.grid
      : sliceGrid(gexUnderDay.grid, playback.position)
    if (timeframe === 'daily') {
      // Forward GEX (#572): budoucí dny z bloků #519; hranice expirací nese
      // grid v hardEdgesX, ať blur útes nerozmaže
      return dailyForward.length > 0
        ? projectDailyForward(sliced, dailyForward, {
            profiles: planeProfiles,
            scale: heatScale,
            units: gexUnits,
          })
        : sliced
    }
    if (!toggles.projection || !selectedExpiry || !playback.isLive) {
      return sliced
    }
    const extra = projectionLength(
      day.lastMinuteIso ?? undefined,
      expirySettleUtc(selectedExpiry, symbol),
      bucketMinutes,
    )
    return projectGexField(sliced, extra, planeField, {
      profiles: planeProfiles,
      lastMinuteIso: day.lastMinuteIso,
      bucketMinutes,
      scale: heatScale,
      units: underlayUnits,
      gapMinutes: underlayPlane === 'gex' ? faGapMinutes : undefined,
    })
  }, [gexUnderDay, planeProfiles, planeField, playback.isLive, playback.position, toggles.projection, timeframe, selectedExpiry, symbol, day.lastMinuteIso, bucketMinutes, heatScale, gexUnits, underlayUnits, dailyForward, underlayPlane, faGapMinutes]) // prettier-ignore
  const projectionExtra = projectedGrid.minutes - (projectedGrid.dataMinutes ?? projectedGrid.minutes) // prettier-ignore
  const chartLabels = useMemo(() => {
    if (projectionExtra <= 0) return day.minuteLabels
    if (timeframe === 'daily') return [...day.minuteLabels, ...forwardLabels(dailyForward)]
    return [
      ...day.minuteLabels,
      ...projectionLabels(
        day.lastMinuteIso ?? undefined,
        projectionExtra,
        bucketMinutes,
        minuteLabel,
      ),
    ]
  }, [day.minuteLabels, day.lastMinuteIso, projectionExtra, bucketMinutes, timeframe, dailyForward]) // prettier-ignore
  // Úseky osy pro časové mapování zpráv (#1290): zobrazený den (koše od 0,
  // včetně projekce — nadcházející CPI padne vpravo od živé hrany, #287)
  // a historické seance se zápornými koši (#788). Daily má sloupec = den, bez markerů.
  const viewBounds = useMemo(() => sessionBoundsUtc(viewDate), [viewDate])
  const newsAxis = useMemo((): {
    view: AxisSegment | null
    /** Uzavřené seance historie, vzestupně podle osy (nejstarší první). */
    history: { date: string; segment: AxisSegment }[]
  } => {
    if (timeframe === 'daily') return { view: null, history: [] }
    const bucketMs = bucketMinutes * 60_000
    let view: AxisSegment | null = null
    const starts = bucketStartsMs(rawDay.minutesIso, rawDay.grid.minutes, bucketMinutes)
    if (starts && starts.length > 0) {
      const withProjection = new Float64Array(starts.length + Math.max(0, projectionExtra))
      withProjection.set(starts)
      for (let index = starts.length; index < withProjection.length; index += 1) {
        withProjection[index] = withProjection[index - 1] + bucketMs
      }
      view = {
        openMs: viewBounds.openMs,
        // Živá projekce sahá až k settle (max 24 h) i přes konec seance
        closeMs: isHistoricalExpiry ? viewBounds.closeMs : Number.POSITIVE_INFINITY,
        startsMs: withProjection,
        bucketMs,
        firstIdx: 0,
      }
    }
    const history: { date: string; segment: AxisSegment }[] = []
    for (const slice of historyView?.slices ?? []) {
      if (!slice.startsMs) continue
      const bounds = sessionBoundsUtc(slice.date)
      history.push({
        date: slice.date,
        segment: { ...bounds, startsMs: slice.startsMs, bucketMs, firstIdx: slice.firstBucket },
      })
    }
    history.sort((a, b) => a.segment.firstIdx - b.segment.firstIdx)
    return { view, history }
  }, [timeframe, bucketMinutes, rawDay.minutesIso, rawDay.grid.minutes, projectionExtra, viewBounds, isHistoricalExpiry, historyView]) // prettier-ignore
  // Zprávy prokliknutého upozornění projdou i filtrem „Významné" (#1290, #1305):
  // upozornění z doby před reklasifikací může nést zprávu, která dnes významná
  // není — marker se i tak zobrazí a graf se na něj posune
  const pinnedNewsIds = useMemo(() => new Set(newsFocus?.eventIds ?? []), [newsFocus])
  // Markery = všechny zprávy zobrazeného dne a historie v ose (#1290), clustery
  // po koších. Filtr „Významné" (#408, #1305) pouští jen zprávy se stupněm
  // významnosti z API (stejná definice jako upozornění) — okrajové titulky
  // plochu nezahltí, FOMC/CPI zůstávají. Uzavřené seance (historie,
  // proběhlá expirace) jdou z cache per den; živý push, dotažení ani „teď"
  // přestaví jen živý den (#1274).
  const newsMarkers = useMemo(() => {
    if (!toggles.news) return []
    const important = newsMarkerFilter === 'important'
    const markers: NewsMarker[] = []
    const append = (part: readonly NewsMarker[]) => {
      for (const marker of part) markers.push(marker)
    }
    for (const { date, segment } of newsAxis.history) {
      const dayNews = chartNews.days.get(date)
      if (dayNews) append(closedDayMarkers(dayNews, segment, important, pinnedNewsIds))
    }
    const view = newsAxis.view
    const viewNews = chartNews.days.get(viewDate)
    if (view && isHistoricalExpiry) {
      if (viewNews) append(closedDayMarkers(viewNews, view, important, pinnedNewsIds))
    } else if (view) {
      const rows: TimedNewsRow[] = viewNews ? [...viewNews.values()] : []
      // Nadcházející za horizontem seance (projekce do settle); duplicitu se
      // zprávou dne odstraní buildNewsMarkers podle id — řádek dne má přednost
      for (const row of newsData.upcoming) rows.push({ ...row, tsMs: Date.parse(row.ts_event) })
      const filtered = important ? significantOnly(rows, pinnedNewsIds) : rows
      append(buildNewsMarkers(filtered, [view], chartNews.nowMs))
    }
    return markers
  }, [toggles.news, newsMarkerFilter, newsAxis, viewDate, chartNews.days, chartNews.nowMs, newsData.upcoming, isHistoricalExpiry, pinnedNewsIds]) // prettier-ignore
  // Dialog zpráv kliknutého markeru (#408); stabilní zavření — dialog je memo
  const [newsDialogMarker, setNewsDialogMarker] = useState<NewsMarker | null>(null)
  const closeNewsDialog = useCallback(() => setNewsDialogMarker(null), [])
  // Range a pre/post (#488/#489) umí jen osa zobrazeného dne — historie a proklik
  // na jiný den je nemají a dialog u nich ukazuje datum (#1290)
  const isNewsRowInView = useCallback(
    (row: ChartNewsRow) => {
      const ms = Date.parse(row.ts_event)
      return ms >= viewBounds.openMs && ms < viewBounds.closeMs
    },
    [viewBounds],
  )
  // Proklik z upozornění (#1290): zprávy podle id → dialog; chyba je vidět
  // (hláška nad grafem, sama zmizí — vzor toastu scénáře)
  const [newsFocusError, setNewsFocusError] = useState<string | null>(null)
  useEffect(() => {
    if (!newsFocus) return
    let cancelled = false
    const fail = (message: string) => {
      setNewsFocusError(message)
      window.setTimeout(
        () => setNewsFocusError((current) => (current === message ? null : current)),
        NEWS_FOCUS_ERROR_MS,
      )
    }
    fetchNewsByIds(newsFocus.eventIds)
      .then((rows) => {
        if (cancelled) return
        const marker = markerFromRows(rows, -1, Date.now())
        setNewsDialogMarker(marker)
        if (marker) setNewsFocusError(null)
        else fail('Zprávy upozornění v databázi nejsou.')
      })
      .catch((failure: unknown) => {
        if (cancelled) return
        const reason = failure instanceof Error ? failure.message : String(failure)
        fail(`Zprávy upozornění se nepodařilo načíst: ${reason}`)
      })
    return () => {
      cancelled = true
    }
  }, [newsFocus])
  // Posun grafu na marker upozornění: jen když zpráva leží v zobrazeném dni
  // a osa je z reálných dat (demo osu nemá). `news_preopen` nese čas otevření
  // Globexu a víkendové zprávy na ose seance neleží — u něj jen dialog.
  // `release_preview` (#1296) nese čas releasu: klik před releasem = jen dialog
  // a nikdy pozdější posun — graf by jinak sám poskočil v minutě releasu, až
  // koš vznikne, a přepsal pohled, který si trader mezitím nastavil. Klik po
  // releasu posune na jeho koš (až v ose je).
  // Aplikovaný požadavek se spotřebuje: Heatmap se při odchodu z grafu
  // odmontuje a po návratu by jinak pohled skočil na staré upozornění znovu.
  const [appliedNewsFocus, setAppliedNewsFocus] = useState<number | null>(null)
  const newsFocusBucket = useMemo(() => {
    if (!newsFocus || newsFocus.nonce === appliedNewsFocus) return null
    if (newsFocus.kind === 'news_preopen' || newsFocus.tsEvent === null) return null
    const tsMs = Date.parse(newsFocus.tsEvent)
    const isRelease = newsFocus.kind === 'release_preview'
    if (isRelease && tsMs > newsFocus.requestedMs) return null
    const viewSegment = newsAxis.view
    if (rawDay.source !== 'replay' || !viewSegment) return null
    if (Number.isNaN(tsMs) || tsMs >= viewBounds.closeMs) return null
    const idx = newsBucketIndex(tsMs, isRelease, [viewSegment])
    return idx === null ? null : { idx, nonce: newsFocus.nonce }
  }, [newsFocus, appliedNewsFocus, rawDay.source, newsAxis, viewBounds])
  // Značky deníku v ose (#673, Traders mode): záznamy symbolu se párují na osu
  // stejným formatterem jako popisky (vzor news markerů). Refetch i při návratu
  // z Deníku (změna view) — nový záznam se má ukázat hned.
  // Mimo Traders mode se záznamy nečtou (viz journalMarkers) — reset stavu
  // v efektu není potřeba (#1123)
  const [journalEntries, setJournalEntries] = useState<JournalEntry[]>([])
  useEffect(() => {
    if (!tradersMode) return
    let cancelled = false
    void fetchJournal({ symbol }).then((rows) => {
      if (!cancelled) setJournalEntries(rows)
    })
    return () => {
      cancelled = true
    }
  }, [tradersMode, symbol, view])
  // Poloha značek deníku, signálů a expirací na ose (#1303): intraday časem na
  // koš zobrazeného dne (vzor news markerů #1290), Daily datem sloupce
  const axisLocator = useMemo(() => {
    if (timeframe === 'daily') return dailyAxisLocator(chartLabels, dayLabel)
    return sessionAxisLocator(newsAxis.view ? [newsAxis.view] : [], chartNews.nowMs)
  }, [timeframe, chartLabels, newsAxis.view, chartNews.nowMs])
  const journalMarkers = useMemo(() => {
    if (!tradersMode || journalEntries.length === 0) return []
    return buildJournalMarkers(journalEntries, axisLocator)
  }, [tradersMode, journalEntries, axisLocator])
  // ⌛ kalendář expirací v ose (#1189): roll, kvartální expirace (SOQ), VIX,
  // měsíční OPEX — intraday jen ze dnů, které osa nese; Daily přes celou osu
  const expiryCalendar = useExpiryCalendar()
  const expiryMarkers = useMemo(() => {
    if (expiryCalendar === null) return []
    return buildExpiryMarkers(expiryCalendar.markers, axisLocator)
  }, [expiryCalendar, axisLocator])
  // Shift+klik do plochy (#673): rychlý zápis k minutě pod kurzorem — myšlenka
  // přijde většinou až s odstupem od okamžiku, ✎ u Replay nese jen minutu playbacku
  const handleJournalQuickAdd = useCallback(
    (minuteIdx: number) => {
      if (day.minutesIso.length === 0) return
      const absolute = Math.max(0, Math.min(minuteIdx * bucketMinutes, day.minutesIso.length - 1))
      const iso = day.minutesIso[absolute]
      if (!iso) return
      setJournalDraft({ tsRef: iso })
      setView('journal')
    },
    [day.minutesIso, bucketMinutes, setJournalDraft, setView],
  )
  // Expected move dne (#676): ATM straddle v referenční minutě (první minuta
  // US seance; před openem průběžný odhad z poslední overnight). Čistě
  // klientský výpočet z mid prémií, které /replay už nese (#469). Bez brány
  // Traders mode — kartu Volatilita v briefingu (#873) zajímá vždy; EM čáry
  // v grafu si Traders mode gatuje níž.
  const dayEm = useMemo(() => {
    if (timeframe !== 'intraday') return null
    const source = rawDay.profileByMinute
    if (!source || rawDay.minutesIso.length === 0) return null
    return computeExpectedMove({
      minutesIso: rawDay.minutesIso,
      spotSeries: rawDay.spotSeries,
      rowsAt: (idx) => source.rowsAt(idx),
      usOpenMs: usOpenMs(viewDate),
    })
  }, [timeframe, rawDay, viewDate])
  const expectedMove = tradersMode ? dayEm : null
  const emLines = useMemo((): LevelLine[] => {
    if (!expectedMove) return []
    const length = day.minuteLabels.length
    const refBucket = Math.floor(expectedMove.refMinuteIdx / bucketMinutes)
    const line = (name: string, value: number): LevelLine => ({
      name,
      color: EM_COLOR,
      dash: [...EM_DASH],
      series: Array.from({ length }, (_, idx) => (idx >= refBucket ? value : null)),
    })
    const upper = line('em_upper', expectedMove.upper)
    // Vyčerpání rozsahu do cenovky: EM v bodech + kde v pásmu cena právě je
    const spotNow = lastValue(day.spotSeries, day.spotSeries.length - 1)
    const usage = spotNow === null ? null : Math.round(emUsage(expectedMove, spotNow) * 100)
    upper.labelSuffix =
      ` · EM ${Math.round(expectedMove.em * 100) / 100} b` +
      (usage === null ? '' : ` · ${usage} %`) +
      (expectedMove.preOpen ? ' (pre-open)' : '')
    return [upper, line('em_lower', expectedMove.lower)]
  }, [expectedMove, day.minuteLabels.length, day.spotSeries, bucketMinutes])
  // Referenční úrovně (#678, Traders mode): ONH/ONL, PDH/PDL, denní VWAP —
  // konfluence zdí s úrovněmi, které sleduje zbytek trhu (zeď na PDH ≠ zeď
  // v prázdnu). Z lehkých /bars, ne z /replay balíku.
  const referenceLevels = useReferenceLevels(
    symbol,
    viewDate,
    tradersMode && timeframe === 'intraday',
  )
  // Čáry paper orderu symbolu (#1187): entry bíle, stop červeně, cíl zeleně
  const paperLines = useMemo((): LevelLine[] => {
    if (!paperAccount) return []
    const length = day.minuteLabels.length
    const orders = [...paperAccount.open, ...paperAccount.working].filter(
      (order) => order.symbol === symbol,
    )
    const line = (name: string, value: number, color: string, suffix: string): LevelLine => ({
      name,
      color,
      dash: [4, 3],
      series: Array.from({ length }, () => value),
      labelSuffix: suffix,
    })
    return orders.flatMap((order) => {
      const tag = `${order.side.toUpperCase()} ${order.qty}×`
      const lines = [
        line(
          `paper_entry_${order.id}`,
          order.fill_price ?? order.entry_price,
          'rgba(235,238,245,0.85)',
          ` · ${tag}${order.status === 'open' ? '' : ' čeká'}`,
        ),
        line(`paper_stop_${order.id}`, order.stop_price, 'rgba(239,68,68,0.9)', ' · stop'),
      ]
      if (order.target_price !== null) {
        lines.push(
          line(`paper_target_${order.id}`, order.target_price, 'rgba(20,184,166,0.9)', ' · cíl'),
        )
      }
      return lines
    })
  }, [paperAccount, symbol, day.minuteLabels.length])
  const refLines = useMemo((): LevelLine[] => {
    if (!referenceLevels) return []
    const length = day.minuteLabels.length
    const constant = (name: string, value: number | null, suffix?: string): LevelLine[] =>
      value === null
        ? []
        : [
            {
              name,
              color: REF_COLOR,
              dash: [...REF_DASH],
              series: Array.from({ length }, () => value),
              ...(suffix ? { labelSuffix: suffix } : {}),
            },
          ]
    const running = referenceLevels.onRunning ? ' (běží)' : undefined
    const lines = [
      ...constant('ref_onh', referenceLevels.onHigh, running),
      ...constant('ref_onl', referenceLevels.onLow, running),
      ...constant('ref_pdh', referenceLevels.prevHigh),
      ...constant('ref_pdl', referenceLevels.prevLow),
    ]
    const vwapSeries = vwapSeriesForAxis(referenceLevels.vwap, day.minutesIso, bucketMinutes)
    if (vwapSeries.some((value) => value !== null)) {
      lines.push({ name: 'ref_vwap', color: VWAP_COLOR, series: vwapSeries })
    }
    return lines
  }, [referenceLevels, day.minuteLabels.length, day.minutesIso, bucketMinutes])
  // Šipky signálů (#295, SPEC 9.0): dropdown vybírá zobrazenou větev (S9 —
  // počítají se obě vždy); ⚠ badge při nepotvrzené intradenní změně stavu
  const signalMarkers = useMemo(() => {
    if (signalMode === 'off') return []
    const branch = signalMode === 'news' ? 'NEWS' : 'COMBINED'
    const rows = newsData.signals.filter((row) => row.mode === branch && row.symbol === symbol)
    return buildSignalMarkers(rows, axisLocator, chartLabels.length - 1, {
      warning: sentState?.unconfirmed ?? false,
    })
  }, [
    signalMode,
    newsData.signals,
    symbol,
    axisLocator,
    chartLabels.length,
    sentState?.unconfirmed,
  ])
  // Progres ke gate pro dropdown (SPEC 9.0 „collecting data")
  const signalGate = useMemo(() => signalGateInfo(newsData.stats, symbol), [newsData.stats, symbol])
  // Daily OHLC SentIndexu (#296) — jen když je Daily pohled a panel zapnutý
  const sentimentDaily = useSentimentDaily(symbol, timeframe === 'daily' && toggles.sentiment)
  const panelSeries = useMemo(() => {
    const base = playback.isLive ? day.panels : slicePanels(day.panels, playback.position)
    if (!toggles.sentiment) return base
    // Daily pohled (#296): svíčka per sloupec-den, párovaná datem přes týž
    // formatter, kterým vznikly popisky osy (vzor alignSeriesToLabels)
    if (timeframe === 'daily') {
      const byLabel = new Map(sentimentDaily.map((row) => [dayLabel(row.date), row]))
      const candles = day.minuteLabels.map((label) => {
        const row = byLabel.get(label)
        if (!row) return null
        // Práh korekce (#565) v σ → surové jednotky svíčky σ téhož dne (#640)
        const threshold =
          row.correction_level_z != null && row.sigma != null && row.sigma > 0
            ? row.correction_level_z * row.sigma
            : null
        return { open: row.open, high: row.high, low: row.low, close: row.close, threshold }
      })
      const sliced = playback.isLive ? candles : candles.slice(0, playback.position + 1)
      return { ...base, sentimentCandles: sliced }
    }
    // Sentiment přichází z jiného zdroje než bary (news-engine → API), takže
    // se páruje podle času, ne podle indexu (#288)
    const aligned = alignSeriesToLabels(newsData.series, day.minuteLabels, minuteLabel)
    // Délka řady se musí zachovat jako u ostatních panelů (#976): zkrácená řada
    // by se v `cumDeltaAreas` roztáhla na celou osu a s každou minutou přetáčení
    // by se body posouvaly doleva
    const sliced = playback.isLive ? aligned : sliceSeries(aligned, playback.position)
    return { ...base, sentiment: sliced }
  }, [
    day.panels,
    day.minuteLabels,
    newsData.series,
    sentimentDaily,
    timeframe,
    playback.isLive,
    playback.position,
    toggles.sentiment,
  ])
  const allOverlays = useMemo(
    () => (playback.isLive ? staticOverlays : sliceOverlays(staticOverlays, playback.position)),
    [staticOverlays, playback.isLive, playback.position],
  )
  const profileRows = useMemo(() => {
    if (day.profileByMinute) {
      const index = Math.min(playback.position, day.profileByMinute.length - 1)
      return day.profileByMinute.rowsAt(index)
    }
    return day.demoProfileRows ?? []
  }, [day, playback.position])
  const spot = useMemo(
    () => liveOverlay.bars.at(-1)?.close ?? lastValue(day.spotSeries, playback.position),
    [liveOverlay.bars, day.spotSeries, playback.position],
  )
  // Absolutní hodnoty buňky do tooltipu heatmapy (#470). Zdroj je profil KOŠE, ne
  // surová 1m matice: `day.raw` se agregací nepřevzorkovává, takže indexovat ji
  // indexem koše by ukazovalo cizí minutu. Ukazují se OI i Vol bez ohledu na mód —
  // obojí je měřená veličina té buňky a mód mění jen to, co se z nich kreslí.
  const cellAbsolute = useCallback(
    (bucketIdx: number, strike: number): string | null => {
      const rows = day.profileByMinute?.rowsAt(bucketIdx) ?? day.demoProfileRows
      const row = rows?.find((item) => item.strike === strike)
      if (!row) return null
      const n = (value: number) => Math.round(value).toLocaleString('cs-CZ')
      return `OI C/P ${n(row.callOi)} / ${n(row.putOi)} · Vol C/P ${n(row.callVolume)} / ${n(row.putVolume)}`
    },
    [day.profileByMinute, day.demoProfileRows],
  )
  // Dyn GEX profil minuty pod playbackem (ADR-0009) — poslední s daty do pozice.
  // Při FA zdroji čte GEX křivka pravého profilu FA řadu (#232) z 1m osy:
  // přes FA mezeru se poslední FA profil nedrží a měřený ho nezastoupí (#1632)
  const gexProfileRow = useMemo(() => {
    if (faActive) {
      return rawDay.gexProfileFa
        ? profileAt(rawDay.gexProfileFa, playbackMinuteIdx, faGapMinutes)
        : null
    }
    const source = day.gexProfile
    if (!source || source.length === 0) return null
    return profileAt(source, playback.position)
  }, [day.gexProfile, rawDay.gexProfileFa, faActive, faGapMinutes, playback.position, playbackMinuteIdx]) // prettier-ignore
  // Stabilní props pro těžké (memoizované) děti — živý spot mění jen graf, ne panely/profil
  const panelsVisible = useMemo(
    () => ({
      vol: toggles.vol,
      optVol: toggles.optVol,
      delta: toggles.delta,
      deltaFlow: toggles.deltaFlow,
      evoOi: toggles.evoOi,
      // Sentiment má od #1084 vlastní přepínač (dřív jel s checkboxem News, #288)
      sentiment: toggles.sentiment,
    }),
    [toggles.vol, toggles.optVol, toggles.delta, toggles.deltaFlow, toggles.evoOi, toggles.sentiment], // prettier-ignore
  )
  const panelTime = useMemo(
    () => ({ offsetX: chartView.offsetX, zoomX: chartView.zoomX }),
    [chartView.offsetX, chartView.zoomX],
  )
  const profileYView = useMemo(
    () => ({ offsetY: chartView.offsetY, zoomY: chartView.zoomY, baseHeight: heatSize.height }),
    [chartView.offsetY, chartView.zoomY, heatSize.height],
  )
  const handleYViewChange = useCallback(
    (next: { offsetY: number; zoomY: number }) => {
      setChartView((view) => ({ ...view, offsetY: next.offsetY, zoomY: next.zoomY }))
      // Drag pravé osy je uživatelské gesto — pásmo Y se persistuje i odsud (#426)
      const range = visiblePriceRange(
        projectedGrid.strikes,
        { offsetX: 0, zoomX: 1, offsetY: next.offsetY, zoomY: next.zoomY },
        heatSize.height,
      )
      if (range) storeYRange(range)
    },
    [projectedGrid.strikes, heatSize.height, storeYRange],
  )
  // Stavy deklarované PŘED callbacky, které je mění (react-hooks/immutability, #1123)
  const [dismissedSetups, setDismissedSetups] = useState<number[]>([])
  // Σ souhrn přes expirace v pravém profilu (čtení celkového positioningu napříč expiracemi)
  const [aggregateOn, setAggregateOn] = useState(false)
  const handleAggregateToggle = useCallback(() => setAggregateOn((value) => !value), [])
  const handleDismissSetup = useCallback(
    (id: number) => setDismissedSetups((previous) => [...previous, id]),
    [],
  )
  // Aktivní setupy (ADR-0004): karta nad grafem + úrovně entry/cíl/stop v heatmapě
  const { setups } = useSetups()
  // Vol režim pro přepočet stopu na % rozsahu v kartě setupu (#874, ADR-0028)
  const volRegime = useVolRegime(symbol, toggles.setups)
  const activeSetups = useMemo(
    () =>
      setups.filter((setup) => setup.status === 'active' && !dismissedSetups.includes(setup.id)),
    [setups, dismissedSetups],
  )
  const setupLines = useMemo<LevelLine[]>(() => {
    const minutes = grid.minutes
    // Checkbox Setupy (#399): vypnutí skryje linie, detektor běží dál
    if (!toggles.setups || minutes === 0) return []
    const line = (name: string, color: string, value: number): LevelLine => {
      // Jen poslední minuta nese hodnotu — kreslí se horizontální projekce s cenovkou
      const series: (number | null)[] = Array.from({ length: minutes }, () => null)
      series[minutes - 1] = value
      return { name, color, series, dash: [6, 5] }
    }
    return activeSetups.flatMap((setup) => [
      line(`setup-entry-${setup.id}`, SETUP_COLORS.entry, setup.entry),
      line(`setup-target-${setup.id}`, SETUP_COLORS.target, setup.target),
      line(`setup-stop-${setup.id}`, SETUP_COLORS.stop, setup.stop),
    ])
  }, [toggles.setups, activeSetups, grid.minutes])

  // GEX žebřík (#244): významné striky k pozici playbacku jako horizontální
  // úrovně s cenovkou — jednobodová série (vzor setup linií), zelená call nad
  // spotem, červená put pod ním; přípona cenovky = podíl na síle strany
  const ladderLines = useMemo<LevelLine[]>(() => {
    const minutes = grid.minutes
    if (!toggles.ladder || minutes === 0 || !day.ladder) return []
    let entry = null
    for (let i = Math.min(playback.position, day.ladder.length - 1); i >= 0; i -= 1) {
      if (day.ladder[i]) {
        entry = day.ladder[i]
        break
      }
    }
    if (!entry) return []
    // Podíl outright objemu na striku (#1007) k pozici playbacku — jen
    // informace vedle podílu na síle strany, bez vlivu na styl
    const raw = day.raw
    const rawMinute = raw ? Math.min(playback.position, raw.minutes - 1) : -1
    const outright = (strike: number, side: 'call' | 'put'): string => {
      if (!raw || rawMinute < 0) return ''
      const strikeIdx = raw.strikes.indexOf(strike)
      if (strikeIdx < 0) return ''
      const share = outrightShareAt(
        side === 'call' ? raw.callPrinted : raw.putPrinted,
        side === 'call' ? raw.callStructured : raw.putStructured,
        strikeIdx * (raw.stride ?? raw.minutes) + rawMinute,
      )
      return share === null ? '' : ` · ${Math.round(share * 100)} % outright`
    }
    const line = (strike: number, share: number, side: 'call' | 'put'): LevelLine => {
      const series: (number | null)[] = Array.from({ length: minutes }, () => null)
      series[minutes - 1] = strike
      return {
        name: `ladder-${side}-${strike}`,
        color: side === 'call' ? 'rgba(62,207,142,0.85)' : 'rgba(240,97,109,0.85)',
        series,
        dash: [6, 5],
        labelSuffix: ` · ${Math.round(share * 100)} %${outright(strike, side)}`,
      }
    }
    return [
      ...entry.callStrikes.map((strike, i) => line(strike, entry.callShares[i] ?? 0, 'call')),
      ...entry.putStrikes.map((strike, i) => line(strike, entry.putShares[i] ?? 0, 'put')),
    ]
  }, [toggles.ladder, day.ladder, day.raw, grid.minutes, playback.position])

  const aggregateRows = useAggregateProfile(
    symbol,
    viewDate,
    aggregateOn && day.source === 'replay',
    spot,
  )
  // ── Range selector (#484): okno [t1, t2] jako pár ISO minut (1m osa) ──
  // Drží se v ISO, ne v indexech — přežije přepnutí TF i playback; URL share.
  const [range, setRange] = useState<RangeSelection | null>(() =>
    decodeRange(new URLSearchParams(window.location.search).get('range')),
  )
  const [rangeTool, setRangeTool] = useState(false)
  // Klouzavý preset (#487): 'last30' v live se posouvá s příchodem nové minuty
  const [rangePresetMode, setRangePresetMode] = useState<'last30' | null>(null)
  // Poznámka k oknu (#488): „okno běží" u reakčního okna clampnutého na živou hranu
  const [rangeNote, setRangeNote] = useState<string | null>(null)
  // Duální rozsah (#489): B existuje jen vedle A; profil přepíná A / B / B−A
  const [rangeB, setRangeB] = useState<RangeSelection | null>(() =>
    decodeRange(new URLSearchParams(window.location.search).get('rangeB')),
  )
  const [rangeMode, setRangeMode] = useState<'a' | 'b' | 'diff'>('a')
  const closeRange = useCallback(() => {
    setRange(null)
    setRangeB(null)
    setRangeMode('a')
    setRangePresetMode(null)
    setRangeNote(null)
  }, [])
  useEffect(() => {
    const url = new URL(window.location.href)
    if (range) url.searchParams.set('range', encodeRange(range))
    else url.searchParams.delete('range')
    if (range && rangeB) url.searchParams.set('rangeB', encodeRange(rangeB))
    else url.searchParams.delete('rangeB')
    window.history.replaceState(null, '', url)
  }, [range, rangeB])
  useEffect(() => {
    if (!range) return
    const onKey = (event: KeyboardEvent) => {
      if (event.key === 'Escape') closeRange()
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [range, closeRange])
  const rangeSpan = useMemo(
    () =>
      range && timeframe === 'intraday' ? rangeBuckets(range, day.minutesIso, bucketMinutes) : null,
    [range, timeframe, day.minutesIso, bucketMinutes],
  )
  const rangeSpanB = useMemo(
    () =>
      range && rangeB && timeframe === 'intraday'
        ? rangeBuckets(rangeB, day.minutesIso, bucketMinutes)
        : null,
    [range, rangeB, timeframe, day.minutesIso, bucketMinutes],
  )
  const handleRangeDrag = useCallback(
    (startBucket: number, endBucket: number, which: 'a' | 'b') => {
      const length = day.minutesIso.length
      if (length === 0) return
      const fromIdx = Math.max(0, Math.min(startBucket * bucketMinutes, length - 1))
      const toIdx = Math.max(
        fromIdx,
        Math.min(endBucket * bucketMinutes + bucketMinutes - 1, length - 1),
      )
      const next = { fromIso: day.minutesIso[fromIdx], toIso: day.minutesIso[toIdx] }
      if (which === 'b') setRangeB(next)
      else setRange(next)
      setRangePresetMode(null) // ruční zásah ruší klouzavý preset (#487)
      setRangeNote(null)
    },
    [day.minutesIso, bucketMinutes],
  )
  // Nové A (nástroj/Alt+tažení) ruší B — restart srovnání (posudek #489)
  const handleRangeCreateStart = useCallback(() => {
    setRangeB(null)
    setRangeMode('a')
  }, [])
  // Pre/post event (#489): A = event−15→event, B = event→+15 — diferenční mód
  const handleMarkerPrePost = useCallback(
    (newsRow: ChartNewsRow) => {
      const result = prePostWindows(newsRow.ts_event, 15, rawDay.minutesIso.at(-1) ?? null)
      if (!result) return
      setRange(result.a)
      setRangeB(result.b)
      setRangeMode('diff')
      setRangePresetMode(null)
      setRangeNote(result.bOpen ? 'okno B běží' : null)
      setNewsDialogMarker(null)
    },
    [rawDay.minutesIso],
  )
  // Range z news markeru (#488): reakční okno zprávy — táž okna jako news_reactions
  const handleMarkerRange = useCallback(
    (newsRow: ChartNewsRow, minutes: number) => {
      const result = reactionWindow(newsRow.ts_event, minutes, rawDay.minutesIso.at(-1) ?? null)
      if (!result) return
      setRange(result.range)
      setRangeB(null)
      setRangeMode('a')
      setRangePresetMode(null)
      setRangeNote(result.open ? 'okno běží' : null)
      setNewsDialogMarker(null)
    },
    [rawDay.minutesIso],
  )
  const handleRangeCommit = useCallback(() => {
    // Klik bez tažení (prázdné okno na 1m) není výběr — zruší se
    setRange((current) => (current && current.fromIso === current.toIso ? null : current))
  }, [])
  // Presety rozsahů (#487): vstupy čistých funkcí — flip řada per 1m z bundlu,
  // pozice = poslední minuta dat (live) / pozice playbacku (replay)
  const presetInputs = useMemo(() => {
    if (timeframe !== 'intraday' || rawDay.minutesIso.length === 0) return null
    const flipSeries =
      rawDay.overlays.levels?.find((line) => line.name === 'flip')?.series ??
      rawDay.minutesIso.map(() => null)
    return {
      dateIso: viewDate,
      minutesIso: rawDay.minutesIso,
      spotSeries: rawDay.spotSeries,
      flipSeries,
      positionIdx: playbackMinuteIdx, // pozice v koších → 1m (#507)
    }
  }, [timeframe, rawDay, playbackMinuteIdx, viewDate])
  const applyPreset = useCallback(
    (preset: RangePreset) => {
      if (!presetInputs) return
      const result = presetRange(preset, presetInputs)
      if (!result) return
      setRange(result)
      setRangeB(null)
      setRangeMode('a')
      // Klouže jen v live — v replay je okno fixní k pozici (zadání #487)
      setRangePresetMode(preset === 'last30' && playback.isLive ? 'last30' : null)
      setRangeNote(null)
    },
    [presetInputs, playback.isLive],
  )
  // Klouzavé okno: nová minuta dne → posun přesně 1×/min (AC #487).
  // setState v efektu vědomě (#1123): okno je uložený stav (URL share, ruční
  // gesta, zmrazení při startu replaye) a příchod minuty nemá handler —
  // odvození při renderu by při přechodu do replaye vrátilo okno z doby
  // zapnutí presetu místo posledního posunutého.
  useEffect(() => {
    if (rangePresetMode !== 'last30' || !presetInputs || !playback.isLive) return
    const result = presetRange('last30', presetInputs)
    // eslint-disable-next-line react-hooks/set-state-in-effect -- posun okna s minutou, viz výše
    if (result) setRange(result)
  }, [rangePresetMode, presetInputs, playback.isLive])
  // Okenní profil V KLIENTOVI (posudek #484): řádky k t2 s objemem okna z 1m
  // matic (Σ přírůstků proti průběžnému maximu, #1631 — sémantika API from);
  // díry v ose se u t2 přeskakují couváním na nejbližší koš se snapshotem.
  const windowForSpan = useCallback(
    (span: { startBucket: number; endBucket: number; fromIdx: number; toIdx: number } | null) => {
      if (!span || !day.profileByMinute || !day.raw) return null
      // profileByMinute je po agregaci KOŠOVÝ (rowsAt bere index koše, #503) —
      // proto se sahá přes startBucket/endBucket, ne 1m indexy (#507 třída chyb)
      const source = day.profileByMinute
      const { startBucket: fromIdx, endBucket: toIdx } = span
      let rows2: ReturnType<typeof source.rowsAt> = []
      for (
        let idx = Math.min(toIdx, source.length - 1);
        idx >= fromIdx && rows2.length === 0;
        idx -= 1
      ) {
        rows2 = source.rowsAt(idx)
      }
      if (rows2.length === 0) return null
      const volumes = windowVolumes(day.raw, span.fromIdx, span.toIdx)
      if (!volumes) return null
      return {
        rows: windowProfileRows(rows2, volumes),
        // Hranice v mezeře objemu (#1631 = B): chip přizná měřenou část okna
        note: windowVolumeNote(volumes, span.fromIdx, span.toIdx, day.minutesIso),
      }
    },
    [day.profileByMinute, day.raw, day.minutesIso],
  )
  const rangeWindow = useMemo(() => windowForSpan(rangeSpan), [windowForSpan, rangeSpan])
  const rangeWindowB = useMemo(() => windowForSpan(rangeSpanB), [windowForSpan, rangeSpanB])
  const rangeWindowRows = rangeWindow?.rows ?? null
  const rangeWindowRowsB = rangeWindowB?.rows ?? null
  // Diferenční profil B−A (#489): surové objemy per strana, golden test v diff.test
  const rangeDiffRows = useMemo(
    () =>
      rangeMode === 'diff' && rangeWindowRows && rangeWindowRowsB
        ? diffProfileRows(rangeWindowRows, rangeWindowRowsB)
        : null,
    [rangeMode, rangeWindowRows, rangeWindowRowsB],
  )
  // Běžící engine nese CumΔ z tisků → minuty s midpoint znaménkem se
  // nekreslí ani nesčítají (ADR-0057 bod 8); pod v5 netečné
  const hideMidpointCumDelta = pipelineStatus.cumdelta_source === CUMDELTA_SOURCE_AGGRESSOR
  // CumΔ okna do chipu — kumulativ per 1m minutu z panelů (kotva se odečte);
  // mezera v okně = „—" (ADR-0057 bod 4), stejná řada jako v panelu
  const rangeCumSeries = useMemo(
    () =>
      visibleCumDelta(rawDay.panels.cumDelta, rawDay.panels.cumDeltaMidpoint, hideMidpointCumDelta)
        .values,
    [rawDay.panels.cumDelta, rawDay.panels.cumDeltaMidpoint, hideMidpointCumDelta],
  )
  const rangeCum = useMemo(
    () => (rangeSpan ? panelWindowCumDelta(rangeCumSeries, rangeSpan.fromIdx, rangeSpan.toIdx) : null), // prettier-ignore
    [rangeSpan, rangeCumSeries],
  )
  const rangeCumB = useMemo(
    () => (rangeSpanB ? panelWindowCumDelta(rangeCumSeries, rangeSpanB.fromIdx, rangeSpanB.toIdx) : null), // prettier-ignore
    [rangeSpanB, rangeCumSeries],
  )
  // Okno má přednost před Σ agregací; v duálním režimu vybírá mód A/B
  // (diff kreslí vlastní vrstvu, profil drží A jako kontext)
  const activeWindowRows = rangeMode === 'b' ? (rangeWindowRowsB ?? rangeWindowRows) : rangeWindowRows // prettier-ignore
  const displayedProfileRows =
    activeWindowRows ?? (aggregateOn && aggregateRows ? aggregateRows : profileRows)

  // Overlay přepínače odpovídají checkboxům (AC issue #24)
  const baseOverlays = useMemo(
    () =>
      visibleOverlays(allOverlays, {
        gexLevels: toggles.gexLevels,
        sessions: toggles.sessions,
        dynGex: toggles.dynGex,
        flowAdjusted: toggles.flowAdjusted,
      }),
    [allOverlays, toggles.gexLevels, toggles.sessions, toggles.dynGex, toggles.flowAdjusted],
  )

  // Seance i v projektované zóně (#195) — všechny seance dne najednou,
  // včetně US Open/Close, které teprve přijdou
  const projectedSessionMarkers = useMemo(() => {
    if (!toggles.sessions || projectionExtra <= 0 || !playback.isLive || !selectedExpiry) return []
    if (timeframe !== 'intraday' || !day.lastMinuteIso) return []
    return projectedSessions(
      day.lastMinuteIso,
      expirySettleUtc(selectedExpiry, symbol),
      bucketMinutes,
      day.grid.minutes,
    )
  }, [toggles.sessions, projectionExtra, playback.isLive, selectedExpiry, symbol, timeframe, day.lastMinuteIso, bucketMinutes, day.grid.minutes]) // prettier-ignore

  // Walls módy (SPEC 4.4): bílé čárkované linie počítané z aktuální vrstvy gridu.
  // Call/put strana vrstvy: signed vrstva se dělí na kladnou a zápornou část.
  const wallsLayers = useMemo(() => {
    if (wallsMode === 'off' || wallsMode === 'flip') return null
    const { layers } = grid
    const callLayer =
      layers.call ??
      (layers.signed ? Float32Array.from(layers.signed, (v) => Math.max(0, v)) : null)
    const putLayer =
      layers.put ??
      (layers.signed ? Float32Array.from(layers.signed, (v) => Math.max(0, -v)) : null)
    return callLayer && putLayer ? { callLayer, putLayer } : null
  }, [wallsMode, grid])
  // Hřebeny se počítají jen nad gridem — výběr dominantního (závislý na spotu)
  // je zvlášť, ať živý tick nepřepočítává ridge přes celý den
  const ridgeData = useMemo(() => {
    if ((wallsMode !== 'ridge' && wallsMode !== 'ridge_dominant') || !wallsLayers) return null
    const { callLayer, putLayer } = wallsLayers
    const magnitude = Float32Array.from(callLayer, (v, i) => v + putLayer[i])
    const tracks = ridgeTracks(magnitude, grid.minutes, grid.strikes).filter(
      (track) => track.length >= 2, // osamocený bod není hřeben
    )
    return { magnitude, tracks }
  }, [wallsMode, wallsLayers, grid.minutes, grid.strikes])
  // Dominantní hřeben (#238): jediný nejsilnější track, při shodě ten blíž spotu
  const dominantRidge = useMemo<RidgePoint[][]>(() => {
    if (wallsMode !== 'ridge_dominant' || !ridgeData) return []
    const track = dominantRidgeTrack(ridgeData.magnitude, grid.minutes, grid.strikes, ridgeData.tracks, spot) // prettier-ignore
    return track ? [track] : []
  }, [wallsMode, ridgeData, grid.minutes, grid.strikes, spot])
  const computedWalls = useMemo<LevelLine[]>(() => {
    if (wallsMode === 'off') return []
    const white = 'rgba(255,255,255,0.85)'
    const dash = [4, 3]
    if (wallsMode === 'flip') {
      const flip = allOverlays.levels?.find((line) => line.name === 'flip')
      return flip ? [{ name: 'walls:flip', color: white, dash, series: flip.series }] : []
    }
    if (!wallsLayers) return []
    const { minutes, strikes } = grid
    if (wallsMode === 'ridge' || wallsMode === 'ridge_dominant') {
      const drawn = wallsMode === 'ridge_dominant' ? dominantRidge : (ridgeData?.tracks ?? [])
      return drawn.map((track, index) => {
        const series: (number | null)[] = Array.from({ length: minutes }, () => null)
        for (const point of track) series[point.minuteIdx] = point.strike
        return { name: `walls:ridge-${index}`, color: white, dash, series }
      })
    }
    const seriesOf = (layer: Float32Array): (number | null)[] => {
      if (wallsMode === 'peak') return peakSeries(layer, minutes, strikes)
      if (wallsMode === 'center') return centerSeries(layer, minutes, strikes)
      return smoothSeries(peakSeries(layer, minutes, strikes))
    }
    return [
      { name: 'walls:call', color: white, dash, series: seriesOf(wallsLayers.callLayer) },
      { name: 'walls:put', color: white, dash, series: seriesOf(wallsLayers.putLayer) },
    ]
  }, [wallsMode, grid, allOverlays.levels, wallsLayers, ridgeData, dominantRidge])

  const overlays = useMemo(
    () => ({
      ...baseOverlays,
      // Sekundární zeď (ADR-0008): spárování po úrovních dle přepínače
      walls: [
        ...resolveSecondaryWalls(baseOverlays.walls ?? [], toggles.secondaryWall),
        ...computedWalls,
      ],
      // Čistý pohled (#238): z úrovní zbývá jen Max Pain — GEX Levels jsou jeden
      // checkbox (flip + těžiště + Max Pain), zúžení řeší filtr, ne nový přepínač
      levels: cleanView.active
        ? cleanViewLevels(baseOverlays.levels ?? [])
        : [...(baseOverlays.levels ?? []), ...setupLines, ...ladderLines, ...emLines, ...refLines, ...paperLines], // prettier-ignore
      // Budoucí seance v projekci (#195)
      sessions: [...(baseOverlays.sessions ?? []), ...projectedSessionMarkers],
      // Markery zpráv (#287) — osa nese i projekční část, takže nadcházející
      // scheduled eventy padnou napravo od živé hrany
      newsMarkers,
      // Značky deníku (#673) — jen v Traders mode (memo je bez něj prázdné)
      journalMarkers,
      // ⌛ kalendář expirací (#1189)
      expiryMarkers,
      // Šipky signálů (#295): při přetáčení jen ty, co v čase pozice existovaly
      signals: playback.isLive
        ? signalMarkers
        : signalMarkers.filter((signal) => signal.minuteIdx <= playback.position),
    }),
    [baseOverlays, computedWalls, setupLines, ladderLines, emLines, refLines, toggles.secondaryWall, projectedSessionMarkers, newsMarkers, journalMarkers, expiryMarkers, signalMarkers, paperLines, playback.isLive, playback.position, cleanView.active], // prettier-ignore
  )

  if (view === 'dashboard') {
    return (
      <Dashboard
        profileRows={profileRows}
        spot={spot}
        pcr={day.raw ? pcrAt(day.raw, Math.min(playbackMinuteIdx, day.raw.minutes - 1)) : undefined}
        pcrSeries={day.raw ? pcrVolumeSeries(day.raw) : undefined}
        callWall={lastValue(
          day.overlays.walls?.find((line) => line.name === 'call_wall')?.series,
          playback.position,
        )}
        putWall={lastValue(
          day.overlays.walls?.find((line) => line.name === 'put_wall')?.series,
          playback.position,
        )}
      />
    )
  }
  if (view === 'chain') return <ChainView />
  if (view === 'news') return <NewsView />
  if (view === 'setups') return <SetupsView />
  if (view === 'briefing') {
    // EM jen pro dnešek (#873): briefing je ranní rituál dneška; prohlížený
    // minulý den by kartě podstrčil cizí straddle
    return <BriefingView expectedMove={viewDate === sessionDateIso() ? dayEm : null} />
  }
  if (view === 'journal') return <JournalView />
  if (view === 'stats') return <StatsView />
  if (view === 'settings') return <SettingsView />

  endRenderTimer()
  return (
    <>
      <TimeframeRow />
      <TogglesRow signalGate={signalGate} />
      <div className="row heatmap-controls" role="toolbar" aria-label="Heatmapa nastavení">
        <label className="toggle">
          Mode
          <select
            value={mode}
            onChange={(event) => {
              perfBegin('modeScale') // měřič výkonu (#1409): do vykreslení kontur
              setMode(event.target.value as MeasuredHeatmapMode)
            }}
            disabled={!rawDay.raw}
            title={rawDay.raw ? undefined : 'Módy jsou dostupné jen nad intraday replay daty'}
            aria-label="Heatmap mód"
          >
            {HEATMAP_MODES.map((item) => (
              <option key={item.value} value={item.value}>
                {item.label}
              </option>
            ))}
          </select>
        </label>
        <label className="toggle">
          Scale
          <select
            value={heatScale}
            onChange={(event) => {
              perfBegin('modeScale')
              setHeatScale(event.target.value as HeatmapScale)
            }}
            disabled={!rawDay.raw}
            aria-label="Škála heatmapy"
          >
            {HEATMAP_SCALES.map((item) => (
              <option key={item.value} value={item.value}>
                {item.label}
              </option>
            ))}
          </select>
        </label>
        {/* Hint (#580): p99 poměr stran nad prahem na Linear → slabší strana
        splývá do tmy. Nikdy nepřepíná samo — škála je uživatelova volba. */}
        {scaleDominance && (
          <span className="scale-hint" data-testid="scale-hint">
            {scaleDominance.side === 'call' ? 'cally' : 'puty'} dominují{' '}
            {Math.round(scaleDominance.ratio)} : 1 —{' '}
            <button
              type="button"
              title="Přepnout škálu na √ — slabší struktura se vynoří, s daty se nic nedělá"
              onClick={() => setHeatScale('sqrt')}
            >
              zkus √ nebo Log
            </button>
            <button
              type="button"
              className="scale-hint-close"
              aria-label="Tuto nápovědu už neukazovat"
              title="Trvale skrýt"
              onClick={() => setScaleHintState('dismissed')}
            >
              ×
            </button>
          </span>
        )}
        <label className="toggle">
          Walls
          <select
            value={wallsMode}
            onChange={(event) => setWallsMode(event.target.value as WallsMode)}
            aria-label="Walls mód"
          >
            {WALLS_MODES.map((item) => (
              <option key={item.value} value={item.value}>
                {item.label}
              </option>
            ))}
          </select>
        </label>
        <label className="toggle">
          Styl
          <select value={style} onChange={(event) => setStyle(event.target.value as HeatmapStyle)}>
            <option value="gradient">Gradient</option>
            <option value="blobs">Blobs</option>
          </select>
        </label>
        <label className="toggle">
          Contours
          <select
            value={contours}
            onChange={(event) => setContours(event.target.value as ContoursMode)}
          >
            <option value="off">Off</option>
            <option value="major">Major</option>
            <option value="all">All</option>
            <option value="flip">Flip</option>
            <option value="major+flip">Major + Flip</option>
            <option value="all+flip">All + Flip</option>
          </select>
        </label>
        <label className="toggle">
          Cena
          <select
            value={priceStyle}
            onChange={(event) => setPriceStyle(event.target.value as PriceStyle)}
            aria-label="Styl ceny"
          >
            <option value="line">Křivka</option>
            <option value="candles">Svíčky</option>
          </select>
        </label>
        <label className="toggle">
          Viditelnost
          <input
            type="range"
            min={10}
            max={100}
            value={Math.round(priceOpacity * 100)}
            onChange={(event) => setPriceOpacity(Number(event.target.value) / 100)}
            aria-label="Viditelnost ceny"
            className="opacity-slider"
          />
        </label>
        <span className="separator" />
        {ANNOTATION_TOOLS.map(({ tool, label }) => (
          <button
            key={label}
            className={activeTool === tool && !rangeTool ? 'chip active' : 'chip'}
            disabled={tool !== null && !write.canWrite}
            title={tool !== null ? write.title : undefined}
            onClick={() => {
              setAnnotationTool(tool)
              setRangeTool(false) // nástroje se vylučují — oba chytají tažení
            }}
          >
            {label}
          </button>
        ))}
        {/* Scénář dne (#1173): z poslední anotace, jen živý den — nikdy do minulosti */}
        <button
          className="chip"
          data-testid="scenario-button"
          disabled={
            isHistoricalExpiry ||
            day.source !== 'replay' ||
            annotationsState.annotations.length === 0 ||
            spot === null ||
            !write.canWrite
          }
          title={
            write.title ??
            'Uloží poslední nakreslenou anotaci jako scénář dne: snímek grafu, cíle v pořadí (z geometrie, jde upravit) a termín (dnes nebo později). Po termínu engine vyhodnotí zásah cílů a odchylku od cesty; výsledek v Briefingu a Stats. Jen na živém dni.'
          }
          onClick={() => {
            const last = annotationsState.annotations[annotationsState.annotations.length - 1]
            if (!last || spot === null) return
            const path = pathFromAnnotation(last.payload, day.minutesIso)
            if (path.length === 0) return
            setScenarioError(null)
            const entry = spot
            void (async () => {
              const stamp = new Date().toLocaleString('cs-CZ', {
                day: '2-digit',
                month: '2-digit',
                hour: '2-digit',
                minute: '2-digit',
              })
              const blob = snapshotRef.current
                ? await snapshotRef.current(`GEXLens · ${symbol} · ${stamp}`)
                : null
              let image: string | null = null
              if (blob) {
                const buffer = new Uint8Array(await blob.arrayBuffer())
                let binary = ''
                for (const byte of buffer) binary += String.fromCharCode(byte)
                image = btoa(binary)
              }
              setScenarioDialog({
                annotationId: last.id,
                path,
                entry,
                targets: targetsFromPath(path, entry),
                image,
              })
            })()
          }}
        >
          ✎ Scénář
        </button>
        {/* Paper order (#1187): ticket nad grafem, fily dělá engine */}
        <button
          className={paperTicket ? 'chip active' : 'chip'}
          data-testid="paper-ticket-button"
          title={
            write.title ??
            'Paper order: vstup, stop, cíl, kontrakty ze sizingu — fily simuluje engine proti živé ceně, risk vrstva blokuje'
          }
          disabled={paperAccount === null || !write.canWrite}
          onClick={() => setPaperTicket((value) => !value)}
        >
          ⚡ Order
        </button>
        {/* Range selector (#484): tažením vyber okno [t1, t2] */}
        <button
          className={rangeTool ? 'chip active' : 'chip'}
          onClick={() => {
            setRangeTool((value) => !value)
            setAnnotationTool(null)
          }}
          title="Rozsah: tažením v grafu vyber časové okno — pravý profil a P/C se přepnou na okno. Hotové okno pak uprav přímo tažením: za okraj měníš tu stranu, tažením uvnitř posouváš celé okno (data se přepočítávají živě). Nové okno: tento nástroj mimo stávající okno, nebo Alt+tažení kdykoli. Esc/× zavře."
        >
          ⧉ Rozsah
        </button>
        {/* Presety rozsahů (#487): jedním klikem typická okna */}
        {timeframe === 'intraday' && (
          <select
            className="range-preset-select"
            value=""
            aria-label="Preset rozsahu"
            title="Typická okna jedním klikem — US open +30 min, RTH, Globex noc, posledních 30 min (v live klouže s časem), od posledního průchodu flipem"
            onChange={(event) => {
              const preset = event.target.value as RangePreset | ''
              if (preset) applyPreset(preset)
            }}
          >
            <option value="">Preset…</option>
            {RANGE_PRESETS.map(({ value, label }) => {
              const available = presetInputs !== null && presetRange(value, presetInputs) !== null
              return (
                <option
                  key={value}
                  value={value}
                  disabled={!available}
                  title={available ? undefined : presetDisabledReason(value)}
                >
                  {label}
                  {available ? '' : ` (${presetDisabledReason(value)})`}
                </option>
              )
            })}
          </select>
        )}
        {/* Preset „Čistý pohled" (#238): dominantní ridge + Max Pain + cena,
            druhé kliknutí vrátí snímek voleb */}
        <button
          className={cleanView.active ? 'chip active' : 'chip'}
          aria-pressed={cleanView.active}
          onClick={toggleCleanView}
          title={CLEAN_VIEW_TOOLTIP}
          data-testid="clean-view-toggle"
        >
          ✦ Čistý pohled
        </button>
        <input
          type="color"
          aria-label="Barva anotace"
          value={annotationColor}
          onChange={(event) => setAnnotationColor(event.target.value)}
        />
        {/* Undo/redo kreslení (#590) — pokrývá i mazání gumou a přesun (#589) */}
        <button
          className="chip"
          onClick={() => void annotationsState.undo()}
          disabled={!annotationsState.canUndo || !write.canWrite}
          aria-label="Zpět"
          title={write.title ?? 'Zpět (Ctrl+Z)'}
        >
          ↶
        </button>
        <button
          className="chip"
          onClick={() => void annotationsState.redo()}
          disabled={!annotationsState.canRedo || !write.canWrite}
          aria-label="Vpřed"
          title={write.title ?? 'Vpřed (Ctrl+Shift+Z)'}
        >
          ↷
        </button>
        <span className="muted" data-testid="data-source">
          {day.source === 'replay'
            ? `replay ${viewDate}${isHistoricalExpiry ? ' · den expirace' : ''}`
            : day.source === 'blank'
              ? 'bez dat'
              : 'demo data'}
        </span>
        {/* Čas posledních dat u grafu (#470): když engine přestane sbírat, graf
        vypadá jako živý — jen se přestane hýbat. Tady je to vidět hned. */}
        {dataStamp && (
          <span
            className={dataStamp.stale ? 'data-stamp stale' : 'data-stamp'}
            data-testid="data-stamp"
            title={
              dataStamp.stale
                ? `Poslední data jsou ${Math.floor(dataStamp.ageMinutes)} min stará — sběr stojí, nebo je trh zavřený.`
                : 'Čas poslední minuty, kterou graf má (bar nebo snapshot).'
            }
          >
            {dataStamp.stale ? '⊘' : '◷'} Data {dataStamp.label}
          </span>
        )}
        {/* FA zdroj (#232): graf ukazuje ODHAD, ne měření — badge to musí křičet.
            Den bez FA řad se přizná, OI vrstvy jsou prázdné (#1632) */}
        {faActive && (
          <span
            className="fa-badge"
            data-testid="fa-badge"
            title={[
              'OI vrstvy, Dyn GEX podklad i GEX křivka profilu jedou z FA odhadu OI — je to model, ne měření.',
              '• od mechaniky v6 OI_est = ranní OI + ρ·objem strany za seanci, bez znaménka toku; zavírání pozic nevidí (ADR-0061)',
              '• do v6 OI_est = ranní OI + α·čistý tok z midpoint testu (ADR-0011)',
              '• minuta bez FA řad (od v6 bez měřeného objemu IBKR, FA vypnutá do kalibrace) je mezera, ne měřené OI',
              '• OI Δ složka pravého profilu zůstává měřená',
              ...(faDayEmpty
                ? [
                    '• tento den FA řady nemá — FA píše jen aktivní řetěz plné pipeline (ne sekundární expirace ani ad-hoc pohled) a od v6 až po kalibraci (badge „FA“ ve stavové liště)',
                    '• měřené OI: přepínač OI → Měřené',
                  ]
                : []),
            ].join('\n')}
          >
            {faDayEmpty ? 'FA odhad · den bez FA' : 'FA odhad'}
          </span>
        )}
        <button
          className={showReplay ? 'chip active' : 'chip'}
          aria-label="Replay ovládání"
          title="Zobrazit/skrýt přehrávání dne (skryté = vždy live)"
          onClick={() => {
            if (showReplay) playback.goLive() // zavření vrací graf na live
            setShowReplay((value) => !value)
          }}
        >
          ⏮ Replay
        </button>
        {/* Ovládání replaye přímo v liště grafu (#1126 3f), ne jako samostatný
            pruh pod panely — slider je vedle tlačítka, které ho zapnulo */}
        {showReplay && <PlaybackBar playback={playback} inline />}
        {/* Rychlý vstup do deníku (#673): okamžik = minuta pod playbackem */}
        <button
          className="chip"
          aria-label="Záznam do deníku k této minutě"
          title="Otevře Deník s předvyplněným okamžikem (aktuální minuta playbacku). Přesnou minutu vybereš Shift+klikem do grafu."
          onClick={() => {
            const minuteIso = playback.isLive
              ? new Date().toISOString()
              : (day.minutesIso[playbackMinuteIdx] ?? new Date().toISOString())
            setJournalDraft({ tsRef: minuteIso })
            setView('journal')
          }}
        >
          ✎
        </button>
      </div>
      {paperTicket && paperAccount && (
        <PaperTicketDialog
          symbol={symbol}
          account={paperAccount}
          spot={paperSpot.last}
          expiry={selectedExpiry}
          onPlaced={() => {
            setPaperTicket(false)
            refreshPaper()
          }}
          onCancel={() => setPaperTicket(false)}
        />
      )}
      {scenarioDialog && (
        <ScenarioDialog
          symbol={symbol}
          entry={scenarioDialog.entry}
          path={scenarioDialog.path}
          suggestedTargets={scenarioDialog.targets}
          today={today}
          busy={scenarioBusy}
          error={scenarioError}
          onCancel={() => setScenarioDialog(null)}
          onConfirm={(draft: ScenarioDraft) => {
            const pending = scenarioDialog
            setScenarioBusy(true)
            setScenarioError(null)
            void (async () => {
              const result = await createScenario({
                symbol,
                entry: pending.entry,
                path: pending.path,
                targets: draft.targets,
                deadline: draft.deadline,
                annotation_id: pending.annotationId,
                note: draft.note || null,
                image_png_base64: pending.image,
              })
              setScenarioBusy(false)
              if (!result.ok) {
                setScenarioError(result.error)
                return
              }
              setScenarioDialog(null)
              setScenarioTick((n) => n + 1)
              setScenarioToast(
                `Scénář #${result.scenario.id} uložen · cíle ${result.scenario.targets.join(' → ')} · termín ${result.scenario.deadline}`,
              )
              window.setTimeout(() => setScenarioToast(null), 6000)
            })()
          }}
        />
      )}
      {scenarioToast && (
        <div className="scenario-toast" role="status">
          {scenarioToast}
        </div>
      )}
      <div className="chart-row">
        <div className="chart-column">
          <main className="chart-area" aria-label="Heatmapa">
            <Heatmap
              grid={projectedGrid}
              underGrid={gexUnderGrid}
              underPalette={planePalette}
              style={style}
              contours={contours}
              overlays={overlays}
              liveBars={liveOverlay.bars}
              liveLabels={liveOverlay.labels}
              minuteLabels={chartLabels}
              forwardMarkers={dailyForwardMarkers}
              cellAbsolute={cellAbsolute}
              priceStyle={priceStyle}
              priceOpacity={priceOpacity}
              annotations={annotationsState.annotations}
              ghostAnnotations={scenarioGhosts}
              bucketMinutes={bucketMinutes}
              minutesIso={day.minutesIso}
              annotationTool={activeTool}
              annotationColor={annotationColor}
              // Prohlížení (#1853): bez handlerů Heatmap anotace nekreslí, nemaže ani nepřesouvá
              onAnnotationCreate={
                write.canWrite ? (payload) => void annotationsState.create(payload) : undefined
              }
              onAnnotationErase={
                write.canWrite ? (id) => void annotationsState.erase(id) : undefined
              }
              onAnnotationMove={
                write.canWrite
                  ? (id, payload) => void annotationsState.move(id, payload)
                  : undefined
              }
              onSnapshotReady={onSnapshotReady}
              view={chartView}
              onViewChange={setChartView}
              initialZoomX={savedZoomX}
              initialPriceRange={savedYRange}
              onUserZoomX={persistZoomX}
              onUserYRange={storeYRange}
              onViewReset={clearSavedView}
              fitRange={fitRange}
              onLogicalSizeChange={setHeatSize}
              dateLabel={
                timeframe === 'intraday' ? viewDate.split('-').reverse().join('.') : undefined
              }
              resetKey={`${symbol}|${selectedExpiry}|${timeframe}|${interval}|${viewDate}`}
              priceTick={priceTick(symbol)}
              onNewsMarkerClick={setNewsDialogMarker}
              onJournalMarkerClick={() => setView('journal')}
              onJournalQuickAdd={timeframe === 'intraday' ? handleJournalQuickAdd : undefined}
              range={rangeSpan ? { startBucket: rangeSpan.startBucket, endBucket: rangeSpan.endBucket } : null} // prettier-ignore
              rangeB={rangeSpanB ? { startBucket: rangeSpanB.startBucket, endBucket: rangeSpanB.endBucket } : null} // prettier-ignore
              onRangeDrag={timeframe === 'intraday' ? handleRangeDrag : undefined}
              onRangeCreateStart={handleRangeCreateStart}
              onRangeCommit={handleRangeCommit}
              rangeCreate={rangeTool}
              history={historyView}
              onNeedHistory={timeframe === 'daily' ? undefined : historyBars.requestMore}
              focusBucket={newsFocusBucket}
              onFocusApplied={setAppliedNewsFocus}
            />
            {/* Chip aktivního range (#484): popisek okna + CumΔ okna + zavření */}
            {range && timeframe === 'intraday' && (
              <div className="range-chip" role="status" data-testid="range-chip">
                ⧉ {rangeB ? 'A ' : ''}
                {rangeLabel(range)}
                {rangeB && ` · B ${rangeLabel(rangeB)}`}
                {rangeNote && ` · ⏳ ${rangeNote}`}
                {rangeCum !== null &&
                  ` · CumΔ${rangeB ? ' A' : ' okna'} ${windowCumLabel(rangeCum)}`}
                {rangeB && rangeCumB !== null && ` · B ${windowCumLabel(rangeCumB)}`}
                {(rangeWindow?.note || rangeWindowB?.note) && (
                  <span data-testid="range-volume-note" title={RANGE_VOLUME_NOTE_TITLE}>
                    {rangeWindow?.note && ` · ${rangeB ? 'A ' : ''}${rangeWindow.note}`}
                    {rangeWindowB?.note && ` · B ${rangeWindowB.note}`}
                  </span>
                )}
                {/* Duální rozsah (#489): +B vytvoří navazující okno, mód přepíná profil */}
                {!rangeB && (
                  <button
                    className="chip"
                    onClick={() => {
                      const next = followUpRange(range, rawDay.minutesIso.at(-1) ?? null)
                      if (next) {
                        setRangeB(next)
                        setRangeMode('diff')
                      }
                    }}
                    disabled={followUpRange(range, rawDay.minutesIso.at(-1) ?? null) === null}
                    title="Přidá druhé okno B (stejná šířka hned za A) — profil pak umí A / B / B−A. Okraje a posun táhneš stejně jako u A; nové A (tažením mimo okna) srovnání zruší."
                  >
                    +B
                  </button>
                )}
                {rangeB && (
                  <select
                    value={rangeMode}
                    onChange={(event) => setRangeMode(event.target.value as 'a' | 'b' | 'diff')}
                    aria-label="Mód duálního rozsahu"
                    title="A / B = profil daného okna; B−A = diferenční profil (co event změnil: nárůst aktivity doprava, pokles doleva)"
                  >
                    <option value="a">A</option>
                    <option value="b">B</option>
                    <option value="diff">B−A</option>
                  </select>
                )}
                {rangePresetMode === 'last30' && (
                  <span className="muted" title="Okno se posouvá s novou minutou (preset)">
                    ⟳
                  </span>
                )}
                <button
                  className="chip"
                  onClick={closeRange}
                  aria-label="Zavřít range"
                  title="Zavře okno (také Esc) — profil se vrátí na živý stav"
                >
                  ×
                </button>
              </div>
            )}
            {newsDialogMarker && (
              <NewsMarkerDialog
                marker={newsDialogMarker}
                onClose={closeNewsDialog}
                onSetRange={timeframe === 'intraday' ? handleMarkerRange : undefined}
                onSetPrePost={timeframe === 'intraday' ? handleMarkerPrePost : undefined}
                isInView={isNewsRowInView}
              />
            )}
            {/* Zprávy grafu (#1290): chyba načtení nesmí vypadat jako den bez zpráv */}
            {toggles.news && (chartNews.error || newsFocusError) && (
              <div className="stale-banner" role="status" data-testid="news-load-error">
                {newsFocusError ??
                  `Zprávy do grafu se nepodařilo načíst (${chartNews.error}) — markery můžou chybět, další pokus do minuty.`}
              </div>
            )}
            {/* Checkbox Setupy (#399): globální viditelnost vrstvy setupů */}
            {toggles.setups && (
              <SetupCard
                setups={activeSetups}
                onDismiss={handleDismissSetup}
                riskAccountUsd={riskAccountUsd}
                riskPct={riskPct}
                volRegime={volRegime}
              />
            )}
            {/* Data se nedaří obnovit (#516): zobrazený stav je starý — nikdy
                tiše neukazovat zastaralé jako živé */}
            {/* Doskok na starší seanci (#946) musí být VIDĚT. O víkendu a o svátku
                je čekaný, ale ve všední den znamená, že sběr pro dnešek neběžel —
                a tichá záměna dne za starší je horší než demo, které aspoň
                křičelo, že něco chybí. Hlásí se fakt, nediagnostikuje se příčina:
                uživatel podle data sám pozná, jestli je to v pořádku. */}
            {expiryFallback && (
              <div className="stale-banner" role="status" data-testid="expiry-fallback-banner">
                {`Pro ${expiryIsoDate(expiryFallback.requested) ?? expiryFallback.requested} nejsou uložená data — ` +
                  `zobrazena poslední seance ${expiryIsoDate(expiryFallback.shown) ?? expiryFallback.shown}. ` +
                  'Mimo obchodní dny je to očekávané; ve všední den to znamená, že sběr neběžel.'}
              </div>
            )}
            {/* Rekonstruovaný úsek (#617) musí být vidět: doplněná minuta nese
                cenu a objem, ale ŽÁDNÝ tok — CumΔ z ní spočítat nejde. Kdyby
                splynula s měřenou, uživatel by četl díru jako naměřený klid.
                Týž princip jako šrafovaná chybějící OI (#465). Zavíratelný
                s pamětí otisku rekonstrukce (#977). */}
            <ReconstructedBanner
              symbol={symbol}
              date={viewDate}
              reconstructedIso={day.reconstructedIso}
            />
            {/* Bar z tisků tastytrade za výpadku barů IBKR (#1772): změřený,
                ale jiným zdrojem — tiché přepnutí zdroje zakazuje ADR-0025. */}
            <ReconstructedBanner
              symbol={symbol}
              date={viewDate}
              reconstructedIso={day.tastyBarsIso}
              kind="tasty"
            />
            {staleData && (
              <div className="stale-banner" role="status" data-testid="stale-banner">
                {`Data se nedaří obnovit (${staleData.failures}× po sobě) — zobrazen stav z ` +
                  (staleData.lastMinuteIso
                    ? `${new Date(staleData.lastMinuteIso).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })} (${Math.max(0, Math.round((staleData.atMs - new Date(staleData.lastMinuteIso).getTime()) / 60000))} min staré)`
                    : 'neznámého času')}
              </div>
            )}
            {/* Probuzení zařízení (#1784): do dočtení stav z doby před spánkem */}
            {waking && !staleData && (
              <div className="stale-banner" role="status" data-testid="waking-banner">
                {'Zařízení spalo — dočítám data, zatím zobrazen stav z ' +
                  (waking.lastMinuteIso
                    ? new Date(waking.lastMinuteIso).toLocaleTimeString([], {
                        hour: '2-digit',
                        minute: '2-digit',
                      })
                    : 'neznámého času')}
              </div>
            )}
            {dailyProgress && (
              <div className="demo-banner" role="status" data-testid="daily-loading">
                {`Načítám denní pohled (${dailyProgress.done}/${dailyProgress.total} dnů)…`}
              </div>
            )}
            {day.source === 'blank' && (
              <div className="demo-banner" role="status" data-testid="day-loading">
                {availability === 'unavailable'
                  ? 'API je nedostupné nebo se spouští — data zatím nejdou načíst, zkouším znovu…'
                  : `Načítám data ${symbol}…`}
              </div>
            )}
            {day.source === 'demo' && !dailyProgress && (
              <div className="demo-banner" role="status">
                {isHistoricalExpiry
                  ? `Demo data — pro expiraci ${viewDate} už nejsou uložená data ` +
                    '(mimo retenci 14 dní).'
                  : adhocLoading
                    ? `Zakládám pohled ${symbol} přes tastytrade — svíčky a první heatmapa ` +
                      'do ~10 s (ad-hoc pohled, #206).'
                    : `Demo data — pro ${symbol} zatím nejsou uložená živá data.` +
                      (timeframe === 'intraday'
                        ? ' Engine začne sbírat do ~5 minut po přidání do watchlistu.'
                        : '')}
              </div>
            )}
            {/* Karta Breaking news (E-6.28c): sbalená je jen štítek, graf nezmenšuje */}
            <BreakingNewsOverlay />
          </main>
          {(toggles.vol || toggles.optVol || toggles.delta || toggles.deltaFlow) && (
            <div
              className="panel-divider-h"
              role="separator"
              aria-label="Výška spodních panelů"
              aria-orientation="horizontal"
              onPointerDown={(event) => {
                panelDragRef.current = { y: event.clientY, height: panelHeight }
                event.currentTarget.setPointerCapture(event.pointerId)
              }}
              onPointerMove={(event) => {
                const drag = panelDragRef.current
                if (!drag) return
                // Tažení nahoru panely zvětšuje (předěl sedí nad nimi). Delta myši
                // se dělí počtem viditelných panelů — mění se výška KAŽDÉHO z nich,
                // takže hrana bloku jinak utíká N× rychleji než kurzor (#177)
                // Počítají se VŠECHNY zapnuté panely (i Evo OI a Sentiment) —
                // do #1066 jen čtyři, takže se šesti panely hrana utíkala 1,5×
                const visibleCount = Math.max(
                  1,
                  Object.values(panelsVisible).filter(Boolean).length,
                )
                const next = drag.height + (drag.y - event.clientY) / visibleCount
                setPanelHeight(
                  Math.min(PANEL_HEIGHT_MAX, Math.max(PANEL_HEIGHT_MIN, Math.round(next))),
                )
                // Globální předěl sjednocuje: individuální výšky (#792) se mažou,
                // jinak by část panelů tažení ignorovala a hrana bloku poskakovala
                setPanelHeights((previous) => (Object.keys(previous).length > 0 ? {} : previous))
              }}
              onPointerUp={() => {
                panelDragRef.current = null
              }}
            />
          )}
          <BottomPanels
            data={panelSeries}
            visible={panelsVisible}
            width={heatSize.width}
            time={panelTime}
            // Shodné měřítko osy X s heatmapou i při projekci (ADR-0006) —
            // panely samy kreslí dál jen naměřená data
            totalMinutes={projectedGrid.minutes}
            height={panelHeight}
            heights={panelHeights}
            onHeightChange={onPanelHeightChange}
            // Vodorovné tažení v panelu = posun sdílené časové osy (27. 8.)
            onTimePan={(dx) => setChartView((view) => ({ ...view, offsetX: view.offsetX + dx }))}
            range={rangeSpan ? { startBucket: rangeSpan.startBucket, endBucket: rangeSpan.endBucket } : null} // prettier-ignore
            rangeB={rangeSpanB ? { startBucket: rangeSpanB.startBucket, endBucket: rangeSpanB.endBucket } : null} // prettier-ignore
            hideMidpointCumDelta={hideMidpointCumDelta}
          />
        </div>
        <div
          className="panel-divider"
          role="separator"
          aria-label="Šířka pravého panelu"
          aria-orientation="vertical"
          onPointerDown={(event) => {
            dividerDragRef.current = { x: event.clientX, width: profileWidth }
            event.currentTarget.setPointerCapture(event.pointerId)
          }}
          onPointerMove={(event) => {
            const drag = dividerDragRef.current
            if (!drag) return
            // Tažení doleva panel rozšiřuje; horní mez nechá jen ~360 px na graf
            const next = drag.width + (drag.x - event.clientX)
            const maxWidth =
              typeof window !== 'undefined' ? Math.max(640, window.innerWidth - 360) : 640
            setProfileWidth(Math.min(maxWidth, Math.max(180, Math.round(next))))
          }}
          onPointerUp={() => {
            dividerDragRef.current = null
          }}
        />
        <StrikeProfile
          rows={displayedProfileRows}
          spot={spot}
          width={profileWidth}
          yView={profileYView}
          onYViewChange={handleYViewChange}
          aggregate={day.source === 'replay' ? aggregateOn : null}
          onAggregateToggle={handleAggregateToggle}
          gexProfile={gexProfileRow}
          gexUnits={gexUnits}
          axisStrikes={day.grid.strikes}
          symbol={symbol}
          multiplier={contractMultiplier}
          expiry={selectedExpiry}
          windowLabel={
            activeWindowRows && range
              ? rangeB
                ? `${rangeMode === 'b' ? 'B' : 'A'} ${rangeLabel(rangeMode === 'b' && rangeB ? rangeB : range)}`
                : rangeLabel(range)
              : null
          }
          diffRows={rangeDiffRows}
          compareRows={
            rangeB && rangeWindowRows && rangeWindowRowsB
              ? { a: rangeWindowRows, b: rangeWindowRowsB }
              : null
          }
        />
      </div>
    </>
  )
}

function Shell() {
  const { theme, priceInfo, ohlcCoverage: ohlcCoverageInfo } = useAppState()
  // Ctrl+kolečko / pinch (chodí jako ctrl+wheel) NAD GRAFEM a jeho ukazateli
  // nesmí zoomovat stránku — tam patří zoom grafu (#179). Mimo .chart-row
  // (sidebar, lišty) zůstává zoom prohlížeče plně funkční, jinak by se
  // rozjetý page zoom nedal vrátit (#181); Ctrl+0 / Ctrl± fungují vždy.
  useEffect(() => {
    const blockPageZoom = (event: WheelEvent) => {
      if (!event.ctrlKey) return
      if (event.target instanceof Element && event.target.closest('.chart-row')) {
        event.preventDefault()
      }
    }
    window.addEventListener('wheel', blockPageZoom, { passive: false })
    return () => window.removeEventListener('wheel', blockPageZoom)
  }, [])
  return (
    <div className="app" data-theme={theme}>
      <Sidebar />
      <div className="main-column">
        <ViewerBanner />
        <InstrumentHeader
          lastPrice={priceInfo.last ?? undefined}
          changePct={priceInfo.changePct ?? undefined}
          ohlc={ohlcCoverageInfo}
        />
        <MainContent />
        <StatusBar />
      </div>
    </div>
  )
}

/** CumΔ okna do chipu (#483): mezera v okně (ADR-0057 bod 4) = „—", jinak se znaménkem. */
function windowCumLabel(value: number | 'gap'): string {
  if (value === 'gap') return '— (neměřeno)'
  return `${value >= 0 ? '+' : ''}${Math.round(value).toLocaleString('cs-CZ')}`
}

export default function App({ socket }: { socket?: LiveSocket }) {
  return (
    <AppStateProvider socket={socket}>
      <CrosshairProvider>
        <Shell />
      </CrosshairProvider>
    </AppStateProvider>
  )
}
