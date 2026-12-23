import { useTranslation } from 'react-i18next'
import { CheckIcon } from '../../components/icons'
import { Progress } from '../../components/ui'
import { written } from '../../lib/jobs/finished'
import { percent } from '../../lib/text/format'
import type { JobEvent } from '../../lib/jobs/jobs'
import { STEP_MESSAGE } from '../../lib/jobs/progress'
import { type Plan, SAMPLE_KEYS, STAGED, STEP_KEYS, type Summary } from './plan'

/** Which of the five steps is current (index 5 = all done) and its %, when one is known. */
function stepState(s: Summary, job: JobEvent | undefined, plan: Plan | undefined): { current: number; pct: number | null } {
  const translatePct = percent(written(s), s.segments)
  if (job && STAGED.has(job.job.kind)) {
    // "n/total Step: …" counts the job's own steps: a trial runs three of the five.
    const m = STEP_MESSAGE.exec(job.job.message)
    const keys = job.job.kind === 'sample' ? SAMPLE_KEYS : STEP_KEYS
    const current = STEP_KEYS.indexOf(keys[m ? Number(m[1]) - 1 : 0] ?? 'prescan')
    return { current, pct: STEP_KEYS[current] === 'translate' ? translatePct : null }
  }
  const idx = job ? STEP_KEYS.indexOf(job.job.kind as (typeof STEP_KEYS)[number]) : -1
  if (job && idx >= 0) return { current: idx, pct: Math.round(job.job.progress * 100) }
  if (s.segments > 0 && written(s) >= s.segments) return { current: STEP_KEYS.length, pct: null }
  if (written(s) > 0) return { current: 1, pct: translatePct }
  const read = plan?.needs_prescan === false || s.volume.status === 'prescanned'
  return read ? { current: 1, pct: 0 } : { current: 0, pct: null }
}

/** §4.7: five equal columns (a vertical list under 768px), the current step in amber. */
export function Stepper({ s, job, plan }: { s: Summary; job: JobEvent | undefined; plan: Plan | undefined }) {
  const { t } = useTranslation()
  const { current, pct } = stepState(s, job, plan)
  return (
    <ol aria-label={t('volume.stepsLabel')} className="grid gap-1.5 max-md:gap-2 md:grid-cols-5">
      {STEP_KEYS.map((key, i) => {
        const label = t(`flow.steps.${key}`)
        const done = i < current
        const now = i === current
        return (
          <li
            key={key}
            aria-current={now ? 'step' : undefined}
            className="flex flex-col gap-2 max-md:flex-row max-md:items-center max-md:gap-3"
          >
            {now ? (
              pct === null ? (
                <progress
                  value={30}
                  max={100}
                  aria-hidden
                  className="progress-bar h-1.5 animate-breathe text-amber max-md:hidden"
                />
              ) : (
                <Progress value={pct} tone="running" thick className="max-md:hidden" />
              )
            ) : (
              <span aria-hidden className={`block h-1.5 rounded-full max-md:hidden ${done ? 'bg-moss' : 'bg-shelf'}`} />
            )}
            <span aria-hidden className={`size-2 shrink-0 rounded-full md:hidden ${done ? 'bg-moss' : now ? 'bg-amber' : 'bg-shelf'}`} />
            <span
              className={`flex items-center gap-1 text-xs leading-[18px] ${done ? 'text-moss' : now ? 'font-semibold text-amber' : 'text-ink-muted'}`}
            >
              {done && <CheckIcon className="size-3.5 shrink-0" />}
              {now && pct !== null ? `${label} · ${pct}%` : label}
            </span>
          </li>
        )
      })}
    </ol>
  )
}
