// Server-sent events over fetch: EventSource cannot send the Authorization header and the
// sidecar token must never go into a URL (ADR-0011, api_v1 /events).

export interface SseEvent {
  event: string
  data: string
}

/** Incremental parser: feed text chunks, get the complete events they finish. */
export class SseParser {
  private buffer = ''

  push(chunk: string): SseEvent[] {
    this.buffer += chunk.replace(/\r\n?/g, '\n')
    const out: SseEvent[] = []
    let end = this.buffer.indexOf('\n\n')
    while (end >= 0) {
      const block = this.buffer.slice(0, end)
      this.buffer = this.buffer.slice(end + 2)
      const ev = parseBlock(block)
      if (ev) out.push(ev)
      end = this.buffer.indexOf('\n\n')
    }
    return out
  }
}

function parseBlock(block: string): SseEvent | null {
  let event = 'message'
  const data: string[] = []
  for (const line of block.split('\n')) {
    if (!line || line.startsWith(':')) continue // comment / heartbeat
    const colon = line.indexOf(':')
    const field = colon < 0 ? line : line.slice(0, colon)
    let value = colon < 0 ? '' : line.slice(colon + 1)
    if (value.startsWith(' ')) value = value.slice(1)
    if (field === 'event') event = value
    else if (field === 'data') data.push(value)
  }
  return data.length ? { event, data: data.join('\n') } : null
}

export interface StreamOptions {
  url: string
  token: string
  signal: AbortSignal
  onEvent: (ev: SseEvent) => void
  /** Delay before reconnecting after the stream ends or fails. */
  retryMs?: number
}

/** Read the stream until aborted, reconnecting after drops. */
export async function streamEvents(opts: StreamOptions): Promise<void> {
  const retry = opts.retryMs ?? 2000
  while (!opts.signal.aborted) {
    try {
      const res = await fetch(opts.url, {
        headers: { Authorization: `Bearer ${opts.token}`, Accept: 'text/event-stream' },
        signal: opts.signal,
      })
      if (!res.ok || !res.body) throw new Error(`events ${res.status}`)
      const reader = res.body.pipeThrough(new TextDecoderStream()).getReader()
      const parser = new SseParser()
      for (;;) {
        const { value, done } = await reader.read()
        if (done) break
        for (const ev of parser.push(value)) opts.onEvent(ev)
      }
    } catch (err) {
      if (opts.signal.aborted) return
      console.warn('event stream dropped', err)
    }
    await new Promise((r) => setTimeout(r, retry))
  }
}
