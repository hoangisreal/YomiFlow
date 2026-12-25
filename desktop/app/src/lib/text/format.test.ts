import { describe, expect, it } from 'vitest'
import { duration, percent, remaining, usd } from './format'

describe('format', () => {
  it('shows small costs with three decimals', () => {
    expect(usd(0.017, 'en-US')).toBe('$0.017')
    expect(usd(1.5, 'en-US')).toBe('$1.50')
    expect(usd(0, 'en-US')).toBe('$0.00')
  })

  it('never shows a cost above nothing as nothing', () => {
    expect(usd(0.0002, 'en-US')).toBe('<$0.001')
    expect(usd(0.0002, 'vi-VN')).toMatch(/^<0,001\sUS\$$/)
    expect(usd(0.001, 'en-US')).toBe('$0.001')
  })

  it('clamps percentages', () => {
    expect(percent(3, 4)).toBe(75)
    expect(percent(5, 0)).toBe(0)
    expect(percent(9, 4)).toBe(100)
  })

  it('formats durations through the translator', () => {
    const t = (k: string, o: Record<string, unknown>) => `${k}:${JSON.stringify(o)}`
    expect(duration(40, t)).toBe('time.seconds:{"count":40}')
    expect(duration(180, t)).toBe('time.minutes:{"count":3}')
    expect(duration(3900, t)).toBe('time.hours:{"h":1,"m":5}')
  })

  it('estimates the time left from the pace so far', () => {
    const start = '2026-12-12T10:00:00Z'
    const now = Date.parse('2026-12-12T10:01:00Z') // 60 s for a quarter → 180 s to go
    expect(remaining(start, 0.25, now)).toBeCloseTo(180)
    expect(remaining(start, 0.01, now)).toBeNull() // too early to guess
    expect(remaining(start, 1, now)).toBeNull()
    expect(remaining('not a date', 0.5, now)).toBeNull()
  })
})
