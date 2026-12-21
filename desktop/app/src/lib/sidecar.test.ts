import { afterEach, describe, expect, it, vi } from 'vitest'
import i18n from '../i18n'
import { fromShell } from './sidecar'

describe('sidecar', () => {
  afterEach(() => {
    vi.unstubAllGlobals()
    vi.resetModules()
  })

  it('clears the cached promise after a rejection so retries can succeed', async () => {
    let calls = 0
    const invoke = vi.fn(async () => {
      calls += 1
      if (calls === 1) throw new Error('temporary failure')
      return { port: 9876, token: 'fresh-tok' }
    })
    vi.stubGlobal('window', { __TAURI__: { core: { invoke } } })

    const mod = await import('./sidecar')
    await expect(mod.sidecar()).rejects.toThrow('temporary failure')
    await expect(mod.sidecar()).resolves.toEqual({ base: 'http://127.0.0.1:9876', token: 'fresh-tok' })
    expect(invoke).toHaveBeenCalledTimes(2)
  })
})

describe('fromShell', () => {
  it('builds the base URL once the shell reports the sidecar ready', async () => {
    const invoke = <T,>() => Promise.resolve({ port: 4321, token: 'tok' } as T)
    await expect(fromShell(invoke)).resolves.toEqual({ base: 'http://127.0.0.1:4321', token: 'tok' })
  })

  it('turns a failed start into a readable error that keeps the sidecar stderr', async () => {
    // Tauri rejects a command with the Rust error string itself, not an Error.
    const detail = 'sidecar exited before READY\nconfig error: unknown key [run] modle'
    const invoke = <T,>() => Promise.reject(detail) as Promise<T>
    const err = await fromShell(invoke).catch((e: unknown) => e)
    expect(err).toBeInstanceOf(Error)
    expect((err as Error).message).toBe(i18n.t('startup.failed', { detail }))
    expect((err as Error).message).toContain('config error: unknown key [run] modle')
  })
})
