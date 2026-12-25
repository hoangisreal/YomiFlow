// How a job ended, in the app's language. The sidecar sends a stable `outcome` code with its
// numbers (ADR-0011); `message` is its Vietnamese text, kept for running jobs (progress) and for
// codes this app does not know yet.
import type { TFunction } from 'i18next'
import { errorPlace, errorText } from '../text/errors'
import { progressText } from './progress'

export interface JobOutcome {
  outcome?: string | null
  outcome_data?: Record<string, number | string>
  message: string
}

export function jobMessage(job: JobOutcome, t: TFunction): string {
  if (!job.outcome) return progressText(job.message, t)
  // A comparison stored before 0.3.2 always had two models and did not say so.
  const data: Record<string, number | string> = { models: 2, ...job.outcome_data }
  // A failed job names its error by code too: say it in the app's language, not the sidecar's.
  const said = errorText(data.error_code, data, String(data.detail ?? ''))
  const detail = [said, errorPlace(data)].filter(Boolean).join(' ')
  return t(`jobs.outcome.${job.outcome}`, { ...data, detail, defaultValue: job.message })
}

// A job finished before the sidecar recorded outcomes has only its Vietnamese summary; these
// were the words its pipeline runs started with.
const LEGACY_REVIEW = 'chờ xem'
const LEGACY_STOPPED = 'dừng sau bước dịch'

/** The run stopped so the user can check the characters or flagged address pairs. */
export function needsReview(job: JobOutcome): boolean {
  if (!job.outcome) return job.message.startsWith(LEGACY_REVIEW)
  // queue_review: the whole-series queue stopped at a notebook (ADR-0021).
  return job.outcome === 'pipeline_review' || job.outcome === 'pipeline_review_pairs' || job.outcome === 'queue_review'
}

/** The run stopped after translating because some segments failed. */
export function stoppedOnErrors(job: JobOutcome): boolean {
  if (!job.outcome) return job.message.startsWith(LEGACY_STOPPED)
  return job.outcome === 'pipeline_failed'
}

// Jobs that rewrite lines of a finished volume and report nowhere else (the AI review has its card).
const LINE_JOBS = new Set(['segments', 'scene', 'bible-retranslate', 'pronoun-fix', 'refine', 'resolve-issues'])

// Whole runs that ended with something for the reader (auto_done_open: jobs of older versions).
const RUN_LEFT_WORK = new Set([
  'auto_done_open',
  'auto_exported_open',
  'auto_exported_missing',
  'auto_exported_check',
  'pipeline_done_missing',
])

/**
 * What the "done" screen says about the volume's last job: a failure, a stop or a job that did
 * nothing stays until the next one; a line job's counts show only while they are news (`fresh`).
 */
export function finishedNotice(
  job: JobOutcome & { kind: string; status: string },
  fresh: boolean,
): 'failed' | 'attention' | 'done' | null {
  if (job.status === 'failed') return 'failed'
  if (job.status === 'cancelled') return 'attention'
  if (job.status !== 'done') return null
  if (needsReview(job) || stoppedOnErrors(job)) return 'attention'
  if (job.outcome === 'segments_skipped' || job.outcome === 'prescan_partial') return 'attention'
  // An automatic run is the whole run: the done screen already says it finished, but remaining
  // findings stay worth a look until the reader resolves them.
  if (job.outcome && RUN_LEFT_WORK.has(job.outcome)) return 'attention'
  if (job.outcome === 'auto_done') return null
  // The one line that names the exported file: worth reading once.
  if (job.outcome === 'auto_exported') return fresh ? 'done' : null
  if (!fresh || !LINE_JOBS.has(job.kind)) return null
  return Number(job.outcome_data?.failed ?? 0) > 0 ? 'attention' : 'done'
}
