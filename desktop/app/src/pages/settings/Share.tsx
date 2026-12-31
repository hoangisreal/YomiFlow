// "Send books to your reader": the OPDS catalog on the home network (ADR-0016). Off by
// default and never on by itself: the warning stays in view while the switch is off.
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import { api, unwrap } from '../../api/client'
import { Button, Card, ErrorBox, Loading } from '../../components/ui'
import { shareState } from '../../lib/ui/share'

const KEY = ['sharing-opds']

export function Share() {
  const { t } = useTranslation()
  const qc = useQueryClient()
  const status = useQuery({
    queryKey: KEY,
    queryFn: async () => unwrap(await (await api()).GET('/api/v1/sharing/opds')),
  })
  const toggle = useMutation({
    mutationFn: async (on: boolean) => {
      const client = await api()
      return unwrap(on ? await client.POST('/api/v1/sharing/opds') : await client.DELETE('/api/v1/sharing/opds'))
    },
    onSuccess: (data) => qc.setQueryData(KEY, data),
  })
  if (status.isPending) return <Loading />
  if (status.isError) return <ErrorBox error={status.error} onRetry={() => void status.refetch()} />
  const state = shareState(status.data)
  return (
    <Card title={t('share.title')}>
      <div className="space-y-3 text-sm">
        <p className="text-ink-muted">{t('share.intro')}</p>
        <p role="note" className="rounded-[10px] bg-amber-soft px-3 py-2 text-amber">
          {t('share.warning')}
        </p>
        <label className="flex cursor-pointer items-start gap-3 pt-1">
          <input
            type="checkbox"
            className="mt-0.5 size-4 accent-moss"
            checked={state.kind !== 'off'}
            disabled={toggle.isPending}
            onChange={(e) => toggle.mutate(e.target.checked)}
          />
          <span className="font-medium">{t('share.toggle')}</span>
        </label>
        {toggle.isError && <ErrorBox error={toggle.error} />}
        {state.kind === 'off' && <p className="text-ink-muted">{t('share.off')}</p>}
        {state.kind === 'noAddress' && <p className="text-rust">{t('share.noAddress')}</p>}
        {state.kind !== 'off' && (
          <dl className="space-y-2">
            {state.kind === 'on' && (
              <div>
                <dt className="text-ink-muted">{t('share.address')}</dt>
                {state.urls.map((url) => (
                  <Copyable key={url} value={url} />
                ))}
                <dt className="mt-2 text-ink-muted">{t('share.browser')}</dt>
                {state.urls.map((url) => (
                  <Copyable key={url} value={new URL('/books', url).href} />
                ))}
              </div>
            )}
            <div>
              <dt className="text-ink-muted">{t('share.user')}</dt>
              <Copyable key={state.user} value={state.user} />
            </div>
            <div>
              <dt className="text-ink-muted">{t('share.pin')}</dt>
              <Copyable key={state.pin} value={state.pin} />
              <p className="text-ink-muted">{t('share.pinNote')}</p>
            </div>
          </dl>
        )}
        {state.kind !== 'off' && (
          <div className="space-y-1">
            <p className="font-medium">{t('share.howTitle')}</p>
            <ul className="list-disc space-y-1 pl-5 text-ink-muted">
              <li>{t('share.sameWifi')}</li>
              <li>{t('share.koreader')}</li>
              <li>{t('share.moon')}</li>
            </ul>
          </div>
        )}
      </div>
    </Card>
  )
}

function Copyable({ value }: { value: string }) {
  const { t } = useTranslation()
  const [copied, setCopied] = useState(false)
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(value)
      setCopied(true)
    } catch {
      // no clipboard permission: the value stays selectable (select-all) to copy by hand
    }
  }
  return (
    <dd className="flex flex-wrap items-center gap-2">
      <span className="select-all break-all font-mono text-xs">{value}</span>
      <Button variant="quiet" size="sm" onClick={() => void copy()}>
        {copied ? t('share.copied') : t('share.copy')}
      </Button>
    </dd>
  )
}
