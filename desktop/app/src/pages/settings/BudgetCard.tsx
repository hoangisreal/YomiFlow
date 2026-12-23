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
  const [last, setLast] = useState<number | null>(null)
  const [wantEnabled, setWantEnabled] = useState<boolean | null>(null)
  const save = useMutation({
    mutationFn: async (usd: number | null) =>
      unwrap(await (await api()).PUT('/api/v1/settings/budget', { body: { budget_usd: usd } })),
    onSuccess: (data) => {
      qc.setQueryData(['budget'], data)
      setTyped(null)
      setWantEnabled(null)
      if (data.budget_usd !== null) setLast(data.budget_usd)
      void qc.invalidateQueries({ queryKey: ['volume'] }) // plans quote the cap
      void qc.invalidateQueries({ queryKey: ['series'] }) // queue questions and their hint
    },
    onError: () => setWantEnabled(null),
  })
  if (budget.isPending) return <Loading />
  if (budget.isError) return <ErrorBox error={budget.error} onRetry={() => void budget.refetch()} />
  const current = budget.data?.budget_usd ?? null
  const enabled = wantEnabled ?? current !== null
  const text = typed ?? (enabled && current !== null ? String(current) : '')
  const usd = parseBudget(text)
  const toggle = (on: boolean) => {
    setWantEnabled(on)
    if (on) {
      save.mutate(usd ?? last ?? 5)
      return
    }
    if (current !== null && current > 0) setLast(current)
    save.mutate(null)
  }
  return (
    <Card title={t('budget.title')}>
      <div className="space-y-3 text-sm">
        <label className="flex cursor-pointer items-start gap-3">
          <input
            type="checkbox"
            className="mt-1 size-4 accent-moss"
            checked={enabled}
            disabled={save.isPending}
            onChange={(e) => toggle(e.target.checked)}
          />
          <span className="font-medium">{t('budget.enable')}</span>
        </label>
        {!enabled ? (
          <p className="text-ink-muted">{t('budget.off')}</p>
        ) : (
          <>
            <p className="text-ink-muted">{t('budget.hint')}</p>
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
          </>
        )}
        {save.isError && <ErrorBox error={save.error} />}
      </div>
    </Card>
  )
}
