import { describe, expect, it } from 'vitest'
import { estimateRows, exportFilename, plainChapterTitle, stepPrice } from './volume'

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

describe('export file name', () => {
  it('marks the bilingual book', () => {
    expect(exportFilename('Lantern Guild', false)).toBe('Lantern Guild.epub')
    expect(exportFilename('Lantern Guild', true)).toBe('Lantern Guild (song ngữ).epub')
  })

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
