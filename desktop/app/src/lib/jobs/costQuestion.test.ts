import type { TFunction } from 'i18next'
import { describe, expect, it } from 'vitest'
import { autoQuestions, costQuestions } from './costQuestion'
import i18n from '../../i18n'

const t = i18n.getFixedT('vi') as TFunction

describe('costQuestions', () => {
  it('asks once, quoting the range and the cap, when every model has a price', () => {
    const asks = costQuestions({ model: 'deepseek:deepseek-flash', unpriced: [] }, '$1–$2', '$5', t)
    expect(asks).toHaveLength(1)
    expect(asks[0]).toContain('$5')
  })

  it('never promises a stop for an unpriced model and asks a second time', () => {
    const asks = costQuestions({ model: 'x:y', unpriced: ['x:y'] }, 'chưa rõ giá', '$5', t)
    expect(asks).toHaveLength(2)
    expect(asks[0]).toContain('x:y')
    expect(asks[0]).toContain('không tự dừng được')
    expect(asks.join(' ')).not.toContain('tự dừng nếu vượt')
  })
})

describe('autoQuestions', () => {
  it('asks once with the automatic range, time, cap and what it does', () => {
    const asks = autoQuestions({ model: 'deepseek:deepseek-flash', unpriced: [] }, '$1–$2', '3–4 min', '$5', t)
    expect(asks).toHaveLength(1)
    for (const part of ['$1–$2', '3–4 min', '$5', 'tự động', 'AI']) expect(asks[0]).toContain(part)
  })

  it('never promises a stop for an unpriced model and asks a second time', () => {
    const asks = autoQuestions({ model: 'x:y', unpriced: ['x:y'] }, 'chưa rõ giá', '3–4 min', '$5', t)
    expect(asks).toHaveLength(2)
    expect(asks[0]).toContain('x:y')
    expect(asks[0]).toContain('không tự dừng được')
    expect(asks.join(' ')).not.toContain('tự dừng nếu vượt')
  })
})
