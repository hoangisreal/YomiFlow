// Light "Giấy" / dark "Mực đêm": a UI preference kept in localStorage (never a secret).
// "system" follows prefers-color-scheme live; the class `dark` on <html> switches every token.
import { useSyncExternalStore } from 'react'

export const THEMES = ['system', 'light', 'dark'] as const
export type Theme = (typeof THEMES)[number]

const KEY = 'yomiflow.theme'
const listeners = new Set<() => void>()
const media = typeof window !== 'undefined' ? window.matchMedia('(prefers-color-scheme: dark)') : null

function read(): Theme {
  try {
    const v = localStorage.getItem(KEY)
    return v === 'light' || v === 'dark' ? v : 'system'
  } catch {
    return 'system'
  }
}

let current: Theme = read()

function apply(): void {
  const dark = current === 'dark' || (current === 'system' && Boolean(media?.matches))
  document.documentElement.classList.toggle('dark', dark)
}

/** Call once at start-up, before the first paint. */
export function initTheme(): void {
  apply()
  media?.addEventListener('change', apply)
}

export function setTheme(theme: Theme): void {
  current = theme
  try {
    localStorage.setItem(KEY, theme)
  } catch {
    /* storage may be disabled */
  }
  apply()
  listeners.forEach((l) => l())
}

export function useTheme(): Theme {
  return useSyncExternalStore(
    (cb) => {
      listeners.add(cb)
      return () => listeners.delete(cb)
    },
    () => current,
  )
}
