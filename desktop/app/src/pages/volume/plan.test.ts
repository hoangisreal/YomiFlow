import { describe, expect, it } from 'vitest'
import type { Schemas } from '../../api/client'
import i18n from '../../i18n'
import { planWords } from './plan'

const plan = (over: Partial<Schemas['PipelinePlan']>) =>
  ({
    low_usd: 0.1, high_usd: 0.2, low_minutes: 1, high_minutes: 2, sample_low_usd: 0.1, sample_high_usd: 0.2,
    cap_usd: 5, unpriced: [], quota: [], spares: [], local: false,
    ...over,
  }) as unknown as Schemas['PipelinePlan']

describe.each(['vi', 'en'])('planWords in %s', (lang) => {
  const t = i18n.getFixedT(lang)
  const words = (over: Partial<Schemas['PipelinePlan']>) => planWords(plan(over), t, lang)

  it('tells a cap of 0 from no cap', () => {
    expect(words({ cap_usd: 0 }).cap).toMatch(/0[.,]00/)
    expect(words({ cap_usd: null }).cap).toBeNull()
  })

  it('never shows a small price as nothing', () => {
    const small = words({ low_usd: 0.0002, high_usd: 0.0004, sample_low_usd: 0.0001, sample_high_usd: 0.0003 })
    for (const said of [small.range, small.trial]) {
      expect(said).toMatch(/^<.*0[.,]001/)
      expect(said).not.toContain(t('flow.free'))
    }
    expect(words({ low_usd: 0, high_usd: 0 }).range).toBe(t('flow.free'))
    expect(words({ local: true, low_usd: 0, high_usd: 0 }).range).toBe(t('flow.local'))
  })
})
