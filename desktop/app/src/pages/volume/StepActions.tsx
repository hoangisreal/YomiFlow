import { Link } from '@tanstack/react-router'
import { useTranslation } from 'react-i18next'
import { Button, ErrorBox } from '../../components/ui'
import { withSpares } from '../../lib/jobs/costQuestion'
import { stepPrice, usePlan, useStartJob } from '../../lib/jobs/volume'
import { STEP_KEYS, type Summary } from './plan'
import { StartOver } from './StartOver'

/** The per-step actions of the earlier design, for readers who want control. */
export function StepActions({ s, disabled }: { s: Summary; disabled: boolean }) {
  const { t, i18n } = useTranslation()
  const start = useStartJob(s.volume.id)
  const plan = usePlan(s.volume.id).data
  return (
    <>
      {STEP_KEYS.map((kind) => {
        // A paid step says what it costs on the button and in its question.
        const price = stepPrice(plan, kind, i18n.language)
        const ask = price ? t('volume.paidAbout', { cost: price }) : t('volume.paid')
        return (
          <Button
            key={kind}
            variant="ghost"
            size="sm"
            disabled={disabled || start.isPending}
            onClick={() => start.mutate({ kind, ask: kind === 'translate' ? withSpares(ask, plan?.translate_spares, t) : ask })}
          >
            {t(`volume.actions.${kind}`)}
            {price && <span className="font-normal text-ink-muted">{price}</span>}
          </Button>
        )
      })}
      <Link
        to="/v/$vid/tools"
        params={{ vid: String(s.volume.id) }}
        className="inline-flex h-9 items-center rounded-full px-3.5 text-[13px] font-medium text-moss hover:bg-paper-sunk"
      >
        {t('tools.title')}
      </Link>
      <Link
        to="/v/$vid/compare"
        params={{ vid: String(s.volume.id) }}
        className="inline-flex h-9 items-center rounded-full px-3.5 text-[13px] font-medium text-moss hover:bg-paper-sunk"
      >
        {t('flow.compare')}
      </Link>
      {start.isError && <ErrorBox error={start.error} />}
      <StartOver s={s} />
    </>
  )
}
