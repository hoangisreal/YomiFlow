// Which words of a line a suggestion changes. Word by word: letters and their marks stay together.

export interface Piece {
  text: string
  changed: boolean
}

const words = (line: string) => line.match(/[\p{L}\p{M}\p{N}]+|\s+|[^\p{L}\p{M}\p{N}\s]/gu) ?? []

/** Neighbouring words with the same mark become one piece; a space between two changed words goes
 * with them, so a rewritten phrase is one highlight. */
function pieces(tokens: string[], kept: boolean[]): Piece[] {
  const out: Piece[] = []
  tokens.forEach((text, i) => {
    const bridge = !text.trim() && i > 0 && i < tokens.length - 1 && !kept[i - 1] && !kept[i + 1]
    const changed = bridge || !kept[i]
    const last = out.at(-1)
    if (last && last.changed === changed) last.text += text
    else out.push({ text, changed })
  })
  return out
}

/** `before` and `after`, each cut into what both keep and what only it has (longest common
 * subsequence of words). */
export function wordDiff(before: string, after: string): [Piece[], Piece[]] {
  const a = words(before)
  const b = words(after)
  const common = Array.from({ length: a.length + 1 }, () => new Array<number>(b.length + 1).fill(0))
  for (let i = a.length - 1; i >= 0; i--)
    for (let j = b.length - 1; j >= 0; j--)
      common[i][j] = a[i] === b[j] ? common[i + 1][j + 1] + 1 : Math.max(common[i + 1][j], common[i][j + 1])
  const keptA = a.map(() => false)
  const keptB = b.map(() => false)
  for (let i = 0, j = 0; i < a.length && j < b.length; ) {
    if (a[i] === b[j]) {
      keptA[i++] = true
      keptB[j++] = true
    } else if (common[i + 1][j] >= common[i][j + 1]) i++
    else j++
  }
  return [pieces(a, keptA), pieces(b, keptB)]
}
