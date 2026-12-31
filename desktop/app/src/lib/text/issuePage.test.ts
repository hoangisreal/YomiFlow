import { describe, expect, it } from 'vitest'
import { dropIssue, type IssuePage } from './issuePage'

const issue = (id: number, code: string, segment_id: number | null) => ({
  id,
  volume_id: 1,
  segment_id,
  severity: 'warning',
  code,
  message: code,
  resolved: false,
  created_at: '',
})

const page: IssuePage = {
  total: 3,
  kinds: [
    { code: 'echo', issues: 2, lines: 2 },
    { code: 'quotes', issues: 1, lines: 1 },
  ],
  resolvable: 2,
  segment_ids: [10, 11],
  items: [
    { issue: issue(1, 'echo', 10), line: null, before: null, after: null, resolvable: true },
    { issue: issue(2, 'echo', 11), line: null, before: null, after: null, resolvable: true },
    { issue: issue(3, 'quotes', 11), line: null, before: null, after: null, resolvable: false },
  ],
}

describe('dropIssue', () => {
  it('removes only the dismissed finding and updates its counts', () => {
    const next = dropIssue(page, 2)
    expect(next.items.map((i) => i.issue.id)).toEqual([1, 3])
    expect([next.total, next.resolvable]).toEqual([2, 1])
    expect(dropIssue(page, 3).resolvable).toBe(2) // the AI was not going to take that one
    expect(next.kinds).toEqual([
      { code: 'echo', issues: 1, lines: 1 },
      { code: 'quotes', issues: 1, lines: 1 },
    ])
    expect(next.segment_ids).toEqual([10, 11]) // line 11 still has its quotes finding
  })

  it('drops a kind and a line once nothing is left on them', () => {
    const next = dropIssue(dropIssue(page, 3), 2)
    expect(next.kinds).toEqual([{ code: 'echo', issues: 1, lines: 1 }])
    expect(next.segment_ids).toEqual([10])
  })

  it('leaves the page as is for an issue it does not hold', () => {
    expect(dropIssue(page, 99)).toBe(page)
  })
})
