// Issue inbox: grouped by kind, jump to the segment, dismiss one by one, or retranslate every line
// of one kind at once.
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Link, useNavigate } from '@tanstack/react-router'
import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import { api, unwrap } from '../api/client'
import { CheckCircleIcon } from '../components/icons'
import { Button, ErrorBox, Loading, Page, SELECT, StatusChip } from '../components/ui'
import { VolumeCrumb } from '../components/VolumeCrumb'
import { PairEvidence, KeepForm, LINK, QaRules } from '../components/IssueTools'
import { stepQuestion } from '../lib/jobs/costQuestion'
import { useVolumeJob } from '../lib/jobs/jobs'
import { inboxEmpty } from '../lib/jobs/finished'
import { dropIssue, issuePageKey, useIssuePage, type IssueItem, type IssuePage } from '../lib/text/issuePage'
import { issueLabel, readableIssueMessage, suggestKeep, TEACHABLE } from '../lib/text/issues'
import { issueText } from '../lib/text/issueText'
import { stripTags } from '../lib/text/text'
import { stepPrice, usePlan, useStartJob, useVid } from '../lib/jobs/volume'

// Rows per "show more": a book can hold tens of thousands of findings.
const PAGE = 100
const MOST = 2000 // the API gives no more at once, and nobody reads on past them

export function Inbox() {
  const { t, i18n } = useTranslation()
  const vid = useVid()
  const qc = useQueryClient()
  const [code, setCode] = useState('')
  const [limit, setLimit] = useState(PAGE)
  const filterKey = { code: code || undefined, limit }
  const issues = useIssuePage(vid, filterKey)
  // Shared with the page header (VolumeCrumb): how many lines are translated decides what an
  // empty list means.
  const summary = useQuery({
    queryKey: ['volume', vid, 'summary'],
    queryFn: async () => unwrap(await (await api()).GET('/api/v1/volumes/{vid}', { params: { path: { vid } } })),
  })
  const bible = useQuery({
    queryKey: ['volume', vid, 'bible'],
    queryFn: async () => unwrap(await (await api()).GET('/api/v1/volumes/{vid}/bible', { params: { path: { vid } } })),
  })
  const characters = bible.data?.bible.characters ?? []
  const pick = (c: string) => {
    setCode(c)
    setLimit(PAGE)
  }
  // A kind whose last finding went away (dismissed, or a re-check) falls back to "all": "no
  // issues left" must only show when none of any kind are left (test report 2026-12-15).
  const gone = Boolean(code) && issues.data !== undefined && !issues.data.kinds.some((k) => k.code === code)
  // Adjusting state while rendering (React's "state from the previous render" pattern): the
  // page renders once more for "all" without an effect.
  if (gone) pick('')
  const start = useStartJob(vid)
  const plan = usePlan(vid).data
  const job = useVolumeJob(vid)
  const navigate = useNavigate()
  // A job, not a bare check: its row is what tells every screen that the volume was checked.
  const recheck = () => start.mutate({ kind: 'qa' })
  // Whatever the filter shows, but not what the job leaves out (a line without a translation...).
  const open = issues.data?.resolvable ?? 0
  const price = stepPrice(plan, 'resolve-issues', i18n.language)
  const resolveAll = () =>
    start.mutate(
      {
        kind: 'resolve-issues',
        ask: `${t('review.resolveInboxAsk', { count: open })}\n\n${stepQuestion('resolve-issues', plan, price, t)}`,
      },
      { onSuccess: (res) => void (res && navigate({ to: '/v/$vid', params: { vid: String(vid) } })) },
    )
  // Only the dismissed row changes: drop it here instead of loading every finding again, unless it
  // makes room for one that no "show more" would bring.
  const dismissed = (iid: number) => {
    const next = limit === MOST && (issues.data?.total ?? 0) > MOST
    void qc.invalidateQueries({ queryKey: ['volume', vid, 'issues'], refetchType: next ? 'active' : 'none' })
    qc.setQueryData<IssuePage>(issuePageKey(vid, filterKey), (p) => p && dropIssue(p, iid))
    void qc.invalidateQueries({ queryKey: ['volume', vid, 'summary'] })
  }

  if (issues.isPending || summary.isPending) return <Page><Loading /></Page>
  if (issues.isError || summary.isError) {
    const failed = issues.isError ? issues : summary
    return (
      <Page>
        <ErrorBox error={failed.error} onRetry={() => void failed.refetch()} />
      </Page>
    )
  }
  const empty = inboxEmpty(summary.data)
  const page = issues.data
  const kinds = new Map(page.kinds.map((k) => [k.code, k]))
  const codes = [...kinds.keys()]
  const filter = codes.includes(code) ? code : ''
  const shown = gone ? [] : page.items
  const groups = new Map<string, IssueItem[]>()
  for (const i of shown) groups.set(i.issue.code, [...(groups.get(i.issue.code) ?? []), i])
  const label = (c: string) => issueLabel(c, t)
  // Distinct lines of the whole kind (counted by the server, which also recomputes them from
  // the code when redoing: it never trusts ids from the page, and skips hand-edited ones).
  const lines = (c: string) => kinds.get(c)?.lines ?? 0
  const left = page.total - page.items.length
  const redo = (c: string, count: number) =>
    start.mutate(
      { kind: 'segments', issue: c, ask: t('inbox.redoAsk', { count, kind: label(c) }) },
      // The volume page shows the running job (null = the cost question was declined).
      { onSuccess: (job) => void (job && navigate({ to: '/v/$vid', params: { vid: String(vid) } })) },
    )

  const busy = Boolean(job) || start.isPending
  const kind = start.variables?.kind

  return (
    <Page className="space-y-6">
      <VolumeCrumb
        vid={vid}
        title={t('inbox.title')}
        actions={
          <>
            <select value={filter} onChange={(e) => pick(e.target.value)} aria-label={t('inbox.all')} className={SELECT}>
              <option value="">{t('inbox.all')}</option>
              {codes.map((c) => (
                <option key={c} value={c}>
                  {label(c)}
                </option>
              ))}
            </select>
            <Button variant="ghost" onClick={recheck} disabled={busy} pending={start.isPending && kind === 'qa'}>
              {t('inbox.rerun')}
            </Button>
            {open > 0 && (
              <Button
                variant="ghost"
                onClick={resolveAll}
                disabled={busy}
                pending={start.isPending && kind === 'resolve-issues'}
              >
                {t('review.resolveInboxButton', { count: open })}
                {price && <span className="font-normal text-ink-muted">{price}</span>}
              </Button>
            )}
          </>
        }
      />
      {start.isError && kind !== 'segments' && <ErrorBox error={start.error} />}
      <QaRules vid={vid} />
      {shown.length === 0 &&
        (empty === 'nothing' ? (
          <div className="flex flex-col items-center gap-3 py-16 text-center">
            <p className="text-heading">{t('inbox.nothingYet')}</p>
            <p className="max-w-prose text-sm text-ink-muted">{t('inbox.nothingYetHint')}</p>
            <Link
              className="font-medium text-moss underline-offset-4 hover:underline"
              to="/v/$vid"
              params={{ vid: String(vid) }}
            >
              {t('inbox.toVolume')}
            </Link>
          </div>
        ) : empty === 'unchecked' ? (
          <div className="flex flex-col items-center gap-3 py-16 text-center">
            <p className="text-heading">{t('flow.unchecked')}</p>
            <Button variant="ghost" onClick={recheck} disabled={busy}>
              {t('volume.actions.qa')}
            </Button>
          </div>
        ) : (
          <div className="flex flex-col items-center gap-3 py-16 text-center">
            <CheckCircleIcon className="size-8 text-moss" />
            <p className="text-heading">
              {empty === 'partial'
                ? t('inbox.emptyPartial', { done: summary.data.translated, total: summary.data.segments })
                : t('inbox.empty')}
            </p>
          </div>
        ))}
      {[...groups.entries()].map(([c, rows]) => (
        <section key={c} className="animate-rise">
          <div className="mb-2 flex flex-wrap items-baseline justify-between gap-3">
            <h2 className="flex items-center gap-2">
              <span className="text-heading">{label(c)}</span>
              <span className="rounded-full bg-paper-sunk px-2 py-0.5 text-xs font-medium text-ink-muted tabular-nums">
                {kinds.get(c)?.issues ?? rows.length}
              </span>
            </h2>
            {/* "override" lines follow a hand edit elsewhere: retranslating them is pointless. */}
            {c !== 'override' && lines(c) > 0 && (
              <Button variant="ghost" size="sm" disabled={busy} onClick={() => redo(c, lines(c))}>
                {t('inbox.redo', { count: lines(c) })}
              </Button>
            )}
          </div>
          {start.isError && kind === 'segments' && start.variables?.issue === c && <ErrorBox error={start.error} />}
          <ul className="text-sm">
            {rows.map((item) => (
              <InboxRow key={item.issue.id} vid={vid} item={item} characters={characters} onDismissed={dismissed} />
            ))}
          </ul>
        </section>
      ))}
      {left > 0 && limit === MOST && <p className="text-sm text-ink-muted">{t('inbox.moreHidden', { count: left })}</p>}
      {left > 0 && limit < MOST && (
        <Button variant="ghost" onClick={() => setLimit((n) => Math.min(n + PAGE * 5, MOST))} disabled={issues.isFetching}>
          {t('inbox.more', { count: left })}
        </Button>
      )}
    </Page>
  )
}

/** One finding: the line it is about, why it was flagged, and what to do, in the order of the
 *  finished volume's rows (IssueRow). */
function InboxRow({
  vid,
  item,
  characters,
  onDismissed,
}: {
  vid: number
  item: IssueItem
  characters: Parameters<typeof readableIssueMessage>[1]
  onDismissed: (iid: number) => void
}) {
  const { t } = useTranslation()
  const { issue: i, line } = item
  const text = line ? stripTags(line.translation?.text ?? line.segment.plain_text) : ''
  const [keep, setKeep] = useState<string | null>(null)
  const dismiss = useMutation({
    mutationFn: async () =>
      unwrap(await (await api()).POST('/api/v1/issues/{iid}/resolve', { params: { path: { iid: i.id } } })),
    onSuccess: () => onDismissed(i.id),
  })
  return (
    <li className="border-b border-line py-3 transition-colors duration-150 hover:bg-paper-sunk/60">
      <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1">
        <StatusChip tone={i.severity === 'error' ? 'error' : 'running'}>{t(`inbox.severity.${i.severity}`, { defaultValue: i.severity })}</StatusChip>
        <span className="min-w-0 flex-1 basis-60">
          {text && <span className="mb-0.5 line-clamp-3 text-reading-vi">{text}</span>}
          <span className="text-ink-muted">{readableIssueMessage(issueText(i.message, t), characters)}</span>
          <PairEvidence vid={vid} item={item} />
        </span>
        <span className="flex shrink-0 flex-wrap gap-3">
          {i.segment_id !== null ? (
            <Link
              className={LINK}
              to="/v/$vid/editor"
              params={{ vid: String(vid) }}
              search={{ chapter: line?.segment.chapter_id, segment: i.segment_id }}
            >
              {t('flow.fix')}
            </Link>
          ) : i.code === 'bible_suspect' && !item.address?.length ? (
            <Link className={LINK} to="/v/$vid/bible" params={{ vid: String(vid) }}>
              {t('flow.openNotebook')}
            </Link>
          ) : (
            <span className="text-ink-muted">{t('inbox.volumeLevel')}</span>
          )}
          <button type="button" title={t('flow.ignoreHint')} className={LINK} disabled={dismiss.isPending} onClick={() => dismiss.mutate()}>
            {t('flow.ignore')}
          </button>
          {TEACHABLE.has(i.code) && i.segment_id !== null && (
            <button type="button" title={t('flow.keepHint')} className={LINK} onClick={() => setKeep(keep === null ? suggestKeep(i, text) : null)}>
              {t('flow.keep')}
            </button>
          )}
        </span>
      </div>
      {keep !== null && <KeepForm vid={vid} id={i.id} initial={keep} onDone={() => setKeep(null)} />}
      {dismiss.isError && <ErrorBox error={dismiss.error} />}
    </li>
  )
}
