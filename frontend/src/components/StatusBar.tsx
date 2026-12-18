/** Stavová lišta pipeline (SPEC 3.7 + 7.1) — živě ze status kanálu /ws/live. */
import { daysLabel, faAlphaBadge, useFaAlpha, type FaAlphaBadge } from '../hooks/useFaAlpha'
import { CUMDELTA_SOURCE_AGGRESSOR } from '../replay/loader'
import { useAppState } from '../state/AppState'

/** Tooltip badge FA — odrážky a `\n` (vzor `ivRankTooltip`). `prints` = engine
běží pod tisky (v6); stav ρ pod v5 (návrat pinem z v6) engine násobí čistým tokem. */
function faAlphaTooltip(badge: FaAlphaBadge, prints: boolean): string {
  if (badge.kind === 'uncalibrated') {
    return [
      `FA odhad OI je vypnutý do kalibrace ρ (ADR-0061): ${badge.days} z ${badge.minDays} platných dnů.`,
      '• ρ se kalibruje každé ráno z objemu strany za seanci proti ΔOI dalšího rána',
      '• den s mezerou snímků řetězu za otevřeného trhu bod nedá',
      '• α z čistého toku (midpoint i tisky) je jiná veličina a nepočítá se',
      '• do té doby engine FA vrstvu (odhad OI, FA levels, FA profil) nepíše',
    ].join('\n')
  }
  if (badge.source === 'volume') {
    return [
      'Kalibrovaná ρ flow-adjusted odhadu OI (ADR-0061):',
      '• ρ = podíl objemu strany za seanci, který se ráno propíše do OI',
      prints
        ? '• odhad = ranní OI + ρ·objem strany, bez znaménka toku'
        : '• engine v5 (návrat z v6) ale ρ násobí čistým tokem jako α — odhad = ranní OI + ρ·čistý tok',
      '• FA OI jen přibývá — zavírání pozic nevidí',
      '• kalibrace z řetězu další expirace (celou seanci sekundár), medián přes strany, EMA přes dny',
      '• ρ z řetězu další expirace je proxy pro aktivní 0DTE řetěz, ten se nekalibruje',
      '• počet = kolik platných dnů už kalibrace započetla',
    ].join('\n')
  }
  return [
    'Kalibrovaná α flow-adjusted odhadu OI (ADR-0011):',
    '• medián poměru skutečného ΔOI k čistému toku z ranních validací, EMA přes dny',
    '• počet = kolik čistých dnů už kalibrace započetla',
    badge.source === CUMDELTA_SOURCE_AGGRESSOR
      ? '• čistý tok z tisků se stranou agresora od burzy (ADR-0057)'
      : '• čistý tok z midpoint testu (mechanika v5)',
  ].join('\n')
}

function formatBytes(bytes?: number): string {
  if (bytes === undefined) return '—'
  const units = ['B', 'kB', 'MB', 'GB']
  let value = bytes
  let unit = 0
  while (value >= 1024 && unit < units.length - 1) {
    value /= 1024
    unit += 1
  }
  return `${value.toFixed(unit === 0 ? 0 : 1)} ${units[unit]}`
}

export function StatusBar() {
  const { status, symbol } = useAppState()
  // Kalibrovaná FA α (#232 fáze 2), pod v6 ρ z objemu (ADR-0061); bez ní „nekalibrováno n/5“
  const faAlpha = faAlphaBadge(
    useFaAlpha(),
    symbol,
    status.cumdelta_source,
    Object.keys(status.cumdelta_coverage ?? {}),
  )
  const greeks =
    status.greeks_complete !== undefined && status.greeks_total !== undefined
      ? `Greeks ${status.greeks_complete}/${status.greeks_total}`
      : 'Greeks —'
  const repair =
    (status.repair_count ?? 0) > 0
      ? `Repair: retrying ${status.repair_count} incomplete strikes`
      : null
  const lines =
    status.lines_utilization !== undefined
      ? `Lines ${Math.round(status.lines_utilization * 100)} %`
      : null
  const disk = `Disk ${formatBytes(status.disk_usage_bytes)} / ${formatBytes(status.disk_limit_bytes)}`
  // Engine v roli prohlížení (#1847) nesbírá a spojení nemá: ne „Stale“ ani výpadek (#1853)
  const viewer = status.engine === 'viewer'
  // Vypnutý přepínač „IBKR na serveru“ (#1977): Gateway stojí záměrně, ne výpadek
  const ibkrOff = !viewer && status.ibkr_on_server === false
  const connection = viewer ? '—' : ibkrOff ? 'vypnuto' : (status.connection ?? status.engine)
  const liveStamp = status.last_tick_ts
    ? `● Live ${status.last_tick_ts}`
    : status.engine === 'online'
      ? '● Live'
      : viewer
        ? 'Prohlížení'
        : 'Stale'

  return (
    <footer className="status-bar" aria-label="Stav pipeline">
      <span data-testid="status-greeks">{greeks}</span>
      {repair && <span data-testid="status-repair">{repair}</span>}
      {lines && <span data-testid="status-lines">{lines}</span>}
      <span data-testid="status-disk">{disk}</span>
      {faAlpha && (
        <span
          data-testid="status-fa-alpha"
          title={faAlphaTooltip(faAlpha, status.cumdelta_source === CUMDELTA_SOURCE_AGGRESSOR)}
        >
          {faAlpha.kind === 'calibrated'
            ? `FA ${faAlpha.source === 'volume' ? 'ρ' : 'α'}=${faAlpha.alpha.toFixed(2)} · ${daysLabel(faAlpha.days)}`
            : `FA nekalibrováno ${faAlpha.days}/${faAlpha.minDays}`}
        </span>
      )}
      <span data-testid="status-ibkr">
        IBKR: {connection}
        {!ibkrOff && status.port !== undefined ? ` :${status.port}` : ''}
      </span>
      <span data-testid="status-live">{liveStamp}</span>
    </footer>
  )
}
