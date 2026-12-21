import { afterEach, describe, expect, it, vi } from 'vitest'

describe('theme state', () => {
  afterEach(() => {
    vi.unstubAllGlobals()
    vi.restoreAllMocks()
    vi.resetModules()
  })

  it('applies dark/light/system themes, persists selection and follows OS media changes', async () => {
    let matches = false
    const handlers: (() => void)[] = []
    const toggled: [string, boolean][] = []

    vi.stubGlobal('window', {
      matchMedia: () => ({
        get matches() {
          return matches
        },
        addEventListener: (_ev: string, fn: () => void) => {
          handlers.push(fn)
        },
      }),
    })
    vi.stubGlobal('document', {
      documentElement: {
        classList: {
          toggle: (cls: string, force: boolean) => toggled.push([cls, force]),
        },
      },
    })

    const { THEMES, initTheme, setTheme } = await import('./theme')
    expect(THEMES).toEqual(['system', 'light', 'dark'])

    initTheme()
    expect(toggled.at(-1)).toEqual(['dark', false])

    // OS switches to dark while in system mode.
    matches = true
    expect(handlers).toHaveLength(1)
    handlers[0]?.()
    expect(toggled.at(-1)).toEqual(['dark', true])

    // Explicit light overrides OS dark and persists.
    setTheme('light')
    expect(localStorage.getItem('yomiflow.theme')).toBe('light')
    expect(toggled.at(-1)).toEqual(['dark', false])

    // Explicit dark overrides OS light.
    matches = false
    setTheme('dark')
    expect(localStorage.getItem('yomiflow.theme')).toBe('dark')
    expect(toggled.at(-1)).toEqual(['dark', true])
  })

  it('survives disabled localStorage without throwing', async () => {
    vi.stubGlobal('window', {
      matchMedia: () => ({ matches: false, addEventListener: () => {} }),
    })
    vi.stubGlobal('document', {
      documentElement: { classList: { toggle: () => {} } },
    })
    vi.spyOn(localStorage, 'setItem').mockImplementation(() => {
      throw new Error('QuotaExceededError')
    })
    const { setTheme } = await import('./theme')
    expect(() => setTheme('dark')).not.toThrow()
  })
})
