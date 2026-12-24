// What the run monitor shows on demand: usage per step, every model call, the lines no model could
// translate with their refused tries, and the report to attach to a bug report. Each part asks the
// core only once it is opened.
import { useInfiniteQuery, useMutation, useQuery } from '@tanstack/react-query'
import { useState, type ReactNode } from 'react'
import { useTranslation } from 'react-i18next'
import { api, unwrap, unwrapVoid, type Schemas } from '../api/client'
import { duration, percent, usd } from '../lib/text/format'
import { stripTags } from '../lib/text/text'
import { Button, ErrorBox, Loading } from './ui'

const HEAD = 'px-2 py-1.5 text-right font-medium first:text-left'
const CELL = 'px-2 py-1.5 text-right first:text-left'
const STEPS: Record<string, string> = {
  review: 'monitor.review',
  learn: 'monitor.learn',
  redo: 'monitor.redo',
  compare: 'monitor.compare',
}

function useStepName() {
  const { t } = useTranslation()
  return (step: string) => t(STEPS[step] ?? `flow.steps.${step}`, { defaultValue: step })
}

function compact(n: number, locale: string): string {
  return new Intl.NumberFormat(locale, { notation: 'compact', maximumFractionDigits: 1 }).format(n)
}

/** The share of the tokens sent that the provider had cached, "—" when nothing was sent. */
function cached(row: { input_tokens: number; cache_hit_tokens: number }): string {
  return row.input_tokens > 0 ? `${percent(row.cache_hit_tokens, row.input_tokens)}%` : '—'
}

function Section({ title, children }: { title: string; children: ReactNode }) {
  const [open, setOpen] = useState(false)
  return (
    <details className="text-xs text-ink-muted" onToggle={(e) => setOpen(e.currentTarget.open)}>
      <summary className="cursor-pointer select-none">{title}</summary>
      {open && <div className="mt-2 space-y-2">{children}</div>}
    </details>
  )
}

export function StepUsage({ vid, active }: { vid: number; active: boolean }) {
  const { t } = useTranslation()
  return (
    <Section title={t('monitor.byStep')}>
      <StepTable vid={vid} active={active} />
    </Section>
  )
}

function StepTable({ vid, active }: { vid: number; active: boolean }) {
  const { t, i18n } = useTranslation()
  const stepName = useStepName()
  const steps = useQuery({
    queryKey: ['volume', vid, 'step-costs'],
    queryFn: async () =>
      unwrap(await (await api()).GET('/api/v1/volumes/{vid}/step-costs', { params: { path: { vid } } })),
    refetchInterval: active ? 5000 : false,
  })
  if (steps.isPending) return <Loading />
  if (steps.isError) return <ErrorBox error={steps.error} />
  if (steps.data.length === 0) return <p>{t('monitor.noCalls')}</p>
  return (
    <>
      <p>{t('monitor.byStepHint')}</p>
      <div className="overflow-x-auto">
        <table className="w-full tabular-nums">
          <thead>
            <tr className="border-b border-line">
              {(['step', 'calls', 'failed', 'input', 'cached', 'output', 'cost'] as const).map((c) => (
                <th key={c} scope="col" className={HEAD}>{t(`monitor.column.${c}`)}</th>
              ))}
            </tr>
          </thead>
          <tbody>
            {steps.data.map((row) => (
              <tr key={row.step} className="border-b border-line">
                <td className={CELL}>{stepName(row.step)}</td>
                <td className={CELL}>{row.calls}</td>
                <td className={`${CELL} ${row.failed ? 'text-rust' : ''}`}>{row.failed}</td>
                <td className={CELL}>{compact(row.input_tokens, i18n.language)}</td>
                <td className={CELL}>{cached(row)}</td>
                <td className={CELL}>{compact(row.output_tokens, i18n.language)}</td>
                <td className={CELL}>{usd(row.cost_usd, i18n.language)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </>
  )
}

export function JobCalls({ jobId, active }: { jobId: number; active: boolean }) {
  const { t } = useTranslation()
  return (
    <Section title={t('monitor.everyCall')}>
      <CallTable jobId={jobId} active={active} />
    </Section>
  )
}

function CallTable({ jobId, active }: { jobId: number; active: boolean }) {
  const { t, i18n } = useTranslation()
  const stepName = useStepName()
  const [failed, setFailed] = useState(false)
  const pages = useInfiniteQuery({
    queryKey: ['job-calls', jobId, failed],
    initialPageParam: undefined as number | undefined,
    queryFn: async ({ pageParam }) =>
      unwrap(
        await (await api()).GET('/api/v1/jobs/{job_id}/calls', {
          params: { path: { job_id: jobId }, query: { failed, before_id: pageParam } },
        }),
      ),
    getNextPageParam: (last) => (last.has_more ? last.calls.at(-1)?.id : undefined),
    refetchInterval: active ? 5000 : false,
  })
  if (pages.isPending) return <Loading />
  if (pages.isError) return <ErrorBox error={pages.error} />
  const calls = pages.data.pages.flatMap((p) => p.calls)
  const totals = pages.data.pages[0]?.totals
  return (
    <>
      <div className="flex flex-wrap items-center justify-between gap-2">
        {totals && (
          <p className="tabular-nums">
            {t('monitor.callTotals', { calls: totals.calls, failed: totals.failed, cached: cached(totals) })}
          </p>
        )}
        <label className="flex items-center gap-2">
          <input type="checkbox" checked={failed} onChange={(e) => setFailed(e.target.checked)} />
          {t('monitor.onlyFailed')}
        </label>
      </div>
      {calls.length === 0 ? (
        <p>{t(failed ? 'monitor.noFailedCalls' : 'monitor.noCalls')}</p>
      ) : (
        <div className="max-h-96 overflow-auto">
          <table className="w-full tabular-nums">
            <thead className="sticky top-0 bg-paper-raised">
              <tr className="border-b border-line">
                {(['at', 'step', 'model', 'input', 'cached', 'output', 'time', 'cost'] as const).map((c) => (
                  <th key={c} scope="col" className={HEAD}>{t(`monitor.column.${c}`)}</th>
                ))}
              </tr>
            </thead>
            <tbody>{calls.map((c) => <Call key={c.id} call={c} step={stepName(c.step)} locale={i18n.language} />)}</tbody>
          </table>
        </div>
      )}
      {pages.hasNextPage && (
        <Button
          variant="ghost"
          size="sm"
          onClick={() => void pages.fetchNextPage()}
          disabled={pages.isFetchingNextPage}
          pending={pages.isFetchingNextPage}
        >
          {t('monitor.loadOlder')}
        </Button>
      )}
    </>
  )
}

function Call({ call: c, step, locale }: { call: Schemas['JobCall']; step: string; locale: string }) {
  const { t } = useTranslation()
  const at = new Date(c.created_at)
  return (
    <>
      <tr className={c.error ? 'text-rust' : 'border-b border-line'}>
        <td className={`${CELL} whitespace-nowrap`}>{at.toLocaleTimeString(locale)}</td>
        <td className={`${CELL} whitespace-nowrap`} title={c.purpose}>
          {step}
          {c.chapter !== null && ` · ${t('monitor.chapter', { n: c.chapter })}`}
        </td>
        <td className={`${CELL} break-all`}>{`${c.provider}:${c.model}`}</td>
        <td className={CELL}>{compact(c.input_tokens, locale)}</td>
        <td className={CELL}>{cached(c)}</td>
        <td className={CELL}>
          {compact(c.output_tokens, locale)}
          {c.reasoning_tokens > 0 && ` (${t('monitor.thinking', { n: compact(c.reasoning_tokens, locale) })})`}
        </td>
        <td className={`${CELL} whitespace-nowrap`}>{duration(c.latency_ms / 1000, t)}</td>
        <td className={CELL}>{usd(c.cost_usd, locale)}</td>
      </tr>
      {c.error && (
        <tr className="border-b border-line">
          <td colSpan={8} className="px-2 pb-2 break-words text-rust">
            {c.error_detail || c.error}
            {c.attempts > 1 && ` · ${t('monitor.attempts', { n: c.attempts })}`}
          </td>
        </tr>
      )}
    </>
  )
}

export function FailedLines({ vid }: { vid: number }) {
  const { t } = useTranslation()
  return (
    <Section title={t('monitor.failedLines')}>
      <FailedList vid={vid} />
    </Section>
  )
}

function FailedList({ vid }: { vid: number }) {
  const { t, i18n } = useTranslation()
  const lines = useQuery({
    queryKey: ['volume', vid, 'failed-lines'],
    queryFn: async () =>
      unwrap(await (await api()).GET('/api/v1/volumes/{vid}/failed-lines', { params: { path: { vid } } })),
  })
  if (lines.isPending) return <Loading />
  if (lines.isError) return <ErrorBox error={lines.error} />
  if (lines.data.length === 0) return <p>{t('monitor.noFailedLines')}</p>
  return (
    <ul className="max-h-96 space-y-3 overflow-y-auto pr-1">
      {lines.data.map((line) => (
        <li key={line.segment_id} className="border-b border-line pb-3">
          <p>{line.chapter}</p>
          <p className="text-sm text-ink">{stripTags(line.source)}</p>
          {line.has_old_text && <p>{t('monitor.keepsOld')}</p>}
          <ul className="mt-1 space-y-0.5">
            {line.tries.map((x, i) => (
              <li key={i}>
                <time dateTime={x.created_at} className="tabular-nums">
                  {new Date(x.created_at).toLocaleString(i18n.language, { dateStyle: 'short', timeStyle: 'short' })}
                </time>
                {x.model && ` · ${x.model}`}: <span className="text-rust">{x.error}</span>
              </li>
            ))}
          </ul>
        </li>
      ))}
    </ul>
  )
}

/** The log folder, and a report of this run in Downloads to read and attach to an issue. */
export function ReportTools({ jobId }: { jobId: number }) {
  const { t } = useTranslation()
  const save = useMutation({
    mutationFn: async () =>
      unwrap(await (await api()).POST('/api/v1/jobs/{job_id}/report', { params: { path: { job_id: jobId } } })),
  })
  const folder = useMutation({
    mutationFn: async () => unwrapVoid(await (await api()).POST('/api/v1/open-logs-folder')),
  })
  return (
    <div className="space-y-1">
      <div className="flex flex-wrap gap-2">
        <Button variant="ghost" size="sm" onClick={() => save.mutate()} disabled={save.isPending} pending={save.isPending}>
          {t('monitor.saveReport')}
        </Button>
        <Button variant="ghost" size="sm" onClick={() => folder.mutate()} disabled={folder.isPending}>
          {t('monitor.openLogs')}
        </Button>
      </div>
      <p role="status" className="max-w-prose text-xs break-words text-ink-muted">
        {save.data ? t('monitor.reportSaved', { path: save.data.path }) : t('monitor.reportHint')}
      </p>
      {save.isError && <ErrorBox error={save.error} />}
      {folder.isError && <ErrorBox error={folder.error} />}
    </div>
  )
}
