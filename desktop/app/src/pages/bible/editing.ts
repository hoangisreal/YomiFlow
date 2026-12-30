// Editing the notebook: one form open at a time, and what is typed in it.
import { useEffect, useRef, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { useConfirm } from '../../lib/ui/confirm'
import { useStable } from '../../lib/ui/stable'
import { useLeaveGuard } from '../editor/drafts'

export const NEW = ' ' // the form that adds an entry: names are trimmed, so none is called this

/** Which entry is being edited, and what is typed for it: kept here, not in the form, which goes
 * away with its entry when that is deleted elsewhere. Another entry, another tab or leaving asks
 * before typed text goes. */
export function useEditing() {
  const { t } = useTranslation()
  const confirm = useConfirm()
  const [open, setOpen] = useState<string | null>(null)
  const [typed, setTyped] = useState<Record<string, { text: string; base: string }>>({})
  const [dirty, setDirty] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<unknown>(null)
  const entryRef = useRef<Record<string, string>>({}) // the fields of the open entry, as last seen
  useLeaveGuard(dirty ? 1 : 0, t('bible.leaveUnsaved'))
  const show = (key: string | null, fields: typeof typed = {}, problem: unknown = null) => {
    setTyped(fields)
    setError(problem)
    setOpen(key)
  }
  // Back to the button the form was opened with, or a keyboard starts again at the top. That
  // button may be gone with its entry, or be filtered out.
  const back = useRef<string | null>(null)
  useEffect(() => {
    if (open !== null) {
      back.current = open
    } else if (back.current !== null) {
      const button = (key: string) => document.querySelector<HTMLElement>(`[data-edit="${CSS.escape(key)}"]`)
      ;(button(back.current) ?? button(NEW))?.focus()
      back.current = null
    }
  }, [open])
  const go = useStable(async (key: string | null) => {
    if (busy) return false
    if (key !== null && key === open) return true
    if (dirty && !(await confirm(t('bible.leaveUnsaved')))) return false
    show(key)
    return true
  })
  /** Runs a save or a deletion and closes the form; `false` from it means thought better of it, a
   * text is the key the entry has now. After a deletion the focus is on its Undo already. */
  const run = async (act: () => Promise<unknown>, deletes = false) => {
    setBusy(true)
    setError(null)
    try {
      const done = await act()
      if (done === false) return
      if (deletes) back.current = null
      else if (typeof done === 'string') back.current = done
      show(null)
    } catch (e) {
      setError(e)
    } finally {
      setBusy(false)
    }
  }
  return {
    open,
    dirty,
    setDirty,
    typed,
    type: (field: string, text: string, now: string) => {
      // Not while it is being saved: what is typed then would go with the form.
      if (!busy) setTyped((all) => ({ ...all, [field]: { text, base: all[field]?.base ?? now } }))
    },
    busy,
    error,
    go,
    run,
    entryRef,
    /** The open entry was deleted or renamed elsewhere: what was typed goes on as a new one. */
    adopt: () => {
      if (!Object.keys(typed).length) return show(null)
      const all = { ...entryRef.current, ...Object.fromEntries(Object.entries(typed).map(([k, v]) => [k, v.text])) }
      show(NEW, Object.fromEntries(Object.entries(all).map(([k, text]) => [k, { text, base: '' }])), new Error(t('bible.entryGone')))
    },
  }
}
export type Editing = ReturnType<typeof useEditing>

/** For a list: `has` tells whether an entry is still in the notebook. */
export function useEntryGone(editing: Editing, has: (key: string) => boolean) {
  const { open, busy } = editing
  const gone = open !== null && open !== NEW && !busy && !has(open)
  const adopt = useStable(editing.adopt)
  useEffect(() => {
    if (gone) adopt()
  }, [gone, adopt])
}

/** The fields of one entry: what is typed, over what the notebook says now. */
export function useEntryForm<K extends string>({
  editing,
  current,
  required = [],
  save,
}: {
  editing: Editing
  current: Record<K, string>
  required?: NoInfer<K>[]
  /** Only the fields that differ, so that a change made elsewhere to the others stays. */
  save: (changed: Partial<Record<K, string>>) => Promise<unknown>
}) {
  const { typed, busy, entryRef } = editing
  const value = (k: K) => typed[k]?.text ?? current[k]
  const changed = (Object.keys(current) as K[]).filter((k) => value(k).trim() !== current[k].trim())
  const dirty = changed.length > 0
  const setDirty = useStable(editing.setDirty)
  useEffect(() => setDirty(dirty), [dirty, setDirty])
  useEffect(() => () => setDirty(false), [setDirty])
  useEffect(() => {
    entryRef.current = current
  })
  const ready = dirty && !busy && required.every((k) => value(k).trim() !== '')
  return {
    value,
    set: (k: K, text: string) => editing.type(k, text, current[k]),
    /** What it reads now, when that changed while this was being typed. */
    elsewhere: (k: K) => {
      const was = typed[k]
      return !busy && was && editing.open !== NEW && was.base !== current[k] && was.text.trim() !== current[k].trim() ? current[k] : null
    },
    ready,
    busy,
    error: editing.error,
    run: editing.run,
    submit: () => {
      if (ready) void editing.run(() => save(Object.fromEntries(changed.map((k) => [k, value(k).trim()])) as Partial<Record<K, string>>))
    },
  }
}
export type EntryForm<K extends string> = ReturnType<typeof useEntryForm<K>>

export const toLines = (names: string[] | undefined) => (names ?? []).join('\n')
export const fromLines = (text: string) => text.split('\n').map((n) => n.trim()).filter(Boolean)
