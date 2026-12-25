// The shelf before it has books: still loading, or none yet.
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { Link, useNavigate } from '@tanstack/react-router'
import { useTranslation } from 'react-i18next'
import { api, unwrap } from '../../api/client'
import { PlusIcon } from '../../components/icons'
import { Button, ErrorBox } from '../../components/ui'

export function ShelvesSkeleton() {
  return (
    <div className="flex flex-wrap gap-x-14 gap-y-8" aria-hidden>
      {[0, 1].map((s) => (
        <div key={s}>
          <div className="shimmer mb-4 ml-2 h-6 w-40 rounded" />
          <div className="flex gap-7 border-b-[3px] border-shelf px-2 pb-3.5">
            {[0, 1, 2].map((b) => (
              <div key={b} className="shimmer cover-radius aspect-[2/3] w-[104px] md:w-[120px]" />
            ))}
          </div>
        </div>
      ))}
    </div>
  )
}

const WAYS = ['api', 'local', 'plan'] as const

/** What translating will take, for a reader with no AI connected. To know, not to settle now. */
function Ways() {
  const { t } = useTranslation()
  return (
    <section aria-labelledby="ways" className="mt-6 w-full max-w-3xl border-t border-line pt-6 text-left text-sm">
      <h2 id="ways" className="font-medium">{t('library.ways.title')}</h2>
      <dl className="mt-3 grid gap-x-8 gap-y-4 md:grid-cols-3">
        {WAYS.map((way) => (
          <div key={way}>
            <dt className="font-medium">{t(`library.ways.${way}`)}</dt>
            <dd className="mt-1 text-ink-muted">{t(`library.ways.${way}Hint`)}</dd>
          </div>
        ))}
      </dl>
      <p className="mt-4 text-ink-muted">{t('library.ways.ask')}</p>
      <Link to="/settings" className="mt-3 inline-block font-medium text-moss underline underline-offset-4">
        {t('connect.open')} →
      </Link>
    </section>
  )
}

/** The first page of a new reader: their own book, or the sample to look around in, before any set-up. */
export function EmptyLibrary({ onAdd, connected }: { onAdd: () => void; connected: boolean }) {
  const { t } = useTranslation()
  const qc = useQueryClient()
  const navigate = useNavigate()
  const sample = useMutation({
    mutationFn: async () => unwrap(await (await api()).POST('/api/v1/imports/sample')),
    onSuccess: (made) => {
      void qc.invalidateQueries({ queryKey: ['volumes'] })
      void navigate({ to: '/v/$vid', params: { vid: String(made.volume_id) } })
    },
  })
  return (
    <div className="flex flex-col items-center gap-5 py-16 text-center">
      <svg viewBox="0 0 160 110" className="w-40 text-shelf" aria-hidden>
        <rect x="34" y="22" width="22" height="78" rx="2" fill="#3E4A63" transform="rotate(-6 45 100)" />
        <rect x="62" y="16" width="20" height="84" rx="2" fill="#2F5550" />
        <rect x="86" y="26" width="24" height="74" rx="2" fill="#A35A5A" transform="rotate(8 98 100)" />
        <rect x="14" y="100" width="132" height="4" rx="2" fill="currentColor" />
      </svg>
      <div>
        <p className="text-heading">{t('library.emptyTitle')}</p>
        <p className="mt-2 max-w-sm text-ink-muted">{t('library.empty')}</p>
      </div>
      <div className="flex flex-wrap justify-center gap-3">
        <Button onClick={onAdd}>
          <PlusIcon />
          {t('library.import')}
        </Button>
        <Button
          variant="ghost"
          aria-describedby="sample-hint"
          disabled={sample.isPending}
          pending={sample.isPending}
          onClick={() => sample.mutate()}
        >
          {t('library.sample')}
        </Button>
      </div>
      <p id="sample-hint" className="max-w-md text-sm text-ink-muted">{t('library.sampleHint')}</p>
      {sample.isError && <ErrorBox error={sample.error} />}
      {!connected && <Ways />}
    </div>
  )
}
