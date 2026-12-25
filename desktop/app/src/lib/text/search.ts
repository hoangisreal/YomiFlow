// Search used across the app (quick search, the shelf, model pickers). Tuned for a Vietnamese
// reader typing in either language: case and diacritics never matter ("ban dich" finds "Bản
// dịch", and a typed "bản" ranks "Bản" above "Bàn"), separators do not either ("v4pro" finds
// "deepseek-v4-pro"), words may come in any order, and slips are forgiven — a letter or two off
// ("deepsek"), letters skipped ("dpsk"), initials ("kna" → "Kết nối AI"), or Telex/VNI typed
// with the input method off ("banr dichj", "ba3n di5ch"). Results are ranked, best first.

/** Lower case without diacritics (đ → d). */
export function fold(text: string): string {
  return text.normalize('NFD').replace(/\p{M}/gu, '').replace(/[đĐ]/g, 'd').toLowerCase()
}

/** Folded one character at a time, so positions in the result match the original text. */
function foldChars(text: string): string[] {
  return Array.from(text.normalize('NFC'), (c) => fold(c).charAt(0) || c.toLowerCase())
}

interface Word {
  text: string
  start: number // index in Prepared.chars
}

/** A text made ready for many queries (keep it with the item: lists are searched per key). */
export interface Prepared {
  raw: string // the NFC text, lower case, diacritics kept
  chars: string[] // folded, one entry per character of raw
  folded: string
  words: Word[]
  compact: string // letters and digits only
  compactAt: number[] // compact index → chars index
  initials: string
}

const WORD = /[\p{L}\p{N}]+/gu

export function prepare(text: string): Prepared {
  const raw = text.normalize('NFC').toLowerCase()
  const chars = foldChars(raw)
  const folded = chars.join('')
  const words: Word[] = []
  // Words split at separators, and at letter↔digit and camelCase steps (gpt4o → gpt 4 o).
  for (const m of folded.matchAll(WORD)) {
    const base = m.index ?? 0
    const original = Array.from(text.normalize('NFC')).slice(base, base + m[0].length).join('')
    let from = 0
    for (let i = 1; i <= m[0].length; i++) {
      const a = m[0][i - 1]
      const b = m[0][i]
      const step =
        i === m[0].length ||
        /\d/.test(a) !== /\d/.test(b ?? '') ||
        (/[a-z]/.test(original[i - 1] ?? '') && /[A-Z]/.test(original[i] ?? ''))
      if (step) {
        words.push({ text: m[0].slice(from, i), start: base + from })
        from = i
      }
    }
  }
  let compact = ''
  const compactAt: number[] = []
  chars.forEach((c, i) => {
    if (/[\p{L}\p{N}]/u.test(c)) {
      compact += c
      compactAt.push(i)
    }
  })
  return { raw, chars, folded, words, compact, compactAt, initials: words.map((w) => w.text[0]).join('') }
}

// Lists are searched again on every keystroke: each text is prepared once.
const CACHE_MAX = 20_000
const cache = new Map<string, Prepared>()

function prepared(text: string): Prepared {
  let p = cache.get(text)
  if (!p) {
    if (cache.size >= CACHE_MAX) cache.clear()
    p = prepare(text)
    cache.set(text, p)
  }
  return p
}

/** Damerau–Levenshtein distance, giving up past `max`. */
function distance(a: string, b: string, max: number): number {
  if (Math.abs(a.length - b.length) > max) return max + 1
  // Each letter of `a` that `b` lacks costs an edit: most words are ruled out here, without tables.
  let missing = 0
  for (let i = 0; i < a.length; i++) if (!b.includes(a[i]) && ++missing > max) return max + 1
  let prev2: number[] = []
  let prev = Array.from({ length: b.length + 1 }, (_, j) => j)
  for (let i = 1; i <= a.length; i++) {
    const cur = [i]
    let best = i
    for (let j = 1; j <= b.length; j++) {
      const cost = a[i - 1] === b[j - 1] ? 0 : 1
      let d = Math.min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + cost)
      if (i > 1 && j > 1 && a[i - 1] === b[j - 2] && a[i - 2] === b[j - 1]) d = Math.min(d, prev2[j - 2] + 1)
      cur.push(d)
      best = Math.min(best, d)
    }
    if (best > max) return max + 1
    prev2 = prev
    prev = cur
  }
  return prev[b.length]
}

const VOWEL = /[aeiouy]/

/** What a Telex or VNI word typed without the input method spells (`vieejt` → `viet`). */
export function untelex(word: string): string {
  if (!VOWEL.test(word)) return word
  let w = word.replace(/dd/g, 'd').replace(/aa|aw/g, 'a').replace(/ee/g, 'e').replace(/oo|ow/g, 'o').replace(/uw/g, 'u')
  w = w.replace(/([aeiouy][a-z]*?)[sfrxj]([a-z]*)$/, (all, head: string, tail: string) =>
    /^[cmnpt]?[gh]?$/.test(tail) ? head + tail : all,
  )
  w = w.replace(/(?<=[a-z])[0-9](?=[a-z]*$)/, '') // VNI: one tone/shape digit inside the word
  return w.replace(/^w/, 'u')
}

export type Range = [start: number, end: number]

interface Hit {
  score: number
  ranges: Range[]
}

/** The best way one query token matches the text, or null. */
function matchToken(p: Prepared, token: string, rawToken: string): Hit | null {
  let best: Hit | null = null
  const take = (score: number, ranges: Range[]) => {
    if (!best || score > best.score) best = { score, ranges }
  }
  p.words.forEach((w, i) => {
    const first = i === 0 ? 6 : 0
    if (w.text === token) take(100 + first, [[w.start, w.start + token.length]])
    else if (w.text.startsWith(token)) take(80 + first - Math.min(w.text.length - token.length, 10), [[w.start, w.start + token.length]])
  })
  if (!best) {
    const at = p.folded.indexOf(token)
    if (at >= 0) take(55, [[at, at + token.length]])
  }
  if (!best) {
    const at = p.compact.indexOf(token)
    if (at >= 0) take(48, [[p.compactAt[at], p.compactAt[at + token.length - 1] + 1]])
  }
  if (!best && token.length >= 2 && p.initials.startsWith(token)) {
    take(45, p.words.slice(0, token.length).map((w): Range => [w.start, w.start + 1]))
  } else if (!best && token.length >= 2) {
    const at = p.initials.indexOf(token)
    if (at >= 0) take(38, p.words.slice(at, at + token.length).map((w): Range => [w.start, w.start + 1]))
  }
  if (!best && token.length >= 4) {
    // A letter or two off: against whole words and against word starts of the same length.
    const max = token.length >= 8 ? 2 : 1
    for (const w of p.words) {
      const d = Math.min(distance(token, w.text, max), distance(token, w.text.slice(0, token.length), max))
      if (d <= max) take(34 - d * 6, [[w.start, w.start + w.text.length]])
    }
  } else if (!best && token.length === 3) {
    // Short words: only two letters swapped (nwe → new), or "cat" would find "bat".
    const sorted = [...token].sort().join('')
    for (const w of p.words) {
      const head = w.text.slice(0, 3)
      if (head !== token && [...head].sort().join('') === sorted && distance(token, head, 1) === 1) {
        take(26, [[w.start, w.start + 3]])
      }
    }
  }
  if (!best && token.length >= 3) {
    // Letters skipped (dpsk → deepseek): in order, inside the letters and digits, starting at a
    // word start and not spread too thin.
    const starts = new Set(p.words.map((w) => w.start))
    for (let s = 0; s < p.compact.length && !best; s++) {
      if (p.compact[s] !== token[0] || !starts.has(p.compactAt[s])) continue
      const pos = [s]
      for (let k = 1, j = s + 1; k < token.length && j < p.compact.length; j++) {
        if (p.compact[j] === token[k]) {
          pos.push(j)
          k++
        }
      }
      const span = pos[pos.length - 1] - s + 1
      if (pos.length === token.length && span <= token.length * 3) {
        take(30 - Math.min(span - token.length, 15), pos.map((c): Range => [p.compactAt[c], p.compactAt[c] + 1]))
      }
    }
  }
  if (best && rawToken !== token && p.raw.includes(rawToken)) {
    // The reader typed the diacritics: the word that has them comes first.
    ;(best as Hit).score += 12
  }
  return best
}

/** How well `query` matches `text` (0: it does not); every word of the query must match. */
export function scoreOf(text: string | Prepared, query: string): { score: number; ranges: Range[] } {
  const p = typeof text === 'string' ? prepared(text) : text
  const rawTokens = query.normalize('NFC').toLowerCase().split(/[\s,;]+/).filter(Boolean)
  if (rawTokens.length === 0) return { score: 1, ranges: [] }
  let score = 0
  const ranges: Range[] = []
  let order = 0
  let last = -1
  for (const rawToken of rawTokens) {
    const token = fold(rawToken).replace(/[^\p{L}\p{N}]/gu, '') || fold(rawToken)
    let hit = matchToken(p, token, rawToken)
    if (!hit) {
      const plain = untelex(token)
      if (plain !== token) {
        const h = matchToken(p, plain, plain)
        if (h) hit = { score: h.score - 8, ranges: h.ranges }
      }
    }
    if (!hit) return { score: 0, ranges: [] }
    score += hit.score
    ranges.push(...hit.ranges)
    const at = hit.ranges[0]?.[0] ?? 0
    if (at > last) order++
    last = at
  }
  // Words in the typed order, and a short text that is mostly the query, rank higher.
  score += order === rawTokens.length ? 6 : 0
  score += Math.max(0, 10 - Math.floor(p.chars.length / 8))
  return { score, ranges: merge(ranges) }
}

function merge(ranges: Range[]): Range[] {
  const sorted = [...ranges].sort((a, b) => a[0] - b[0])
  const out: Range[] = []
  for (const r of sorted) {
    const prev = out[out.length - 1]
    if (prev && r[0] <= prev[1]) prev[1] = Math.max(prev[1], r[1])
    else out.push([r[0], r[1]])
  }
  return out
}

/** True when every word of the query matches somewhere in the text. */
export function matches(text: string, query: string): boolean {
  return scoreOf(text, query).score > 0
}

/** The items matching `query`, best first (ties keep their order); all of them for no query. */
export function search<T>(items: readonly T[], query: string, key: (item: T) => string | Prepared): T[] {
  if (!query.trim()) return [...items]
  return items
    .map((item, i) => ({ item, i, s: scoreOf(key(item), query).score }))
    .filter((r) => r.s > 0)
    .sort((a, b) => b.s - a.s || a.i - b.i)
    .map((r) => r.item)
}

/** `text` cut into plain and matched pieces, for showing what matched in bold. */
export function pieces(text: string, ranges: Range[]): { text: string; hit: boolean }[] {
  const chars = Array.from(text.normalize('NFC'))
  const out: { text: string; hit: boolean }[] = []
  let at = 0
  for (const [s, e] of ranges) {
    if (s > at) out.push({ text: chars.slice(at, s).join(''), hit: false })
    out.push({ text: chars.slice(s, e).join(''), hit: true })
    at = e
  }
  if (at < chars.length) out.push({ text: chars.slice(at).join(''), hit: false })
  return out
}
