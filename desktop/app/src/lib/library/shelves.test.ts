import { describe, expect, it } from 'vitest'
import { movedTo, nameAlone, sharedName, shelvesOf, span, type Volume } from './shelves'

const vol = (id: number, series: number, ordinal: number, more: Partial<Volume> = {}): Volume => ({
  id,
  series_id: series,
  series_name: `Series ${series}`,
  series_position: null,
  ordinal,
  title: `Book ${id}`,
  created_at: '2026-01-01T00:00:00Z',
  source_path: '',
  source_sha256: String(id),
  source_lang: 'en',
  pipeline_version: 1,
  status: 'imported',
  segments: 100,
  translated: 0,
  open_issues: 0,
  exported: false,
  has_cover: false,
  ...more,
})

describe('shelvesOf', () => {
  const vols = [
    vol(1, 1, 2, { series_position: 1 }),
    vol(2, 1, 1, { series_position: 1 }),
    vol(3, 2, 1, { created_at: '2026-03-01T00:00:00Z' }),
    vol(4, 3, 1, { translated: 50, series_position: 0 }),
  ]
  const ids = (...args: Parameters<typeof shelvesOf>) => shelvesOf(...args).map((s) => s.id)

  it('groups by series, volumes by number', () => {
    expect(shelvesOf(vols, 'name', [])[0].volumes.map((v) => v.id)).toEqual([2, 1])
  })
  it('orders the shelves', () => {
    expect(ids(vols, 'name', [])).toEqual([1, 2, 3])
    expect(ids(vols, 'recent', [3, 1])).toEqual([2, 1, 3])
    expect(ids(vols, 'manual', [])).toEqual([3, 1, 2]) // never placed: last
    expect(ids(vols, 'added', [])).toEqual([2, 1, 3])
    expect(ids(vols, 'progress', [])).toEqual([3, 1, 2])
  })
})

it('moves one id to a gap', () => {
  expect(movedTo([1, 2, 3], 1, 2)).toEqual([2, 3, 1])
  expect(movedTo([1, 2, 3], 3, 0)).toEqual([3, 1, 2])
})

it('spans both ways, and only the clicked book without a start', () => {
  expect(span([5, 6, 7, 8], 7, 5)).toEqual([5, 6, 7])
  expect(span([5, 6, 7, 8], 99, 6)).toEqual([6])
})

it('names a lone book by a free name', () => {
  const v = vol(1, 1, 3, { title: 'Lantern' })
  expect(nameAlone(v, new Set())).toBe('Lantern')
  expect(nameAlone(v, new Set(['lantern']))).toBe('Lantern (3)')
  expect(nameAlone(v, new Set(['lantern', 'lantern (3)']))).toBe('Lantern (3.2)')
})

it('guesses a series name from two titles', () => {
  expect(sharedName('Pocket Lantern, Vol. 1', 'Pocket Lantern, Vol. 2')).toBe('Pocket Lantern')
  expect(sharedName('Pocket Lantern Tập 1', 'Pocket Lantern Tập 2')).toBe('Pocket Lantern')
  expect(sharedName('Pocket Lantern', 'Pocket Lantern 2')).toBe('Pocket Lantern')
  expect(sharedName('Pocket Lantern', 'Pocketbook')).toBe('Pocket Lantern') // half a word is no name
  expect(sharedName('Alpha', 'Beta')).toBe('Alpha')
})
