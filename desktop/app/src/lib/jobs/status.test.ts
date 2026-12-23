import { describe, expect, it } from 'vitest'
import type { JobEvent } from './jobs'
import { matchesLibraryFilter, volumeStatus } from './status'

const makeJob = (kind = 'translate', progress = 0.42): JobEvent => ({
  job: { id: 1, volume_id: 1, kind, status: 'running', progress, message: '' } as JobEvent['job'],
  volume_cost_usd: 0,
  volume_cost: { calls: 0, input_tokens: 0, output_tokens: 0, cache_hit_tokens: 0, cache_miss_tokens: 0, cost_usd: 0 },
})

describe('library status filters', () => {
  const imported = { status: 'imported', segments: 100, translated: 0, open_issues: 0 }
  const prescanned = { status: 'prescanned', segments: 100, translated: 0, open_issues: 0 }
  const partial = { status: 'translating', segments: 100, translated: 40, open_issues: 0 }
  const warned = { status: 'translated', segments: 100, translated: 100, open_issues: 4 }
  const done = { status: 'translated', segments: 100, translated: 100, open_issues: 0 }
  const empty = { status: 'imported', segments: 0, translated: 0, open_issues: 0 }

  it('classifies books into all, active, issues and done', () => {
    expect(matchesLibraryFilter(imported, undefined, 'all')).toBe(true)
    expect(matchesLibraryFilter(imported, undefined, 'active')).toBe(false)
    expect(matchesLibraryFilter(prescanned, undefined, 'active')).toBe(true)
    expect(matchesLibraryFilter(partial, undefined, 'active')).toBe(true)
    expect(matchesLibraryFilter(warned, undefined, 'issues')).toBe(true)
    expect(matchesLibraryFilter(warned, undefined, 'done')).toBe(true)
    expect(matchesLibraryFilter(done, undefined, 'done')).toBe(true)
    expect(matchesLibraryFilter(done, undefined, 'issues')).toBe(false)
    // A running job marks a finished book active and not done; 0-segment books are never done.
    expect(matchesLibraryFilter(done, makeJob(), 'done')).toBe(false)
    expect(matchesLibraryFilter(done, makeJob(), 'active')).toBe(true)
    expect(matchesLibraryFilter(empty, undefined, 'done')).toBe(false)
  })
})

describe('volumeStatus', () => {
  const t = (key: string, opts: Record<string, unknown>) => `${key}:${JSON.stringify(opts)}`

  it('prioritizes running job over open issues, exported over translated, and falls back safely', () => {
    expect(volumeStatus({ status: 'translated', open_issues: 3, exported: true }, makeJob('refine', 0.5), t)).toEqual({
      tone: 'running',
      label: 'status.running:{"kind":"status.kinds.refine:{\\"defaultValue\\":\\"refine\\"}","pct":50}',
    })
    expect(volumeStatus({ status: 'translated', open_issues: 2, exported: true }, undefined, t)).toEqual({
      tone: 'running',
      label: 'status.issues:{"count":2}',
    })
    expect(volumeStatus({ status: 'translated', exported: true }, undefined, t)).toEqual({
      tone: 'done',
      label: 'status.exported:{}',
    })
    expect(volumeStatus({ status: 'translated', exported: false }, undefined, t)).toEqual({
      tone: 'done',
      label: 'status.translated:{"defaultValue":"translated"}',
    })
    expect(volumeStatus({ status: 'future_unknown' }, undefined, t)).toEqual({
      tone: 'idle',
      label: 'status.future_unknown:{"defaultValue":"future_unknown"}',
    })
  })
})
