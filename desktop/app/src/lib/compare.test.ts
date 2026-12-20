import { describe, expect, it } from 'vitest'
import { compareStep, complete, pairReady, stripTags, suggestSecondModel } from './compare'

describe('compare helpers', () => {
  it('reads the step from the job message', () => {
    expect(compareStep('1/3 Đọc trước: map 2/5')).toBe('prescan')
    expect(compareStep('2/3 Lượt 1: cảnh 1/4')).toBe(1)
    expect(compareStep('3/3 Lượt 2: xong')).toBe(2)
    expect(compareStep('cảnh 1/4')).toBeNull()
    expect(compareStep('4/3 x: y')).toBeNull()
  })

  it('needs two different, complete models', () => {
    expect(complete('deepseek:deepseek-flash')).toBe(true)
    expect(complete('deepseek:')).toBe(false)
    expect(complete(':model')).toBe(false)
    expect(pairReady('a:x', 'a:y')).toBe(true)
    expect(pairReady('a:x', ' a:x ')).toBe(false)
    expect(pairReady('a:x', 'a:')).toBe(false)
  })

  it('drops formatting tags before the reader judges the text', () => {
    expect(stripTags('<t1>Xin</t1> chào<t2/>')).toBe('Xin chào')
  })

  it('suggests another ready provider or another distinct model on the same provider', () => {
    const onlyAgy = [{ id: 'agy', status: 'ready', kind: 'acp_agent', suggested_models: [] }]
    expect(suggestSecondModel('agy:gemini-helium-low', ['gemini-helium-low', 'gemini-4-neon'], onlyAgy)).toBe(
      'agy:gemini-4-neon',
    )
    const two = [
      ...onlyAgy,
      { id: 'deepseek', status: 'ready', kind: 'api_key', suggested_models: ['deepseek-flash'] },
    ]
    expect(suggestSecondModel('agy:gemini-helium-low', ['gemini-helium-low', 'gemini-4-neon'], two)).toBe(
      'deepseek:deepseek-flash',
    )
    expect(suggestSecondModel('agy:gemini-helium-low', ['gemini-helium-low'], onlyAgy)).toBe('')
  })
})
