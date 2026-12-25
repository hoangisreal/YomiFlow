// How the bookshelf is shown: a UI preference in localStorage.
import { useSyncExternalStore } from 'react'
import { SORTS, type Sort } from './shelves'

const KEY = 'yomiflow.library'

export interface LibraryView {
  sort: Sort
  layout: 'grid' | 'list'
  folded: number[] // series ids
}

/** The stored choice, whatever an older or damaged entry holds. */
export function parseView(raw: string | null): LibraryView {
  let stored: Partial<Record<keyof LibraryView, unknown>> = {}
  try {
    const parsed: unknown = JSON.parse(raw ?? '{}')
    if (parsed && typeof parsed === 'object') stored = parsed
  } catch {
    /* damaged: start over */
  }
  return {
    sort: SORTS.find((s) => s === stored.sort) ?? 'recent',
    layout: stored.layout === 'list' ? 'list' : 'grid',
    folded: Array.isArray(stored.folded) ? stored.folded.filter((id): id is number => Number.isInteger(id)) : [],
  }
}

function load(): LibraryView {
  try {
    return parseView(localStorage.getItem(KEY))
  } catch {
    return parseView(null)
  }
}

let view = load()
const listeners = new Set<() => void>()

export function setLibraryView(change: Partial<LibraryView>): void {
  view = { ...view, ...change }
  try {
    localStorage.setItem(KEY, JSON.stringify(view))
  } catch {
    /* storage may be disabled */
  }
  listeners.forEach((l) => l())
}

export function toggleFolded(id: number): void {
  const folded = view.folded.includes(id) ? view.folded.filter((f) => f !== id) : [...view.folded, id]
  setLibraryView({ folded })
}

export function useLibraryView(): LibraryView {
  return useSyncExternalStore(
    (cb) => {
      listeners.add(cb)
      return () => listeners.delete(cb)
    },
    () => view,
  )
}
