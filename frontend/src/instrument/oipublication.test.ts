import { describe, expect, it } from 'vitest'
import { staleOiParts, staleOiTooltip } from './oipublication'

describe('OI z předchozí publikace (#1952 C)', () => {
  it('značka jen při false, ne při null ani chybějícím klíči', () => {
    expect(staleOiParts({}, 'ES')).toBeNull()
    expect(
      staleOiParts({ ibkr_oi_published: { ES: null }, wide_oi_published: { ES: null } }, 'ES'),
    ).toBeNull()
    expect(staleOiParts({ ibkr_oi_published: { ES: true, NQ: false } }, 'ES')).toBeNull()
    expect(staleOiParts({ ibkr_oi_published: { ES: false } }, 'ES')).toEqual({
      ibkr: true,
      wings: false,
    })
    expect(
      staleOiParts({ ibkr_oi_published: { ES: true }, wide_oi_published: { ES: false } }, 'ES'),
    ).toEqual({ ibkr: false, wings: true })
  })

  it('tooltip v odrážkách podle části, kalibrace ρ jen u obálky IBKR', () => {
    const ibkr = staleOiTooltip({ ibkr: true, wings: false })
    expect(ibkr.split('\n')[0]).toContain('OI z předchozí publikace')
    expect(ibkr).toContain('• obálka IBKR')
    expect(ibkr).toContain('kalibrace ρ')
    expect(ibkr).not.toContain('• křídla z tasty')
    const wings = staleOiTooltip({ ibkr: false, wings: true })
    expect(wings).toContain('• křídla z tasty')
    expect(wings).not.toContain('kalibrace ρ')
  })
})
