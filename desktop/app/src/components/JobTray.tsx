// The one job tray, as cards at the foot of the sidebar:
// each running job with its book, %, time left and a real "Stop"; model and cost on hover or
// focus. Hidden when nothing runs. Below 900px the cards become a bar fixed at the bottom.
import { useQuery } from '@tanstack/react-query'
import { Link } from '@tanstack/react-router'
import { useTranslation } from 'react-i18next'
import { api, unwrap } from '../api/client'
import { duration, remaining, usd } from '../lib/text/format'
import { ACTIVE, useJobs, useStopJob } from '../lib/jobs/jobs'
import { BookCover } from './BookCover'
import { Button, ErrorBox, Progress } from './ui'

const SHOWN = 3

function StopButton({ jobId }: { jobId: number }) {
  const { t } = useTranslation()
  const { stop, stopping } = useStopJob(jobId)
  return (
    <Button variant="quiet" size="sm" className="-mr-2" onClick={stop} disabled={stopping}>
      {stopping ? t('jobs.stopping') : t('jobs.stop')}
    </Button>
  )
}

/** E.g. the job belongs to another window: a Stop that does nothing must say so. */
function StopError({ jobId }: { jobId: number }) {
  const { error } = useStopJob(jobId)
  if (!error) return null
  return (
    <div className="mb-2 max-[899px]:mx-4">
      <ErrorBox error={error} />
    </div>
  )
}

export function JobTray({ folded = false }: { folded?: boolean }) {
  const { t, i18n } = useTranslation()
  const { jobs, routes } = useJobs()
  const active = Object.values(jobs).filter((e) => ACTIVE.has(e.job.status))
  // Same query as the shelf, so the tray names the book without a request of its own.
  const volumes = useQuery({
    queryKey: ['volumes'],
    queryFn: async () => unwrap(await (await api()).GET('/api/v1/volumes')),
    enabled: active.length > 0,
  })
  const byId = new Map((volumes.data ?? []).map((v) => [v.id, v]))

  return (
    <div
      className="max-[899px]:fixed max-[899px]:inset-x-0 max-[899px]:bottom-0 max-[899px]:z-20 max-[899px]:empty:hidden min-[900px]:mt-auto"
    >
      {/* Read out when a job starts or ends, never on each % (the bars carry the progress). */}
      <p aria-live="polite" className="sr-only">
        {active.map(({ job }) => `${t(`volume.actions.${job.kind}`, { defaultValue: job.kind })} · ${byId.get(job.volume_id)?.title ?? `#${job.volume_id}`}`).join('; ')}
      </p>
      {/* Folded sidebar: one tile per job (its % and bar), a link to its volume. */}
      {folded && active.length > 0 && (
        <ul className="flex flex-col items-center gap-2 max-[899px]:hidden">
          {active.map(({ job }) => {
            const pct = Math.round(job.progress * 100)
            const name = `${t(`volume.actions.${job.kind}`, { defaultValue: job.kind })} · ${byId.get(job.volume_id)?.title ?? `#${job.volume_id}`} · ${pct}%`
            return (
              <li key={job.id} className="animate-rise">
                <Link
                  to="/v/$vid"
                  params={{ vid: String(job.volume_id) }}
                  title={name}
                  aria-label={name}
                  className="flex w-11 flex-col items-center gap-1 rounded-lg bg-paper-sunk px-1.5 py-2 text-[11px] font-semibold text-amber tabular-nums hover:bg-line"
                >
                  {pct}%
                  <Progress value={pct} tone="running" className="w-full" label={name} />
                </Link>
              </li>
            )
          })}
        </ul>
      )}
      {active.map(({ job }) => (
        <StopError key={job.id} jobId={job.id} />
      ))}
      {active.length > 0 && (
        <ul
          className={`flex flex-col gap-2 ${folded ? 'min-[900px]:hidden' : ''} max-[899px]:h-14 max-[899px]:justify-center max-[899px]:border-t max-[899px]:border-line max-[899px]:bg-paper max-[899px]:px-4`}
        >
          {active.slice(0, SHOWN).map(({ job, volume_cost_usd }) => {
            const vol = byId.get(job.volume_id)
            const pct = Math.round(job.progress * 100)
            const left = remaining(job.started_at, job.progress)
            const model = routes[job.volume_id]?.model
            const details = t('jobs.details', { model: model ?? '—', usd: usd(volume_cost_usd, i18n.language) })
            return (
              <li
                key={job.id}
                title={details}
                className="group animate-rise rounded-[10px] bg-paper-sunk p-3.5 max-[899px]:flex max-[899px]:items-center max-[899px]:gap-3 max-[899px]:bg-transparent max-[899px]:p-0 max-[899px]:[&:not(:first-child)]:hidden"
              >
                <div className="flex items-start gap-2.5 max-[899px]:min-w-0 max-[899px]:flex-1">
                  {vol && (
                    <BookCover
                      volumeId={vol.id}
                      bookHash={vol.source_sha256}
                      seriesName={vol.series_name}
                      ordinal={vol.ordinal}
                      hasCover={vol.has_cover}
                      size="thumb"
                      className="max-[899px]:hidden"
                    />
                  )}
                  <div className="min-w-0 flex-1">
                    <p className="text-xs text-amber">
                      {t(`volume.actions.${job.kind}`, { defaultValue: job.kind })}
                    </p>
                    <p className="truncate text-[13px] font-semibold">{vol?.title ?? `#${job.volume_id}`}</p>
                  </div>
                </div>
                <Progress value={pct} tone="running" className="my-2 max-[899px]:my-0 max-[899px]:w-24" label={details} />
                <div className="flex items-center justify-between gap-2 text-xs text-ink-muted">
                  <span className="min-w-0 truncate tabular-nums">
                    {left === null ? `${pct}%` : t('jobs.eta', { pct, eta: duration(left, t) })}
                  </span>
                  <StopButton jobId={job.id} />
                </div>
                {/* Model and cost: shown on hover/focus of the card, always read by screen readers. */}
                <p aria-hidden className="mt-1 hidden text-xs text-ink-muted group-focus-within:block group-hover:block max-[899px]:!hidden">
                  {details}
                </p>
                <p className="sr-only">{details}</p>
              </li>
            )
          })}
          {active.length > SHOWN && (
            <li className="px-1 text-xs text-ink-muted max-[899px]:hidden">
              {t('jobs.more', { count: active.length - SHOWN })}
            </li>
          )}
        </ul>
      )}
    </div>
  )
}
