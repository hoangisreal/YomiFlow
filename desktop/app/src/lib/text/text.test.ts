import { describe, expect, it } from 'vitest'
import { stripTags } from './text'

describe('stripTags', () => {
  it('drops formatting tags', () => {
    expect(stripTags('<t1>Xin</t1> chào<t2/>')).toBe('Xin chào')
  })

  it('reads the escaped characters back, once', () => {
    expect(stripTags('Hỏi &amp; đáp &lt;3 &gt;')).toBe('Hỏi & đáp <3 >')
    expect(stripTags('&amp;lt;')).toBe('&lt;')
  })
})
