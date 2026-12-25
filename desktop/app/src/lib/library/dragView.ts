// What the shelves show while something is dragged. A store of its own: a new target renders the
// few books and shelves it concerns, not the page.
import { useSyncExternalStore } from 'react'
import type { Numbers } from './arrange'

/** Where the dragged books would land. */
export type Target =
  | { kind: 'shelf'; series: number; index: number | null } // null: no chosen spot
  | { kind: 'pair'; book: number } // on a lone book: the two become a series
  | { kind: 'alone' } // out of their series

export interface DragView {
  dragged: ReadonlySet<number>
  target: Target | null
  numbers: Numbers // the numbers books would get
  before: number | null // the book after the gap
  after: number | null // the book before the gap
  shelf: number | null // the series whose shelf is dragged
  shelfBefore: number | null // the shelf after the gap
  shelfAfter: number | null // the shelf before the gap, when none comes after
}

export const IDLE: DragView = {
  dragged: new Set(),
  target: null,
  numbers: new Map(),
  before: null,
  after: null,
  shelf: null,
  shelfBefore: null,
  shelfAfter: null,
}

let view = IDLE
const listeners = new Set<() => void>()

export function showDrag(next: DragView): void {
  if (next === view) return
  view = next
  listeners.forEach((l) => l())
}

const subscribe = (cb: () => void) => {
  listeners.add(cb)
  return () => listeners.delete(cb)
}

/** `select` returns a primitive: only a change of it renders. */
export function useDragView<T extends string | number | boolean | null | undefined>(
  select: (view: DragView) => T,
): T {
  return useSyncExternalStore(subscribe, () => select(view))
}

export type BookLook = 'still' | 'dragged' | 'pair' | 'before' | 'after' | 'last'

/** How one book looks: lifted, about to be paired, or beside the gap ('last': the gap is at the
 * shelf's end, so this one draws the mark). */
export function bookLook(v: DragView, id: number): BookLook {
  if (v.dragged.has(id)) return 'dragged'
  if (v.target?.kind === 'pair' && v.target.book === id) return 'pair'
  if (v.before === id) return 'before'
  if (v.after === id) return v.before === null ? 'last' : 'after'
  return 'still'
}
