/** Zeď nebo flip u okraje obálky striků (#1940 C).

Engine počítá flip a zdi jen nad obálkou striků minuty (řada `levelsband`:
nejnižší a nejvyšší strike profilu). Zeď u okraje může být největší jen proto,
že obálka useknula větší striky za ním, a flip u okraje může být artefakt
useknutého profilu. Měření 2. 11.–4. 12. 2026 (23 seancí RTH): call wall ES do
25 b od okraje v 5,8 % minut, NQ put 4,3 % a call 8,3 % (#1940
issuecomment-7426823034). Práh je v bodech jako šířka obálky
(`GEXLENS_STRIKE_RANGE_POINTS`, společná pro ES i NQ). */

/** Vzdálenost od krajního striku obálky, do které je úroveň „u okraje“ (body). */
export const ENVELOPE_EDGE_POINTS = 25

/** Leží úroveň do `ENVELOPE_EDGE_POINTS` od okraje obálky? null = obálku neznáme. */
export function nearEnvelopeEdge(
  value: number,
  bandLo: number | null,
  bandHi: number | null,
): boolean | null {
  if (bandLo === null || bandHi === null) return null
  return value - bandLo <= ENVELOPE_EDGE_POINTS || bandHi - value <= ENVELOPE_EDGE_POINTS
}

/** Přípona cenovky úrovně: poslední minuta, kde úroveň existuje, se srovná
s obálkou téže minuty. Minuta bez obálky (dny před #1940) značku nedá. */
export function envelopeEdgeSuffix(
  series: (number | null)[],
  bandLo: (number | null)[],
  bandHi: (number | null)[],
): string {
  for (let idx = series.length - 1; idx >= 0; idx -= 1) {
    const value = series[idx]
    if (value === null) continue
    return nearEnvelopeEdge(value, bandLo[idx] ?? null, bandHi[idx] ?? null) ? ' ⚠ u okraje' : ''
  }
  return ''
}
