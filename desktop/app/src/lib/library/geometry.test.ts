import { describe, expect, it } from 'vitest'
import { edgeSpeed, gapAt, type Box } from './geometry'

/** Five 100x150 boxes, three on the first line and two on the second. */
const boxes: Box[] = [0, 1, 2, 3, 4].map((i) => {
  const left = (i % 3) * 120
  const top = Math.floor(i / 3) * 200
  return { left, top, right: left + 100, bottom: top + 150 }
})

describe('gapAt', () => {
  it('finds the gap within a line', () => {
    expect(gapAt(boxes, 10, 50)).toBe(0)
    expect(gapAt(boxes, 60, 50)).toBe(1)
    expect(gapAt(boxes, 900, 50)).toBe(3) // after the last of the first line, not of all
    expect(gapAt(boxes, 10, 250)).toBe(3)
    expect(gapAt(boxes, 900, 900)).toBe(5)
  })
  it('takes the nearest line between two', () => {
    expect(gapAt(boxes, 10, 160)).toBe(0)
    expect(gapAt(boxes, 10, 190)).toBe(3)
  })
  it('handles an empty shelf and one box per line', () => {
    expect(gapAt([], 5, 5)).toBe(0)
    const rows = [0, 1, 2].map((i) => ({ left: 0, right: 500, top: i * 40, bottom: i * 40 + 40 }))
    expect(gapAt(rows, 499, 10, true)).toBe(0)
    expect(gapAt(rows, 0, 70, true)).toBe(2)
  })
})

describe('edgeSpeed', () => {
  it('scrolls only near an edge, faster the closer', () => {
    expect(edgeSpeed(400, 0, 800)).toBe(0)
    expect(edgeSpeed(0, 0, 800)).toBe(-18)
    expect(edgeSpeed(-500, 0, 800)).toBe(-18)
    expect(edgeSpeed(755, 0, 800)).toBe(9)
  })
})
