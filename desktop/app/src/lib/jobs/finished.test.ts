import { describe, expect, it } from 'vitest'
import { checksCut, doneKind, inboxEmpty, written } from './finished'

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

describe('checksCut', () => {
  const job = (kind: string, status: string) => ({ kind, status })

  it('is true when the last job that writes lines did not finish', () => {
    expect(checksCut([job('pipeline', 'cancelled')])).toBe(true)
    expect(checksCut([job('compare', 'done'), job('pipeline', 'failed'), job('qa', 'done')])).toBe(true)
  })

  it('is false once a run or a check finished, or without jobs (the CLI writes none)', () => {
    expect(checksCut([])).toBe(false)
    expect(checksCut([job('qa', 'done'), job('pipeline', 'cancelled')])).toBe(false)
    expect(checksCut([job('compare', 'failed'), job('refine', 'done')])).toBe(false)
  })
})

describe('inboxEmpty', () => {
  it('never calls an untranslated volume free of issues', () => {
    expect(inboxEmpty({ segments: 18, translated: 0, dry_run: 0, jobs: [] })).toBe('nothing')
    // A dry run only echoed the English: still nothing checked.
    expect(inboxEmpty({ segments: 18, translated: 0, dry_run: 18, jobs: [] })).toBe('nothing')
    expect(inboxEmpty({ segments: 0, translated: 0, jobs: [] })).toBe('nothing')
  })

  it('says how much was checked while the volume is half done', () => {
    expect(inboxEmpty({ segments: 18, translated: 5, dry_run: 0, jobs: [] })).toBe('partial')
    expect(inboxEmpty({ segments: 18, translated: 18, dry_run: 0, jobs: [] })).toBe('clean')
  })

  it('says nothing was looked at when the last run stopped before its checks', () => {
    const jobs = [{ kind: 'pipeline', status: 'cancelled' }]
    expect(inboxEmpty({ segments: 18, translated: 5, jobs })).toBe('unchecked')
    expect(inboxEmpty({ segments: 18, translated: 18, jobs })).toBe('unchecked')
    expect(inboxEmpty({ segments: 18, translated: 0, jobs })).toBe('nothing')
  })
})
