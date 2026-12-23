import { useMutation } from '@tanstack/react-query'
import { useTranslation } from 'react-i18next'
import { api, unwrap } from '../../api/client'
import { Badge, Button, Card, ErrorBox } from '../../components/ui'
import { useConfirm } from '../../lib/ui/confirm'

/** One real call with the translate model on a fixed line: does it answer in our format, how
 * fast, at what cost. Paid (capped at 0.05 USD server-side), so it asks first. */
export function Probe() {
  const { t } = useTranslation()
  const confirm = useConfirm()
  const run = useMutation({
    mutationFn: async () => {
      if (!(await confirm(t('probe.ask')))) return null
      return unwrap(await (await api()).POST('/api/v1/probe', { body: { model: null } }))
    },
  })
  const r = run.data
  return (
    <Card title={t('probe.title')}>
      <div className="space-y-2 text-sm">
        <p className="text-ink-muted">{t('probe.hint')}</p>
        <Button variant="ghost" onClick={() => run.mutate()} disabled={run.isPending}>
          {run.isPending ? t('probe.running') : t('probe.run')}
        </Button>
        {run.isError && <ErrorBox error={run.error} />}
        {r && (
          <div className="space-y-1">
            <p>
              <Badge tone={r.ok ? 'green' : 'red'}>{r.ok ? t('probe.ok') : t('probe.bad')}</Badge>{' '}
              <span className="font-medium">{r.model}</span>
            </p>
            <p className="text-ink-muted">
              {t('probe.stats', {
                ms: r.latency_ms,
                input: r.input_tokens,
                output: r.output_tokens,
                cost: r.cost_usd.toFixed(5),
              })}
            </p>
            {r.problem && <p className="text-rust">{r.problem}</p>}
            {r.text && <p className="font-serif">{r.text}</p>}
          </div>
        )}
      </div>
    </Card>
  )
}
