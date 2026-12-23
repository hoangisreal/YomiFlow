// The shared run monitor: the volume page's running panel and the Monitor screen show the same
// phase rail, live counters, money/tokens, current model and the persisted progress log. The
// log is polled only while the job runs; the final outcome is shown via jobMessage, not as raw
// core text. Only the activity line is a live region — the clock and progress bar tick silently.
import { useQuery } from '@tanstack/react-query'
import { Link } from '@tanstack/react-router'
import { useEffect, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { api, unwrap } from '../api/client'
import { ACTIVE, useJobs, useStopJob, type JobEvent } from '../lib/jobs/jobs'
import { useJobLog } from '../lib/jobs/jobLog'
import { activity, modelInUse } from '../lib/jobs/monitor'
import { jobMessage } from '../lib/jobs/outcome'
import { progressText } from '../lib/jobs/progress'
import { planMode, usePlan } from '../lib/jobs/volume'
import { duration, percent, remaining, usd } from '../lib/text/format'
import { Stepper } from '../pages/volume/Stepper'
import { Button, ErrorBox, Loading, Panel, Progress, StatusChip } from './ui'

const COST_STEP_KEYS: Record<string, string> = {
  review: 'monitor.review',
  learn: 'monitor.learn',
  redo: 'monitor.redo',
  compare: 'monitor.compare',
}

function compact(n: number, locale: string): string {
  return new Intl.NumberFormat(locale, { notation: 'compact', maximumFractionDigits: 1 }).format(n)
}

function clock(at: string, locale: string): string {
  const d = new Date(at)
  if (Number.isNaN(d.getTime())) return '—'
  return d.toLocaleTimeString(locale, { hour: '2-digit', minute: '2-digit', second: '2-digit' })
}

export function RunMonitor({ job, linkToMonitor = false }: { job: JobEvent; linkToMonitor?: boolean }) {
  const { t, i18n } = useTranslation()
  const { routes } = useJobs()
  const active = ACTIVE.has(job.job.status)
  const vid = job.job.volume_id
  const summary = useQuery({
    queryKey: ['volume', vid, 'summary'],
    queryFn: async () =>
      unwrap(await (await api()).GET('/api/v1/volumes/{vid}', { params: { path: { vid } } })),
  })
  const plan = usePlan(vid, planMode(job.job.kind, 'pipeline'))
  const log = useJobLog(job.job.id, active)
  const stepCosts = useQuery({
    queryKey: ['volume', vid, 'step-costs'],
    queryFn: async () =>
      unwrap(
        await (await api()).GET('/api/v1/volumes/{vid}/step-costs', { params: { path: { vid } } }),
      ),
    refetchInterval: active ? 5000 : false,
  })
  const { stop, stopping, error: stopError } = useStopJob(job.job.id)
  const [now, setNow] = useState(() => Date.now())
  useEffect(() => {
    if (!active) return
    const timer = window.setInterval(() => setNow(Date.now()), 1000)
    return () => window.clearInterval(timer)
  }, [active])

  const s = summary.data
  const p = plan.data
  const cost = job.volume_cost ?? s?.cost
  const spent = job.volume_cost_usd ?? cost?.cost_usd ?? 0
  const cap = p?.cap_usd ?? null
  const unpriced = Boolean(p && p.unpriced.length > 0 && spent === 0)
  const kind = t(`volume.actions.${job.job.kind}`, { defaultValue: job.job.kind })
  const state = job.job.status
  const status = t(`jobs.status.${state}`, { defaultValue: state })
  const tone = state === 'failed' ? 'error' : ACTIVE.has(state) ? 'running' : state === 'done' ? 'done' : 'idle'
  const current = activity(job.job)
  const route = routes[vid]
  const routeAt = route ? Date.parse(route.at) : Number.NaN
  const routeInJob =
    route !== undefined &&
    route.model !== '' &&
    Number.isFinite(routeAt) &&
    routeAt >= Date.parse(job.job.started_at) &&
    routeAt <=
      (job.job.finished_at ? Date.parse(job.job.finished_at) : Number.POSITIVE_INFINITY)
  const switched = routeInJob
  // A finished run's "now" would be its outcome line read as a stage (and a plan's models can
  // have changed since); only a live run has a current model.
  const model = active ? modelInUse(job.job, p, routeInJob ? route : undefined) : null
  const started = Date.parse(job.job.started_at)
  const ended = job.job.finished_at ? Date.parse(job.job.finished_at) : now
  const elapsed = Number.isFinite(started) ? Math.max(0, (ended - started) / 1000) : 0
  const eta = active ? remaining(job.job.started_at, job.job.progress, now) : null
  const initial = p ? `${duration(p.low_minutes * 60, t)}–${duration(p.high_minutes * 60, t)}` : null
  const newest = log.entries.at(-1)
  const sinceUpdate = active && newest ? (now - Date.parse(newest.at)) / 1000 : null
  const activityText = active ? progressText(job.job.message, t) : jobMessage(job.job, t)
  const lastMessageId = newest?.id
  const costRows = stepCosts.data?.filter((row) => row.cost_usd > 0) ?? []
  const models = p?.stage_models ?? {}

  const costName = (key: string) =>
    t(COST_STEP_KEYS[key] ?? `flow.steps.${key}`, { defaultValue: key })

  return (
    <Panel
      title={
        <span className="flex flex-wrap items-center gap-2">
          <span>{active ? t('flow.running', { kind }) : kind}</span>
          <StatusChip tone={tone} plain>
            {status}
          </StatusChip>
        </span>
      }
      actions={
        active ? (
          <Button
            variant="ghost"
            size="sm"
            onClick={stop}
            disabled={stopping}
            pending={stopping}
          >
            {stopping ? t('jobs.stopping') : t('flow.pause')}
          </Button>
        ) : undefined
      }
    >
      <div className="space-y-4 text-sm">
        {s && active && <Stepper s={s} job={job} plan={p} />}

        <div className="space-y-2">
          <div className="flex flex-wrap items-baseline justify-between gap-x-4 gap-y-1">
            <p className="text-2xl font-semibold tabular-nums">{Math.round(job.job.progress * 100)}%</p>
            <p className="text-xs text-ink-muted">
              {t('monitor.elapsed', { time: duration(elapsed, t) })}
              {active && eta !== null && ` · ${t('monitor.eta', { time: duration(eta, t) })}`}
            </p>
          </div>
          <Progress
            value={Math.round(job.job.progress * 100)}
            tone={active ? 'running' : 'done'}
            thick
            label={`${kind}: ${status}`}
          />
          {active && eta === null && initial && (
            <p className="text-xs text-ink-muted">
              {t('monitor.initialEstimate', { range: initial })}
            </p>
          )}
          <p
            aria-live="polite"
            className={`min-h-5 text-sm ${current.retrying ? 'text-amber' : 'text-ink'}`}
          >
            {stopping ? t('flow.stoppingHint') : activityText}
          </p>
          {newest && (
            <p className="text-xs text-ink-muted">
              {t('monitor.lastUpdate', { time: clock(newest.at, i18n.language) })}
            </p>
          )}
          {active && sinceUpdate !== null && sinceUpdate >= 30 && (
            <p className="text-xs text-amber">
              {t('monitor.noUpdate', { time: duration(sinceUpdate, t) })}
            </p>
          )}
        </div>

        <div className="grid gap-3 sm:grid-cols-2">
          <div className="rounded-xl bg-paper-sunk px-3 py-2">
            <p className="font-medium tabular-nums">
              {unpriced
                ? t('flow.spentByProvider')
                : t('flow.spent', { usd: usd(spent, i18n.language) })}
            </p>
            {p && !unpriced && cap !== null && (
              <>
                <p className="text-xs text-ink-muted tabular-nums">
                  {t('flow.capShort', { cap: usd(cap, i18n.language) })} ·{' '}
                  {t('monitor.remaining', { usd: usd(Math.max(cap - spent, 0), i18n.language) })}
                </p>
                <Progress value={percent(spent, cap)} tone={active ? 'running' : 'done'} className="mt-2" />
              </>
            )}
            {p && !unpriced && cap === null && (
              <p className="text-xs text-ink-muted">{t('flow.noCapNote')}</p>
            )}
          </div>
          <div className="rounded-xl bg-paper-sunk px-3 py-2">
            {cost ? (
              <>
                <p className="tabular-nums">{t('monitor.calls', { n: compact(cost.calls, i18n.language) })}</p>
                <p className="text-xs text-ink-muted tabular-nums">
                  {t('monitor.tokens', {
                    input: compact(cost.input_tokens, i18n.language),
                    output: compact(cost.output_tokens, i18n.language),
                  })}
                </p>
                {cost.cache_hit_tokens > 0 && (
                  <p className="text-xs text-ink-muted tabular-nums">
                    {t('monitor.cached', { n: compact(cost.cache_hit_tokens, i18n.language) })}
                  </p>
                )}
              </>
            ) : (
              <Loading />
            )}
          </div>
        </div>

        <div className="space-y-2">
          {s && s.segments > 0 && (
            <p className="text-xs text-ink-muted tabular-nums">
              {t('volume.progress', { done: s.translated, total: s.segments })}
            </p>
          )}
          {active && model && (
            <p className="text-xs text-ink-muted">
              {t('monitor.modelNow', { model })}
            </p>
          )}
          {switched && route && (
            <p className="text-xs text-amber">
              {t('monitor.routeChanged', { model: route.model })}
            </p>
          )}
          {active && job.job.kind !== 'compare' && Object.keys(models).length > 0 && (
            <details className="text-xs text-ink-muted">
              <summary className="cursor-pointer select-none">{t('monitor.models')}</summary>
              <dl className="mt-2 space-y-1">
                {models.translate && (
                  <div>
                    <dt className="inline">{t('flow.steps.translate')}: </dt>
                    <dd className="inline font-mono">{models.translate}</dd>
                  </div>
                )}
                {(models.prescan_map || models.prescan_reduce) && (
                  <div>
                    <dt className="inline">
                      {t('monitor.prescanModels', {
                        map: models.prescan_map ?? '—',
                        reduce: models.prescan_reduce ?? '—',
                      })}
                    </dt>
                  </div>
                )}
                {models.review && (
                  <div>
                    <dt className="inline">{t('monitor.reviewModel', { model: models.review })}</dt>
                  </div>
                )}
                {models.refine && (
                  <div>
                    <dt className="inline">{t('monitor.refineModel', { model: models.refine })}</dt>
                  </div>
                )}
              </dl>
            </details>
          )}
          {stepCosts.data !== undefined && (
            <details className="text-xs text-ink-muted">
              <summary className="cursor-pointer select-none">{t('monitor.costByStep')}</summary>
              {costRows.length === 0 ? (
                <p className="mt-2">{t('monitor.noCosts')}</p>
              ) : (
                <ul className="mt-2 space-y-1">
                  {costRows.map((row) => (
                    <li key={row.step} className="flex justify-between gap-4 tabular-nums">
                      <span>{costName(row.step)}</span>
                      <span>{usd(row.cost_usd, i18n.language)}</span>
                    </li>
                  ))}
                </ul>
              )}
            </details>
          )}
        </div>

        <div className="border-t border-line pt-3">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h3 className="text-xs font-semibold tracking-wide text-ink-muted uppercase">
              {t('monitor.log')}
            </h3>
            {linkToMonitor && (
              <Link
                to="/monitor"
                className="text-xs text-moss underline-offset-2 hover:underline"
              >
                {t('monitor.title')} →
              </Link>
            )}
          </div>
          {log.isLoading ? (
            <Loading />
          ) : log.entries.length === 0 ? (
            <p className="mt-2 text-xs text-ink-muted">{t('monitor.noLog')}</p>
          ) : (
            <>
              <p className="mt-1 text-[11px] text-ink-muted">{t('monitor.newestFirst')}</p>
              <ol
                aria-label={t('monitor.log')}
                className="mt-2 max-h-64 space-y-1 overflow-y-auto pr-1 text-xs"
              >
                {[...log.entries].reverse().map((entry) => (
                  <li key={entry.id} className="flex gap-2">
                    <time dateTime={entry.at} className="shrink-0 text-ink-muted tabular-nums">
                      {clock(entry.at, i18n.language)}
                    </time>
                    <span className="min-w-0">
                      {!active && entry.id === lastMessageId && entry.message === job.job.message
                        ? activityText
                        : progressText(entry.message, t)}
                    </span>
                  </li>
                ))}
              </ol>
            </>
          )}
          {log.error && <ErrorBox error={log.error} />}
          {log.hasMore && (
            <Button
              variant="ghost"
              size="sm"
              className="mt-2"
              onClick={() => void log.loadOlder()}
              disabled={log.loadingOlder}
              pending={log.loadingOlder}
            >
              {t('monitor.loadOlder')}
            </Button>
          )}
        </div>

        {active && (
          <p className="max-w-prose text-xs text-ink-muted">{t('flow.background')}</p>
        )}
        {stopError && <ErrorBox error={stopError} />}
      </div>
    </Panel>
  )
}
