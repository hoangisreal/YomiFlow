import { describe, expect, it } from 'vitest'
import { fold, matches, pieces, prepare, scoreOf, search, untelex } from './search'

const MODELS = [
  'deepseek-flash',
  'deepseek-v4-pro',
  'deepseek/deepseek-chat-v3.1',
  'openai/gpt-4o-mini',
  'openai/gpt-4o',
  'google/gemini-3.8-flash',
  'anthropic/claude-haiku-5-5',
  'baidu/ernie-light-dt-1.0-intl',
  'cohere/command-r-plus-08-2024',
  'meta-llama/llama-4-maverick',
]
const first = (q: string, list = MODELS) => search(list, q, (m) => m)[0]

describe('fold and matches', () => {
  it('ignores case and Vietnamese diacritics', () => {
    expect(fold('Đọc Bản Dịch')).toBe('doc ban dich')
    expect(matches('Bản dịch · Tập 2', 'ban dich')).toBe(true)
    expect(matches('Bản dịch · Tập 2', 'BẢN DỊCH')).toBe(true)
  })

  it('needs every word, in any order', () => {
    expect(matches('Starlight Club · Tập 2', 'tap 2 starlight')).toBe(true)
    expect(matches('Starlight Club · Tập 2', 'starlight 3')).toBe(false)
    expect(matches('anything', '  ')).toBe(true)
  })
})

describe('ranking', () => {
  it('puts whole words and word starts before letters inside a word', () => {
    expect(search(['Unflashy model', 'flash', 'flashlight'], 'flash', (s) => s)).toEqual(['flash', 'flashlight', 'Unflashy model'])
  })

  it('prefers the word with the diacritics the reader typed', () => {
    expect(search(['Bàn học', 'Bản dịch', 'Bạn bè'], 'bản', (s) => s)[0]).toBe('Bản dịch')
    expect(search(['Bàn học', 'Bản dịch', 'Bạn bè'], 'ban', (s) => s)).toHaveLength(3)
  })

  it('keeps the original order for an empty query and for ties', () => {
    expect(search(['b', 'a', 'c'], '', (s) => s)).toEqual(['b', 'a', 'c'])
  })
})

describe('model names', () => {
  it('reads separators as word breaks and also ignores them', () => {
    expect(first('v4 pro')).toBe('deepseek-v4-pro')
    expect(first('v4pro')).toBe('deepseek-v4-pro')
    expect(first('gpt4o')).toBe('openai/gpt-4o')
    expect(first('gemini flash')).toBe('google/gemini-3.8-flash')
    expect(first('haiku 5.5')).toBe('anthropic/claude-haiku-5-5')
  })

  it('ranks the shorter, closer name first', () => {
    expect(search(MODELS, 'gpt 4o', (m) => m).slice(0, 2)).toEqual(['openai/gpt-4o', 'openai/gpt-4o-mini'])
  })

  it('forgives typos and skipped letters', () => {
    expect(first('deepsek flash')).toBe('deepseek-flash')
    expect(first('calude')).toBe('anthropic/claude-haiku-5-5')
    expect(first('dpsk v4')).toBe('deepseek-v4-pro')
    expect(first('mavrick')).toBe('meta-llama/llama-4-maverick')
    expect(search(['flash-new', 'flash-old'], 'flash nwe', (s) => s)).toEqual(['flash-new'])
    expect(search(['bat'], 'cat', (s) => s)).toEqual([])
  })

  it('does not match noise', () => {
    expect(search(MODELS, 'zzz', (m) => m)).toEqual([])
    expect(search(MODELS, 'deepseek qqq', (m) => m)).toEqual([])
  })
})

describe('Vietnamese typing', () => {
  const PLACES = ['Kết nối AI', 'Tủ sách', 'Bản dịch', 'Cài đặt', 'Sổ tay bộ truyện', 'Chương 12: Ngày mưa']

  it('finds initials', () => {
    expect(first('kna', PLACES)).toBe('Kết nối AI')
    expect(first('stbt', PLACES)).toBe('Sổ tay bộ truyện')
  })

  it('reads Telex and VNI typed with the input method off', () => {
    expect(untelex('vieejt')).toBe('viet')
    expect(untelex('banr')).toBe('ban')
    expect(untelex('ba3n')).toBe('ban')
    expect(first('banr dichj', PLACES)).toBe('Bản dịch')
    expect(first('caif ddawt', PLACES)).toBe('Cài đặt')
    expect(first('chuong 12', PLACES)).toBe('Chương 12: Ngày mưa')
    expect(first('ngay mua', PLACES)).toBe('Chương 12: Ngày mưa')
  })

  it('finds English words too', () => {
    expect(first('settings', ['Library', 'Settings', 'Translation'])).toBe('Settings')
    expect(first('transl', ['Library', 'Settings', 'Translation'])).toBe('Translation')
  })
})

describe('speed', () => {
  it('ranks thousands of prepared names well within a frame budget per keystroke', () => {
    const names = Array.from({ length: 5000 }, (_, i) => prepare(`vendor-${i % 40}/model-${i}-instruct-${i % 7}b`))
    // The fastest of five rounds: a busy machine only ever adds time, slow code is slow in each.
    const rounds = Array.from({ length: 5 }, () => {
      const t0 = performance.now()
      for (const q of ['m', 'mo', 'model 49', 'instruct 3b', 'vndr 12']) search(names, q, (p) => p)
      return (performance.now() - t0) / 5
    })
    expect(Math.min(...rounds)).toBeLessThan(60)
  })
})

describe('highlight', () => {
  it('marks the matched letters on the original text', () => {
    const { ranges } = scoreOf('Bản dịch', 'dich')
    expect(pieces('Bản dịch', ranges)).toEqual([
      { text: 'Bản ', hit: false },
      { text: 'dịch', hit: true },
    ])
    const v4 = scoreOf(prepare('deepseek-v4-pro'), 'v4pro')
    expect(pieces('deepseek-v4-pro', v4.ranges).filter((p) => p.hit).map((p) => p.text).join('')).toBe('v4-pro')
  })
})
