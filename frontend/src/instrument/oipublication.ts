/** OI z předchozí publikace (#1952 C): archiv OI dne po publikačním okně CME
nenese novou publikaci. Engine srovnává archiv aktivní expirace s předchozím
obchodním dnem — uvnitř obálky strany s IBKR měřením (`/status.ibkr_oi_published`),
mimo ni křídla z tasty (`/status.wide_oi_published`, #1611). `false` = IBKR strany
u podkladu se změnily u méně než 15 % (pravidlo stráže kalibrace, #1981), nebo se
nezměnila žádná strana; `null` nebo chybějící klíč = publikaci nečekáme nebo nevíme,
a to značka není. ES 4. 12. 2026 tak běžel celý den na OI z 2. 12. a nic to
neoznačilo. */

export interface OiPublicationStatus {
  ibkr_oi_published?: Record<string, boolean | null>
  wide_oi_published?: Record<string, boolean | null>
}

/** Která část OI symbolu nese předchozí publikaci; null = značka se neukazuje. */
export interface StaleOiParts {
  ibkr: boolean
  wings: boolean
}

export function staleOiParts(status: OiPublicationStatus, symbol: string): StaleOiParts | null {
  const ibkr = status.ibkr_oi_published?.[symbol] === false
  const wings = status.wide_oi_published?.[symbol] === false
  return ibkr || wings ? { ibkr, wings } : null
}

/** Tooltip chipu — odrážky a `\n` (vzor `ivRankTooltip`). */
export function staleOiTooltip(parts: StaleOiParts): string {
  return [
    'OI z předchozí publikace (#1952): archiv OI dne po publikačním okně CME nenese novou publikaci proti předchozímu obchodnímu dni.',
    ...(parts.ibkr
      ? [
          '• obálka IBKR aktivní expirace: u podkladu se změnilo méně než 15 % stran, GEX, flip, zdi a profil stojí na OI o den starším',
          '• seance dne se do kalibrace ρ nezapočítá',
        ]
      : []),
    ...(parts.wings
      ? [
          '• křídla z tasty mimo obálku: OI zdi, Max Pain a P/C mimo obálku nesou předchozí publikaci',
        ]
      : []),
    '• nejčastěji CME OI za předchozí den nevydalo; když dorazí později, značka zmizí s dalším čtením',
  ].join('\n')
}
