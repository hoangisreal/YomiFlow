// Autonomous AI Review Report Card (MAS-LitEval 3-pillar score, ADR-0023).
import { Fragment, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Link } from '@tanstack/react-router'
import { useTranslation } from 'react-i18next'
import {
  applyAllSuggestions,
  applySuggestion,
  dismissFinding,
  getReviewReport,
  getReviewSettings,
  undoApplyAll,
  type FindingKind,
  type ReadFinding,
  type ReadResult,
} from '../lib/ui/features'
import { useConfirm } from '../lib/ui/confirm'
import { wordDiff, type Piece } from '../lib/text/diff'
import { useStartJob } from '../lib/jobs/volume'
import { usd } from '../lib/text/format'
import { stripTags } from '../lib/text/text'
import { Button, ErrorBox, Panel, Progress, StatusChip } from './ui'

interface Props {
  vid: number
  busy: boolean
  estimateUsd?: number | null
}

export function ReviewReportCard({ vid, busy, estimateUsd }: Props) {
  const { t, i18n } = useTranslation()
  const startJob = useStartJob(vid)

  const query = useQuery({
    queryKey: ['volume', vid, 'review-report'],
    queryFn: () => getReviewReport(vid),
  })

  const settings = useQuery({ queryKey: ['review-settings'], queryFn: getReviewSettings })
  const depth = t(`review.askDepth.${settings.data?.review_depth ?? 'unknown'}`)

  const runReview = () => {
    const ask =
      estimateUsd // null or 0: no price known, or none to pay
        ? t('review.confirmAskCost', { cost: usd(estimateUsd, i18n.language), depth })
        : t('review.confirmAsk', { depth })
    startJob.mutate({ kind: 'auto-review', ask })
  }

  const report = query.data?.report
  const actions = query.data?.actions ?? []
  const verdictTone =
    report?.verdict === 'ready'
      ? 'done'
      : report?.verdict === 'minor_review'
        ? 'running'
        : 'error'

  return (
    <Panel
      title={t('review.title')}
    >
      <div className="space-y-4 text-sm">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <p className="max-w-prose text-ink-muted">{t('review.subtitle')}</p>
          <Button
            size="sm"
            variant={report ? 'ghost' : 'primary'}
            disabled={busy || startJob.isPending}
            pending={startJob.isPending}
            onClick={runReview}
          >
            {report ? t('review.rerun') : t('review.runButton')}
          </Button>
        </div>

        {startJob.isError && <ErrorBox error={startJob.error} />}
        {query.isError && <ErrorBox error={query.error} />}

        {report && (
          <div className="space-y-4 border-t border-line pt-4">
            <div className="flex flex-wrap items-center gap-3">
              <span className="text-2xl font-semibold tabular-nums">
                {report.read
                  ? t('review.readCounts', {
                      major: report.read.findings?.filter((f) => f.severity === 'major').length ?? 0,
                      minor: report.read.findings?.filter((f) => f.severity === 'minor').length ?? 0,
                    })
                  : report.overall_score == null
                    ? t('review.notScored')
                    : `${report.overall_score}/100`}
              </span>
              <StatusChip tone={verdictTone}>
                {t(`review.verdict.${report.verdict}`)}
              </StatusChip>
              <span className="text-xs text-ink-muted">
                {t('review.summaryCounts', {
                  fixed: report.auto_fixed + report.editor_edits,
                  dismissed: report.auto_dismissed,
                  escalated: report.escalated,
                  open: report.open_issues,
                })}
              </span>
            </div>

            {/* Also without a whole read: an earlier apply all can still be undone. */}
            <WholeRead
              vid={vid}
              busy={busy}
              ranAt={report.ran_at}
              read={report.read}
              undoable={query.data?.undoable}
            />

            {report.redo_written > 0 && (
              <p className="text-xs text-ink-muted">{t('review.redoCount', { count: report.redo_written })}</p>
            )}

            {(report.chapters_unscored ?? 0) > 0 && (
              <p className="text-xs text-ink-muted">
                {t('review.unscoredNote', {
                  count: report.chapters_unscored,
                  total: report.chapters?.length ?? 0,
                })}
              </p>
            )}

            {report.terminology_score != null &&
              report.consistency_score != null &&
              report.style_score != null && (
                <div className="grid gap-3 sm:grid-cols-3">
                  <ScoreBar label={t('review.pillars.terminology')} value={report.terminology_score} />
                  <ScoreBar label={t('review.pillars.consistency')} value={report.consistency_score} />
                  <ScoreBar label={t('review.pillars.style')} value={report.style_score} />
                </div>
              )}

            {(report.consistency_findings?.length ?? 0) > 0 && (
              <div className="space-y-1.5 rounded-lg border border-line bg-paper p-3">
                <p className="text-xs font-semibold text-ink">{t('review.consistencyTitle')}</p>
                <ul className="space-y-1 text-xs text-ink-muted">
                  {(report.consistency_findings ?? []).map((f, i) => (
                    <li key={i}>
                      <span className="font-medium text-ink">[{f.code}]</span> {f.summary} —{' '}
                      {f.recommendation}
                    </li>
                  ))}
                </ul>
              </div>
            )}

            {(report.chapters?.length ?? 0) > 0 && (
              <details className="text-xs">
                <summary className="cursor-pointer font-medium text-ink-muted hover:text-ink">
                  {t('review.chaptersToggle', { count: report.chapters?.length ?? 0 })}
                </summary>
                <ul className="mt-2 space-y-2">
                  {(report.chapters ?? []).map((ch) => (
                    <li key={ch.chapter_id} className="rounded-lg border border-line bg-paper/50 p-2.5">
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <Link
                          to="/v/$vid/editor"
                          params={{ vid: String(vid) }}
                          search={{ chapter: ch.chapter_id }}
                          className="font-medium text-moss underline-offset-4 hover:underline"
                        >
                          {String(ch.ordinal).padStart(2, '0')} · {ch.title}
                        </Link>
                        <span className="font-mono tabular-nums text-ink-muted">
                          {ch.overall_score == null
                            ? t('review.notScored')
                            : `${ch.overall_score}/100 (T${ch.terminology_score} · C${ch.consistency_score} · S${ch.style_score})`}
                        </span>
                      </div>
                      {ch.note && <p className="mt-1 text-ink-muted">{ch.note}</p>}
                    </li>
                  ))}
                </ul>
              </details>
            )}

            {actions.length > 0 && (
              <details className="text-xs">
                <summary className="cursor-pointer font-medium text-ink-muted hover:text-ink">
                  {t('review.actionsToggle', { count: actions.length })}
                </summary>
                <ul className="mt-2 max-h-60 space-y-1.5 overflow-auto pr-1">
                  {actions.map((a, idx) => (
                    <li
                      key={`${a.segment_id}-${idx}`}
                      className="flex flex-wrap items-center gap-2 border-b border-line py-1.5"
                    >
                      <StatusChip
                        tone={
                          a.kind === 'fix' ? 'done' : a.kind === 'dismiss' ? 'idle' : 'running'
                        }
                      >
                        {t(`review.actionKind.${a.kind}`)}
                      </StatusChip>
                      <span className="min-w-0 flex-1 text-ink-muted">{a.reason}</span>
                      <Link
                        to="/v/$vid/editor"
                        params={{ vid: String(vid) }}
                        search={{ segment: a.segment_id }}
                        className="shrink-0 font-medium text-moss underline-offset-4 hover:underline"
                      >
                        #{a.segment_id}
                      </Link>
                    </li>
                  ))}
                </ul>
              </details>
            )}
          </div>
        )}
      </div>
    </Panel>
  )
}

const KINDS: FindingKind[] = ['meaning', 'address', 'term', 'style']

/** How many lines "apply all" would write: the server's rule (`apply_suggestions`). A line is left
 * to the reader when its findings, of any kind, do not all suggest the same text. */
function linesToApply(findings: ReadFinding[], kinds: FindingKind[]): number {
  const lines = new Map<number, ReadFinding[]>()
  for (const f of findings) lines.set(f.segment_id, [...(lines.get(f.segment_id) ?? []), f])
  return [...lines.values()].filter(
    (on) =>
      on.some((f) => f.suggestion && kinds.includes(f.kind)) && new Set(on.map((f) => f.suggestion)).size === 1,
  ).length
}

/** What the last action did, said above the list: the rows it was about are gone. */
type Notice =
  | { done: 'one' | 'dismissed' | 'restored'; finding: ReadFinding }
  | { done: 'all'; applied: number; left: number; refused: number }
  | { done: 'undone'; restored: number; kept: number }

interface WholeReadProps {
  vid: number
  busy: boolean
  ranAt: string
  read?: ReadResult | null // none when a later review read only a sample
  undoable?: { batch_id: string; lines: number } | null
}

function WholeRead({ vid, busy, ranAt, read, undoable }: WholeReadProps) {
  const { t } = useTranslation()
  const qc = useQueryClient()
  const confirm = useConfirm()
  const [notice, setNotice] = useState<Notice | null>(null)
  const [filter, setFilter] = useState<FindingKind | 'all'>('all')
  // Once open it stays open: an undo that brings a major error back must not fold the list away.
  const [minorOpen, setMinorOpen] = useState(false)
  const { lines_read = 0, lines_total = 0, closed = 0, dismissed = 0, findings = [] } = read ?? {}
  const counts = KINDS.map((kind) => ({ kind, count: findings.filter((f) => f.kind === kind).length })).filter(
    (c) => c.count > 0,
  )
  // A kind whose last finding went away would leave an empty list behind an unseen filter.
  const active = counts.some((c) => c.kind === filter) ? filter : 'all'
  const shown = findings.filter((f) => active === 'all' || f.kind === active)
  const major = shown.filter((f) => f.severity === 'major')
  const minor = shown.filter((f) => f.severity === 'minor')
  const writable = linesToApply(findings, active === 'all' ? KINDS : [active])

  const refresh = () => qc.invalidateQueries({ queryKey: ['volume', vid] })
  const applyAll = useMutation({
    mutationFn: (seen: { kinds: FindingKind[]; ranAt: string }) => applyAllSuggestions(vid, seen.kinds, seen.ranAt),
    onSuccess: (r) => setNotice({ done: 'all', applied: r.applied, left: r.left_to_choose, refused: r.refused }),
    onSettled: refresh, // a refused apply means the list on screen is old
  })
  const undo = useMutation({
    mutationFn: (batch: string) => undoApplyAll(vid, batch),
    onSuccess: (r) => setNotice({ done: 'undone', restored: r.restored, kept: r.kept }),
    onSettled: refresh,
  })
  const restore = useMutation({
    mutationFn: (finding: ReadFinding) => dismissFinding(vid, finding, false),
    onSuccess: (_, finding) => setNotice({ done: 'restored', finding }),
    onSettled: refresh,
  })
  const pending = applyAll.isPending || undo.isPending || restore.isPending
  const reset = () => {
    applyAll.reset()
    undo.reset()
    restore.reset()
  }

  const askAndApply = async () => {
    reset()
    // What the question is about: the list may be refetched while it is open.
    const seen = { kinds: active === 'all' ? KINDS : [active], ranAt }
    if (await confirm(t('review.applyAllAsk', { count: writable }))) applyAll.mutate(seen)
  }

  return (
    <div className="space-y-2">
      {read && (
        <p className="text-xs text-ink-muted">
          {t('review.readCoverage', {
            read: lines_read,
            lines: lines_total,
            percent: lines_total ? Math.floor((100 * lines_read) / lines_total) : 100,
          })}{' '}
          {lines_read < lines_total && `${t('review.readPartial')} `}
          {closed > 0 && t('review.readClosed', { count: closed })}{' '}
          {dismissed > 0 && t('review.readDismissed', { count: dismissed })}
        </p>
      )}
      {read && findings.length === 0 && closed === 0 && dismissed === 0 && lines_read > 0 && (
        <p>{t('review.readClean')}</p>
      )}
      {findings.length > 0 && <p className="text-xs text-ink-muted">{t('review.readNote')}</p>}
      <div className="flex flex-wrap items-center gap-2">
        {counts.length > 1 &&
          [{ kind: 'all' as const, count: findings.length }, ...counts].map((c) => (
            <Button
              key={c.kind}
              size="sm"
              variant={active === c.kind ? 'primary' : 'ghost'}
              aria-pressed={active === c.kind}
              onClick={() => setFilter(c.kind)}
            >
              {c.kind === 'all' ? t('review.filterAll') : t(`review.kind.${c.kind}`)} ({c.count})
            </Button>
          ))}
        {writable > 0 && (
          <Button size="sm" disabled={busy || pending} pending={applyAll.isPending} onClick={askAndApply}>
            {t('review.applyAll', { count: writable })}
          </Button>
        )}
        {undoable && (
          <Button
            size="sm"
            variant="ghost"
            disabled={busy || pending}
            pending={undo.isPending}
            onClick={() => {
              reset()
              undo.mutate(undoable.batch_id)
            }}
          >
            {t('review.undoAll', { count: undoable.lines })}
          </Button>
        )}
      </div>
      <p role="status" className="text-xs text-moss">
        {(notice?.done === 'one' || notice?.done === 'dismissed' || notice?.done === 'restored') && (
          <>
            {t(`review.notice.${notice.done}`)} <LineLink vid={vid} finding={notice.finding} />{' '}
            {notice.done === 'dismissed' && (
              <Button size="sm" variant="ghost" disabled={pending} onClick={() => restore.mutate(notice.finding)}>
                {t('review.restore')}
              </Button>
            )}
          </>
        )}
        {notice?.done === 'all' &&
          [
            t('review.appliedAll', { count: notice.applied }),
            notice.left > 0 && t('review.leftToChoose', { count: notice.left }),
            notice.refused > 0 && t('review.refused', { count: notice.refused }),
          ]
            .filter(Boolean)
            .join(' ')}
        {notice?.done === 'undone' &&
          [
            t('review.undone', { count: notice.restored }),
            notice.kept > 0 && t('review.undoKept', { count: notice.kept }),
          ]
            .filter(Boolean)
            .join(' ')}
      </p>
      {[applyAll, undo, restore].map(
        (m, i) => m.isError && <ErrorBox key={i} error={m.error} />,
      )}
      <Findings vid={vid} findings={major} onDone={setNotice} />
      {minor.length > 0 && (
        <details open={minorOpen || major.length === 0} onToggle={(e) => setMinorOpen(e.currentTarget.open)}>
          <summary className="cursor-pointer text-xs font-medium text-ink-muted hover:text-ink">
            {t('review.readMinorToggle', { count: minor.length })}
          </summary>
          <Findings vid={vid} findings={minor} onDone={setNotice} />
        </details>
      )}
    </div>
  )
}

type Done = (notice: Notice) => void

function Findings({ vid, findings, onDone }: { vid: number; findings: ReadFinding[]; onDone: Done }) {
  if (findings.length === 0) return null
  return (
    <ul className="mt-2 space-y-2">
      {findings.map((f) => (
        <Finding key={`${f.segment_id}-${f.kind}`} vid={vid} f={f} onDone={onDone} />
      ))}
    </ul>
  )
}

function Finding({ vid, f, onDone }: { vid: number; f: ReadFinding; onDone: Done }) {
  const { t } = useTranslation()
  const qc = useQueryClient()
  const refresh = () => qc.invalidateQueries({ queryKey: ['volume', vid] })
  const apply = useMutation({
    mutationFn: () => applySuggestion(vid, f),
    onSuccess: () => {
      onDone({ done: 'one', finding: f })
      return refresh()
    },
    onError: refresh, // refused: the line or the review is another by now
  })
  const dismiss = useMutation({
    mutationFn: () => dismissFinding(vid, f),
    onSuccess: () => {
      onDone({ done: 'dismissed', finding: f })
      return refresh()
    },
  })
  const current = stripTags(f.current ?? '')
  const suggestion = stripTags(f.suggestion ?? '')
  const [was, now] = current && suggestion ? wordDiff(current, suggestion) : [null, null]
  const place = { chapter: f.chapter, line: f.ordinal }
  const pending = apply.isPending || dismiss.isPending
  return (
    <li className="space-y-1 rounded-lg border border-line bg-paper/50 p-2.5">
      <div className="flex flex-wrap items-center gap-2 text-xs">
        <StatusChip tone={f.severity === 'major' ? 'error' : 'running'}>{t(`review.kind.${f.kind}`)}</StatusChip>
        <LineLink vid={vid} finding={f} />
      </div>
      <p>
        “{f.quote}” <span className="text-ink-muted">{f.reason}</span>
      </p>
      <div className="flex flex-wrap items-end justify-between gap-2">
        <div className="min-w-0 flex-1 basis-64 space-y-1 text-xs text-ink-muted">
          {f.source && (
            <p>
              {t('review.readSource')} {f.source}
            </p>
          )}
          {current && (
            <p>
              {t('review.readCurrent')} {was ? <Marked pieces={was} tone="bg-rust-soft" /> : current}
            </p>
          )}
          {suggestion && (
            <p>
              {t('review.readSuggestion')}{' '}
              <span className="text-ink">{now ? <Marked pieces={now} tone="bg-amber-soft" /> : suggestion}</span>
            </p>
          )}
        </div>
        <div className="flex gap-2">
          <Button
            size="sm"
            variant="ghost"
            aria-label={t('review.dismissLabel', place)}
            pending={dismiss.isPending}
            disabled={pending}
            onClick={() => dismiss.mutate()}
          >
            {t('review.dismiss')}
          </Button>
          {f.suggestion && (
            <Button
              size="sm"
              variant="ghost"
              aria-label={t('review.readApplyLabel', place)}
              pending={apply.isPending}
              disabled={pending}
              onClick={() => apply.mutate()}
            >
              {t('review.readApply')}
            </Button>
          )}
        </div>
      </div>
      {apply.isError && <ErrorBox error={apply.error} />}
      {dismiss.isError && <ErrorBox error={dismiss.error} />}
    </li>
  )
}

function Marked({ pieces, tone }: { pieces: Piece[]; tone: string }) {
  return pieces.map((p, i) =>
    p.changed ? (
      <mark key={i} className={`rounded-sm text-ink ${tone}`}>
        {p.text}
      </mark>
    ) : (
      <Fragment key={i}>{p.text}</Fragment>
    ),
  )
}

function LineLink({ vid, finding: f }: { vid: number; finding: ReadFinding }) {
  const { t } = useTranslation()
  return (
    <Link
      to="/v/$vid/editor"
      params={{ vid: String(vid) }}
      search={{ segment: f.segment_id }}
      className="font-medium text-moss underline-offset-4 hover:underline"
    >
      {t('review.readLine', { chapter: f.chapter, line: f.ordinal })}
    </Link>
  )
}

function ScoreBar({ label, value }: { label: string; value: number }) {
  const tone = value >= 82 ? 'done' : 'running'
  return (
    <div className="space-y-1">
      <div className="flex justify-between text-xs">
        <span className="text-ink-muted">{label}</span>
        <span className="font-medium tabular-nums">{value}</span>
      </div>
      <Progress value={value} tone={tone} label={label} />
    </div>
  )
}
