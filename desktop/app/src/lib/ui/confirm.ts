// In-page confirmation instead of window.confirm: in Tauri 2 the native one does nothing on
// macOS WKWebView, and with the dialog plugin it turns into a Promise that a sync `if` reads as
// "yes" (tauri-apps/plugins-workspace#3664) — a paid job must never start unasked.
import { createContext, useContext } from 'react'

/** A cap the question lets the user change before saying yes (the volume budget, in USD). */
export interface BudgetAsk {
  usd: number
  save: (usd: number) => Promise<unknown>
}
/** An optional cap typed for this question only (nothing is saved): empty = none. */
export interface CapAsk {
  label: string
  hint?: string
  onValue: (usd: number | null) => void
}
export interface AskOptions {
  budget?: BudgetAsk
  cap?: CapAsk
  /** The question is about leaving the page, asked while Back is under way: navigation events
   * must not close it, only an answer. */
  leaving?: boolean
}
export type Ask = (message: string, opts?: AskOptions) => Promise<boolean>
/** Calls `leave` on every in-app navigation; returns the unsubscribe. */
export type OnNavigate = (leave: () => void) => () => void

export const ConfirmContext = createContext<Ask>(() => Promise.resolve(false))

/** Ask the user; resolves true only on an explicit "Confirm". */
export function useConfirm(): Ask {
  return useContext(ConfirmContext)
}

/** A typed budget as USD, or null when it is not a usable cap (empty, 0, negative, huge). */
export function parseBudget(text: string): number | null {
  const raw = text.trim()
  // "0,5" is a Vietnamese decimal; "1,000" or "1,000.50" would be read wrong, so refuse them.
  if ((raw.match(/,/g) ?? []).length > 1 || (raw.includes(',') && raw.includes('.'))) return null
  if (/,\d{3}$/.test(raw)) return null
  const usd = Number(raw.replace(',', '.'))
  return Number.isFinite(usd) && usd > 0 && usd <= 100_000 ? usd : null
}
