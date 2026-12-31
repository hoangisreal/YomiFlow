import { useEffect, useRef } from 'react'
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

type Row = { segment: { id: number }; issues: readonly unknown[] }

/** The next flagged line after `after` (none: from the top); null when the chapter has no more. */
export function nextFlagged(rows: readonly Row[], after: number | undefined): number | null {
  const from = rows.findIndex((r) => r.segment.id === after) + 1
  return rows.slice(from).find((r) => r.issues.length > 0)?.segment.id ?? null
}

/**
 * "Next issue": the flagged lines of the chapter in order, then the first one of the next chapter
 * that has any, and round to the start only when no other chapter does. It goes on from the line
 * shown last, so mending that line does not skip one; `focus` is the line a link opened.
 */
export function useNextIssue({
  chapter,
  rows,
  focus,
  nextChapter,
  show,
  openChapter,
}: {
  chapter: number | undefined
  rows: readonly Row[] // of `chapter`; empty while it loads
  focus: number | undefined
  nextChapter: number | undefined
  show: (segment: number) => void
  openChapter: (chapter: number) => void
}): () => void {
  const last = useRef<number | undefined>(undefined)
  const going = useRef<{ from: number | undefined; to: number } | null>(null)
  const shows = (id: number) => {
    last.current = id
    show(id)
  }
  useEffect(() => {
    // Still in the chapter it left (a question about unsaved lines may be open), or loading.
    if (going.current === null || going.current.from === chapter || rows.length === 0) return
    const arrived = going.current.to === chapter
    going.current = null // also when the reader went somewhere else instead
    const first = arrived ? nextFlagged(rows, undefined) : null
    if (first !== null) shows(first)
  })
  return () => {
    const seen = rows.some((r) => r.segment.id === last.current) ? last.current : focus
    const next = nextFlagged(rows, seen)
    if (next !== null) return shows(next)
    if (nextChapter !== undefined) {
      going.current = { from: chapter, to: nextChapter }
      return openChapter(nextChapter)
    }
    const first = nextFlagged(rows, undefined)
    if (first !== null) shows(first)
  }
}
