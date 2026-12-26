// Autonomous AI Review Report Card (MAS-LitEval 3-pillar score, ADR-0023).
import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Link } from '@tanstack/react-router'
import { useTranslation } from 'react-i18next'
import { applySuggestion, getReviewReport, getReviewSettings, type ReadFinding, type ReadResult } from '../lib/ui/features'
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

            {report.read && <WholeRead vid={vid} read={report.read} />}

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

function WholeRead({ vid, read }: { vid: number; read: ReadResult }) {
  const { t } = useTranslation()
  const [applied, setApplied] = useState<ReadFinding | null>(null) // the last one: its row is gone
  const { lines_read = 0, lines_total = 0, closed = 0, findings = [] } = read
  const major = findings.filter((f) => f.severity === 'major')
  const minor = findings.filter((f) => f.severity === 'minor')
  return (
    <div className="space-y-2">
      <p className="text-xs text-ink-muted">
        {t('review.readCoverage', {
          read: lines_read,
          lines: lines_total,
          percent: lines_total ? Math.floor((100 * lines_read) / lines_total) : 100,
        })}{' '}
        {lines_read < lines_total && `${t('review.readPartial')} `}
        {closed > 0 && t('review.readClosed', { count: closed })}
      </p>
      {findings.length === 0 && closed === 0 && lines_read > 0 && <p>{t('review.readClean')}</p>}
      {findings.length > 0 && <p className="text-xs text-ink-muted">{t('review.readNote')}</p>}
      <p role="status" className="text-xs text-moss">
        {applied && (
          <>
            {t('review.readApplied')} <LineLink vid={vid} finding={applied} />
          </>
        )}
      </p>
      <Findings vid={vid} findings={major} onApplied={setApplied} />
      {minor.length > 0 && (
        <details open={major.length === 0}>
          <summary className="cursor-pointer text-xs font-medium text-ink-muted hover:text-ink">
            {t('review.readMinorToggle', { count: minor.length })}
          </summary>
          <Findings vid={vid} findings={minor} onApplied={setApplied} />
        </details>
      )}
    </div>
  )
}

type Applied = (finding: ReadFinding) => void

function Findings({ vid, findings, onApplied }: { vid: number; findings: ReadFinding[]; onApplied: Applied }) {
  if (findings.length === 0) return null
  return (
    <ul className="mt-2 max-h-96 space-y-2 overflow-auto pr-1">
      {findings.map((f) => (
        <Finding key={`${f.segment_id}-${f.kind}`} vid={vid} f={f} onApplied={onApplied} />
      ))}
    </ul>
  )
}

function Finding({ vid, f, onApplied }: { vid: number; f: ReadFinding; onApplied: Applied }) {
  const { t } = useTranslation()
  const qc = useQueryClient()
  const apply = useMutation({
    mutationFn: () => applySuggestion(vid, f),
    onSuccess: () => {
      onApplied(f)
      return qc.invalidateQueries({ queryKey: ['volume', vid] })
    },
  })
  return (
    <li className="space-y-1 rounded-lg border border-line bg-paper/50 p-2.5">
      <div className="flex flex-wrap items-center gap-2 text-xs">
        <StatusChip tone={f.severity === 'major' ? 'error' : 'running'}>{t(`review.kind.${f.kind}`)}</StatusChip>
        <LineLink vid={vid} finding={f} />
      </div>
      <p>
        “{f.quote}” <span className="text-ink-muted">{f.reason}</span>
      </p>
      {f.suggestion && (
        <div className="flex flex-wrap items-end justify-between gap-2">
          <div className="min-w-0 flex-1 basis-64 space-y-1 text-xs text-ink-muted">
            {f.current && (
              <p>
                {t('review.readCurrent')} {stripTags(f.current)}
              </p>
            )}
            <p>
              {t('review.readSuggestion')} <span className="text-ink">{stripTags(f.suggestion)}</span>
            </p>
          </div>
          <Button
            size="sm"
            variant="ghost"
            aria-label={t('review.readApplyLabel', { chapter: f.chapter, line: f.ordinal })}
            pending={apply.isPending}
            disabled={apply.isPending}
            onClick={() => apply.mutate()}
          >
            {t('review.readApply')}
          </Button>
        </div>
      )}
      {apply.isError && <ErrorBox error={apply.error} />}
    </li>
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
