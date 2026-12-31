import { describe, expect, it } from 'vitest'
import { doneKind, inboxEmpty, written } from './finished'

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

describe('inboxEmpty', () => {
  it('never calls an untranslated volume free of issues', () => {
    expect(inboxEmpty({ segments: 18, translated: 0, dry_run: 0 })).toBe('nothing')
    // A dry run only echoed the English: still nothing checked.
    expect(inboxEmpty({ segments: 18, translated: 0, dry_run: 18 })).toBe('nothing')
    expect(inboxEmpty({ segments: 0, translated: 0 })).toBe('nothing')
  })

  it('says how much was checked while the volume is half done', () => {
    expect(inboxEmpty({ segments: 18, translated: 5, dry_run: 0 })).toBe('partial')
    expect(inboxEmpty({ segments: 18, translated: 18, dry_run: 0 })).toBe('clean')
  })

  it('says nothing was looked at when the last run stopped before its checks', () => {
    expect(inboxEmpty({ segments: 18, translated: 5, checks_cut: true })).toBe('unchecked')
    expect(inboxEmpty({ segments: 18, translated: 18, checks_cut: true })).toBe('unchecked')
    expect(inboxEmpty({ segments: 18, translated: 0, checks_cut: true })).toBe('nothing')
  })
})
