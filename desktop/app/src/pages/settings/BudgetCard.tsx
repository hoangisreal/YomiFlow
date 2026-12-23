import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import { api, unwrap } from '../../api/client'
import { BOX, Button, Card, ErrorBox, Loading } from '../../components/ui'
import { parseBudget } from '../../lib/ui/confirm'

export function BudgetCard() {
  const { t } = useTranslation()
  const qc = useQueryClient()
  const budget = useQuery({
    queryKey: ['budget'],
    queryFn: async () => unwrap(await (await api()).GET('/api/v1/settings/budget')),
  })
  const [typed, setTyped] = useState<string | null>(null)
  const save = useMutation({
    mutationFn: async (usd: number) =>
      unwrap(await (await api()).PUT('/api/v1/settings/budget', { body: { budget_usd: usd } })),
    onSuccess: (data) => {
      qc.setQueryData(['budget'], data)
      setTyped(null)
      void qc.invalidateQueries({ queryKey: ['volume'] }) // plans quote the cap
    },
  })
  if (budget.isPending) return <Loading />
  if (budget.isError) return <ErrorBox error={budget.error} onRetry={() => void budget.refetch()} />
  const current = budget.data?.budget_usd ?? null
  const text = typed ?? (current === null ? '' : String(current))
  const usd = parseBudget(text)
  return (
    <Card title={t('budget.title')}>
      <div className="space-y-3 text-sm">
        <p className="text-ink-muted">{current === null ? t('budget.off') : t('budget.hint')}</p>
        <div className="flex flex-wrap items-center gap-2">
          <input
            inputMode="decimal"
            aria-label={t('budget.field')}
            value={text}
            onChange={(e) => setTyped(e.target.value)}
            className={`${BOX} w-32`}
          />
          <span className="text-ink-muted">USD</span>
          <Button onClick={() => usd !== null && save.mutate(usd)} disabled={usd === null || usd === current || save.isPending}>
            {t('budget.save')}
          </Button>
        </div>
        {typed !== null && usd === null && <p className="text-rust">{t('budget.invalid')}</p>}
        {save.isError && <ErrorBox error={save.error} />}
      </div>
    </Card>
  )
}
