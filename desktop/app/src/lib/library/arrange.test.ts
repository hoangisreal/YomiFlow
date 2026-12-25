import { describe, expect, it } from 'vitest'
import { addTo, consequences, dropAt, placed, type Book } from './arrange'

/** Books of one series whose ids are their numbers (series 2: ids from 100). */
const shelf = (...numbers: number[]): Book[] => numbers.map((n) => ({ id: n, series_id: 1, ordinal: n }))
const guest = (ordinal: number): Book => ({ id: 100 + ordinal, series_id: 2, ordinal })
const pick = (books: Book[], ...ids: number[]) => ids.map((id) => books.find((b) => b.id === id)!)
const plain = (m: Map<number, number>) => Object.fromEntries(m)

describe('dropAt', () => {
  const gapped = shelf(1, 2, 3, 4, 5, 7)

  it('takes the free number between two volumes', () => {
    expect(plain(dropAt(gapped, [guest(1)], 5))).toEqual({ 101: 6 })
    expect(plain(dropAt(gapped, pick(gapped, 2), 4))).toEqual({ 2: 6 })
  })
  it('changes nothing when a book is dropped where it was', () => {
    expect(dropAt(gapped, pick(gapped, 3), 2).size).toBe(0)
    expect(dropAt(gapped, pick(gapped, 7), 5).size).toBe(0)
    expect(dropAt(gapped, pick(gapped, 2, 3), 1).size).toBe(0)
  })
  it('trades places within a series, keeping its numbers', () => {
    expect(plain(dropAt(gapped, pick(gapped, 1), 2))).toEqual({ 2: 1, 3: 2, 1: 3 })
    expect(plain(dropAt(gapped, pick(gapped, 4), 0))).toEqual({ 4: 1, 1: 2, 2: 3, 3: 4 })
    // To the very end: the numbers rotate, no new one appears and the gap at 6 stays.
    expect(plain(dropAt(shelf(1, 2, 3), pick(shelf(1, 2, 3), 1), 2))).toEqual({ 2: 1, 3: 2, 1: 3 })
    expect(plain(dropAt(gapped, pick(gapped, 5), 5))).toEqual({ 7: 5, 5: 7 })
  })
  it('makes room for a newcomer only up to the next gap', () => {
    expect(plain(dropAt(gapped, [guest(9)], 2))).toEqual({ 109: 3, 3: 4, 4: 5, 5: 6 })
    expect(plain(dropAt(gapped, [guest(9)], 0))).toEqual({ 109: 1, 1: 2, 2: 3, 3: 4, 4: 5, 5: 6 })
    expect(plain(dropAt(shelf(3, 4), [guest(9)], 0))).toEqual({ 109: 2 })
  })
  it('lets a book at the end keep the number it states', () => {
    expect(plain(dropAt(gapped, [guest(9)], 6))).toEqual({ 109: 9 })
    expect(plain(dropAt(gapped, [guest(1)], 6))).toEqual({ 101: 8 })
    expect(plain(dropAt([], [guest(3)], 0))).toEqual({ 103: 3 })
  })
  it('never gives two volumes one number', () => {
    const guests = [guest(2), guest(5)]
    for (let index = 0; index <= gapped.length; index += 1) {
      for (const dragged of [guests, [gapped[1], gapped[3]], [gapped[0], guest(4)]]) {
        const moved = dropAt(gapped, dragged, index)
        const books = [...gapped, ...dragged.filter((b) => b.series_id === 2)]
        const numbers = books.map((b) => moved.get(b.id) ?? b.ordinal)
        expect(new Set(numbers).size).toBe(books.length)
        expect(Math.min(...numbers)).toBeGreaterThan(0)
        expect(dragged.filter((b) => b.series_id === 2).every((b) => moved.has(b.id))).toBe(true)
      }
    }
  })
})

describe('addTo', () => {
  it('keeps free numbers and puts the others last', () => {
    expect(plain(addTo(shelf(1, 2, 5), [guest(2), guest(3)]))).toEqual({ 102: 6, 103: 3 })
    expect(addTo(shelf(1, 2), pick(shelf(1, 2), 2)).size).toBe(0)
  })
})

describe('placed and consequences', () => {
  const vols = [
    { id: 1, series_id: 1, ordinal: 1, series_name: 'S', series_position: 3, translated: 5 },
    { id: 2, series_id: 1, ordinal: 2, series_name: 'S', series_position: 3, translated: 0 },
    { id: 9, series_id: 2, ordinal: 1, series_name: 'T', series_position: null, translated: 7 },
  ]
  const numbers = new Map([[9, 1], [1, 2], [2, 3]])
  const moved = new Set([9])

  it('puts moved volumes in their new series', () => {
    const after = placed(vols, numbers, moved, 1)
    expect(after.map((v) => [v.id, v.series_name, v.ordinal])).toEqual([[1, 'S', 2], [2, 'S', 3], [9, 'S', 1]])
    expect(after[2].series_position).toBe(3)
  })
  it('names the other volumes that change and counts translated ones that leave', () => {
    const found = consequences(vols, numbers, moved, 1)
    expect(found.renumbered.map((r) => [r.vol.id, r.to])).toEqual([[1, 2], [2, 3]])
    expect(found.translated).toBe(1)
    expect(consequences(vols, new Map([[1, 4]]), new Set([1]), 1)).toEqual({ renumbered: [], translated: 0 })
  })
})
