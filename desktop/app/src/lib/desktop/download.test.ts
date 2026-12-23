import { afterEach, describe, expect, it, vi } from 'vitest'

const tauriCore = vi.hoisted(() => ({ invoke: vi.fn(), isTauri: vi.fn(() => false) }))
vi.mock('@tauri-apps/api/core', () => tauriCore)

describe('export download and desktop save', () => {
  afterEach(() => {
    tauriCore.invoke.mockReset()
    tauriCore.isTauri.mockReturnValue(false)
    vi.unstubAllGlobals()
    vi.restoreAllMocks()
    vi.resetModules()
    vi.useRealTimers()
  })

  it('downloads via fetch with bearer token and revokes the blob URL in browser mode', async () => {
    vi.useFakeTimers()
    vi.stubGlobal('window', {})
    const clicked: { href: string; download: string }[] = []
    vi.stubGlobal('document', {
      documentElement: { lang: '' },
      createElement: () => {
        const a = { href: '', download: '', click: () => clicked.push({ href: a.href, download: a.download }) }
        return a
      },
    })
    const createUrl = vi.spyOn(URL, 'createObjectURL').mockReturnValue('blob:mock-epub')
    const revokeUrl = vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => {})
    const fetchMock = vi.fn(async () => new Response('epub-bytes', { status: 200 }))
    vi.stubGlobal('fetch', fetchMock)

    vi.doMock('./sidecar', () => ({ sidecar: async () => ({ base: 'http://127.0.0.1:9000', token: 'tok' }) }))
    const { saveExport } = await import('./download')

    await expect(saveExport(7, 'Book (vi).epub')).resolves.toBeNull()
    expect(fetchMock).toHaveBeenCalledWith('http://127.0.0.1:9000/api/v1/volumes/7/export/file', {
      headers: { Authorization: 'Bearer tok' },
    })
    expect(createUrl).toHaveBeenCalledOnce()
    expect(clicked).toEqual([{ href: 'blob:mock-epub', download: 'Book (vi).epub' }])
    expect(revokeUrl).not.toHaveBeenCalled()
    vi.advanceTimersByTime(10_000)
    expect(revokeUrl).toHaveBeenCalledWith('blob:mock-epub')
  })

  it('saves directly into OS Downloads via the sidecar endpoint in desktop mode', async () => {
    tauriCore.isTauri.mockReturnValue(true)
    const post = vi.fn(async () => ({
      data: { path: '/home/user/Downloads/Book.epub' },
      response: new Response(null, { status: 200 }),
    }))
    vi.doMock('../../api/client', async () => {
      const actual = await vi.importActual<typeof import('../../api/client')>('../../api/client')
      return { ...actual, api: async () => ({ POST: post }) }
    })
    const { saveExport } = await import('./download')
    await expect(saveExport(3, 'Book.epub')).resolves.toBe('/home/user/Downloads/Book.epub')
    expect(post).toHaveBeenCalledWith('/api/v1/volumes/{vid}/export/save', { params: { path: { vid: 3 } } })
  })

  it('surfaces HTTP failures as typed ApiError', async () => {
    vi.stubGlobal('window', {})
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => new Response(JSON.stringify({ detail: 'chưa xuất bản' }), { status: 404 })),
    )
    vi.doMock('./sidecar', () => ({ sidecar: async () => ({ base: 'http://127.0.0.1:9000', token: 'tok' }) }))
    const [{ download }, { ApiError }] = await Promise.all([import('./download'), import('../../api/client')])
    await expect(download('/api/v1/volumes/9/export/file', 'x.epub')).rejects.toMatchObject({
      status: 404,
      message: 'chưa xuất bản',
    })
    await expect(download('/api/v1/volumes/9/export/file', 'x.epub')).rejects.toBeInstanceOf(ApiError)
  })
})
