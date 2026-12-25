// Volumes opened lately, newest first, for the sidebar: a UI preference in localStorage (ids only).
import { useSyncExternalStore } from 'react'

const KEY = 'yomiflow.recent'
export const RECENT_MAX = 5
const listeners = new Set<() => void>()

function read(): number[] {
  try {
    const raw: unknown = JSON.parse(localStorage.getItem(KEY) ?? '[]')
    return Array.isArray(raw) ? raw.filter((v): v is number => Number.isInteger(v)).slice(0, RECENT_MAX) : []
  } catch {
    return []
  }
}

let recent = read()

/** The list with a volume first; one already listed moves up instead of appearing twice. */
export function withFirst(list: readonly number[], vid: number): number[] {
  return [vid, ...list.filter((v) => v !== vid)].slice(0, RECENT_MAX)
}

export function touchRecent(vid: number): void {
  if (recent[0] === vid) return
  recent = withFirst(recent, vid)
  try {
    localStorage.setItem(KEY, JSON.stringify(recent))
  } catch {
    /* storage may be disabled */
  }
  listeners.forEach((l) => l())
}

export function useRecent(): number[] {
  return useSyncExternalStore(
    (cb) => {
      listeners.add(cb)
      return () => listeners.delete(cb)
    },
    () => recent,
  )
}
