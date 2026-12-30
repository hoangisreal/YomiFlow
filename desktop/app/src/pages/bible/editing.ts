// Editing the notebook: one form open at a time, and what is typed in it.
import { useEffect, useRef, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { useConfirm } from '../../lib/ui/confirm'
import { useStable } from '../../lib/ui/stable'
import { useLeaveGuard } from '../editor/drafts'

export const NEW = '*new' // the form that adds an entry; "new" alone may be a term or a person

/** Which entry is being edited. Another one, another tab or leaving asks before typed text goes. */
export function useEditing() {
  const { t } = useTranslation()
  const confirm = useConfirm()
  const [open, setOpen] = useState<string | null>(null)
  const [dirty, setDirty] = useState(false)
  useLeaveGuard(dirty ? 1 : 0, t('bible.leaveUnsaved'))
  // Back to the button the form was opened with, or a keyboard starts again at the top.
  const last = useRef<string | null>(null)
  useEffect(() => {
    if (open === null && last.current !== null) {
      document.querySelector<HTMLElement>(`[data-edit="${CSS.escape(last.current)}"]`)?.focus()
    }
    last.current = open
  }, [open])
  const go = useStable(async (key: string | null) => {
    if (dirty && !(await confirm(t('bible.leaveUnsaved')))) return false
    setDirty(false)
    setOpen(key)
    return true
  })
  return { open, dirty, setDirty, go, close: () => setOpen(null) }
}
export type Editing = ReturnType<typeof useEditing>

/** The fields of one entry: what is typed here, over what the notebook says now. */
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
  const [typed, setTyped] = useState<Partial<Record<K, { text: string; base: string }>>>({})
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<unknown>(null)
  const value = (k: K) => typed[k]?.text ?? current[k]
  const changed = (Object.keys(current) as K[]).filter((k) => value(k).trim() !== current[k].trim())
  const dirty = changed.length > 0
  const setDirty = useStable(editing.setDirty)
  useEffect(() => setDirty(dirty), [dirty, setDirty])
  useEffect(() => () => setDirty(false), [setDirty]) // the entry was deleted elsewhere
  const ready = dirty && !busy && required.every((k) => value(k).trim() !== '')
  const run = async (act: () => Promise<unknown>) => {
    setBusy(true)
    setError(null)
    try {
      if ((await act()) !== false) editing.close() // false: thought better of it
    } catch (e) {
      setError(e)
    } finally {
      setBusy(false)
    }
  }
  return {
    value,
    set: (k: K, text: string) => setTyped((now) => ({ ...now, [k]: { text, base: now[k]?.base ?? current[k] } })),
    /** What it reads now, when that changed while this was being typed. */
    elsewhere: (k: K) => (!busy && typed[k] && typed[k].base !== current[k] && value(k).trim() !== current[k].trim() ? current[k] : null),
    ready,
    busy,
    error,
    run,
    submit: () => {
      if (ready) void run(() => save(Object.fromEntries(changed.map((k) => [k, value(k).trim()])) as Partial<Record<K, string>>))
    },
  }
}
export type EntryForm<K extends string> = ReturnType<typeof useEntryForm<K>>

export const toLines = (names: string[] | undefined) => (names ?? []).join('\n')
export const fromLines = (text: string) => text.split('\n').map((n) => n.trim()).filter(Boolean)
