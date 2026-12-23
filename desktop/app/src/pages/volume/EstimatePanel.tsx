import { useTranslation } from 'react-i18next'
import { ErrorBox, Loading, Panel } from '../../components/ui'
import { usePlan } from '../../lib/jobs/volume'
import { money, planWords } from './plan'

/** "Ước tính chi phí" (§5.2.4): the plan's range, time, model, cap and who pays. */
export function EstimatePanel({ plan }: { plan: ReturnType<typeof usePlan> }) {
  const { t, i18n } = useTranslation()
  const p = plan.data
  const { range, time, cap } = planWords(p, t, i18n.language)
  return (
    <Panel title={t('volume.estimate.title')}>
      {plan.isPending && <Loading />}
      {plan.isError && <ErrorBox error={plan.error} />}
      {p && (
        <div className="space-y-1.5 text-sm">
          <p className="text-[17px] font-semibold tabular-nums">{range}</p>
          <p className="text-ink-muted">
            {time} · {p.model}
            {p.spent_usd > 0 && <> · {t('flow.spentSoFar', { usd: money(p.spent_usd, i18n.language) })}</>}
          </p>
          <p className="text-ink-muted">{cap ? t('flow.cap', { cap }) : t('flow.noCapNote')}</p>
          <p className="text-ink-muted">{t('flow.whoPays')}</p>
          {p.unpriced.length > 0 && <p className="text-amber">{t('volume.estimate.unpriced', { models: p.unpriced.join(', ') })}</p>}
        </div>
      )}
    </Panel>
  )
}
