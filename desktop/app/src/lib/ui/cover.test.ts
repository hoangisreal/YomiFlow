import { describe, expect, it } from 'vitest'
import { COVER_TONES, toneIndex, wrapTitle } from './cover'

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
