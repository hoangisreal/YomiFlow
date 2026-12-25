import { describe, expect, it } from 'vitest'
import { COVER_TONES, limiter, toneIndex, wrapTitle } from './cover'

describe('toneIndex', () => {
  it('is stable and in range', () => {
    const a = toneIndex('Người giữ sách cuối cùng')
    expect(a).toBe(toneIndex('Người giữ sách cuối cùng'))
    expect(a).toBeGreaterThanOrEqual(0)
    expect(a).toBeLessThan(COVER_TONES.length)
  })
})

describe('wrapTitle', () => {
  it('wraps on words', () => {
    expect(wrapTitle('The Little Fixture Novel', 13)).toEqual(['The Little', 'Fixture Novel'])
  })
  it('cuts after the last allowed line', () => {
    const lines = wrapTitle('one two three four five six seven eight nine ten', 6, 3)
    expect(lines).toHaveLength(3)
    expect(lines[2].endsWith('…')).toBe(true)
  })
  it('cuts a single very long word', () => {
    expect(wrapTitle('Supercalifragilisticexpialidocious', 10)[0]).toBe('Supercali…')
  })
  it('keeps an empty title empty', () => {
    expect(wrapTitle('   ')).toEqual([])
  })
})

describe('limiter', () => {
  it('runs a few at a time, in order, and goes on after a failure', async () => {
    const inTurn = limiter(2)
    const started: number[] = []
    let running = 0
    let most = 0
    const tasks = [0, 1, 2, 3, 4].map((n) =>
      inTurn(async () => {
        started.push(n)
        most = Math.max(most, ++running)
        await Promise.resolve()
        running -= 1
        if (n === 1) throw new Error('no cover')
        return n
      }),
    )
    const results = await Promise.allSettled(tasks)
    expect(started).toEqual([0, 1, 2, 3, 4])
    expect(most).toBe(2)
    expect(results.map((r) => r.status)).toEqual(['fulfilled', 'rejected', 'fulfilled', 'fulfilled', 'fulfilled'])
  })
})
