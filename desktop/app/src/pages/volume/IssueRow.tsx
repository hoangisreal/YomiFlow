import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Link } from '@tanstack/react-router'
import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import { api, ApiError, unwrap } from '../../api/client'
import { PairEvidence, KeepForm, LINK } from '../../components/IssueTools'
import { AREA, Button, ErrorBox } from '../../components/ui'
import { dropIssue, issuePageKey, type IssueItem, type IssuePage } from '../../lib/text/issuePage'
import { readableIssueMessage, suggestKeep, TEACHABLE } from '../../lib/text/issues'
import { issueText } from '../../lib/text/issueText'
import { stripTags } from '../../lib/text/text'
import { afterSave, type Draft, type SetDraft } from '../editor/drafts'

/** One finding: the line, why it was flagged, and — opened — its context with a quick hand edit.
 *  "Ignore" dismisses a false alarm until the line's translation changes (server fingerprint). */
export function IssueRow({
  vid,
  item,
  pageKey,
  edit,
  setDraft,
}: {
  vid: number
  item: IssueItem
  pageKey: ReturnType<typeof issuePageKey>
  edit: Draft | null // the page's: it asks before leaving with one
  setDraft: SetDraft
}) {
  const { t } = useTranslation()
  const qc = useQueryClient()
  const bible = useQuery({
    queryKey: ['volume', vid, 'bible'],
    queryFn: async () => unwrap(await (await api()).GET('/api/v1/volumes/{vid}/bible', { params: { path: { vid } } })),
  })
  const characters = bible.data?.bible.characters ?? []
  const [open, setOpen] = useState(edit !== null) // a job ran meanwhile, and the page is back
  const issue = item.issue
  const row = item.line ?? undefined
  const server = row?.translation?.text ?? ''
  const ignore = useMutation({
    mutationFn: async () =>
      unwrap(await (await api()).POST('/api/v1/issues/{iid}/resolve', { params: { path: { iid: issue.id } } })),
    // Drop its row at once, then reload the three short group pages (a few KB each): the
    // counts heading them and the group's next issue come from the server.
    onSuccess: () => {
      qc.setQueryData<IssuePage>(pageKey, (p) => p && dropIssue(p, issue.id))
      void qc.invalidateQueries({ queryKey: ['volume', vid, 'issues'] })
      void qc.invalidateQueries({ queryKey: ['volume', vid, 'summary'] })
    },
  })
  const save = useMutation({
    mutationFn: async ({ sent, seen }: { sent: string; seen: string | null }) =>
      unwrap(
        await (await api()).PUT('/api/v1/segments/{sid}', {
          params: { path: { sid: row?.segment.id ?? 0 } },
          body: { text: sent, seen },
        }),
      ),
    // Pending until the list is back, and the box read-only: the row of a mended line goes away
    // then, with anything typed meanwhile.
    onSuccess: async (saved, { sent }) => {
      await qc.invalidateQueries({ queryKey: ['volume', vid] })
      // Another finding of the same line shares the draft, and may have more in it by now.
      setDraft(saved.segment.id, afterSave(sent, saved.translation?.text ?? ''))
    },
  })
  // Refused as the line was written elsewhere: told so, the reader may still replace it.
  const told = save.error instanceof ApiError && save.error.code === 'line_changed'
  // "Always keep as is": the suggested phrase while its form is open, null when closed.
  const [keep, setKeep] = useState<string | null>(null)
  const near = (d: number) => (d < 0 ? item.before : item.after) ?? undefined
  const shown = (r: IssueItem['line'] | string | undefined) =>
    !r ? '' : stripTags(typeof r === 'string' ? r : (r.translation?.text ?? r.segment.plain_text))
  // Placeholder tags carry italics/notes: a plain textarea would drop them, the editor keeps them.
  const tagged = row?.segment.source_text.includes('<t') ?? false
  const draft = edit?.text ?? server
  const dirty = edit !== null && edit.text !== server
  return (
    <li className="border-b border-line py-3 text-sm">
      <div className="flex flex-wrap items-baseline justify-between gap-x-4 gap-y-1">
        <span className="min-w-0 flex-1 basis-80">
          {row && <span className="mb-0.5 block text-reading-vi">{shown(row)}</span>}
          <span className="text-ink-muted">{readableIssueMessage(issueText(issue.message, t), characters)}</span>
          <PairEvidence vid={vid} item={item} />
        </span>
        <span className="flex shrink-0 flex-wrap gap-3">
          {row && (
            <button type="button" aria-expanded={open} className={LINK} onClick={() => setOpen(!open)}>
              {t('flow.fix')}
            </button>
          )}
          {issue.code === 'bible_suspect' && !item.address?.length && (
            <Link className={LINK} to="/v/$vid/bible" params={{ vid: String(vid) }}>
              {t('flow.openNotebook')}
            </Link>
          )}
          <button type="button" title={t('flow.ignoreHint')} className={LINK} disabled={ignore.isPending || dirty} onClick={() => ignore.mutate()}>
            {t('flow.ignore')}
          </button>
          {TEACHABLE.has(issue.code) && row && (
            <button type="button" title={t('flow.keepHint')} className={LINK} disabled={dirty} onClick={() => setKeep(keep === null ? suggestKeep(issue, shown(row)) : null)}>
              {t('flow.keep')}
            </button>
          )}
        </span>
      </div>
      {keep !== null && <KeepForm vid={vid} id={issue.id} initial={keep} onDone={() => setKeep(null)} />}
      {open && row && (
        <div className="mt-3 space-y-2 rounded-[10px] bg-paper-sunk p-3">
          {near(-1) && <p className="text-ink-muted">{shown(near(-1))}</p>}
          <p>
            <span className="mr-2 text-xs tracking-wider text-ink-muted uppercase">{t('flow.source')}</span>
            <span className="text-reading-en">{row.segment.plain_text}</span>
          </p>
          {tagged ? (
            <p className="text-amber">{t('flow.tagged')}</p>
          ) : (
            <textarea
              aria-label={t('flow.saveEdit')}
              className={`text-reading-vi ${AREA}`}
              rows={Math.min(8, Math.max(2, Math.ceil(draft.length / 80)))}
              value={draft}
              readOnly={save.isPending}
              onChange={(e) => {
                const base = edit?.base ?? server
                setDraft(row.segment.id, e.target.value === base ? null : { text: e.target.value, base })
              }}
            />
          )}
          {near(1) && <p className="text-ink-muted">{shown(near(1))}</p>}
          <div className="flex flex-wrap items-center gap-4">
            {!tagged && (
              <Button size="sm" disabled={!dirty || !draft.trim() || save.isPending} onClick={() => save.mutate({ sent: draft, seen: told ? null : server })}>
                {t('flow.saveEdit')}
              </Button>
            )}
            <Link
              className={LINK}
              to="/v/$vid/editor"
              params={{ vid: String(vid) }}
              search={{ chapter: row.segment.chapter_id, segment: row.segment.id }}
            >
              {t('flow.openEditor')}
            </Link>
          </div>
        </div>
      )}
      {[ignore, save].map((m, n) => m.isError && <ErrorBox key={n} error={m.error} />)}
    </li>
  )
}
