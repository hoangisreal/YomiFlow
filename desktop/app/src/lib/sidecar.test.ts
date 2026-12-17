import { describe, expect, it } from 'vitest'
import i18n from '../i18n'
import { fromShell } from './sidecar'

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
