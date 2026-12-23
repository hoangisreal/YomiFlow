import { describe, expect, it } from 'vitest'
import type { Schemas } from '../../api/client'
import { alignedPercent, chosenIds, learnPrice, MAX_EXAMPLES, otherChosenCount, togglePick } from './reference'

const stats = { chapters_en: 3, chapters_vi: 4, chapters_matched: 3, paragraphs_en: 90, paragraphs_aligned: 81, share: 0.9 }
const view = (learn_usd: number | null): Schemas['ReferenceView'] => ({
  file_name: 'vi.epub',
  added_at: '2026-12-18T00:00:00Z',
  stats,
  stale: false,
  learn_calls: 2,
  learn_input_tokens: 9000,
  learn_usd,
  learned_at: null,
  examples: 0,
})

describe('reference panel helpers', () => {
  it('shows the aligned share and a known price only', () => {
    expect(alignedPercent({ ...stats, share: 0.876 })).toBe(88)
    expect(learnPrice(view(null), 'en')).toBeNull()
    expect(learnPrice(view(0), 'en')).toBeNull()
    expect(learnPrice(view(0.25), 'en')).toBe('≈ $0.25')
  })

  it('finds the chosen candidates by their text and caps the pick', () => {
    const cand = (id: string, n: number) => ({ id, chapter: 1, source: `en ${n}`, target: `vi ${n}`, words: 40, dialogue: 2 })
    const examples: Schemas['ExamplesView'] = {
      candidates: [cand('1-a', 1), cand('1-b', 2), cand('2-c', 3)],
      chosen: [{ source: 'en 3', target: 'vi 3', chapter: 2 }],
      revision: 'r',
    }
    expect(chosenIds(examples)).toEqual(['2-c'])
    let ids: string[] = []
    for (const id of ['a', 'b', 'c', 'd', 'e', 'f']) ids = togglePick(ids, id)
    expect(ids).toHaveLength(MAX_EXAMPLES)
    expect(togglePick(ids, 'a')).toEqual(['b', 'c', 'd', 'e'])
    expect(otherChosenCount(examples)).toBe(0)
    expect(
      otherChosenCount({
        ...examples,
        chosen: [{ source: 'other en', target: 'other vi', chapter: 1 }],
      }),
    ).toBe(1)
  })
})
