import { describe, expect, it } from 'vitest'
import { byRecent, RECENT_MAX, touchRecent, withFirst } from './recent'

describe('recent volumes', () => {
  it('keeps the newest first, without duplicates, up to the limit', () => {
    const list = [1, 2, 3, 2].reduce<number[]>(withFirst, [])
    expect(list).toEqual([2, 3, 1])
    const long = Array.from({ length: 10 }, (_, i) => 10 + i).reduce(withFirst, list)
    expect(long).toHaveLength(RECENT_MAX)
    expect(long[0]).toBe(19)
  })

  it('puts the shelf opened last first and the never-opened ones after, by name', () => {
    const shelves: [string, { id: number }[]][] = [
      ['Beta', [{ id: 1 }]],
      ['Alpha', [{ id: 2 }]],
      ['Gamma', [{ id: 3 }, { id: 4 }]],
    ]
    expect(byRecent(shelves, [4, 1]).map(([name]) => name)).toEqual(['Gamma', 'Beta', 'Alpha'])
    expect(byRecent(shelves, []).map(([name]) => name)).toEqual(['Alpha', 'Beta', 'Gamma'])
  })

  it('persists touched volumes to localStorage without rewriting when unchanged', () => {
    touchRecent(11)
    touchRecent(22)
    expect(JSON.parse(localStorage.getItem('yomiflow.recent') ?? '[]')).toEqual([22, 11])
    touchRecent(22)
    expect(JSON.parse(localStorage.getItem('yomiflow.recent') ?? '[]')).toEqual([22, 11])
  })
})
