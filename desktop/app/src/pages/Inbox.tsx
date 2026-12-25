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
import { KeepForm, QaRules } from '../components/IssueTools'
import { useVolumeJob } from '../lib/jobs/jobs'
import { inboxEmpty } from '../lib/jobs/finished'
import { dropIssue, issuePageKey, useIssuePage, type IssueItem, type IssuePage } from '../lib/text/issuePage'
import { issueLabel, readableIssueMessage, suggestKeep, TEACHABLE } from '../lib/text/issues'
import { issueText } from '../lib/text/issueText'
import { useStartJob, useVid } from '../lib/jobs/volume'

// Rows per "show more": a book can hold tens of thousands of findings.
const PAGE = 100

export function Inbox() {
  const { t } = useTranslation()
  const vid = useVid()
  const qc = useQueryClient()
  const [code, setCode] = useState('')
  const [limit, setLimit] = useState(PAGE)
  const [keeping, setKeeping] = useState<{ id: number; phrase: string } | null>(null)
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
  const refresh = () => void qc.invalidateQueries({ queryKey: ['volume', vid] })
  const rerun = useMutation({
    mutationFn: async () => unwrap(await (await api()).POST('/api/v1/volumes/{vid}/qa', { params: { path: { vid } } })),
    onSuccess: refresh,
  })
  const start = useStartJob(vid)
  const job = useVolumeJob(vid)
  const navigate = useNavigate()
  const resolveAll = () =>
    start.mutate(
      { kind: 'resolve-issues', ask: t('review.resolveInboxAsk') },
      { onSuccess: (res) => void (res && navigate({ to: '/v/$vid', params: { vid: String(vid) } })) },
    )
  const dismiss = useMutation({
    mutationFn: async (iid: number) =>
      unwrap(await (await api()).POST('/api/v1/issues/{iid}/resolve', { params: { path: { iid } } })),
    // Only the dismissed row changes: drop it here instead of loading every finding again.
    onSuccess: (_row, iid) => {
      void qc.invalidateQueries({ queryKey: ['volume', vid, 'issues'], refetchType: 'none' })
      qc.setQueryData<IssuePage>(issuePageKey(vid, filterKey), (p) => p && dropIssue(p, iid))
      void qc.invalidateQueries({ queryKey: ['volume', vid, 'summary'] })
    },
  })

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
  const textOf = (i: IssueItem) => (i.line ? (i.line.translation?.text ?? i.line.segment.plain_text) : '')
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
            <Button variant="ghost" onClick={() => rerun.mutate()} disabled={rerun.isPending} pending={rerun.isPending}>
              {t('inbox.rerun')}
            </Button>
            {shown.length > 0 && (
              <Button
                variant="primary"
                onClick={resolveAll}
                disabled={Boolean(job) || start.isPending}
                pending={start.isPending}
              >
                {t('review.resolveInboxButton')}
              </Button>
            )}
          </>
        }
      />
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
              <Button variant="ghost" size="sm" disabled={start.isPending} onClick={() => redo(c, lines(c))}>
                {t('inbox.redo', { count: lines(c) })}
              </Button>
            )}
          </div>
          <ul className="text-sm">
            {rows.map(({ issue: i, ...item }) => (
              <li
                key={i.id}
                className="flex min-h-11 flex-wrap items-center gap-x-3 gap-y-1 border-b border-line py-2 transition-colors duration-150 hover:bg-paper-sunk/60"
              >
                <StatusChip tone={i.severity === 'error' ? 'error' : 'running'}>{t(`inbox.severity.${i.severity}`, { defaultValue: i.severity })}</StatusChip>
                <span className="min-w-0 flex-1 basis-60">{readableIssueMessage(issueText(i.message, t), characters)}</span>
                {i.segment_id !== null ? (
                  <Link
                    className="shrink-0 font-medium text-moss underline-offset-4 hover:underline"
                    to="/v/$vid/editor"
                    params={{ vid: String(vid) }}
                    search={{ chapter: item.line?.segment.chapter_id, segment: i.segment_id }}
                  >
                    {t('inbox.goto')}
                  </Link>
                ) : i.code === 'bible_suspect' ? (
                  <Link className="shrink-0 font-medium text-moss underline-offset-4 hover:underline" to="/v/$vid/bible" params={{ vid: String(vid) }}>
                    {t('flow.openNotebook')}
                  </Link>
                ) : (
                  <span className="shrink-0 text-ink-muted">{t('inbox.volumeLevel')}</span>
                )}
                {TEACHABLE.has(i.code) && i.segment_id !== null && (
                  <Button
                    variant="quiet"
                    size="sm"
                    title={t('flow.keepHint')}
                    onClick={() => setKeeping(keeping?.id === i.id ? null : { id: i.id, phrase: suggestKeep(i, textOf({ issue: i, ...item })) })}
                  >
                    {t('flow.keep')}
                  </Button>
                )}
                <Button variant="quiet" size="sm" onClick={() => dismiss.mutate(i.id)}>
                  {t('inbox.dismiss')}
                </Button>
                {keeping?.id === i.id && (
                  <div className="w-full">
                    <KeepForm vid={vid} id={i.id} initial={keeping.phrase} onDone={() => setKeeping(null)} />
                  </div>
                )}
              </li>
            ))}
          </ul>
        </section>
      ))}
      {left > 0 && (
        <Button variant="ghost" onClick={() => setLimit((n) => n + PAGE * 5)} disabled={issues.isFetching}>
          {t('inbox.more', { count: left })}
        </Button>
      )}
      {(rerun.isError || dismiss.isError || start.isError) && (
        <ErrorBox error={rerun.error ?? dismiss.error ?? start.error} />
      )}
    </Page>
  )
}
