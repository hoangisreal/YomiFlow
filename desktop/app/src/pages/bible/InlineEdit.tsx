import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import { BOX, Button, SELECT, StatusChip } from '../../components/ui'

/** Learned from the user's own translation (ADR-0017); hovering shows the lines it came from. */
export function FromReference({ evidence }: { evidence: string[] }) {
  const { t } = useTranslation()
  return (
    <StatusChip tone="idle" className="mt-1">
      <span title={evidence.length ? evidence.join('\n') : undefined}>{t('bible.fromReference')}</span>
    </StatusChip>
  )
}

export const FIELD = SELECT

/** A value with a small Edit button that turns into a field + Save/Cancel (Enter / Escape). */
export function InlineEdit({
  value,
  label,
  empty,
  disabled,
  required,
  onSave,
}: {
  value: string
  label: string
  empty?: string
  disabled: boolean
  required?: boolean
  onSave: (value: string) => Promise<unknown>
}) {
  const { t } = useTranslation()
  const [draft, setDraft] = useState<string | null>(null)
  const [base, setBase] = useState(value) // what the edit started from
  if (draft === null) {
    return (
      <span className="inline-flex items-center gap-1.5">
        <span className={value ? '' : 'text-ink-muted italic'}>{value || empty}</span>
        <button
          type="button"
          aria-label={label}
          disabled={disabled}
          onClick={() => {
            setDraft(value)
            setBase(value)
          }}
          className="rounded px-1 text-xs font-medium text-moss underline-offset-2 hover:underline disabled:opacity-50"
        >
          {t('bible.edit')}
        </button>
      </span>
    )
  }
  const text = draft.trim()
  const ok = text !== value.trim() && (!required || text !== '')
  const commit = () => {
    if (!ok || disabled) return
    // Close only once saved: a refused save (409, 422) keeps what was typed, and so does one
    // that comes back after more was typed.
    void onSave(draft).then(
      () => {
        setDraft((now) => (now === draft ? null : now))
        setBase(text)
      },
      () => undefined,
    )
  }
  return (
    <span className="inline-flex flex-wrap items-center gap-1.5">
      <input
        autoFocus
        aria-label={label}
        value={draft}
        maxLength={200}
        onChange={(e) => setDraft(e.target.value)}
        onKeyDown={(e) => {
          if (e.key === 'Enter') commit()
          if (e.key === 'Escape') setDraft(null)
        }}
        className={`${BOX} h-9 w-44`}
      />
      {/* Another window or a job wrote it meanwhile: saving would replace that. */}
      {!disabled && value !== base && <StatusChip tone="running">{t('bible.nowReads', { value })}</StatusChip>}
      <Button onClick={commit} disabled={!ok || disabled}>
        {t('bible.save')}
      </Button>
      <Button variant="ghost" onClick={() => setDraft(null)}>
        {t('bible.cancel')}
      </Button>
    </span>
  )
}
