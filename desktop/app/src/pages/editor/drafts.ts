// Edits typed but not saved yet.
import { useBlocker } from '@tanstack/react-router'
import { useCallback, useEffect, useState } from 'react'
import { useTranslation } from 'react-i18next'
import type { Schemas } from '../../api/client'
import { beforeClose } from '../../lib/desktop/desktop'
import { useConfirm } from '../../lib/ui/confirm'
import { useStable } from '../../lib/ui/stable'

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

/** Leaving the page (a link, Alt+Left, closing the window) would drop the drafts without a word:
 *  ask first. Another chapter or view of the same page keeps them. */
export function useLeaveGuard(unsaved: number, question?: string) {
  const { t } = useTranslation()
  const confirm = useConfirm()
  const discard = useStable(() => confirm(question ?? t('editor.leaveUnsaved', { count: unsaved }), { leaving: true }))
  const some = unsaved > 0
  // The shell closes the window without the page's `beforeunload`.
  useEffect(() => (some ? beforeClose(discard) : undefined), [some, discard])
  useBlocker({
    shouldBlockFn: async ({ current, next }) =>
      some && next.pathname !== current.pathname && !(await discard()),
    enableBeforeUnload: () => some,
  })
}

/** What is left to save once `sent` is stored as `stored`: the words typed meanwhile, if any. */
export const afterSave = (sent: string, stored: string) => (current: Draft | null): Draft | null =>
  current && current.text !== sent ? { text: current.text, base: stored } : null
