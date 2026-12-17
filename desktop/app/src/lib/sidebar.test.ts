import { describe, expect, it } from 'vitest'
import { foldedOn } from './sidebar'

describe('sidebar fold', () => {
  const reading = '/v/3/editor'
  it('folds on the translation page while "fold while reading" is on', () => {
    expect(foldedOn(reading, { folded: false, auto: true, peek: false })).toBe(true)
    expect(foldedOn('/v/3', { folded: false, auto: true, peek: false })).toBe(false)
    expect(foldedOn(reading, { folded: false, auto: false, peek: false })).toBe(false)
  })

  it('stays open there once unfolded by hand, and the saved fold wins elsewhere', () => {
    expect(foldedOn(reading, { folded: false, auto: true, peek: true })).toBe(false)
    expect(foldedOn('/settings', { folded: true, auto: true, peek: false })).toBe(true)
  })
})
