import { useIsMutating, useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { memo, useEffect, useRef, useState, type KeyboardEvent } from 'react'
import { useTranslation } from 'react-i18next'
import { api, unwrap } from '../../api/client'
import { LockIcon } from '../../components/icons'
import { Button, ErrorBox, StatusChip } from '../../components/ui'
import { issueLabel, originLabel } from '../../lib/text/issues'
import { issueText } from '../../lib/text/issueText'
import { useJob, useVolumeJob } from '../../lib/jobs/jobs'
import { estimateRows, plainChapterTitle, useStartJob } from '../../lib/jobs/volume'
import { Layers } from './Layers'
import { TranslatorNote } from './TranslatorNote'
import { afterSave, type Draft, type SegmentView, type SetDraft } from './drafts'
import { EDIT_BOX } from './style'
import { useNearView } from './useNearView'

type RowProps = {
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
}

// Memoised for the side-by-side rows: every row gets the same stable setDraft and its own draft
// object, which stays the same object while another row is being typed in.
export const SegmentRow = memo(function SegmentRow({ lazy = false, ...row }: RowProps & { lazy?: boolean }) {
  const { view, edit, noteEdit, showRuby = true } = row
  const ref = useRef<HTMLLIElement>(null)
  const { near, height } = useNearView(ref, lazy)
  // Once used, a row stays whole: it may hold a running save, an error or an open history.
  const [used, setUsed] = useState<'no' | 'yes' | 'to type in'>('no')
  const whole = near || row.focused || edit !== null || noteEdit !== null || used !== 'no'
  const dirty = edit !== null && edit.text !== (view.translation?.text ?? '')
  return (
    <li
      ref={ref}
      id={`seg-${view.segment.id}`}
      onFocus={() => used === 'no' && setUsed(whole ? 'yes' : 'to type in')}
      onPointerDown={() => whole && used === 'no' && setUsed('yes')}
      onClick={() => whole && used === 'no' && setUsed('yes')} // a screen reader presses without a pointer
      className={`grid grid-cols-2 gap-7 rounded-xl px-3 py-4 transition-colors duration-150 ${dirty ? 'bg-paper-raised ring-1 ring-amber' : 'hover:bg-paper-sunk/60'}`}
    >
      {whole ? <RowCells {...row} focused={row.focused || used === 'to type in'} /> : <FarCells view={view} showRuby={showRuby} height={height} />}
    </li>
  )
})

// A row out of view: its text only. Thousands of text boxes with their buttons took seconds to
// build and made typing lag. Not `content-visibility: auto`: in WebKitGTK every such row is a layer,
// gone through again for each frame, and scrolling fell to a quarter of the frames.
function FarCells({ view, showRuby, height }: { view: SegmentView; showRuby: boolean; height?: number }) {
  return (
    <>
      <SourceText view={view} showRuby={showRuby} />
      <div className="flex min-w-0 items-start">
        {/* Ctrl+Enter in the row above can land here: focus makes the row whole. */}
        <p tabIndex={-1} data-far className="text-reading-vi mb-[94px] min-w-0 flex-1 border border-transparent p-3 whitespace-pre-wrap">
          {view.translation?.text}
        </p>
        {/* As tall as the whole row was (32px are the row's own padding): the lines below stay put. */}
        {height !== undefined && <svg aria-hidden width="0" height={height - 32} className="shrink-0" />}
      </div>
    </>
  )
}

function SourceText({ view, showRuby }: { view: SegmentView; showRuby: boolean }) {
  return (
    <p className="text-reading-en whitespace-pre-wrap text-ink-muted">
      {showRuby ? view.segment.plain_text : plainChapterTitle(view.segment.plain_text)}
    </p>
  )
}

function RowCells({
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
}: RowProps) {
  const { t } = useTranslation()
  const qc = useQueryClient()
  const tr = view.translation
  const setEdit = (d: Draft | null) => setDraft(view.segment.id, d)
  const server = tr?.text ?? ''
  const text = edit?.text ?? server
  const setText = (value: string) => {
    const base = edit?.base ?? server
    // An edit taken back is none, or it would hide what a job writes next. While it is being saved
    // the old words are an edit again.
    setEdit(value === base && !saving ? null : { text: value, base })
  }
  const [tags, setTags] = useState(false)
  const ref = useRef<HTMLTextAreaElement>(null)
  useEffect(() => {
    if (focused) ref.current?.focus()
  }, [focused])
  const refresh = () => void qc.invalidateQueries({ queryKey: ['volume', vid] })
  // One save of a line at a time, also when the row was closed and opened again meanwhile: a second
  // one would not know yet what the first stored.
  const saveKey = ['save-segment', view.segment.id]
  const saving = useIsMutating({ mutationKey: saveKey }) > 0
  const save = useMutation({
    mutationKey: saveKey,
    mutationFn: async ({ sent }: { sent: string; moveOn?: boolean }) =>
      unwrap(
        await (await api()).PUT('/api/v1/segments/{sid}', {
          params: { path: { sid: view.segment.id } },
          body: { text: sent, seen: server },
        }),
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
    onError: refresh, // refused as another window wrote the line: the row then says so
  })
  const unlock = useMutation({
    mutationFn: async () =>
      unwrap(await (await api()).POST('/api/v1/segments/{sid}/unlock', { params: { path: { sid: view.segment.id } } })),
    onSuccess: refresh,
  })
  const dirty = edit !== null && edit.text !== server
  const changedMeanwhile = dirty && edit.base !== server // rewritten while you typed
  const hasTags = view.segment.source_text.includes('<t')

  function onKey(e: KeyboardEvent<HTMLTextAreaElement>) {
    if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) {
      e.preventDefault()
      if (qc.isMutating({ mutationKey: saveKey }) > 0) return // asked now: a held key is faster than a render
      if (onNext) {
        // Reading view: moving on closes this row, and with it the error box. Move only once
        // the save went through, so a refused edit (a tag out of place) stays open and says why.
        if (dirty) save.mutate({ sent: text, moveOn: true })
        else onNext()
        return
      }
      if (dirty) save.mutate({ sent: text })
      const next = e.currentTarget.closest('li')?.nextElementSibling?.querySelector<HTMLElement>('textarea, [data-far]')
      next?.focus()
    }
  }

  return (
    <>
      <div className="min-w-0 space-y-2">
        <SourceText view={view} showRuby={showRuby} />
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
            <Button size="sm" onClick={() => save.mutate({ sent: text })} disabled={saving} pending={saving}>
              {t('editor.save')}
            </Button>
          )}
          {tr?.human_locked && !dirty && (
            <Button variant="quiet" size="sm" onClick={() => unlock.mutate()}>
              {t('editor.unlock')}
            </Button>
          )}
        </div>
        {tr && !tr.human_locked && !dirty && <RedoLine vid={vid} sid={view.segment.id} current={server} onUse={setText} />}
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
    </>
  )
}

function RedoLine({ vid, sid, current, onUse }: { vid: number; sid: number; current: string; onUse: (text: string) => void }) {
  const { t } = useTranslation()
  const [note, setNote] = useState('')
  // A paid preview belongs to this paragraph, not the currently mounted editor.
  const qc = useQueryClient()
  const key = ['redo', vid, sid]
  const { data: request } = useQuery<{ id: number; base: string } | null>({
    queryKey: key, enabled: false, queryFn: () => null, gcTime: Infinity,
  })
  const start = useStartJob(vid)
  const busy = useVolumeJob(vid)
  const job = useJob(request?.id)
  const preview = job?.outcome_data?.preview
  return (
    <details className="text-xs">
      <summary className="cursor-pointer py-1 text-moss">{t('editor.redoLine')}</summary>
      <textarea className={EDIT_BOX} maxLength={500} value={note} onChange={e => setNote(e.target.value)}
        aria-label={t('editor.redoHint')} placeholder={t('editor.redoHint')} />
      <Button size="sm" variant="quiet" disabled={!!busy || start.isPending} onClick={() => {
        void start.mutateAsync({ kind: 'segments', segment_ids: [sid], preview: true, note, ask: t('editor.redoAsk') })
          .then(result => {
            if (result && !result.already_running) qc.setQueryData(key, { id: result.job_id, base: current })
          }, () => { /* rendered by start.isError */ })
      }}>{t('editor.redoPreview')}</Button>
      {start.isError && <ErrorBox error={start.error} />}
      {typeof preview === 'string' ? (
        <div className="mt-2 space-y-2 rounded-lg bg-paper-sunk p-3">
          <p className="text-reading-vi">{preview}</p>
          {request?.base !== current ? <p>{t('editor.changedMeanwhile')}</p> :
            <Button size="sm" onClick={() => onUse(preview)}>{t('editor.redoUse')}</Button>}
        </div>
      ) : (start.data?.already_running || (job && !['queued', 'running'].includes(job.status))) && <p>{t('editor.redoMissing')}</p>}
    </details>
  )
}
