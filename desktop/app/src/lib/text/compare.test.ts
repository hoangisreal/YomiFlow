import { describe, expect, it } from 'vitest'
import type { Effort } from '../jobs/stages'
import { compareStep, complete, listReady, repeated, suggestSecondModel, usable } from './compare'

const at = (specs: string[], effort: Effort = 'off') => specs.map((spec) => ({ spec, effort }))

describe('compare helpers', () => {
  it('reads the step from the job message', () => {
    expect(compareStep('1/3 Đọc trước: map 2/5')).toBe('prescan')
    expect(compareStep('2/3 Lượt 1: cảnh 1/4')).toEqual({ turn: 1, of: 2 })
    expect(compareStep('7/7 Lượt 6: xong')).toEqual({ turn: 6, of: 6 })
    expect(compareStep('cảnh 1/4')).toBeNull()
    expect(compareStep('4/3 x: y')).toBeNull()
  })

  it('needs two to six different, complete models', () => {
    expect(complete('deepseek:deepseek-flash')).toBe(true)
    expect(complete('deepseek:')).toBe(false)
    expect(complete(':model')).toBe(false)
    expect(listReady(at(['a:x', 'a:y']))).toBe(true)
    expect(listReady(at(['a:x', 'a:y', 'a:z', 'b:x', 'b:y', 'b:z']))).toBe(true)
    expect(listReady(at(['a:x', 'a:y', 'a:z', 'b:x', 'b:y', 'b:z', 'b:t']))).toBe(false)
    expect(listReady(at(['a:x']))).toBe(false)
    expect(listReady(at(['a:x', 'b:y', ' a:x ']))).toBe(false)
    expect(listReady(at(['a:x', 'a:']))).toBe(false)
    expect(repeated(at(['a:x', '', '']))).toBeNull()
    expect(repeated(at(['a:x', 'b:y', ' a:x ']))).toBe('a:x')
    // One model at two efforts makes two different versions.
    expect(listReady([...at(['a:x']), ...at(['a:x'], 'high')])).toBe(true)
  })

  it('starts on no model whose provider has no key', () => {
    const conn = (id: string, status: string) => ({ id, status, kind: 'api_key', suggested_models: ['m'] })
    expect(usable('a:x', [conn('a', 'ready')])).toBe('a:x')
    expect(usable('a:x', [conn('a', 'missing_key'), conn('b', 'ready')])).toBe('')
    expect(usable('gone:x', [conn('b', 'ready')])).toBe('')
    expect(usable(undefined, [conn('a', 'ready')])).toBe('')
    expect(usable('a:x', [conn('a', 'ready')], 'a:x')).toBe('') // already the other side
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
