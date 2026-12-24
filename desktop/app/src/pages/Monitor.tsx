// The Monitor screen: every running job (including a series queue, which moves volume by
// volume) with the shared RunMonitor, then the history of finished jobs from the database, whose
// logs and calls can be opened at any time.
import { useInfiniteQuery, useQuery } from '@tanstack/react-query'
import { Link } from '@tanstack/react-router'
import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import { api, unwrap } from '../api/client'
import { RunMonitor } from '../components/RunMonitor'
import { Button, ErrorBox, Page, StatusChip } from '../components/ui'
import { ACTIVE, useJobs, type JobEvent } from '../lib/jobs/jobs'
import { jobMessage } from '../lib/jobs/outcome'

function JobTime({ job, locale }: { job: JobEvent['job']; locale: string }) {
  const at = job.finished_at ?? job.started_at
  const date = new Date(at)
  if (Number.isNaN(date.getTime())) return null
  return (
    <time dateTime={at} className="text-xs text-ink-muted tabular-nums">
      {date.toLocaleString(locale, { dateStyle: 'short', timeStyle: 'short' })}
    </time>
  )
}

export function Monitor() {
  const { t, i18n } = useTranslation()
  const { jobs } = useJobs()
  const [selected, setSelected] = useState<number | null>(null)
  const volumes = useQuery({
    queryKey: ['volumes'],
    queryFn: async () => unwrap(await (await api()).GET('/api/v1/volumes')),
  })
  const byVolume = new Map((volumes.data ?? []).map((v) => [v.id, v]))
  const active = Object.values(jobs)
    .filter((e) => ACTIVE.has(e.job.status))
    .sort((a, b) => a.job.id - b.job.id)
  const history = useInfiniteQuery({
    queryKey: ['job-history'],
    initialPageParam: undefined as number | undefined,
    queryFn: async ({ pageParam }) =>
      unwrap(await (await api()).GET('/api/v1/jobs', { params: { query: { before_id: pageParam } } })),
    getNextPageParam: (last) => (last.has_more ? last.jobs.at(-1)?.id : undefined),
  })
  // The event stream is ahead of the stored pages: a job that just ended is only there.
  const rows = new Map((history.data?.pages ?? []).flatMap((p) => p.jobs).map((j) => [j.id, j]))
  for (const e of Object.values(jobs)) rows.set(e.job.id, e.job)
  const recent = [...rows.values()]
    .filter((j) => !ACTIVE.has(j.status))
    .sort((a, b) => Date.parse(b.finished_at ?? b.started_at) - Date.parse(a.finished_at ?? a.started_at))
  const row = selected !== null ? rows.get(selected) : undefined
  const chosen = row && !ACTIVE.has(row.status) ? (jobs[row.id] ?? { job: row }) : undefined

  const volumeLink = (job: Pick<JobEvent, 'job'>) => {
    const v = byVolume.get(job.job.volume_id)
    const name = v
      ? `${v.series_name} · ${t('cover.volume', { n: v.ordinal })} · ${v.title}`
      : t('monitor.openVolume')
    return (
      <Link
        to="/v/$vid"
        params={{ vid: String(job.job.volume_id) }}
        className="inline-flex max-w-full truncate text-sm font-medium text-ink underline-offset-2 hover:underline"
      >
        {name}
      </Link>
    )
  }

  return (
    <Page>
      <header className="mb-8">
        <h1 className="text-display">{t('monitor.title')}</h1>
        <p className="mt-1 max-w-prose text-sm text-ink-muted">{t('monitor.intro')}</p>
      </header>

      <section aria-labelledby="monitor-active" className="space-y-4">
        <h2 id="monitor-active" className="text-subheading">
          {t('monitor.active')}
        </h2>
        {active.length === 0 ? (
          <p className="text-sm text-ink-muted">{t('monitor.none')}</p>
        ) : (
          active.map((event) => (
            <article key={event.job.id} className="space-y-2">
              {volumeLink(event)}
              <RunMonitor job={event} />
            </article>
          ))
        )}
      </section>

      <section aria-labelledby="monitor-recent" className="mt-10">
        <h2 id="monitor-recent" className="text-subheading">
          {t('monitor.recent')}
        </h2>
        {recent.length === 0 ? (
          <p className="mt-2 text-sm text-ink-muted">{t('monitor.noRecent')}</p>
        ) : (
          <ul className="mt-3 divide-y divide-line rounded-(--radius-card) border border-line bg-paper-raised">
            {recent.map((job) => {
              const kind = t(`volume.actions.${job.kind}`, { defaultValue: job.kind })
              return (
                <li key={job.id}>
                  <button
                    type="button"
                    aria-expanded={selected === job.id}
                    aria-controls={selected === job.id ? 'monitor-selected' : undefined}
                    onClick={() => setSelected(selected === job.id ? null : job.id)}
                    className="flex w-full flex-wrap items-center gap-x-3 gap-y-1 px-4 py-3 text-left hover:bg-paper-sunk"
                  >
                    <span className="min-w-0 flex-1">
                      <span className="block truncate text-sm font-medium">
                        {kind} · {byVolume.get(job.volume_id)?.title ?? t('monitor.openVolume')}
                      </span>
                      <span className="mt-0.5 block truncate text-xs text-ink-muted">
                        {jobMessage(job, t)}
                      </span>
                    </span>
                    <StatusChip tone={job.status === 'failed' ? 'error' : job.status === 'done' ? 'done' : 'idle'} plain>
                      {t(`jobs.status.${job.status}`, { defaultValue: job.status })}
                    </StatusChip>
                    <JobTime job={job} locale={i18n.language} />
                  </button>
                </li>
              )
            })}
          </ul>
        )}
        {history.isError && <ErrorBox error={history.error} />}
        {history.hasNextPage && (
          <Button
            variant="ghost"
            size="sm"
            className="mt-2"
            onClick={() => void history.fetchNextPage()}
            disabled={history.isFetchingNextPage}
            pending={history.isFetchingNextPage}
          >
            {t('monitor.olderJobs')}
          </Button>
        )}
        {chosen && (
          <div id="monitor-selected" className="mt-4 space-y-2">
            {volumeLink(chosen)}
            <RunMonitor key={chosen.job.id} job={chosen} />
          </div>
        )}
      </section>
    </Page>
  )
}
