import { afterEach, describe, expect, it, vi } from 'vitest'

const tauriCore = vi.hoisted(() => ({ invoke: vi.fn(), isTauri: vi.fn(() => false) }))
vi.mock('@tauri-apps/api/core', () => tauriCore)

import { runSmokeIfAsked } from './smoke'

describe('runSmokeIfAsked', () => {
  afterEach(() => {
    tauriCore.invoke.mockReset()
    tauriCore.isTauri.mockReturnValue(false)
    vi.unstubAllGlobals()
    vi.restoreAllMocks()
  })

  it('is a no-op outside desktop or when smoke mode is off', async () => {
    await expect(runSmokeIfAsked()).resolves.toBeUndefined()

    tauriCore.isTauri.mockReturnValue(true)
    tauriCore.invoke.mockImplementation(async () => ({ port: 8000, token: 'tok', smoke: null }))
    await runSmokeIfAsked()
    expect(tauriCore.invoke).toHaveBeenCalledTimes(1)
  })

  it('reports ok=true when valid token returns 200 and wrong token returns 401', async () => {
    tauriCore.isTauri.mockReturnValue(true)
    tauriCore.invoke.mockImplementation(async (cmd: string) => {
      if (cmd === 'sidecar_info') return { port: 8765, token: 'good-tok', smoke: '1' }
      return null
    })
    vi.stubGlobal(
      'fetch',
      vi.fn(async (_url: string, init?: RequestInit) => {
        const auth = (init?.headers as Record<string, string>)?.Authorization
        if (auth === 'Bearer good-tok') {
          return new Response(JSON.stringify({ version: '0.1.1' }), { status: 200 })
        }
        return new Response(null, { status: 401 })
      }),
    )

    await runSmokeIfAsked()
    expect(tauriCore.invoke).toHaveBeenCalledWith('smoke_done', { ok: true, detail: 'version=0.1.1' })
  })

  it('reports ok=false when auth guard fails or fetch throws', async () => {
    tauriCore.isTauri.mockReturnValue(true)
    tauriCore.invoke.mockImplementation(async (cmd: string) => {
      if (cmd === 'sidecar_info') return { port: 8765, token: 'good-tok', smoke: '1' }
      return null
    })
    // Wrong token accidentally accepted -> smoke must fail.
    vi.stubGlobal('fetch', vi.fn(async () => new Response('{}', { status: 200 })))
    await runSmokeIfAsked()
    expect(tauriCore.invoke).toHaveBeenCalledWith('smoke_done', {
      ok: false,
      detail: expect.stringContaining('wrong token 200'),
    })

    tauriCore.invoke.mockClear()
    vi.stubGlobal('fetch', vi.fn(async () => Promise.reject(new Error('ECONNREFUSED'))))
    await runSmokeIfAsked()
    expect(tauriCore.invoke).toHaveBeenCalledWith('smoke_done', {
      ok: false,
      detail: expect.stringContaining('ECONNREFUSED'),
    })
  })
})
