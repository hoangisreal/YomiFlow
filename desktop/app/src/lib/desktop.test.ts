import { afterEach, describe, expect, it, vi } from 'vitest'

const tauriCore = vi.hoisted(() => ({ invoke: vi.fn(), isTauri: vi.fn(() => false) }))
const tauriEvent = vi.hoisted(() => ({ listen: vi.fn() }))
vi.mock('@tauri-apps/api/core', () => tauriCore)
vi.mock('@tauri-apps/api/event', () => tauriEvent)

import {
  checkUpdate,
  getUpdateStatus,
  inDesktop,
  installUpdate,
  notify,
  onUpdateProgress,
  type UpdateInfo,
  type UpdateProgress,
} from './desktop'

const SAMPLE: UpdateInfo = {
  enabled: true,
  portable: false,
  manual: false,
  current: '0.1.1',
  version: '0.2.0',
  notes: 'Fixes',
  date: '2026-12-20',
}

describe('desktop bridge', () => {
  afterEach(() => {
    tauriCore.invoke.mockReset()
    tauriCore.isTauri.mockReturnValue(false)
    tauriEvent.listen.mockReset()
    vi.restoreAllMocks()
  })

  it('degrades gracefully outside the Tauri desktop shell', async () => {
    expect(inDesktop()).toBe(false)
    await expect(getUpdateStatus()).resolves.toBeNull()
    await expect(checkUpdate()).resolves.toBeNull()
    await expect(installUpdate()).resolves.toBeUndefined()
    await expect(notify('Title', 'Body')).resolves.toBeUndefined()
    const unlisten = await onUpdateProgress(() => {})
    expect(() => unlisten()).not.toThrow()
  })

  it('invokes Rust commands and subscribes to update-progress events inside Tauri', async () => {
    tauriCore.isTauri.mockReturnValue(true)
    tauriCore.invoke.mockImplementation(async (cmd: string) => {
      if (cmd === 'update_status' || cmd === 'update_check') return SAMPLE
      if (cmd === 'notify') return true
      return null
    })
    const listeners: ((ev: { payload: UpdateProgress }) => void)[] = []
    const unsub = vi.fn()
    tauriEvent.listen.mockImplementation(async (event: string, handler: (ev: { payload: UpdateProgress }) => void) => {
      expect(event).toBe('update-progress')
      listeners.push(handler)
      return unsub
    })

    expect(inDesktop()).toBe(true)
    await expect(getUpdateStatus()).resolves.toEqual(SAMPLE)
    await expect(checkUpdate()).resolves.toEqual(SAMPLE)
    await expect(installUpdate()).resolves.toBeUndefined()
    await notify('Done', 'Chapter finished')
    expect(tauriCore.invoke).toHaveBeenCalledWith('notify', { title: 'Done', body: 'Chapter finished' })

    const seen: UpdateProgress[] = []
    const off = await onUpdateProgress((p) => seen.push(p))
    expect(listeners).toHaveLength(1)
    listeners[0]?.({ payload: { stage: 'downloading', downloaded: 500, total: 1000 } })
    expect(seen).toEqual([{ stage: 'downloading', downloaded: 500, total: 1000 }])
    off()
    expect(unsub).toHaveBeenCalledOnce()
  })

  it('swallows notification errors without breaking callers', async () => {
    const warn = vi.spyOn(console, 'warn').mockImplementation(() => {})
    tauriCore.isTauri.mockReturnValue(true)
    tauriCore.invoke.mockImplementation(async () => {
      throw new Error('notification denied')
    })
    await expect(notify('Hi', 'Body')).resolves.toBeUndefined()
    expect(warn).toHaveBeenCalledOnce()
  })
})
