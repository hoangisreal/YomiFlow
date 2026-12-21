import { afterEach, describe, expect, it, vi } from 'vitest'
import { runSmokeIfAsked } from './smoke'

describe('runSmokeIfAsked', () => {
  afterEach(() => {
    vi.unstubAllGlobals()
    vi.restoreAllMocks()
  })

  it('is a no-op outside desktop or when smoke mode is off', async () => {
    vi.stubGlobal('window', {})
    await expect(runSmokeIfAsked()).resolves.toBeUndefined()

    const invoke = vi.fn(async () => ({ port: 8000, token: 'tok', smoke: null }))
    vi.stubGlobal('window', { __TAURI__: { core: { invoke } } })
    await runSmokeIfAsked()
    expect(invoke).toHaveBeenCalledTimes(1)
  })

  it('reports ok=true when valid token returns 200 and wrong token returns 401', async () => {
    const invoke = vi.fn(async (cmd: string) => {
      if (cmd === 'sidecar_info') return { port: 8765, token: 'good-tok', smoke: '1' }
      return null
    })
    vi.stubGlobal('window', { __TAURI__: { core: { invoke } } })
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
    expect(invoke).toHaveBeenCalledWith('smoke_done', { ok: true, detail: 'version=0.1.1' })
  })

  it('reports ok=false when auth guard fails or fetch throws', async () => {
    const invoke = vi.fn(async (cmd: string) => {
      if (cmd === 'sidecar_info') return { port: 8765, token: 'good-tok', smoke: '1' }
      return null
    })
    vi.stubGlobal('window', { __TAURI__: { core: { invoke } } })
    // Wrong token accidentally accepted -> smoke must fail.
    vi.stubGlobal('fetch', vi.fn(async () => new Response('{}', { status: 200 })))
    await runSmokeIfAsked()
    expect(invoke).toHaveBeenCalledWith('smoke_done', {
      ok: false,
      detail: expect.stringContaining('wrong token 200'),
    })

    invoke.mockClear()
    vi.stubGlobal('fetch', vi.fn(async () => Promise.reject(new Error('ECONNREFUSED'))))
    await runSmokeIfAsked()
    expect(invoke).toHaveBeenCalledWith('smoke_done', {
      ok: false,
      detail: expect.stringContaining('ECONNREFUSED'),
    })
  })
})
