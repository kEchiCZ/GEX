import { describe, expect, it } from 'vitest'
import { ENVELOPE_EDGE_POINTS, envelopeEdgeSuffix, nearEnvelopeEdge } from './envelope'

describe('zeď a flip u okraje obálky (#1940 C)', () => {
  it('do 25 b od kteréhokoli okraje, bez obálky nevíme', () => {
    expect(ENVELOPE_EDGE_POINTS).toBe(25)
    // ES 3. 12. 12:18: obálka 7215–7615, call wall 7500 i put wall 7250 (35 b) uvnitř
    expect(nearEnvelopeEdge(7500, 7215, 7615)).toBe(false)
    expect(nearEnvelopeEdge(7250, 7215, 7615)).toBe(false)
    expect(nearEnvelopeEdge(7240, 7215, 7615)).toBe(true)
    expect(nearEnvelopeEdge(7615, 7215, 7615)).toBe(true)
    expect(nearEnvelopeEdge(7590, 7215, 7615)).toBe(true)
    expect(nearEnvelopeEdge(7589, 7215, 7615)).toBe(false)
    expect(nearEnvelopeEdge(7500, null, 7615)).toBeNull()
  })

  it('cenovka podle poslední minuty, kde úroveň existuje, a obálky téže minuty', () => {
    const lo = [7215, 7215, 7215]
    const hi = [7615, 7615, 7520]
    expect(envelopeEdgeSuffix([7500, 7500, 7500], lo, hi)).toBe(' ⚠ u okraje')
    expect(envelopeEdgeSuffix([7500, 7500, null], lo, hi)).toBe('')
    expect(envelopeEdgeSuffix([7600, null, null], lo, hi)).toBe(' ⚠ u okraje')
    // Den před #1940 řadu nemá — značka se nevymýšlí
    expect(envelopeEdgeSuffix([7600, 7600], [null, null], [null, null])).toBe('')
    expect(envelopeEdgeSuffix([null, null], lo, hi)).toBe('')
  })
})
