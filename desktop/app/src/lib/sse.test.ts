import { describe, expect, it } from 'vitest'
import { SseParser } from './sse'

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
