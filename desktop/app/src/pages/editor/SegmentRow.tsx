import { useMutation, useQueryClient } from '@tanstack/react-query'
import { memo, useEffect, useRef, useState, type KeyboardEvent } from 'react'
import { useTranslation } from 'react-i18next'
import { api, unwrap } from '../../api/client'
import { LockIcon } from '../../components/icons'
import { Button, ErrorBox, StatusChip } from '../../components/ui'
import { issueLabel, originLabel } from '../../lib/text/issues'
import { issueText } from '../../lib/text/issueText'
import { estimateRows, plainChapterTitle } from '../../lib/jobs/volume'
import { Layers } from './Layers'
import { TranslatorNote } from './TranslatorNote'
import { afterSave, type Draft, type SegmentView, type SetDraft } from './drafts'
import { EDIT_BOX, LAZY_ROW } from './style'

// Memoised for the side-by-side rows: every row gets the same stable setDraft and its own draft
// object, which stays the same object while another row is being typed in.
export const SegmentRow = memo(function SegmentRow({
  view,
  vid,
  focused,
  edit,
  setDraft,
  noteEdit,
  setNoteDraft,
  onNext,
  notesOn,
  showRuby = true,
  lazy = false,
}: {
  view: SegmentView
  vid: number
  focused: boolean
  edit: Draft | null
  setDraft: SetDraft
  noteEdit: Draft | null
  setNoteDraft: SetDraft
  onNext?: () => void
  notesOn: boolean
  showRuby?: boolean
  lazy?: boolean
}) {
  const { t } = useTranslation()
  const qc = useQueryClient()
  const tr = view.translation
  const setEdit = (d: Draft | null) => setDraft(view.segment.id, d)
  const server = tr?.text ?? ''
  const text = edit?.text ?? server
  const setText = (value: string) => setEdit({ text: value, base: edit?.base ?? server })
  const [tags, setTags] = useState(false)
  const ref = useRef<HTMLTextAreaElement>(null)
  useEffect(() => {
    if (focused) ref.current?.focus()
  }, [focused])
  const refresh = () => void qc.invalidateQueries({ queryKey: ['volume', vid] })
  const save = useMutation({
    mutationFn: async ({ sent }: { sent: string; moveOn?: boolean }) =>
      unwrap(
        await (await api()).PUT('/api/v1/segments/{sid}', { params: { path: { sid: view.segment.id } }, body: { text: sent } }),
      ),
    onSuccess: (saved, { sent, moveOn }) => {
      const typed = ref.current?.value // undefined: the row was closed meanwhile
      setDraft(view.segment.id, afterSave(sent, saved.translation?.text ?? ''))
      // The saved line shows at once, not the old text until the refetch below is back.
      qc.setQueriesData<SegmentView[]>({ queryKey: ['volume', vid, 'segments'] }, (rows) =>
        rows?.map((r) => (r.segment.id === saved.segment.id ? saved : r)),
      )
      refresh()
      if (moveOn && typed === sent) onNext?.()
    },
  })
  const unlock = useMutation({
    mutationFn: async () =>
      unwrap(await (await api()).POST('/api/v1/segments/{sid}/unlock', { params: { path: { sid: view.segment.id } } })),
    onSuccess: refresh,
  })
  const dirty = edit !== null && edit.text !== server
  const changedMeanwhile = dirty && edit.base !== server // a job rewrote it while you typed
  const hasTags = view.segment.source_text.includes('<t')

  function onKey(e: KeyboardEvent<HTMLTextAreaElement>) {
    if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) {
      e.preventDefault()
      if (onNext) {
        // Reading view: moving on closes this row, and with it the error box. Move only once
        // the save went through, so a refused edit (a tag out of place) stays open and says why.
        if (dirty) save.mutate({ sent: text, moveOn: true })
        else onNext()
        return
      }
      if (dirty) save.mutate({ sent: text })
      const next = e.currentTarget.closest('li')?.nextElementSibling?.querySelector('textarea')
      next?.focus()
    }
  }

  return (
    <li
      id={`seg-${view.segment.id}`}
      className={`grid grid-cols-2 gap-7 rounded-xl px-3 py-4 transition-colors duration-150 ${dirty ? 'bg-paper-raised ring-1 ring-amber' : 'hover:bg-paper-sunk/60'} ${lazy && !dirty && !focused ? LAZY_ROW : ''}`}
    >
      <div className="min-w-0 space-y-2">
        <p className="text-reading-en whitespace-pre-wrap text-ink-muted">
          {showRuby ? view.segment.plain_text : plainChapterTitle(view.segment.plain_text)}
        </p>
        {/* The save is checked against these tags (422 otherwise), so they stay one click away. */}
        {hasTags && (
          <>
            <div className="flex flex-wrap items-center gap-2">
              <Button variant="quiet" size="sm" className="-ml-3.5" aria-expanded={tags} onClick={() => setTags(!tags)}>
                {tags ? t('editor.hideTags') : t('editor.showTags')}
              </Button>
              <span className="text-xs text-ink-muted">{t('editor.keepTagsHint')}</span>
            </div>
            {tags && <code className="block text-xs break-words whitespace-pre-wrap text-ink-muted">{view.segment.source_text}</code>}
          </>
        )}
      </div>
      <div className="min-w-0 space-y-2">
        <textarea
          ref={ref}
          value={text}
          onChange={(e) => setText(e.target.value)}
          onKeyDown={onKey}
          rows={estimateRows(text)}
          placeholder={t('editor.untranslated')}
          aria-label={`${t('editor.target')} ${view.segment.ordinal}`}
          className={`${EDIT_BOX} ${dirty ? 'border-amber bg-paper-raised' : 'border-transparent bg-transparent hover:border-line focus:border-moss focus:bg-paper-raised'}`}
        />
        <div className="flex flex-wrap items-center gap-2 text-xs">
          {tr?.human_locked && (
            <StatusChip tone="done">
              {/* Pops in when a save locks the line (§5.4): the chip mounts at that moment. */}
              <LockIcon className="size-3.5 animate-lock" />
              {t('editor.locked')}
            </StatusChip>
          )}
          {tr && <StatusChip tone="idle">{originLabel(tr.model, tr.origin, t)}</StatusChip>}
          {view.issues.map((i) => (
            <StatusChip key={i.id} tone={i.severity === 'error' ? 'error' : 'running'}>
              <span title={issueText(i.message, t)}>{issueLabel(i.code, t)}</span>
            </StatusChip>
          ))}
          {changedMeanwhile && <StatusChip tone="running">{t('editor.changedMeanwhile')}</StatusChip>}
          <span className="flex-1" />
          {dirty && (
            <Button variant="ghost" size="sm" onClick={() => setEdit(null)}>
              {t('editor.discard')}
            </Button>
          )}
          {dirty && (
            <Button size="sm" onClick={() => save.mutate({ sent: text })} disabled={save.isPending} pending={save.isPending}>
              {t('editor.save')}
            </Button>
          )}
          {tr?.human_locked && !dirty && (
            <Button variant="quiet" size="sm" onClick={() => unlock.mutate()}>
              {t('editor.unlock')}
            </Button>
          )}
        </div>
        {dirty && <p className="text-xs text-ink-muted">{t('editor.saveHint')}</p>}
        {view.issues.length > 0 && (
          <ul className="space-y-0.5 text-xs text-ink-muted">
            {view.issues.map((i) => (
              <li key={i.id}>• {issueText(i.message, t)}</li>
            ))}
          </ul>
        )}
        {save.isError && <ErrorBox error={save.error} />}
        {tr && (
          <TranslatorNote
            sid={view.segment.id}
            vid={vid}
            note={view.translator_note ?? null}
            edit={noteEdit}
            setDraft={setNoteDraft}
            notesOn={notesOn}
          />
        )}
        {tr && <Layers sid={view.segment.id} vid={vid} current={tr.text} />}
      </div>
    </li>
  )
})
