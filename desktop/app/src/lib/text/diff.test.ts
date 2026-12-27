import { describe, expect, it } from 'vitest'
import { wordDiff, type Piece } from './diff'

const changed = (pieces: Piece[]) => pieces.filter((p) => p.changed).map((p) => p.text)
const whole = (pieces: Piece[]) => pieces.map((p) => p.text).join('')

describe('wordDiff', () => {
  it('marks whole words, not the letters two of them share', () => {
    const [before, after] = wordDiff('giọng uể oải, lả lơi cô ấy dùng', 'giọng uể oải, tùy tiện cô ấy dùng')
    expect(changed(before)).toEqual(['lả lơi'])
    expect(changed(after)).toEqual(['tùy tiện'])
  })

  it('keeps every character of both lines, punctuation and decomposed marks included', () => {
    const a = 'Cô ấy nói: “Đi.”'.normalize('NFD')
    const b = 'Cô ấy nói: “Đi đi!”'
    const [before, after] = wordDiff(a, b)
    expect(whole(before)).toBe(a)
    expect(whole(after)).toBe(b)
  })

  it('marks nothing in equal lines and everything against an empty one', () => {
    expect(changed(wordDiff('Mưa rơi.', 'Mưa rơi.')[1])).toEqual([])
    expect(changed(wordDiff('', 'Mưa rơi.')[1])).toEqual(['Mưa rơi.'])
  })

  it('marks an added word only on the side that has it', () => {
    const [before, after] = wordDiff('Tôi đi.', 'Tôi không đi.')
    expect(changed(before)).toEqual([])
    expect(changed(after).join('').trim()).toBe('không')
  })
})
