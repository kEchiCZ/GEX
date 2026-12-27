/** Záznam denních setupů (#2113): načtení při otevření záložky a obnova po minutě.

Úloha enginu záznam mění nejvýš jednou za minutu a WS kanál nemá (ADR-0064, Zamítnuto),
proto prosté dotazování. Selže-li obnova, drží se poslední záznam a `failed` řekne, že
server teď neodpovídá: stáří je vidět na čase poslední vyhodnocené minuty. */
import { useEffect, useState } from 'react'
import { fetchDailySetups } from '../api/dailySetups'
import type { DailySetupsPayload } from '../api/dailySetups'

export const DAILY_SETUPS_REFRESH_MS = 60_000

export interface DailySetupsState {
  record: DailySetupsPayload | null
  /** true = poslední dotaz server nezodpověděl (API nebo databáze). */
  failed: boolean
}

export function useDailySetups(): DailySetupsState {
  const [state, setState] = useState<DailySetupsState>({ record: null, failed: false })

  useEffect(() => {
    let cancelled = false
    const load = () => {
      void fetchDailySetups().then((record) => {
        if (cancelled) return
        setState((previous) =>
          record === null ? { record: previous.record, failed: true } : { record, failed: false },
        )
      })
    }
    load()
    const timer = window.setInterval(load, DAILY_SETUPS_REFRESH_MS)
    return () => {
      cancelled = true
      window.clearInterval(timer)
    }
  }, [])

  return state
}
