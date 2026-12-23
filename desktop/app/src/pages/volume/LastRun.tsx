import { Link } from '@tanstack/react-router'
import { useTranslation } from 'react-i18next'
import { useJustEnded } from '../../lib/jobs/jobs'
import { finishedNotice, jobMessage, needsReview, stoppedOnErrors } from '../../lib/jobs/outcome'
import type { Summary } from './plan'

/** The last job's outcome when it did not finish the book (stopped for review, errors, failure). */
export function LastRun({ s, onTrial }: { s: Summary; onTrial?: () => void }) {
  const { t } = useTranslation()
  const last = s.jobs[0]
  const waiting = last ? needsReview(last) : false
  const stopped = last ? stoppedOnErrors(last) : false
  const trial = last?.status === 'done' && last.outcome === 'sample'
  // A trial that stopped for the notebook resumes as a trial, not as the whole volume.
  const trialWaiting = waiting && last?.kind === 'sample' && onTrial
  const trialRead = trial && Number(last.outcome_data?.written ?? 0) > 0
  if (!last || (last.status === 'done' && !waiting && !stopped && !trial)) return null
  const failed = last.status === 'failed'
  return (
    <div
      role="status"
      className={`rounded-[10px] px-4 py-3 text-sm ${failed ? 'bg-rust-soft text-rust' : 'bg-amber-soft text-amber'}`}
    >
      <p className="font-semibold">{t(`jobs.status.${last.status}`, { defaultValue: last.status })}</p>
      <p>{jobMessage(last, t)}</p>
      {waiting && (
        <Link className="font-medium underline underline-offset-4" to="/v/$vid/bible" params={{ vid: String(s.volume.id) }}>
          {t('flow.openCharacters')}
        </Link>
      )}
      {trialRead && (
        <Link className="font-medium underline underline-offset-4" to="/v/$vid/editor" params={{ vid: String(s.volume.id) }}>
          {t('flow.readTrial')}
        </Link>
      )}
      {trialWaiting && (
        <p className="mt-1">
          <button type="button" className="font-medium underline underline-offset-4" onClick={onTrial}>
            {t('flow.trialAgain')}
          </button>
        </p>
      )}
    </div>
  )
}

const NOTICE_TONE = {
  failed: 'bg-rust-soft text-rust',
  attention: 'bg-amber-soft text-amber',
  done: 'bg-paper-sunk text-ink',
}

/** The last job on a finished volume: "Translated" alone would hide that a paid job failed. */
export function LastJob({ s }: { s: Summary }) {
  const { t } = useTranslation()
  const last = s.jobs[0]
  const fresh = useJustEnded(last?.id)
  const tone = last ? finishedNotice(last, fresh) : null
  if (!last || !tone) return null
  return (
    <div role="status" className={`rounded-[10px] px-4 py-3 text-sm ${NOTICE_TONE[tone]}`}>
      <p className="font-semibold">
        {t(`volume.actions.${last.kind}`, { defaultValue: last.kind })}: {t(`jobs.status.${last.status}`, { defaultValue: last.status })}
      </p>
      <p>{jobMessage(last, t)}</p>
      {needsReview(last) && (
        <Link className="font-medium underline underline-offset-4" to="/v/$vid/bible" params={{ vid: String(s.volume.id) }}>
          {t('flow.openCharacters')}
        </Link>
      )}
    </div>
  )
}
