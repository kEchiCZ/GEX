/** Režim prohlížení v UI (#1853, ADR-0063 bod 2): banner nahoře a obal zápisových skupin.

Stroj v roli prohlížení nesbírá a nezapisuje; čte data z poslední synchronizace (F19 #1851).
Banner říká, do kdy data sahají (nejstarší z posledních minut zapsaných enginem po symbolech: na
prohlížení z potvrzení zastavení, `last_written_minute` ve `/status`) a kde je aktivní stroj (`peer_url`). Čas
synchronizace nahradí poslední minutu až F19.
*/
import { useEffect } from 'react'
import type { ReactNode } from 'react'
import { fetchPeerUrl } from '../api/instance'
import { setActiveUrl, useCanWrite, useMachineRole } from '../state/role'
import { useAppState } from '../state/AppState'

/** Kam sahají data všech symbolů: nejstarší z posledních zapsaných minut, ať banner
nenadsadí symbol, který zaostal; `null` = engine žádnou nezapsal (nebo neplatná data). */
function dataUntil(minutes: Record<string, string> | undefined): Date | null {
  let earliest: number | null = null
  for (const iso of Object.values(minutes ?? {})) {
    const ms = Date.parse(iso)
    if (Number.isFinite(ms) && (earliest === null || ms < earliest)) earliest = ms
  }
  return earliest === null ? null : new Date(earliest)
}

function hostOf(url: string): string {
  try {
    return new URL(url).host
  } catch {
    return url
  }
}

export function ViewerBanner() {
  const { role, activeUrl } = useMachineRole()
  const { status } = useAppState()
  // Adresu aktivního stroje nese odpověď 409; bez ní ji banner jednou načte z `/instance`
  useEffect(() => {
    if (role !== 'viewer' || activeUrl !== null) return
    let cancelled = false
    void fetchPeerUrl().then((url) => {
      if (!cancelled && url !== null) setActiveUrl(url)
    })
    return () => {
      cancelled = true
    }
  }, [role, activeUrl])
  if (role !== 'viewer') return null
  const until = dataUntil(status.last_written_minute)
  return (
    <div className="viewer-banner" role="status" data-testid="viewer-banner">
      <span>
        {until !== null
          ? `Prohlížíš data do ${until.toLocaleString('cs-CZ', {
              day: 'numeric',
              month: 'numeric',
              hour: '2-digit',
              minute: '2-digit',
            })}.`
          : 'Prohlížíš data tohoto stroje.'}{' '}
        Zápis je vypnutý — aktivní je druhý stroj
        {activeUrl !== null ? (
          <>
            {' → '}
            <a href={activeUrl} target="_blank" rel="noreferrer">
              {hostOf(activeUrl)}
            </a>
          </>
        ) : (
          '.'
        )}
      </span>
    </div>
  )
}

/** Skupina zápisových prvků: v prohlížení ji nativní `disabled` fieldsetu vypne celou. */
export function WriteGuard({ children, className }: { children: ReactNode; className?: string }) {
  const write = useCanWrite()
  return (
    <fieldset
      className={className ? `write-guard ${className}` : 'write-guard'}
      disabled={!write.canWrite}
      title={write.title}
    >
      {children}
    </fieldset>
  )
}
