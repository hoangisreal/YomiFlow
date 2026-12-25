import type { TFunction } from 'i18next'
import { describe, expect, it } from 'vitest'
import { autoQuestions, costQuestions, withSpares } from './costQuestion'
import i18n from '../../i18n'

const t = i18n.getFixedT('vi') as TFunction

describe('costQuestions', () => {
  it('asks once, quoting the range and the cap, when every model has a price', () => {
    const asks = costQuestions({ model: 'deepseek:deepseek-flash', unpriced: [], spares: [] }, '$1–$2', '$5', t)
    expect(asks).toHaveLength(1)
    expect(asks[0]).toContain('$5')
  })

  it('asks once calmly for an unpriced model without promising a local cap stop', () => {
    const asks = costQuestions({ model: 'x:y', unpriced: ['x:y'], spares: [] }, 'chưa rõ giá', '$5', t)
    expect(asks).toHaveLength(1)
    expect(asks[0]).toContain('x:y')
    expect(asks[0]).toContain('nhà cung cấp')
    expect(asks[0]).not.toContain('tự dừng nếu vượt')
  })

  it('does not promise a stop when the spending cap is off', () => {
    const asks = costQuestions({ model: 'x:y', unpriced: [], spares: [] }, '$1–$2', null, t)
    expect(asks).toHaveLength(1)
    expect(asks[0]).toContain('không đặt trần chi tiêu')
    expect(asks[0]).not.toContain('tự dừng nếu vượt')
  })
})

describe('autoQuestions', () => {
  it('asks once with the automatic range, time, cap and what it does', () => {
    const asks = autoQuestions({ model: 'deepseek:deepseek-flash', unpriced: [], spares: [] }, '$1–$2', '3–4 min', '$5', t)
    expect(asks).toHaveLength(1)
    for (const part of ['$1–$2', '3–4 min', '$5', 'tự động', 'AI']) expect(asks[0]).toContain(part)
  })

  it('asks once calmly for an unpriced model in automatic mode', () => {
    const asks = autoQuestions({ model: 'x:y', unpriced: ['x:y'], spares: [] }, 'chưa rõ giá', '3–4 min', '$5', t)
    expect(asks).toHaveLength(1)
    expect(asks[0]).toContain('x:y')
    expect(asks[0]).toContain('nhà cung cấp')
    expect(asks[0]).not.toContain('tự dừng nếu vượt')
  })

  it('does not promise a stop in automatic mode when the cap is off', () => {
    const asks = autoQuestions({ model: 'x:y', unpriced: [], spares: [] }, '$1–$2', '3–4 min', null, t)
    expect(asks).toHaveLength(1)
    expect(asks[0]).toContain('không đặt trần chi tiêu')
    expect(asks[0]).not.toContain('tự dừng nếu vượt')
  })
})

describe('withSpares', () => {
  it('names the models elsewhere before the question, in both kinds of run', () => {
    const p = { model: 'ollama:qwen3', unpriced: [], spares: ['gemini:g', 'deepseek:d'] }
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
