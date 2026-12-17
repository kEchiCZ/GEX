/** Testy režimu prohlížení (#1853): přepnutí role v klientu a kontrola zápisových prvků. */
import { act } from '@testing-library/react'
import { expect } from 'vitest'
import { VIEWER_WRITE_TITLE, applyStatusRole } from '../state/role'
import type { MachineRole } from '../state/role'

/** Role, jak ji přinese `/status` nebo WS `status`. */
export function setMachineRole(role: MachineRole | null): void {
  act(() => applyStatusRole(role))
}

/** Vypnutý prvek: vlastní `disabled`, nebo leží ve vypnutém fieldsetu (`WriteGuard`). */
export function isWriteDisabled(element: Element): boolean {
  return (
    (element as HTMLButtonElement).disabled === true ||
    element.closest('fieldset[disabled]') !== null
  )
}

function viewerTitle(element: Element): string | null {
  return element.closest(`[title="${VIEWER_WRITE_TITLE}"]`)?.getAttribute('title') ?? null
}

function describe(element: Element): string {
  return element.getAttribute('aria-label') ?? element.textContent?.trim() ?? element.tagName
}

/** Prvky jsou v roli aktivní zapnuté, v prohlížení vypnuté s vysvětlením a po návratu zase
zapnuté. `controls` se volá znovu po každé změně role (React prvky může překreslit). */
export function expectWriteGuarded(controls: () => Element[]): void {
  const check = (role: MachineRole) => {
    setMachineRole(role)
    const elements = controls()
    expect(elements.length).toBeGreaterThan(0)
    for (const element of elements) {
      expect(isWriteDisabled(element), `${describe(element)} v roli ${role}`).toBe(
        role === 'viewer',
      )
      if (role === 'viewer')
        expect(viewerTitle(element), describe(element)).toBe(VIEWER_WRITE_TITLE)
    }
  }
  check('active')
  check('viewer')
  check('active')
}
