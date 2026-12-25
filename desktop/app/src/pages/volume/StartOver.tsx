import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import { NotConnected } from '../../components/NotConnected'
import { RunModeSwitch } from '../../components/RunModeSwitch'
import { Button, ErrorBox } from '../../components/ui'
import { onlyQuota, withQuota, withSpares } from '../../lib/jobs/costQuestion'
import { usePlan, useStartJob } from '../../lib/jobs/volume'
import { AUTO_KINDS, planWords, type Summary } from './plan'

type How = 'keep' | 'reread'

/** Translate the whole volume again. What is kept, what it costs and the notebook choice are shown
 * before the one question; stopping halfway is safe, the next run goes on from there. */
export function StartOver({ s }: { s: Summary }) {
  const { t, i18n } = useTranslation()
  const [open, setOpen] = useState(false)
  const [how, setHow] = useState<How>('keep')
  const start = useStartJob(s.volume.id)
  // The same kind of run that made the text: automatic to the end, or stopping for the reader.
  const kind = AUTO_KINDS.has(s.jobs.find((j) => AUTO_KINDS.has(j.kind) || j.kind === 'pipeline')?.kind ?? '')
    ? 'auto'
    : 'pipeline'
  const plan = usePlan(s.volume.id, kind, open ? how : undefined)
  const p = open ? plan.data : undefined
  const { range, time, cap } = planWords(p, t, i18n.language)
  // Spending the app cannot count is not stopped by its cap: never promise that.
  const priced = p?.unpriced.length
    ? t('startOver.askUnpriced', { models: p.unpriced.join(', '), time })
    : t(cap ? 'startOver.ask' : 'startOver.askNoCap', { range, time, cap })
  const ask =
    p && onlyQuota(p) ? t('startOver.askQuota', { models: p.quota.join(', '), time }) : withQuota(priced, p?.quota, t)
  if (s.translated === 0) return null
  return (
    <div className="w-full">
      <Button variant="ghost" size="sm" aria-expanded={open} onClick={() => setOpen(!open)}>
        {t('startOver.title')}
      </Button>
      {open && (
        <div className="mt-3 space-y-3 rounded-[10px] border border-line p-4">
          <p className="max-w-prose text-sm">{t('startOver.what')}</p>
          <RunModeSwitch
            label={t('startOver.notebook')}
            value={how}
            onChange={setHow}
            options={[
              { value: 'keep', label: t('startOver.keep'), hint: t('startOver.keepHint') },
              { value: 'reread', label: t('startOver.reread'), hint: t('startOver.rereadHint') },
            ]}
          />
          {plan.isError && <ErrorBox error={plan.error} />}
          {p && !p.ready ? (
            <NotConnected rows={p.not_ready} />
          ) : (
            <Button
              size="sm"
              disabled={start.isPending || !p}
              pending={start.isPending}
              onClick={() =>
                start.mutate({
                  kind,
                  start_over: how,
                  budget: p?.cap_usd,
                  ask: withSpares(ask, p?.spares, t),
                })
              }
            >
              {t('startOver.start')}
              {p && p.low_usd !== null && <span className="font-normal opacity-80">{range}</span>}
            </Button>
          )}
          {start.data?.already_running && <p className="text-sm text-amber">{t('jobs.already')}</p>}
          {start.isError && <ErrorBox error={start.error} />}
        </div>
      )}
    </div>
  )
}
