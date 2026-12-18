import { describe, expect, it } from 'vitest'
import { compareStep, complete, pairReady, stripTags } from './compare'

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
})
