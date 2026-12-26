import type { TFunction } from 'i18next'
import { describe, expect, it } from 'vitest'
import { autoQuestions, costQuestions, priceRange, stepQuestion, trialQuestion, withSpares } from './costQuestion'
import i18n from '../../i18n'

const t = i18n.getFixedT('vi') as TFunction

describe('costQuestions', () => {
  it('says that the reasoning in the price is a rough guess, and only beside a price', () => {
    const p = { high_usd: 2, unpriced: [] as string[], quota: [], spares: [], reasoning: true }
    const note = t('flow.reasoningNote')
    expect(costQuestions(p, '$1–$2', '$5', t)[0]).toContain(note)
    expect(autoQuestions(p, '$1–$2', '3–4 min', '$5', t)[0]).toContain(note)
    expect(costQuestions({ ...p, reasoning: false }, '$1–$2', '$5', t)[0]).not.toContain(note)
    expect(costQuestions({ ...p, high_usd: null, unpriced: ['x:y'] }, '?', '$5', t)[0]).not.toContain(note)
  })

  it('asks once, quoting the range and the cap, when every model has a price', () => {
    const asks = costQuestions({ high_usd: 2, unpriced: [], quota: [], spares: [] }, '$1–$2', '$5', t)
    expect(asks).toHaveLength(1)
    expect(asks[0]).toContain('$5')
  })

  it('asks once calmly for an unpriced model without promising a local cap stop', () => {
    const asks = costQuestions({ high_usd: null, unpriced: ['x:y'], quota: [], spares: [] }, 'chưa rõ giá', '$5', t)
    expect(asks).toHaveLength(1)
    expect(asks[0]).toContain('x:y')
    expect(asks[0]).toContain('nhà cung cấp')
    expect(asks[0]).not.toContain('tự dừng nếu vượt')
  })

  it('does not promise a stop when the spending cap is off', () => {
    const asks = costQuestions({ high_usd: 2, unpriced: [], quota: [], spares: [] }, '$1–$2', null, t)
    expect(asks).toHaveLength(1)
    expect(asks[0]).toContain('không đặt trần chi tiêu')
    expect(asks[0]).not.toContain('tự dừng nếu vượt')
  })
})

describe('stepQuestion', () => {
  const p = {
    high_usd: 2,
    quota: ['agy:h'],
    unpriced: ['x:y'],
    stage_models: { translate: 'deepseek:f', refine: 'deepseek:f + agy:h', review: 'x:y' },
  }

  it('names a subscription that does part of the step beside its price', () => {
    const ask = stepQuestion('refine', p, '≈ $1', t)
    expect(ask).toContain(t('flow.quotaNote', { models: 'agy:h' }))
    expect(ask).toContain('≈ $1')
    expect(ask).not.toContain('x:y')
  })

  it('names a model without a price, and says nothing of models the step does not call', () => {
    const stage_models = { ...p.stage_models, refine: 'deepseek:f + x:y' }
    expect(stepQuestion('refine', { ...p, stage_models }, null, t)).toContain('x:y')
    expect(stepQuestion('translate', p, '≈ $1', t)).toBe(t('volume.paidAbout', { cost: '≈ $1' }))
    expect(stepQuestion('refine', undefined, null, t)).toBe(t('volume.paid'))
  })
})

describe('autoQuestions', () => {
  it('asks once with the automatic range, time, cap and what it does', () => {
    const asks = autoQuestions({ high_usd: 2, unpriced: [], quota: [], spares: [] }, '$1–$2', '3–4 min', '$5', t)
    expect(asks).toHaveLength(1)
    for (const part of ['$1–$2', '3–4 min', '$5', 'tự động', 'AI']) expect(asks[0]).toContain(part)
  })

  it('asks once calmly for an unpriced model in automatic mode', () => {
    const asks = autoQuestions({ high_usd: null, unpriced: ['x:y'], quota: [], spares: [] }, 'chưa rõ giá', '3–4 min', '$5', t)
    expect(asks).toHaveLength(1)
    expect(asks[0]).toContain('x:y')
    expect(asks[0]).toContain('nhà cung cấp')
    expect(asks[0]).not.toContain('tự dừng nếu vượt')
  })

  it('does not promise a stop in automatic mode when the cap is off', () => {
    const asks = autoQuestions({ high_usd: 2, unpriced: [], quota: [], spares: [] }, '$1–$2', '3–4 min', null, t)
    expect(asks).toHaveLength(1)
    expect(asks[0]).toContain('không đặt trần chi tiêu')
    expect(asks[0]).not.toContain('tự dừng nếu vượt')
  })
})

describe('withSpares', () => {
  it('names the models elsewhere before the question, in both kinds of run', () => {
    const p = { high_usd: 0, unpriced: [], quota: [], spares: ['gemini:g', 'deepseek:d'] }
    for (const [ask] of [costQuestions(p, '0 đ', '$5', t), autoQuestions(p, '0 đ', '3–4 min', '$5', t)]) {
      expect(ask).toContain('gemini:g, deepseek:d')
      expect(ask).toContain('chưa có trong ước tính')
      expect(ask).toMatch(/Bắt đầu\?$/)
    }
  })

  it('adds nothing when there is none', () => {
    expect(withSpares('Bắt đầu?', [], t)).toBe('Bắt đầu?')
    expect(withSpares('Bắt đầu?', undefined, t)).toBe('Bắt đầu?')
  })
})

describe('a subscription', () => {
  const quota = ['codex-cli:g']

  it('names its quota and promises no stop at a cap when it does all the paid work', () => {
    const p = { high_usd: 0, unpriced: [], quota, spares: [] }
    const trial = trialQuestion({ sample_high_usd: 0, sample_quota: quota }, 'dùng hạn mức gói', t)
    for (const ask of [...costQuestions(p, 'x', '$5', t), ...autoQuestions(p, 'x', '3–4 min', '$5', t), trial]) {
      expect(ask).toContain('codex-cli:g')
      expect(ask).toContain('không dừng được phần này')
      expect(ask).not.toMatch(/tự dừng nếu vượt|usage\.cost|Tiền trừ vào|trừ vào tài khoản/)
    }
  })

  it('beside a paid model leaves the price, the cap and who pays in the question', () => {
    const p = { high_usd: 2, unpriced: [], quota, spares: [] }
    for (const [ask] of [costQuestions(p, '$1–$2', '$5', t), autoQuestions(p, '$1–$2', '3–4 min', '$5', t)]) {
      for (const part of ['$1–$2', '$5', 'Tiền trừ vào tài khoản', t('flow.quotaNote', { models: 'codex-cli:g' })]) {
        expect(ask).toContain(part)
      }
    }
    const trial = trialQuestion({ sample_high_usd: 1, sample_quota: quota }, '$0.5–$1', t)
    expect(trial).toContain('$0.5–$1')
    expect(trial).toContain('codex-cli:g')
  })

  it('is named beside a model of unknown price too', () => {
    const p = { high_usd: null, unpriced: ['x:y'], quota, spares: [] }
    for (const [ask] of [costQuestions(p, '?', '$5', t), autoQuestions(p, '?', '3–4 min', '$5', t)]) {
      expect(ask).toContain('x:y')
      expect(ask).toContain('codex-cli:g')
    }
  })

  it('stands for a price only when nothing else costs money', () => {
    expect(priceRange(0, 0, quota, t, 'en-US')).toBe(t('flow.quota'))
    expect(priceRange(0, 0, [], t, 'en-US')).toBe(t('flow.free'))
    expect(priceRange(1, 2, quota, t, 'en-US')).toBe('$1.00–$2.00')
    expect(priceRange(null, null, quota, t, 'en-US')).toBe(t('flow.unpriced'))
    expect(priceRange(null, null, [], t, 'en-US')).toBe(t('flow.unpriced')) // a dry run
  })
})
