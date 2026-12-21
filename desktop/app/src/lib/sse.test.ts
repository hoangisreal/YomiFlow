import { afterEach, describe, expect, it, vi } from 'vitest'
import { SseParser, streamEvents, type SseEvent } from './sse'

describe('SseParser', () => {
  it('joins events split across chunks and skips heartbeats', () => {
    const p = new SseParser()
    expect(p.push('retry: 2000\n\n: ping\n\nevent: job\nda')).toEqual([])
    expect(p.push('ta: {"id":1}\n\nevent: route\ndata: {"a":')).toEqual([
      { event: 'job', data: '{"id":1}' },
    ])
    expect(p.push('2}\r\n\r\n')).toEqual([{ event: 'route', data: '{"a":2}' }])
  })

  it('joins multi-line data and defaults the event name', () => {
    expect(new SseParser().push('data: a\ndata: b\n\n')).toEqual([{ event: 'message', data: 'a\nb' }])
  })
})

describe('streamEvents', () => {
  afterEach(() => {
    vi.unstubAllGlobals()
    vi.restoreAllMocks()
  })

  it('sends Bearer auth, streams chunks, reconnects after errors and stops on abort', async () => {
    const warn = vi.spyOn(console, 'warn').mockImplementation(() => {})
    const controller = new AbortController()
    const received: SseEvent[] = []
    let attempt = 0

    const makeStream = (chunks: string[]) =>
      new ReadableStream<Uint8Array>({
        start(ctrl) {
          const enc = new TextEncoder()
          for (const c of chunks) ctrl.enqueue(enc.encode(c))
          ctrl.close()
        },
      })

    const fetchMock = vi.fn(async (_url: string, init?: RequestInit) => {
      attempt += 1
      const headers = (init?.headers ?? {}) as Record<string, string>
      expect(headers.Authorization).toBe('Bearer secret-tok')
      expect(headers.Accept).toBe('text/event-stream')
      if (attempt === 1) return new Response(null, { status: 503 })
      return new Response(makeStream(['event: job\nda', 'ta: {"id":7}\n\n']), { status: 200 })
    })
    vi.stubGlobal('fetch', fetchMock)

    await streamEvents({
      url: 'http://127.0.0.1:8765/api/v1/events',
      token: 'secret-tok',
      signal: controller.signal,
      retryMs: 1,
      onEvent: (ev) => {
        received.push(ev)
        controller.abort()
      },
    })

    expect(attempt).toBe(2)
    expect(warn).toHaveBeenCalledOnce()
    expect(received).toEqual([{ event: 'job', data: '{"id":7}' }])
  })
})
