import { describe, expect, it } from 'vitest'
import { matchesLibraryFilter } from './status'

describe('library status filters', () => {
  const imported = { status: 'imported', segments: 100, translated: 0, open_issues: 0 }
  const partial = { status: 'translating', segments: 100, translated: 40, open_issues: 0 }
  const warned = { status: 'translated', segments: 100, translated: 100, open_issues: 4 }
  const done = { status: 'translated', segments: 100, translated: 100, open_issues: 0 }

  it('classifies books into all, active, issues and done', () => {
    expect(matchesLibraryFilter(imported, undefined, 'all')).toBe(true)
    expect(matchesLibraryFilter(imported, undefined, 'active')).toBe(false)
    expect(matchesLibraryFilter(partial, undefined, 'active')).toBe(true)
    expect(matchesLibraryFilter(warned, undefined, 'issues')).toBe(true)
    expect(matchesLibraryFilter(warned, undefined, 'done')).toBe(true)
    expect(matchesLibraryFilter(done, undefined, 'done')).toBe(true)
    expect(matchesLibraryFilter(done, undefined, 'issues')).toBe(false)
  })
})
