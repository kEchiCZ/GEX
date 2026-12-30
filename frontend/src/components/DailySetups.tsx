/** Setupy → Denní setupy (#2113, #2127, ADR-0064 bod 1): měřený setup „Slabý závěr“ pro ES a NQ.

Záložka není vázaná na zobrazený instrument: `GET /daily-setups` vrací oba naráz. Na
instrument ukazuje stav záznamu s časem poslední vyhodnocené minuty, výhrady k datům,
přepnutí kontraktu, kartu řady v1 s kontrolními body, karty tří pravidel v2 se srovnáním
skupin a knihovnu obchodů se stavem podmínek u každého signálu. Čísla počítá server, UI je
jen vykresluje. Co je pro čtení nutné, je vidět jako text (na mobilu se tooltip neukáže);
tooltipy jen doplňují. */
import type { ReactNode } from 'react'
import {
  CAVEATS_TOOLTIP,
  CHECKPOINTS_TOOLTIP,
  checkpointStateLabel,
  COMPARISON_TOOLTIP,
  CONDITION_STATES,
  conditionSourceText,
  conditionStateText,
  conditionValuesText,
  DRAWDOWN_TOOLTIP,
  EXIT_TOOLTIP,
  formatDay,
  formatIbs,
  formatMinute,
  formatPrice,
  formatSharpe,
  formatSigned,
  formatUsd,
  GROUP_LABELS,
  HOLD_TOOLTIP,
  MEASURED_ONLY_TOOLTIP,
  positioningTooltip,
  PRICES_TOOLTIP,
  PROVISIONAL_TOOLTIP,
  R_TOOLTIP,
  RULE_TRADES_TOOLTIP,
  RULE_VALUE_TOOLTIP,
  ruleLabel,
  RULES_TOOLTIP,
  ruleShortLabel,
  ruleTooltip,
  sharpeTooltip,
  STATUS_TOOLTIP,
  statusText,
  tradeEntryText,
  tradeExitText,
  tradeReasonLabel,
  tradeRollsText,
  TRADES_TOOLTIP,
  tradeStatusLabel,
  UNFILLED_TOOLTIP,
  usdTooltip,
  VALUE_TOOLTIP,
} from '../api/dailySetups'
import type {
  DailySetupRoll,
  DailySetupRule,
  DailySetupSeries,
  DailySetupSymbol,
  DailySetupTrade,
} from '../api/dailySetups'
import { useDailySetups } from '../hooks/useDailySetups'

/** Kolik posledních dnů s výhradou se vypíše jmenovitě; starší jen počtem. */
const CAVEAT_DAYS_SHOWN = 5

function toneClass(value: number | null): string | undefined {
  if (value === null || value === 0) return undefined
  return value > 0 ? 'r-positive' : 'r-negative'
}

function Tile({
  label,
  value,
  tone,
  title,
  testId,
}: {
  label: string
  value: ReactNode
  tone?: number | null
  title?: string
  testId?: string
}) {
  return (
    <div className="stat" title={title}>
      <span className="stat-label muted">{label}</span>
      <span className={`stat-value ${toneClass(tone ?? null) ?? ''}`} data-testid={testId}>
        {value}
      </span>
    </div>
  )
}

/** Posledních pár dnů jmenovitě, starší počtem („… a 12 starších“). */
function recentDays(days: string[]): string {
  const shown = days.slice(-CAVEAT_DAYS_SHOWN).reverse()
  const older = days.length - shown.length
  return shown.join(', ') + (older > 0 ? ` … a ${older} starších` : '')
}

function StatusLine({ block }: { block: DailySetupSymbol }) {
  const text = statusText(block.status, block.error !== null)
  const evaluated = block.status?.evaluated_to ?? null
  return (
    <div
      className={`library-status daily-status daily-status-${text.tone}`}
      title={STATUS_TOOLTIP}
      data-testid={`daily-status-${block.symbol}`}
    >
      <span>
        Stav: <strong>{text.label}</strong>
      </span>
      <span data-testid={`daily-evaluated-${block.symbol}`}>
        vyhodnoceno do: {evaluated === null ? 'zatím žádná minuta' : formatMinute(evaluated)}
      </span>
      <span>
        poslední uzavřený den: {block.closed_day === null ? '—' : formatDay(block.closed_day)}
      </span>
      {text.detail !== null && text.detail !== '' && (
        <span className="daily-status-detail">{text.detail}</span>
      )}
      {text.note !== null && <strong className="daily-status-note">{text.note}</strong>}
    </div>
  )
}

function Caveats({ block }: { block: DailySetupSymbol }) {
  const incomplete = block.incomplete_days.map(
    (item) => `${formatDay(item.day)} (${item.minutes} minut, ${item.excluded} vyřazených)`,
  )
  const missing = block.missing_days.map(formatDay)
  if (incomplete.length === 0 && missing.length === 0) {
    return (
      <p className="muted setups-page-note" data-testid={`daily-caveats-${block.symbol}`}>
        Výhrady k datům: žádné.
      </p>
    )
  }
  return (
    <p
      className="setups-page-note daily-caveats"
      title={CAVEATS_TOOLTIP}
      data-testid={`daily-caveats-${block.symbol}`}
    >
      Výhrady k datům:
      {incomplete.length > 0 &&
        ` bar s příznakem ${incomplete.length}× (${recentDays(incomplete)})`}
      {incomplete.length > 0 && missing.length > 0 && ' ·'}
      {missing.length > 0 && ` den bez baru ${missing.length}× (${recentDays(missing)})`}
    </p>
  )
}

function RollLine({ roll }: { roll: DailySetupRoll }) {
  if (roll.old_contract === null) {
    return <li className="muted">výchozí kontrakt záznamu {roll.new_contract}</li>
  }
  // Stát může i ověřené přepnutí (pipeline sleduje starší kontrakt): ověření se tím nemaže
  const verified =
    roll.verified_at !== null
      ? `ověřeno${roll.verified_through === null ? '' : ` dnem ${formatDay(roll.verified_through)}`}`
      : roll.halt_reason !== null
        ? 'neověřeno, ověřování stojí'
        : 'prozatímní, ověřování běží'
  return (
    <li>
      {roll.old_contract} → {roll.new_contract}:{' '}
      {roll.boundary_ts === null
        ? 'hranice zatím nezměřena'
        : `hranice ${formatMinute(roll.boundary_ts)}`}
      {roll.gap !== null && `, mezera ${formatSigned(roll.gap)} b`}
      {roll.excluded_minutes > 0 && `, vyřazeno ${roll.excluded_minutes} minut jiného kontraktu`} (
      <span
        className={
          roll.verified_at === null && roll.halt_reason === null
            ? 'daily-provisional-text'
            : undefined
        }
      >
        {verified}
      </span>
      )
      {roll.halt_reason !== null && (
        <strong className="r-negative"> · záznam stojí: {roll.halt_reason}</strong>
      )}
    </li>
  )
}

function Rolls({ block }: { block: DailySetupSymbol }) {
  if (block.rolls.length === 0) return null
  return (
    <div className="daily-rolls" data-testid={`daily-rolls-${block.symbol}`}>
      <span className="muted">Přepnutí kontraktu:</span>
      <ul>
        {block.rolls.map((roll) => (
          <RollLine key={roll.new_contract} roll={roll} />
        ))}
      </ul>
    </div>
  )
}

function SeriesCard({ block, series }: { block: DailySetupSymbol; series: DailySetupSeries }) {
  const card = series.card
  const hasTrades = card.trades > 0
  return (
    <div className="daily-series" data-testid={`daily-card-${block.symbol}-${series.variant}`}>
      <h4>
        Karta {series.variant}{' '}
        <span className="muted">
          · definice {series.definition} · {card.days} dnů řady · otevřené obchody{' '}
          {series.open_trades} · čekající signály {series.pending_signals}
        </span>
      </h4>
      <div className="setups-stats">
        <Tile label="Obchody" value={card.trades} title={TRADES_TOOLTIP} testId="daily-trades" />
        <Tile label="Neprovedené signály" value={card.unfilled} title={UNFILLED_TOOLTIP} />
        <Tile
          label="Úspěšnost"
          value={card.win_rate === null ? '—' : `${Math.round(card.win_rate * 100)} %`}
        />
        <Tile
          label="Σ R"
          value={hasTrades ? formatSigned(card.sum_r) : '—'}
          tone={hasTrades ? card.sum_r : null}
          title={R_TOOLTIP}
        />
        <Tile label="Ø R" value={formatSigned(card.mean_r)} tone={card.mean_r} title={R_TOOLTIP} />
        <Tile
          label="USD uzavřených"
          value={hasTrades ? formatUsd(card.sum_usd) : '—'}
          tone={hasTrades ? card.sum_usd : null}
          title={VALUE_TOOLTIP}
          testId="daily-sum-usd"
        />
        <Tile
          label="Hodnota řady"
          value={formatUsd(series.value_usd)}
          tone={series.value_usd}
          title={VALUE_TOOLTIP}
          testId="daily-value-usd"
        />
        <Tile
          label={`Držení 1 ${block.micro}`}
          value={formatUsd(series.hold_usd)}
          tone={series.hold_usd}
          title={HOLD_TOOLTIP}
        />
        <Tile
          label="Největší propad"
          value={card.days === 0 ? '—' : formatUsd(card.max_drawdown)}
          tone={card.days === 0 ? null : card.max_drawdown}
          title={DRAWDOWN_TOOLTIP}
        />
        <Tile
          label="Nejhorší den"
          value={formatUsd(card.worst_day)}
          tone={card.worst_day}
          title={DRAWDOWN_TOOLTIP}
        />
        <Tile
          label="Sharpe ± chyba"
          value={formatSharpe(card.sharpe)}
          title={sharpeTooltip(card.sharpe, series.measured_sharpe)}
          testId="daily-sharpe"
        />
        <Tile label="Sharpe z měření" value={series.measured_sharpe.toFixed(2)} />
      </div>
      <div className="setups-table-wrap">
        <table
          className="setups-table setups-split daily-checkpoints"
          aria-label={`Kontrolní body ${block.symbol} ${series.variant}`}
          title={CHECKPOINTS_TOOLTIP}
        >
          <thead>
            <tr>
              <th scope="col">Kontrolní bod</th>
              <th scope="col">Seancí</th>
              <th scope="col">Hodnotí se</th>
              <th scope="col">Stav</th>
            </tr>
          </thead>
          <tbody>
            {series.checkpoints.map((checkpoint) => (
              <tr key={checkpoint.day}>
                <td>{formatDay(checkpoint.day)}</td>
                <td>{checkpoint.sessions}</td>
                <td>{checkpoint.verdict ? 'verdikt' : 'jen kolaps'}</td>
                <td className={checkpoint.state === null ? 'muted' : undefined}>
                  {checkpointStateLabel(checkpoint, block.closed_day)}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <p className="muted setups-page-note">
        Stav v kontrolním bodě je výpočet z denní řady. Jako verdikt platí, až má každá výhrada k
        datům zapsanou příčinu. Žádný verdikt není svolení obchodovat.
      </p>
    </div>
  )
}

/** Karta pravidla v2: metriky karty v1 nad obchody, které pravidlo vzalo, měřítko držení
a srovnání skupin. Popis bez verdiktu: kontrolní body, Sharpe z měření ani neprovedené signály
nemá. */
function RuleCard({ block, rule }: { block: DailySetupSymbol; rule: DailySetupRule }) {
  const card = rule.card
  const hasTrades = card.trades > 0
  return (
    <div
      className="daily-series daily-rule"
      data-testid={`daily-card-${block.symbol}-${rule.variant}`}
    >
      <h4 title={ruleTooltip(rule.variant)}>
        Karta {rule.variant}{' '}
        <span className="muted">
          · {ruleLabel(rule.variant)} · definice {rule.definition} · otevřené obchody{' '}
          {rule.open_trades}
        </span>
      </h4>
      <div className="setups-stats">
        <Tile
          label="Obchody"
          value={card.trades}
          title={RULE_TRADES_TOOLTIP}
          testId="daily-trades"
        />
        <Tile
          label="Úspěšnost"
          value={card.win_rate === null ? '—' : `${Math.round(card.win_rate * 100)} %`}
        />
        <Tile
          label="Σ R"
          value={hasTrades ? formatSigned(card.sum_r) : '—'}
          tone={hasTrades ? card.sum_r : null}
          title={R_TOOLTIP}
        />
        <Tile label="Ø R" value={formatSigned(card.mean_r)} tone={card.mean_r} title={R_TOOLTIP} />
        <Tile
          label="USD uzavřených"
          value={hasTrades ? formatUsd(card.sum_usd) : '—'}
          tone={hasTrades ? card.sum_usd : null}
          title={RULE_VALUE_TOOLTIP}
          testId="daily-sum-usd"
        />
        <Tile
          label="Hodnota řady"
          value={formatUsd(rule.value_usd)}
          tone={rule.value_usd}
          title={RULE_VALUE_TOOLTIP}
          testId="daily-value-usd"
        />
        <Tile
          label={`Držení 1 ${block.micro}`}
          value={formatUsd(rule.hold_usd)}
          tone={rule.hold_usd}
          title={HOLD_TOOLTIP}
        />
        <Tile
          label="Největší propad"
          value={card.days === 0 ? '—' : formatUsd(card.max_drawdown)}
          tone={card.days === 0 ? null : card.max_drawdown}
          title={DRAWDOWN_TOOLTIP}
        />
        <Tile
          label="Nejhorší den"
          value={formatUsd(card.worst_day)}
          tone={card.worst_day}
          title={DRAWDOWN_TOOLTIP}
        />
        <Tile
          label="Sharpe ± chyba"
          value={formatSharpe(card.sharpe)}
          title={sharpeTooltip(card.sharpe, null)}
          testId="daily-sharpe"
        />
      </div>
      <div className="setups-table-wrap">
        <table
          className="setups-table setups-split daily-comparison"
          aria-label={`Srovnání obchodů v1 podle pravidla ${rule.variant} ${block.symbol}`}
          title={COMPARISON_TOOLTIP}
        >
          <thead>
            <tr>
              <th scope="col">Obchody v1</th>
              <th scope="col">Počet</th>
              <th scope="col">Σ R</th>
              <th scope="col">Ø R</th>
            </tr>
          </thead>
          <tbody>
            {CONDITION_STATES.map((state) => {
              const group = rule.comparison[state]
              const filled = group.trades > 0
              return (
                <tr
                  key={state}
                  data-testid={`daily-group-${block.symbol}-${rule.variant}-${state}`}
                >
                  <td>{GROUP_LABELS[state]}</td>
                  <td>{group.trades}</td>
                  <td className={filled ? toneClass(group.sum_r) : undefined}>
                    {filled ? formatSigned(group.sum_r) : '—'}
                  </td>
                  <td className={toneClass(group.mean_r)}>{formatSigned(group.mean_r)}</td>
                </tr>
              )
            })}
          </tbody>
        </table>
      </div>
    </div>
  )
}

function Rules({ block }: { block: DailySetupSymbol }) {
  const rules = block.rules
  if (rules === undefined) {
    // API starší než záložka pravidla nedodá: říct to, ne mlčet ani spadnout
    return (
      <p
        className="setups-summary-error r-negative"
        role="alert"
        data-testid={`daily-rules-missing-${block.symbol}`}
      >
        Karty pravidel v2 server nedodal: API je starší než tato záložka.
      </p>
    )
  }
  return (
    <div className="daily-rules" data-testid={`daily-rules-${block.symbol}`}>
      <h4 title={RULES_TOOLTIP}>
        Pravidla v2{' '}
        <span className="muted">· výběry z obchodů v1 podle opčního positioningu u signálu</span>
      </h4>
      <p className="muted setups-page-note">
        Pravidlo vezme obchod v1, jen když jeho podmínka u signálu platí; obchod je jinak stejný
        jako ve v1. Karty jsou popis bez verdiktu a kontrolních bodů: obchodů pravidla je za rok
        příliš málo na to, aby rozdíl proti v1 něco doložil, a žádné pravidlo není svolení
        obchodovat. Srovnání dělí uzavřené obchody v1 na ty, které pravidlo vzalo, které vynechalo a
        u kterých data chyběla; otevřený obchod do něj přibude po uzavření.
      </p>
      {rules.map((rule) => (
        <RuleCard key={`${rule.variant}-${rule.definition}`} block={block} rule={rule} />
      ))}
    </div>
  )
}

/** Stav tří podmínek pravidel v2 u signálu: stav (u „bez dat“ důvod), přečtené hodnoty a z čeho
se četlo, všechno jako text. */
function Conditions({ trade }: { trade: DailySetupTrade }) {
  const positioning = trade.positioning
  if (positioning === undefined) {
    return <span className="muted">server stav podmínek nedodal</span>
  }
  return (
    <span className="daily-conditions">
      {positioning.rules.map((condition) => {
        const detail = [conditionValuesText(condition), conditionSourceText(condition)]
          .filter((part) => part !== '')
          .join(' · ')
        return (
          <span key={condition.variant} data-testid={`daily-condition-${condition.variant}`}>
            {ruleShortLabel(condition.variant)}: <strong>{conditionStateText(condition)}</strong>
            {detail !== '' && <span className="muted"> · {detail}</span>}
          </span>
        )
      })}
      <span className="muted">závěr dne {formatPrice(positioning.close)}</span>
    </span>
  )
}

function TradeRow({ block, trade }: { block: DailySetupSymbol; trade: DailySetupTrade }) {
  const rolls = tradeRollsText(trade)
  const unfilled = trade.status === 'unfilled'
  return (
    <tr
      className={trade.provisional ? 'daily-provisional' : undefined}
      data-testid={`daily-trade-${block.symbol}-${trade.signal_day}-${trade.variant}`}
    >
      <td data-label="Signál">{formatDay(trade.signal_day)}</td>
      <td data-label="Varianta">{trade.variant}</td>
      <td data-label="IBS">{formatIbs(trade.ibs)}</td>
      <td data-label="ATR">{formatPrice(trade.atr)}</td>
      <td data-label="Stav" title={unfilled ? UNFILLED_TOOLTIP : undefined}>
        <span>
          {tradeStatusLabel(trade)}
          {rolls !== '' && ` · ${rolls}`}
          {trade.provisional && (
            <span className="daily-badge" title={PROVISIONAL_TOOLTIP}>
              {' '}
              náhled
            </span>
          )}
        </span>
      </td>
      <td data-label="Vstup" title={PRICES_TOOLTIP}>
        {tradeEntryText(trade)}
      </td>
      <td data-label="Stop" title={PRICES_TOOLTIP}>
        {formatPrice(trade.stop)}
      </td>
      <td data-label="Výstup" title={PRICES_TOOLTIP}>
        {tradeExitText(trade)}
      </td>
      <td data-label="Důvod" title={unfilled ? UNFILLED_TOOLTIP : EXIT_TOOLTIP}>
        {tradeReasonLabel(trade)}
      </td>
      <td data-label="R" title={R_TOOLTIP}>
        <span className={toneClass(trade.r)}>{formatSigned(trade.r)}</span>
      </td>
      <td data-label={`USD / 1 ${block.micro}`} title={usdTooltip(trade, block.micro)}>
        <span className={toneClass(trade.usd)}>{formatUsd(trade.usd)}</span>
      </td>
      <td
        data-label="Pravidla v2"
        title={trade.positioning === undefined ? undefined : positioningTooltip(trade.positioning)}
      >
        <Conditions trade={trade} />
      </td>
    </tr>
  )
}

function Trades({ block }: { block: DailySetupSymbol }) {
  if (block.trades.length === 0) {
    return (
      <p className="muted setups-page-note" data-testid={`daily-trades-empty-${block.symbol}`}>
        Knihovna obchodů: zatím žádný signál.
      </p>
    )
  }
  return (
    <>
      <div className="setups-table-wrap">
        {/* Třída library-table: na úzké obrazovce řádek jako karta s popisky z data-label */}
        <table
          className="setups-table library-table daily-table"
          aria-label={`Obchody denního setupu ${block.symbol}`}
        >
          <thead>
            <tr>
              <th scope="col">Signál</th>
              <th scope="col">Varianta</th>
              <th scope="col">IBS</th>
              <th scope="col">ATR</th>
              <th scope="col">Stav</th>
              <th scope="col">Vstup</th>
              <th scope="col">Stop</th>
              <th scope="col">Výstup</th>
              <th scope="col">Důvod</th>
              <th scope="col">R</th>
              <th scope="col">USD / 1 {block.micro}</th>
              <th scope="col">Pravidla v2</th>
            </tr>
          </thead>
          <tbody>
            {block.trades.map((trade) => (
              <TradeRow
                key={`${trade.variant}-${trade.definition}-${trade.signal_day}`}
                block={block}
                trade={trade}
              />
            ))}
          </tbody>
        </table>
      </div>
      <p className="muted setups-page-note">
        Ceny jsou upravené o mezery přepnutí kontraktu, od prvního přepnutí se od grafu liší o
        součet mezer · náhled = neuzavřený den, řádek se může změnit a do karty nevstupuje · u
        neprovedeného signálu je ve sloupci Vstup vstupní minuta, ne vstup · R a USD jen u
        uzavřeného obchodu, za 1 {block.micro} po nákladech · časy v čase prohlížeče · Pravidla v2 =
        stav tří podmínek zapsaný při uzavření dne signálu (obchod v1 se stavem „platí“ pravidlo
        vzalo, se stavem „neplatí“ vynechalo, bez dat = podmínku nešlo vyhodnotit); závěr dne a
        úrovně u nich jsou ve skutečných cenách kontraktu
      </p>
    </>
  )
}

function SymbolBlock({ block }: { block: DailySetupSymbol }) {
  return (
    <section
      className="daily-symbol"
      aria-label={`Denní setup ${block.symbol}`}
      data-testid={`daily-symbol-${block.symbol}`}
    >
      <h3>
        {block.symbol}{' '}
        <span className="muted">
          · 1 {block.micro}, {block.point_usd} $ za bod
        </span>
      </h3>
      <StatusLine block={block} />
      {block.error !== null ? (
        <p
          className="setups-summary-error r-negative"
          role="alert"
          data-testid={`daily-error-${block.symbol}`}
        >
          Záznam {block.symbol} nejde vyhodnotit, karta ani obchody se proto neukazují:{' '}
          {block.error}
        </p>
      ) : (
        <>
          <Caveats block={block} />
          <Rolls block={block} />
          {block.series.map((series) => (
            <SeriesCard
              key={`${series.variant}-${series.definition}`}
              block={block}
              series={series}
            />
          ))}
          <Rules block={block} />
          <Trades block={block} />
        </>
      )}
    </section>
  )
}

export function DailySetups() {
  const { record, failed } = useDailySetups()
  const micros =
    record === null
      ? ''
      : ` (${record.symbols.map((item) => `${item.micro} ${item.point_usd} $ za bod`).join(', ')})`
  return (
    <section className="daily-setups" aria-label="Denní setupy">
      <header className="setups-summary">
        <h2>Denní setupy · Slabý závěr</h2>
        {record !== null && (
          <span className="muted" data-testid="daily-scope">
            měří se od {formatDay(record.measurement_start)}
          </span>
        )}
      </header>
      <p className="setups-page-note" title={MEASURED_ONLY_TOOLTIP} data-testid="daily-measured">
        Jen měřený setup: stop je nad rozpočtem rizika (ADR-0038), proto je bez upozornění, mimo
        brzdy a jeho součty se nemíchají se souhrnem Přehledu ani s Knihovnou. USD jsou skutečné za
        1 mikro kontrakt po nákladech{micros}, ne ×10.
      </p>
      {failed && record === null && (
        <p className="muted setups-summary-error" role="alert" data-testid="daily-failed">
          Denní setupy se nepodařilo načíst ze serveru (API nebo databáze).
        </p>
      )}
      {failed && record !== null && (
        <p className="setups-summary-error r-negative" role="alert" data-testid="daily-stale">
          Server teď neodpovídá: údaje níže jsou z posledního úspěšného načtení.
        </p>
      )}
      {record === null && !failed && <p className="muted">Načítám denní setupy…</p>}
      {record !== null && !record.recorded && (
        <p className="setups-page-note" data-testid="daily-not-recorded">
          Záznam na tomto stroji ještě není: úloha enginu, která denní setup počítá, tu zatím
          neběžela. Až poběží, ukážou se tu obchody a karty od {formatDay(record.measurement_start)}
          .
        </p>
      )}
      {record !== null &&
        record.recorded &&
        record.symbols.map((block) => <SymbolBlock key={block.symbol} block={block} />)}
    </section>
  )
}
