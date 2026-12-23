import { useTranslation } from 'react-i18next'
import { Button, ErrorBox } from '../../components/ui'
import { useStopJob, type JobEvent } from '../../lib/jobs/jobs'
import { progressText, STEP_MESSAGE } from '../../lib/jobs/progress'
import { NextStepPanel } from './NextStepPanel'
import { money, type Plan } from './plan'

/** While running: what runs now, what it has cost against the cap, and that closing the app pauses it. */
export function Running({ job, plan }: { job: JobEvent; plan: Plan | undefined }) {
  const { t, i18n } = useTranslation()
  const { stop, stopping, error } = useStopJob(job.job.id)
  const m = STEP_MESSAGE.exec(job.job.message)
  const cap = plan?.cap_usd
  const unpricedNoSpend = Boolean(plan && plan.unpriced.length > 0 && job.volume_cost_usd === 0)
  const kind = t(`volume.actions.${job.job.kind}`, { defaultValue: job.job.kind })
  return (
    <section aria-live="polite" className="space-y-2">
      <NextStepPanel
        title={t('flow.running', { kind })}
        lines={
          <>
            <p className="tabular-nums">
              {Math.round(job.job.progress * 100)}% ·{' '}
              {unpricedNoSpend ? (
                t('flow.spentByProvider')
              ) : (
                <>
                  {t('flow.spent', { usd: money(job.volume_cost_usd, i18n.language) })}
                  {cap ? ` · ${t('flow.capShort', { cap: money(cap, i18n.language) })}` : ''}
                </>
              )}
            </p>
            {stopping ? (
              <p className="text-amber">{t('flow.stoppingHint')}</p>
            ) : (
              m && <p className="text-amber">{progressText(job.job.message, t)}</p>
            )}
          </>
        }
        action={
          <Button variant="ghost" onClick={stop} disabled={stopping} pending={stopping}>
            {stopping ? t('jobs.stopping') : t('flow.pause')}
          </Button>
        }
      />
      <p className="max-w-prose px-1 text-sm text-ink-muted">{t('flow.background')}</p>
      {error && <ErrorBox error={error} />}
    </section>
  )
}
