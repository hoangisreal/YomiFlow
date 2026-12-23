import { afterEach, describe, expect, it, vi } from 'vitest'
import type { UpdateInfo } from './desktop'
import {
  AUTO_CHECK_INTERVAL_MS,
  RELEASES_URL,
  badgeVersion,
  formatMegabytes,
  formatReleaseDate,
  isStaleOffer,
  parseUpdateError,
  releaseUrl,
  shouldAutoCheck,
  updateView,
} from './update'

const base: UpdateInfo = {
  enabled: true,
  portable: false,
  manual: false,
  current: '0.1.0',
  version: '0.2.0',
  notes: null,
  date: null,
}

describe('updateView', () => {
  it('links to the releases page when self-update is off', () => {
    expect(updateView({ ...base, enabled: false, version: null })).toEqual({ note: 'off', link: true, install: false })
  })

  it('says nothing more and offers nothing when up to date', () => {
    expect(updateView({ ...base, version: null })).toEqual({ note: 'none', link: false, install: false })
  })

  it('offers to install only where the copy can replace itself', () => {
    expect(updateView(base)).toEqual({ note: null, link: false, install: true })
  })

  it('sends the portable zip and a .deb install to the releases page instead', () => {
    expect(updateView({ ...base, portable: true, manual: true })).toEqual({ note: 'portable', link: true, install: false })
    expect(updateView({ ...base, manual: true })).toEqual({ note: 'manual', link: true, install: false })
  })

  it('points at the public releases page', () => {
    expect(RELEASES_URL).toBe('https://github.com/hoangisreal/YomiFlow/releases')
  })
})

describe('releaseUrl', () => {
  it('links directly to the version tag when known', () => {
    expect(releaseUrl('0.2.0')).toBe('https://github.com/hoangisreal/YomiFlow/releases/tag/v0.2.0')
    expect(releaseUrl('v0.2.0')).toBe('https://github.com/hoangisreal/YomiFlow/releases/tag/v0.2.0')
  })

  it('falls back to the releases index without a version', () => {
    expect(releaseUrl(null)).toBe(RELEASES_URL)
    expect(releaseUrl('')).toBe(RELEASES_URL)
  })
})

describe('formatReleaseDate', () => {
  it('handles OffsetDateTime strings and ISO-8601 dates returned by tauri-plugin-updater', () => {
    const out = formatReleaseDate('2026-12-20 12:34:56.0 +00:00:00', 'en-US')
    expect(out).toContain('2026')
    expect(out).toContain('Dec')
    const iso = formatReleaseDate('2026-12-20T12:34:56Z', 'en-US')
    expect(iso).toContain('2026')
    expect(iso).toContain('Dec')
    expect(formatReleaseDate('not-a-date', 'en-US')).toBe('not-a-date')
  })

  it('returns null when empty', () => {
    expect(formatReleaseDate(null, 'vi-VN')).toBeNull()
  })
})

describe('formatMegabytes', () => {
  it('formats byte counts in MB', () => {
    expect(formatMegabytes(35_500_000)).toBe('35.5 MB')
    expect(formatMegabytes(0)).toBe('0.0 MB')
  })
})

describe('parseUpdateError', () => {
  it('parses structured errors from the shell', () => {
    expect(parseUpdateError('UPDATE_ERR:signature:invalid sig')).toEqual({
      code: 'signature',
      detail: 'invalid sig',
    })
    expect(parseUpdateError('UPDATE_ERR:disk_space:No space left')).toEqual({
      code: 'disk_space',
      detail: 'No space left',
    })
  })

  it('maps raw fallback errors and unknown structured codes safely', () => {
    expect(parseUpdateError('UPDATE_ERR:brand_new_code:boom')).toEqual({
      code: 'unknown',
      detail: 'boom',
    })
    expect(parseUpdateError('UPDATE_ERR:busy:already installing')).toEqual({
      code: 'busy',
      detail: 'already installing',
    })
    expect(parseUpdateError('network timeout occurred')).toEqual({
      code: 'offline',
      detail: 'network timeout occurred',
    })
    expect(parseUpdateError(new Error('weird failure'))).toEqual({
      code: 'unknown',
      detail: 'weird failure',
    })
  })
})

describe('isStaleOffer', () => {
  it('flags offers whose base or target version matches a newer installed version', () => {
    expect(isStaleOffer(null, '0.2.0')).toBe(false)
    expect(isStaleOffer(base, '0.1.0')).toBe(false)
    expect(isStaleOffer(base, '0.2.0')).toBe(true)
    expect(isStaleOffer({ ...base, version: '0.3.0' }, '0.2.0')).toBe(true)
  })
})

describe('shouldAutoCheck & badgeVersion', () => {
  it('checks only when enabled and at least 24h passed', () => {
    const now = 10_000_000_000
    expect(shouldAutoCheck(false, null, now)).toBe(false)
    expect(shouldAutoCheck(true, null, now)).toBe(true)
    expect(shouldAutoCheck(true, now - AUTO_CHECK_INTERVAL_MS + 1000, now)).toBe(false)
    expect(shouldAutoCheck(true, now - AUTO_CHECK_INTERVAL_MS, now)).toBe(true)
  })

  it('hides the badge when dismissed for the same version and shows it for a newer one', () => {
    expect(badgeVersion({ available: base, dismissed: null })).toBe('0.2.0')
    expect(badgeVersion({ available: base, dismissed: '0.2.0' })).toBeNull()
    expect(badgeVersion({ available: { ...base, version: '0.3.0' }, dismissed: '0.2.0' })).toBe('0.3.0')
    expect(badgeVersion({ available: { ...base, enabled: false }, dismissed: null })).toBeNull()
  })
})

const tauriCore = vi.hoisted(() => ({ invoke: vi.fn(), isTauri: vi.fn(() => false) }))
vi.mock('@tauri-apps/api/core', () => tauriCore)

describe('update store runtime flows', () => {
  afterEach(() => {
    tauriCore.invoke.mockReset()
    tauriCore.isTauri.mockReturnValue(false)
    vi.restoreAllMocks()
    vi.resetModules()
  })

  it('does not call update_check on startup until the user opts in', async () => {
    tauriCore.isTauri.mockReturnValue(true)
    tauriCore.invoke.mockImplementation(async (cmd: string) => {
      if (cmd === 'update_status') return { ...base, version: null }
      if (cmd === 'update_check') return { ...base, version: '0.3.0' }
      return null
    })

    const mod = await import('./update')
    await mod.maybeAutoCheckUpdate()
    expect(tauriCore.invoke).toHaveBeenCalledWith('update_status', undefined)
    expect(tauriCore.invoke).not.toHaveBeenCalledWith('update_check', undefined)
    expect(localStorage.getItem('yomiflow.update.lastCheck')).toBeNull()
  })

  it('reconciles a stale cached offer after upgrading and respects 24h auto-check throttle', async () => {
    localStorage.setItem('yomiflow.update.autoCheck', 'on')
    localStorage.setItem('yomiflow.update.available', JSON.stringify(base))
    tauriCore.isTauri.mockReturnValue(true)
    tauriCore.invoke.mockImplementation(async (cmd: string) => {
      if (cmd === 'update_status') return { ...base, current: '0.2.0', version: null }
      if (cmd === 'update_check') return { ...base, current: '0.2.0', version: '0.3.0' }
      return null
    })

    const mod = await import('./update')
    await mod.maybeAutoCheckUpdate()
    expect(tauriCore.invoke).toHaveBeenCalledWith('update_status', undefined)
    expect(tauriCore.invoke).toHaveBeenCalledWith('update_check', undefined)
    expect(JSON.parse(localStorage.getItem('yomiflow.update.available') ?? 'null')?.version).toBe('0.3.0')

    // Second call inside 24h window checks local status only, never calls network update_check.
    tauriCore.invoke.mockClear()
    await mod.maybeAutoCheckUpdate()
    expect(tauriCore.invoke).toHaveBeenCalledWith('update_status', undefined)
    expect(tauriCore.invoke).not.toHaveBeenCalledWith('update_check', undefined)
  })

  it('silently records lastCheck when offline and prevents stale background check overwriting manual check', async () => {
    localStorage.setItem('yomiflow.update.autoCheck', 'on')
    let resolveBg: ((v: UpdateInfo) => void) | null = null
    tauriCore.isTauri.mockReturnValue(true)
    tauriCore.invoke.mockImplementation((cmd: string) => {
      if (cmd === 'update_status') return Promise.resolve({ ...base, version: null })
      if (cmd === 'update_check') {
        return new Promise<UpdateInfo>((resolve) => {
          resolveBg = resolve
        })
      }
      return Promise.resolve(null)
    })

    const mod = await import('./update')
    const bgPromise = mod.maybeAutoCheckUpdate()
    // Wait a microtask so update_status resolves and update_check is in flight.
    await vi.waitFor(() => expect(resolveBg).not.toBeNull())

    // Manual check finishes first with a newer result.
    mod.recordManualUpdateCheck({ ...base, version: '0.4.0' })
    resolveBg!({ ...base, version: '0.2.0' })
    await bgPromise
    // Manual result wins; older in-flight background check did not overwrite it.
    expect(JSON.parse(localStorage.getItem('yomiflow.update.available') ?? 'null')?.version).toBe('0.4.0')

    // Toggling auto-check and dismissing persist cleanly.
    mod.setAutoCheckUpdate(false)
    expect(localStorage.getItem('yomiflow.update.autoCheck')).toBe('off')
    mod.dismissUpdate('0.4.0')
    expect(localStorage.getItem('yomiflow.update.dismissed')).toBe('0.4.0')
    mod.reconcileCurrentVersion('0.4.0')
    expect(localStorage.getItem('yomiflow.update.available')).toBeNull()
  })

  it('stays silent when background update_check rejects offline', async () => {
    localStorage.setItem('yomiflow.update.autoCheck', 'on')
    tauriCore.isTauri.mockReturnValue(true)
    tauriCore.invoke.mockImplementation(async (cmd: string) => {
      if (cmd === 'update_status') return { ...base, version: null }
      throw new Error('UPDATE_ERR:offline:dns error')
    })

    const mod = await import('./update')
    await expect(mod.maybeAutoCheckUpdate()).resolves.toBeUndefined()
    expect(localStorage.getItem('yomiflow.update.lastCheck')).not.toBeNull()
  })
})
