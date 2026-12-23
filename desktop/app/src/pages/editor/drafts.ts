// Edits typed but not saved yet.
import { useCallback, useState } from 'react'
import type { Schemas } from '../../api/client'

export type SegmentView = Schemas['SegmentView']

// An unsaved edit: base = the server text it started from (to spot a job rewriting it meanwhile).
export type Draft = { text: string; base: string }
export type Drafts = ReadonlyMap<number, Draft>
// Stable (useCallback): rows are memoised, so a keystroke re-renders only the row being typed
// in, not the hundreds of others in the chapter (measured 47–110 ms per key before).
export type SetDraft = (sid: number, d: Draft | null | ((current: Draft | null) => Draft | null)) => void

/** Edits not saved yet, by line; the setter is stable (see `SetDraft`). */
export function useDrafts(): [Drafts, SetDraft] {
  const [drafts, setDrafts] = useState<Drafts>(new Map())
  const setDraft = useCallback<SetDraft>(
    (sid, d) =>
      setDrafts((prev) => {
        const value = typeof d === 'function' ? d(prev.get(sid) ?? null) : d
        const next = new Map(prev)
        if (value) next.set(sid, value)
        else next.delete(sid)
        return next
      }),
    [],
  )
  return [drafts, setDraft]
}

export const isUnsaved = (d: Draft) => d.text !== d.base

/** What is left to save once `sent` is stored as `stored`: the words typed meanwhile, if any. */
export const afterSave = (sent: string, stored: string) => (current: Draft | null): Draft | null =>
  current && current.text !== sent ? { text: current.text, base: stored } : null
