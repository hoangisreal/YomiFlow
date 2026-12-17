import { describe, expect, it } from 'vitest'
import { doneKind, written } from './finished'

describe('doneKind', () => {
  it('is done only when every line was through a run', () => {
    expect(doneKind({ segments: 10, translated: 4, dry_run: 0 })).toBeNull()
    expect(doneKind({ segments: 0, translated: 0, dry_run: 0 })).toBeNull()
    expect(doneKind({ segments: 10, translated: 10, dry_run: 0 })).toBe('translated')
  })

  it('never calls a dry run translated', () => {
    expect(doneKind({ segments: 10, translated: 0, dry_run: 10 })).toBe('dry')
    expect(doneKind({ segments: 10, translated: 7, dry_run: 3 })).toBe('dry')
    expect(written({ segments: 10, translated: 7, dry_run: 3 })).toBe(10)
  })
})
