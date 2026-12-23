import { useMutation, useQueryClient } from '@tanstack/react-query'
import { useTranslation } from 'react-i18next'
import { api, unwrap } from '../../api/client'
import { Button, ErrorBox, TEXTAREA } from '../../components/ui'
import { afterSave, type Draft, type SetDraft } from './drafts'

// The line's translator's note (ADR-0019): shown, edited or deleted here. Saving a note does
// not lock the line; it only changes the note.
export function TranslatorNote({
  sid,
  vid,
  note,
  edit,
  setDraft,
  notesOn,
}: {
  sid: number
  vid: number
  note: string | null
  edit: Draft | null // null: not editing
  setDraft: SetDraft
  notesOn: boolean
}) {
  const { t } = useTranslation()
  const qc = useQueryClient()
  const text = edit?.text ?? null
  const setText = (value: string) => setDraft(sid, { text: value, base: edit?.base ?? note ?? '' })
  const discard = () => {
    setDraft(sid, null)
    save.reset()
    remove.reset()
  }
  const refresh = () => void qc.invalidateQueries({ queryKey: ['volume', vid] })
  const save = useMutation({
    mutationFn: async (value: string) =>
      unwrap(await (await api()).PUT('/api/v1/segments/{sid}/note', { params: { path: { sid } }, body: { text: value } })),
    onSuccess: (_saved, sent) => {
      setDraft(sid, afterSave(sent, sent))
      refresh()
    },
  })
  const remove = useMutation({
    mutationFn: async () =>
      unwrap(await (await api()).DELETE('/api/v1/segments/{sid}/note', { params: { path: { sid } } })),
    onSuccess: refresh,
  })
  const error = save.isError ? save.error : remove.isError ? remove.error : null
  if (text !== null) {
    return (
      <div className="space-y-2 text-xs">
        <textarea
          value={text}
          onChange={(e) => setText(e.target.value)}
          rows={2}
          aria-label={t('editor.note')}
          className={TEXTAREA}
        />
        <p className="text-ink-muted">{t('editor.noteHint')}</p>
        <div className="flex flex-wrap gap-2">
          <Button size="sm" onClick={() => save.mutate(text)} disabled={save.isPending} pending={save.isPending}>
            {t('editor.noteSave')}
          </Button>
          <Button variant="ghost" size="sm" onClick={discard}>
            {t('editor.discard')}
          </Button>
        </div>
        {error !== null && <ErrorBox error={error} />}
      </div>
    )
  }
  if (note === null) {
    // Adding one only makes sense while the series prints notes.
    return notesOn ? (
      <Button variant="quiet" size="sm" className="-ml-3.5" onClick={() => setText('')}>
        {t('editor.noteAdd')}
      </Button>
    ) : null
  }
  return (
    <div className="space-y-1 rounded-[10px] border border-line bg-paper p-3 text-xs">
      <p className="font-medium text-ink-muted">{t('editor.note')}</p>
      <p className="whitespace-pre-wrap">{note}</p>
      {!notesOn && <p className="text-ink-muted">{t('editor.noteOff')}</p>}
      <div className="flex flex-wrap gap-2">
        <Button variant="ghost" size="sm" onClick={() => setText(note)}>
          {t('editor.noteEdit')}
        </Button>
        <Button variant="quiet" size="sm" onClick={() => remove.mutate()} disabled={remove.isPending} pending={remove.isPending}>
          {t('editor.noteDelete')}
        </Button>
      </div>
      {error !== null && <ErrorBox error={error} />}
    </div>
  )
}
