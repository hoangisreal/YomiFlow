import { describe, expect, it } from 'vitest'
import { stepPrice } from './volume'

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
