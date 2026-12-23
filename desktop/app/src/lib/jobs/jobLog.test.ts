import { describe, expect, it } from 'vitest'
import { mergeLog, type JobLogRow } from './jobLog'

const row = (id: number): JobLogRow => ({
  id,
  job_id: 1,
  at: '2026-12-22T04:05:10.000Z',
  progress: id / 2000,
  message: `m${id}`,
})

const rows = (from: number, to: number) => Array.from({ length: to - from + 1 }, (_, i) => row(from + i))

describe('job log history', () => {
  it('keeps the boundary line when a new poll shifts the newest page', () => {
    const first = mergeLog(undefined, rows(801, 1000), true)
    expect(first.entries[0].id).toBe(801)
    expect(first.complete).toBe(false)
    const older = mergeLog(first, rows(601, 800), true)
    const next = mergeLog(older, rows(802, 1001), true)
    expect(next.entries.map((e) => e.id)[0]).toBe(601)
    expect(next.entries.map((e) => e.id).at(-1)).toBe(1001)
    expect(next.entries).toHaveLength(401)
    expect(next.entries.some((e) => e.id === 801)).toBe(true)
    expect(next.complete).toBe(false)
  })

  it('marks the history complete only at the oldest line and never regresses', () => {
    const all = mergeLog(undefined, rows(1, 200), false)
    expect(all.complete).toBe(true)
    const next = mergeLog(all, rows(2, 201), true)
    expect(next.complete).toBe(true)
    expect(next.entries[0].id).toBe(1)
    const older = mergeLog({ entries: rows(801, 1000), complete: false }, rows(601, 800), false)
    expect(older.complete).toBe(true)
    expect(older.entries).toHaveLength(400)
  })

  it('restarts from a detached newest page instead of hiding a gap behind "complete"', () => {
    const short = mergeLog(undefined, rows(1, 50), false)
    expect(short.complete).toBe(true)
    // The job grew past a page while no observer was polling.
    const jumped = mergeLog(short, rows(101, 300), true)
    expect(jumped.entries.map((e) => e.id)).toEqual(rows(101, 300).map((e) => e.id))
    expect(jumped.complete).toBe(false)
    // "Load older" now starts before 101 and can fill 1..100 (and finish the history).
    const filled = mergeLog(jumped, rows(1, 100), false)
    expect(filled.entries[0].id).toBe(1)
    expect(filled.entries).toHaveLength(300)
    expect(filled.complete).toBe(true)
  })

  it('keeps complete when a short history grows within the next page', () => {
    const short = mergeLog(undefined, rows(1, 50), false)
    const grown = mergeLog(short, rows(2, 201), true)
    expect(grown.complete).toBe(true)
    expect(grown.entries[0].id).toBe(1)
    expect(grown.entries).toHaveLength(201)
  })
})
