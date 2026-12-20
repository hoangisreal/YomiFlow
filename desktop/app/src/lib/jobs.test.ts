import { describe, expect, it } from 'vitest'
import { movedFrom, type JobRow } from './jobs'

const job = (id: number, volume_id: number) => ({ id, volume_id }) as JobRow

describe('movedFrom', () => {
  it('names the volume a series job just left, once', () => {
    const where = new Map<number, number>()
    expect(movedFrom(where, job(1, 3))).toBeUndefined() // first sight
    expect(movedFrom(where, job(1, 3))).toBeUndefined() // same volume
    expect(movedFrom(where, job(1, 4))).toBe(3)
    expect(movedFrom(where, job(1, 4))).toBeUndefined()
    expect(movedFrom(where, job(2, 4))).toBeUndefined() // another job
  })
})
