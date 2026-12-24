import { describe, expect, it } from 'vitest'
import { estimateRows, firstMode, planMode, plainChapterTitle, stepPrice } from './volume'

describe('price on a paid button', () => {
  const plan = { step_usd: { prescan: 0.0123, translate: 0.4, refine: null, 'pronoun-fix': 0 } }

  it('quotes a priced step', () => {
    expect(stepPrice(plan, 'translate', 'en-US')).toBe('≈ $0.40')
    expect(stepPrice(plan, 'prescan', 'en-US')).toBe('≈ $0.012')
  })

  it('says nothing without a price or for a free step', () => {
    expect(stepPrice(plan, 'refine', 'en-US')).toBeNull()
    expect(stepPrice(plan, 'pronoun-fix', 'en-US')).toBeNull()
    expect(stepPrice(undefined, 'translate', 'en-US')).toBeNull()
  })
})

describe('planMode', () => {
  it('follows a running job, so a reload mid-run keeps its plan', () => {
    expect(planMode(undefined, 'pipeline')).toBe('pipeline')
    expect(planMode(undefined, 'auto')).toBe('auto')
    expect(planMode('auto', 'pipeline')).toBe('auto')
    expect(planMode('series-auto', 'pipeline')).toBe('auto')
    expect(planMode('pipeline', 'auto')).toBe('pipeline')
    expect(planMode('translate', 'auto')).toBe('pipeline')
  })
})

describe('text helpers', () => {
  it('strips Aozora furigana from stored chapter titles', () => {
    expect(plainChapterTitle('｜眉山《びざん》')).toBe('眉山')
    expect(plainChapterTitle('Chapter One')).toBe('Chapter One')
  })

  it('estimates side-by-side textarea rows for narrow wrapped lines and newlines', () => {
    expect(estimateRows('Ngắn')).toBe(2)
    expect(estimateRows('a'.repeat(190))).toBe(5)
    expect(estimateRows('a\nb\nc')).toBe(3)
    expect(estimateRows('a'.repeat(2000))).toBe(18)
  })
})

it('opens in the mode this volume was last run in, automatic for a new one', () => {
  const ran = (kind: string, outcome: string | null = null) => ({ kind, outcome })
  expect(firstMode([])).toBe('auto')
  expect(firstMode([ran('auto', 'auto_exported')])).toBe('auto')
  expect(firstMode([ran('compare'), ran('sample', 'sample')])).toBe('auto')
  // Waiting for the reader, or left to them: automatic mode would approve the notebook itself.
  expect(firstMode([ran('sample', 'pipeline_review')])).toBe('pipeline')
  expect(firstMode([ran('compare'), ran('pipeline')])).toBe('pipeline')
})

