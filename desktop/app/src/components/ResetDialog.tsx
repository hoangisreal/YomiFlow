// Back to untranslated: what goes is counted first, what stays is said, and lines edited by hand go
// only after a second question (ADR-0007). Nothing is translated here.
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { useState, type ReactNode } from 'react'
import { useTranslation } from 'react-i18next'
import { api, unwrap } from '../api/client'
import { usd } from '../lib/text/format'
import { useConfirm } from '../lib/ui/confirm'
import { FormDialog } from './FormDialog'
import { ErrorBox, Loading } from './ui'

export function ResetDialog({
  title,
  volumes,
  chapters,
  onClose,
  onDone,
}: {
  title: string
  volumes: number[]
  chapters?: number[] // only these chapters of the one volume
  onClose: () => void
  onDone?: () => void
}) {
  const { t, i18n } = useTranslation()
  const qc = useQueryClient()
  const confirm = useConfirm()
  const [text, setText] = useState(true)
  const [notebook, setNotebook] = useState(false)
  const [hand, setHand] = useState(false)
  const [backup, setBackup] = useState<string | null>(null)
  const what = { volume_ids: volumes, chapter_ids: chapters ?? null }
  const preview = useQuery({
    queryKey: ['reset', volumes, chapters ?? null],
    queryFn: async () =>
      unwrap(
        await (await api()).POST('/api/v1/reset/preview', {
          body: { ...what, translations: true, notebook: !chapters, hand_edits: false },
        }),
      ),
    // The numbers a question quotes are never old ones.
    gcTime: 0,
    refetchOnMount: 'always',
  })
  const p = preview.data
  const dropsHand = text && hand && Boolean(p?.hand_edits)

  if (backup !== null) {
    return (
      <FormDialog key="done" title={t('reset.done')} submitLabel={t('common.close')} onlyClose onClose={onClose} onSubmit={async () => true}>
        <p className="text-sm">{t('reset.backup')}</p>
        <p className="font-mono text-xs break-all text-ink-muted select-text">{backup}</p>
      </FormDialog>
    )
  }
  return (
    <FormDialog
      title={title}
      submitLabel={t('reset.do')}
      danger
      canSubmit={Boolean(p) && (text || notebook)}
      onClose={onClose}
      onSubmit={async () => {
        if (dropsHand && !(await confirm(t('reset.askHand', { n: p?.hand_edits })))) return false
        const answer = await (await api()).POST('/api/v1/reset', {
          body: {
            ...what, translations: text, notebook, hand_edits: dropsHand,
            hand_edits_seen: dropsHand ? p?.hand_edits : null,
          },
        })
        if (answer.error) void preview.refetch() // more hand edits than it named, for one
        const done = unwrap(answer)
        void qc.invalidateQueries({ queryKey: ['volumes'] })
        void qc.invalidateQueries({ queryKey: ['volume'] })
        void qc.invalidateQueries({ queryKey: ['chapters'] })
        onDone?.()
        setBackup(done.backup)
        return done.backup === null // stays open to say where the copy is
      }}
    >
      {preview.isPending && <Loading />}
      {preview.isError && <ErrorBox error={preview.error} onRetry={() => void preview.refetch()} />}
      {p && (
        <>
          {!chapters && (
            <Choice checked={text} onChange={setText} label={t('reset.text')} hint={t('reset.textHint', { n: p.lines })} />
          )}
          {chapters && <p className="text-sm">{t('reset.chaptersHint', { n: p.lines })}</p>}
          {p.hand_edits > 0 && (
            <Choice
              checked={text && hand}
              disabled={!text}
              onChange={setHand}
              label={t('reset.hand', { n: p.hand_edits })}
              hint={t('reset.handHint')}
            />
          )}
          {!chapters && (
            <Choice
              checked={notebook}
              onChange={setNotebook}
              label={t('reset.notebook')}
              hint={
                <>
                  {p.notebooks.map((n) => (
                    <span key={n.series_id} className="block">
                      {t('reset.notebookOf', {
                        series: n.series_name, characters: n.characters, pairs: n.pairs, terms: n.terms, volumes: n.volumes,
                      })}
                    </span>
                  ))}
                  {t('reset.notebookHint')}
                </>
              }
            />
          )}
          <p className="text-xs text-ink-muted">
            {t('reset.stays')}
            {p.spent_usd > 0 && ` ${t('reset.spent', { usd: usd(p.spent_usd, i18n.language) })}`}
          </p>
        </>
      )}
    </FormDialog>
  )
}

function Choice({
  label,
  hint,
  checked,
  disabled = false,
  onChange,
}: {
  label: string
  hint: ReactNode
  checked: boolean
  disabled?: boolean
  onChange: (on: boolean) => void
}) {
  return (
    <label className={`flex items-start gap-3 text-sm ${disabled ? 'opacity-60' : 'cursor-pointer'}`}>
      <input
        type="checkbox"
        className="mt-0.5 size-4 shrink-0 accent-moss"
        checked={checked}
        disabled={disabled}
        onChange={(e) => onChange(e.target.checked)}
      />
      <span className="min-w-0">
        <span className="font-medium">{label}</span>
        <span className="block text-xs text-ink-muted">{hint}</span>
      </span>
    </label>
  )
}
