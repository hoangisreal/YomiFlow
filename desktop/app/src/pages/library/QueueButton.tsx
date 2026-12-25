import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Link } from '@tanstack/react-router'
import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import { api, unwrap } from '../../api/client'
import { NotConnected } from '../../components/NotConnected'
import { RunModeSwitch, type ModeOption } from '../../components/RunModeSwitch'
import { Button, ErrorBox } from '../../components/ui'
import { useConfirm } from '../../lib/ui/confirm'
import { usd } from '../../lib/text/format'
import { ACTIVE, useJobs, useJobsValue } from '../../lib/jobs/jobs'
import { jobMessage } from '../../lib/jobs/outcome'
import type { StageReadiness } from '../../lib/jobs/readiness'
import { latestQueueJob, queueQuestions, queueStop } from '../../lib/jobs/seriesQueue'
import type { RunMode } from '../../lib/jobs/volume'
import type { Volume } from '../../lib/library/shelves'

/** "Dịch cả bộ" (ADR-0021): the plan's cost question (and an optional series budget), then
 * one series job. Pipeline stops at the first notebook not yet approved; automatic mode runs
 * the full automatic pipeline per volume (ADR-0025). */
export function QueueButton({ seriesId, volumes }: { seriesId: number; volumes: Volume[] }) {
  const { t, i18n } = useTranslation()
  const confirm = useConfirm()
  const qc = useQueryClient()
  const [mode, setMode] = useState<RunMode>('auto')
  const [missing, setMissing] = useState<StageReadiness[]>([])
  const [nothing, setNothing] = useState(false)
  const ids = volumes.map((v) => v.id)
  const busy = useJobsValue(({ jobs }) =>
    Object.values(jobs).some((e) => ids.includes(e.job.volume_id) && ACTIVE.has(e.job.status)),
  )
  // Switching mode fetches that mode's plan; a click refreshes it once more before the question.
  const plans = useQuery({
    queryKey: ['series', seriesId, 'queue-plan', mode],
    queryFn: async () =>
      unwrap(
        await (await api()).GET('/api/v1/series/{series_id}/queue/plan', {
          params: { path: { series_id: seriesId }, query: { mode } },
        }),
      ),
  })
  const start = useMutation({
    mutationFn: async () => {
      setMissing([])
      setNothing(false)
      const fresh = await plans.refetch()
      if (fresh.isError) throw fresh.error
      const plan = fresh.data
      if (!plan) return null
      if (!plan.ready) {
        setMissing(plan.not_ready)
        return null
      }
      if (plan.volumes.length === 0) {
        setNothing(true)
        return null
      }
      let budget: number | null = null
      const questions = queueQuestions(plan, t, i18n.language)
      for (const [i, q] of questions.entries()) {
        const cap =
          i === questions.length - 1
            ? {
                label: t('library.queueCap'),
                hint: t(
                  plan.cap_usd === null ? 'library.queueCapHintNoCap' : 'library.queueCapHint',
                  { spent: usd(plan.spent_usd, i18n.language) },
                ),
                onValue: (v: number | null) => {
                  budget = v
                },
              }
            : undefined
        if (!(await confirm(q, { cap }))) return null
      }
      return unwrap(
        await (await api()).POST('/api/v1/series/{series_id}/queue', {
          params: { path: { series_id: seriesId } },
          body: { budget_usd: budget, mode },
        }),
      )
    },
    onSuccess: () => void qc.invalidateQueries({ queryKey: ['volumes'] }),
  })
  const modeOptions: ModeOption<RunMode>[] = [
    { value: 'auto', label: t('library.queueModes.auto'), hint: t('library.queueModeHints.auto') },
    { value: 'pipeline', label: t('library.queueModes.pipeline'), hint: t('library.queueModeHints.pipeline') },
  ]
  return (
    <>
      <div className="ml-auto flex flex-wrap items-center gap-2">
        <RunModeSwitch
          label={t('library.queueMode')}
          value={mode}
          onChange={setMode}
          options={modeOptions}
          disabled={busy || start.isPending}
          showHint={false}
        />
        <Button
          size="sm"
          variant="ghost"
          disabled={busy || start.isPending}
          pending={start.isPending}
          onClick={() => start.mutate()}
        >
          {t('library.queue')}
        </Button>
      </div>
      {(missing.length > 0 || nothing || start.isError) && (
        <div className="basis-full">
          {missing.length > 0 && <NotConnected rows={missing} />}
          {nothing && <p className="text-sm text-ink-muted">{t('library.queueNothing')}</p>}
          {start.isError && <ErrorBox error={start.error} />}
        </div>
      )}
    </>
  )
}

/** Under the shelf: where the series queue is, or why it stopped and where to go next. */
export function QueueNote({ volumes }: { volumes: Volume[] }) {
  const { t } = useTranslation()
  const { jobs } = useJobs()
  const ids = volumes.map((v) => v.id)
  const live = latestQueueJob(jobs, ids)
  if (live && ACTIVE.has(live.status)) {
    const ordinal = volumes.find((v) => v.id === live.volume_id)?.ordinal ?? '?'
    return (
      <p role="status" className="mt-2 px-2 text-sm text-amber tabular-nums">
        {t('library.queueRunning', { ordinal, pct: Math.round(live.progress * 100) })}
      </p>
    )
  }
  const stop = queueStop(jobs, ids)
  if (!stop) return null
  const ordinal = volumes.find((v) => v.id === stop.volumeId)?.ordinal ?? stop.job.outcome_data?.ordinal
  const failed = stop.job.status === 'failed'
  const link = 'font-medium underline underline-offset-4'
  return (
    <div
      role="status"
      className={`mt-3 max-w-prose rounded-[10px] px-4 py-3 text-sm ${failed ? 'bg-rust-soft text-rust' : 'bg-amber-soft text-amber'}`}
    >
      <p>{jobMessage(stop.job, t)}</p>
      {stop.page === 'bible' ? (
        <Link className={link} to="/v/$vid/bible" params={{ vid: String(stop.volumeId) }}>
          {t('library.openNotebook', { ordinal })}
        </Link>
      ) : (
        <Link className={link} to="/v/$vid" params={{ vid: String(stop.volumeId) }}>
          {t('library.openVolume', { ordinal })}
        </Link>
      )}
    </div>
  )
}
