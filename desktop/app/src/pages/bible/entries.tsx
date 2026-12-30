// What the lists of the notebook look alike in: the form of an entry, the bar to find and add.
import { useId, type FormEvent, type ReactNode } from 'react'
import { useTranslation } from 'react-i18next'
import { ApiError } from '../../api/client'
import { PlusIcon } from '../../components/icons'
import { BOX, Button, ErrorBox, StatusChip, TEXTAREA, SELECT } from '../../components/ui'
import { NEW, type Editing, type EntryForm } from './editing'

export function EntryFormBox<K extends string>({
  form,
  editing,
  label,
  onDelete,
  children,
}: {
  form: EntryForm<K>
  editing: Editing
  label: string
  onDelete?: () => Promise<unknown>
  children: ReactNode
}) {
  const { t } = useTranslation()
  return (
    <form
      aria-label={label}
      onSubmit={(e: FormEvent) => {
        e.preventDefault()
        form.submit()
      }}
      onKeyDown={(e) => {
        if (e.key === 'Escape' && !form.busy) void editing.go(null)
      }}
      className="space-y-3 rounded-[10px] border border-line bg-paper p-4 text-sm"
    >
      {children}
      {form.error !== null && (
        <ErrorBox error={form.error instanceof ApiError && form.error.code === 'bible_changed' ? new Error(t('bible.changedMeanwhile')) : form.error} />
      )}
      <div className="flex flex-wrap items-center gap-2">
        <Button type="submit" size="sm" disabled={!form.ready} pending={form.busy}>
          {t('bible.save')}
        </Button>
        <Button type="button" size="sm" variant="ghost" disabled={form.busy} onClick={() => void editing.go(null)}>
          {t('bible.cancel')}
        </Button>
        {onDelete && (
          <Button type="button" size="sm" variant="quietDanger" className="ml-auto" disabled={form.busy} onClick={() => void form.run(onDelete, true)}>
            {t('bible.delete')}
          </Button>
        )}
      </div>
    </form>
  )
}

export function Field<K extends string>({
  form,
  name,
  label,
  hint,
  max = 200,
  rows,
  choices,
  autoFocus,
}: {
  form: EntryForm<K>
  name: K
  label: string
  hint?: string
  max?: number
  rows?: number // several lines
  choices?: { value: string; label: string }[]
  autoFocus?: boolean
}) {
  const { t } = useTranslation()
  const id = useId()
  const now = form.elsewhere(name)
  const shared = {
    id,
    // Beside the label, not in it: the name of the field stays the same when a note appears.
    'aria-describedby': hint || now !== null ? `${id}-note` : undefined,
    value: form.value(name),
    autoFocus,
    onChange: (e: { target: { value: string } }) => form.set(name, e.target.value),
  }
  // Read only while it is being saved (`editing.type`); a select cannot be, so it is only ignored.
  const text = { ...shared, readOnly: form.busy }
  return (
    <div className="min-w-0">
      <label htmlFor={id} className="mb-1 block text-xs font-medium text-ink-muted">
        {label}
      </label>
      {choices ? (
        <select {...shared} aria-disabled={form.busy || undefined} className={`${SELECT} w-full`}>
          {choices.map((c) => (
            <option key={c.value} value={c.value}>
              {c.label}
            </option>
          ))}
        </select>
      ) : rows ? (
        <textarea {...text} rows={rows} maxLength={max} className={TEXTAREA} />
      ) : (
        <input {...text} maxLength={max} className={`${BOX} w-full`} />
      )}
      <div id={`${id}-note`}>
        {hint && <p className="mt-1 text-xs text-ink-muted">{hint}</p>}
        {now !== null && (
          <StatusChip tone="running" className="mt-1 whitespace-normal">
            {t('bible.nowReads', { value: choices?.find((c) => c.value === now)?.label ?? now })}
          </StatusChip>
        )}
      </div>
    </div>
  )
}

/** Find, look only at what waits, add. */
export function ListBar({
  editing,
  search,
  query,
  onQuery,
  waiting,
  only,
  onOnly,
  add,
}: {
  editing: Editing
  search: string
  query: string
  onQuery: (q: string) => void
  waiting: string | null // "To review (3)"; null when nothing waits
  only: boolean
  onOnly: (on: boolean) => void
  add: string
}) {
  return (
    <div className="mb-4 flex flex-wrap items-center gap-2">
      <input type="search" aria-label={search} placeholder={search} value={query} onChange={(e) => onQuery(e.target.value)} className={`${BOX} min-w-48 flex-1`} />
      {waiting && (
        <Button size="sm" variant={only ? 'primary' : 'ghost'} aria-pressed={only} onClick={() => onOnly(!only)}>
          {waiting}
        </Button>
      )}
      <Button size="sm" variant="ghost" data-edit={NEW} onClick={() => void editing.go(NEW)}>
        <PlusIcon className="size-4" />
        {add}
      </Button>
    </div>
  )
}

export function EditButton({ editing, id, label, disabled }: { editing: Editing; id: string; label: string; disabled?: boolean }) {
  const { t } = useTranslation()
  return (
    <Button size="sm" variant="quiet" aria-label={label} data-edit={id} disabled={disabled} onClick={() => void editing.go(id)}>
      {t('bible.edit')}
    </Button>
  )
}

/** Learned from the user's own translation (ADR-0017); hovering shows the lines it came from. */
export function FromReference({ evidence }: { evidence: string[] }) {
  const { t } = useTranslation()
  return (
    <StatusChip tone="idle">
      <span title={evidence.length ? evidence.join('\n') : undefined}>{t('bible.fromReference')}</span>
    </StatusChip>
  )
}
