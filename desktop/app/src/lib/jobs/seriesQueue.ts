// "Dịch cả bộ" from the shelf (ADR-0021): one series job runs the volumes in order (pipeline
// stops at the first notebook not yet approved; automatic mode runs the full automatic pipeline
// per volume, ADR-0025). Its row points at the volume it is on, so the shelf finds it among the
// jobs of its volumes.
import type { TFunction } from 'i18next'
import type { Schemas } from '../../api/client'
import { duration } from '../text/format'
import { onlyQuota, priceRange, withQuota, withReasoning, withSpares } from './costQuestion'
import { ACTIVE, type JobEvent, type JobRow } from './jobs'

export const SERIES_QUEUE = 'series-queue'
export const SERIES_AUTO = 'series-auto'
const QUEUE_KINDS = new Set([SERIES_QUEUE, SERIES_AUTO])
const QUEUE_FINISHED = new Set([
  'queue_done',
  'queue_auto_done',
  'queue_done_missing',
  'queue_auto_done_missing',
  'queue_auto_done_check',
])

type QueuePlan = Schemas['QueuePlan']

/** Everything is translated and reviewed, only EPUB files are missing: no model, no price, no cap. */
export function onlyBooks(p: Pick<QueuePlan, 'volumes' | 'export_only'>): boolean {
  return p.volumes.length > 0 && p.export_only === p.volumes.length
}

/** The question asked before the queue starts (single calm confirmation even when a model has
 * no upfront price; spending is tracked via usage.cost if returned and capped by the provider). */
export function queueQuestions(p: QueuePlan, t: TFunction, lang: string): string[] {
  const series = p.series_name
  const count = p.volumes.length
  const auto = p.mode === 'auto'
  if (onlyBooks(p)) return [t('library.queueAskExport', { series, count })]
  if (p.unpriced.length > 0) {
    const models = p.unpriced.join(', ')
    const key = auto ? 'library.queueAskAutoUnpriced' : 'library.queueAskUnpriced'
    return [withSpares(withQuota(t(key, { series, count, models }), p.quota, t), p.spares, t)]
  }
  const range = p.local ? t('flow.local') : priceRange(p.low_usd, p.high_usd, p.quota, t, lang)
  const time = `${duration(p.low_minutes * 60, t)}–${duration(p.high_minutes * 60, t)}`
  if (onlyQuota(p)) {
    const key = auto ? 'library.queueAskAutoQuota' : 'library.queueAskQuota'
    return [withSpares(t(key, { series, count, models: p.quota.join(', '), time }), p.spares, t)]
  }
  const key =
    p.cap_usd === null
      ? auto
        ? 'library.queueAskAutoNoCap'
        : 'library.queueAskNoCap'
      : auto
        ? 'library.queueAskAuto'
        : 'library.queueAsk'
  const ask = withReasoning(t(key, { series, count, range, time }), p, t)
  return [withSpares(withQuota(ask, p.quota, t), p.spares, t)]
}

/** The newest series job of these volumes (pipeline or automatic). */
export function latestQueueJob(jobs: Record<number, JobEvent>, volumeIds: number[]): JobRow | undefined {
  const mine = new Set(volumeIds)
  return Object.values(jobs)
    .map((e) => e.job)
    .filter((j) => QUEUE_KINDS.has(j.kind) && mine.has(j.volume_id))
    .sort((a, b) => b.id - a.id)[0]
}

export interface QueueStop {
  job: JobRow
  volumeId: number
  /** Where the reader goes next: the notebook to approve, or the volume that failed. */
  page: 'bible' | 'volume'
}

/** Why the series' last queue stopped short, while that still matters: a later job on the same
 * volume (the reader went on by hand) or a new queue retires it. */
export function queueStop(jobs: Record<number, JobEvent>, volumeIds: number[]): QueueStop | null {
  const job = latestQueueJob(jobs, volumeIds)
  if (!job || ACTIVE.has(job.status) || job.status === 'cancelled') return null
  if (job.outcome && QUEUE_FINISHED.has(job.outcome)) return null
  const volumeId = Number(job.outcome_data?.volume_id ?? job.volume_id)
  const later = Object.values(jobs).some((e) => e.job.id > job.id && e.job.volume_id === volumeId)
  if (later) return null
  // Automatic mode never stops for the notebook; a stale queue_review code cannot send it there.
  const page = job.kind !== SERIES_AUTO && job.outcome === 'queue_review' ? 'bible' : 'volume'
  return { job, volumeId, page }
}
