import type { Chapter } from './EditorBar'

export function findNextIssueChapter(
  chapters: readonly Chapter[],
  currentId: number | undefined,
  counts: ReadonlyMap<number, number>,
): number | undefined {
  if (!chapters.length) return undefined
  const idx = chapters.findIndex((c) => c.id === currentId)
  for (let i = 1; i <= chapters.length; i += 1) {
    const ch = chapters[(idx + i) % chapters.length]
    if (ch && ch.id !== currentId && (counts.get(ch.id) ?? 0) > 0) return ch.id
  }
  return undefined
}
