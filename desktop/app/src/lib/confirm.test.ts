import { describe, expect, it } from 'vitest'
import { parseBudget } from './confirm'

describe('budget typed in the start question or Settings', () => {
  it('reads dots and Vietnamese commas', () => {
    expect(parseBudget('2')).toBe(2)
    expect(parseBudget(' 0,5 ')).toBe(0.5)
    expect(parseBudget('1.25')).toBe(1.25)
  })

  it('refuses what is not a usable cap', () => {
    for (const bad of ['', '0', '-1', 'abc', '100001', 'Infinity', '1,000', '1,000.50', '1,2,3'])
      expect(parseBudget(bad)).toBeNull()
  })
})
