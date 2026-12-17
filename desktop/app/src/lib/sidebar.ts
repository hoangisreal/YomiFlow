// The sidebar folded to an icon rail, for reading: UI preferences kept in localStorage.
// Ctrl/⌘+B toggles it (as in code editors), except while typing in a text box.
// "Fold while reading" folds it on the translation page without touching the saved choice;
// unfolding it there holds until the page is left.
import { useSyncExternalStore } from 'react'

const KEY = 'yomiflow.sidebar'
const AUTO_KEY = 'yomiflow.sidebar.auto'
const listeners = new Set<() => void>()
const READING = /^\/v\/\d+\/editor$/

function load(key: string): string | null {
  try {
    return localStorage.getItem(key)
  } catch {
    return null
  }
}

function save(key: string, value: string): void {
  try {
    localStorage.setItem(key, value)
  } catch {
    /* storage may be disabled */
  }
}

let folded = load(KEY) === 'folded'
let auto = load(AUTO_KEY) !== 'off' // on unless switched off
let peek = false // unfolded by hand on the reading page, until it is left
let state = { folded, auto, peek }

function emit(): void {
  state = { folded, auto, peek }
  listeners.forEach((l) => l())
}

function useStore(): typeof state {
  return useSyncExternalStore(
    (cb) => {
      listeners.add(cb)
      return () => listeners.delete(cb)
    },
    () => state,
  )
}

/** Is the rail shown on this path, given the saved choice and "fold while reading". */
export function foldedOn(path: string, s: typeof state): boolean {
  return s.folded || (s.auto && READING.test(path) && !s.peek)
}

export function setFolded(value: boolean): void {
  folded = value
  save(KEY, value ? 'folded' : 'open')
  emit()
}

export function setAutoFold(value: boolean): void {
  auto = value
  save(AUTO_KEY, value ? 'on' : 'off')
  emit()
}

export function useAutoFold(): boolean {
  return useStore().auto
}

/** The sidebar's state on a path and its toggle. */
export function useSidebar(path: string): { folded: boolean; toggle: () => void } {
  const s = useStore()
  const shown = foldedOn(path, s)
  const toggle = () => {
    if (s.auto && READING.test(path)) {
      // Reading: unfolding holds for this visit (and clears the saved fold); folding again
      // goes back to the automatic fold.
      if (shown) {
        folded = false
        save(KEY, 'open')
        peek = true
      } else {
        peek = false
      }
      emit()
    } else {
      setFolded(!s.folded)
    }
  }
  return { folded: shown, toggle }
}

/** Leaving the reading page ends a hand unfold made there. */
export function leftPage(path: string): void {
  if (peek && !READING.test(path)) {
    peek = false
    emit()
  }
}

/** Ctrl/⌘+K opens quick search from anywhere, a text box included (it types nothing). */
export function isSearchShortcut(e: KeyboardEvent): boolean {
  return e.key.toLowerCase() === 'k' && (e.ctrlKey || e.metaKey) && !e.altKey && !e.shiftKey
}

/** True for the fold shortcut, unless the key goes to a field the user is typing in. */
export function isFoldShortcut(e: KeyboardEvent): boolean {
  if (e.key.toLowerCase() !== 'b' || !(e.ctrlKey || e.metaKey) || e.altKey || e.shiftKey) return false
  const el = e.target instanceof HTMLElement ? e.target : null
  return !(el && (el.isContentEditable || el.closest('input, textarea, select')))
}
