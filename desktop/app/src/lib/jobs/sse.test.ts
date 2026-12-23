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

  it.each([401, 403])('stops retrying immediately on HTTP %d', async (status) => {
    const warn = vi.spyOn(console, 'warn').mockImplementation(() => {})
    const fetchMock = vi.fn(async () => new Response(null, { status }))
    vi.stubGlobal('fetch', fetchMock)

    await streamEvents({
      url: 'http://127.0.0.1:8765/api/v1/events',
      token: 'bad-tok',
      signal: new AbortController().signal,
      retryMs: 1,
      onEvent: () => {},
    })

    expect(fetchMock).toHaveBeenCalledTimes(1)
    expect(warn).toHaveBeenCalledOnce()
  })

  it('cancels the reader on handler error and aborts retry sleep immediately', async () => {
    vi.spyOn(console, 'warn').mockImplementation(() => {})
    vi.spyOn(Math, 'random').mockReturnValue(1)
    let cancelled = false
    const controller = new AbortController()
    const stream = new ReadableStream<Uint8Array>({
      start(ctrl) {
        ctrl.enqueue(new TextEncoder().encode('event: job\ndata: {"id":1}\n\n'))
      },
      cancel() {
        cancelled = true
      },
    })
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => new Response(stream, { status: 200 })),
    )

    const done = streamEvents({
      url: 'http://127.0.0.1:8765/api/v1/events',
      token: 'tok',
      signal: controller.signal,
      retryMs: 60_000, // huge delay so test proves abort interrupts the timer immediately
      onEvent: () => {
        setTimeout(() => controller.abort(), 5)
        throw new Error('boom')
      },
    })

    await done
    expect(cancelled).toBe(true)
  })
})
