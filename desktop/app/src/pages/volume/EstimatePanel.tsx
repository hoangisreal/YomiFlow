import { useQueries, useQuery, useQueryClient } from '@tanstack/react-query'
import { useEffect } from 'react'
import { useTranslation } from 'react-i18next'
import { api, unwrap } from '../../api/client'
import { ErrorBox, Loading, Panel } from '../../components/ui'
import { onlyQuota } from '../../lib/jobs/costQuestion'
import { usePlan } from '../../lib/jobs/volume'
import { canList } from '../settings/useConnections'
import { money, planWords } from './plan'

/** Silently refresh ``GET /models`` once for providers with unpriced models so gateways that
 * advertise pricing (e.g. OpenRouter) fill ``price-cache.json`` without any user action. */
function useAutoFetchPrices(unpriced: string[] | undefined) {
  const qc = useQueryClient()
  const providers = [
    ...new Set((unpriced ?? []).map((spec) => spec.split(':', 1)[0]).filter(Boolean)),
  ]
  const conns = useQuery({
    queryKey: ['connections'],
    enabled: providers.length > 0,
    staleTime: 10 * 60_000,
    retry: false,
    queryFn: async () => unwrap(await (await api()).GET('/api/v1/connections')),
  })
  const listable = providers
    .map((id) => conns.data?.find((c) => c.id === id))
    .filter((c): c is NonNullable<typeof c> => canList(c))
  const results = useQueries({
    queries: listable.map((c) => ({
      queryKey: ['models', c.id],
      staleTime: 10 * 60_000,
      retry: false,
      queryFn: async () =>
        unwrap(
          await (await api()).GET('/api/v1/connections/{conn_id}/models', {
            params: { path: { conn_id: c.id } },
          }),
        ),
    })),
  })
  const fetchedTotal = results.reduce((sum, r) => sum + (r.data?.prices_fetched ?? 0), 0)
  useEffect(() => {
    if (fetchedTotal > 0) void qc.invalidateQueries({ queryKey: ['volume'] })
  }, [fetchedTotal, qc])
}

/** "Ước tính chi phí" (§5.2.4): the plan's range, time, model, cap and who pays. */
export function EstimatePanel({ plan }: { plan: ReturnType<typeof usePlan> }) {
  const { t, i18n } = useTranslation()
  const p = plan.data
  useAutoFetchPrices(p?.unpriced)
  const { range, time, cap } = planWords(p, t, i18n.language)
  const hasUnpriced = Boolean(p && p.unpriced.length > 0)
  const capCounts = p !== undefined && !onlyQuota(p) // a cap on money says nothing about a quota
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
          {capCounts && (
            <p className="text-ink-muted">
              {hasUnpriced ? t('flow.unpricedCap') : cap ? t('flow.cap', { cap }) : t('flow.noCapNote')}
            </p>
          )}
          {p.reasoning && !hasUnpriced && <p className="text-ink-muted">{t('flow.reasoningNote')}</p>}
          {p.quota.length > 0 && <p className="text-ink-muted">{t('flow.quotaNote', { models: p.quota.join(', ') })}</p>}
          {cap && capCounts && !hasUnpriced && !p.local && <p className="text-ink-muted">{t('flow.capNote')}</p>}
          <p className="text-ink-muted">{t('flow.whoPays')}</p>
          {p.spares.length > 0 && <p className="text-ink-muted">{t('flow.spares', { models: p.spares.join(', ') })}</p>}
          {hasUnpriced && (
            <p className="text-ink-muted">{t('volume.estimate.unpriced', { models: p.unpriced.join(', ') })}</p>
          )}
        </div>
      )}
    </Panel>
  )
}
