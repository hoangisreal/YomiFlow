// The header of a volume's sub-pages (Bible, Inbox, Tools): back to the volume,
// its cover thumb, series · volume, the page title, and the page's own action on the right.
// Shares the summary query with the volume page, so it costs no extra request there.
import { useQuery } from '@tanstack/react-query'
import { Link } from '@tanstack/react-router'
import type { ReactNode } from 'react'
import { useTranslation } from 'react-i18next'
import { api, unwrap } from '../api/client'
import { BookCover } from './BookCover'
import { ArrowLeftIcon } from './icons'
import { Overline } from './ui'

export function VolumeCrumb({ vid, title, actions }: { vid: number; title: string; actions?: ReactNode }) {
  const { t } = useTranslation()
  const summary = useQuery({
    queryKey: ['volume', vid, 'summary'],
    queryFn: async () => unwrap(await (await api()).GET('/api/v1/volumes/{vid}', { params: { path: { vid } } })),
  })
  const vol = summary.data?.volume
  return (
    <header className="mb-8 flex flex-wrap items-center gap-x-4 gap-y-3">
      <Link
        to="/v/$vid"
        params={{ vid: String(vid) }}
        aria-label={vol?.title ?? t('common.loading')}
        className="-ml-3 inline-flex size-11 shrink-0 items-center justify-center rounded-full text-ink-muted hover:bg-paper-sunk hover:text-ink"
      >
        <ArrowLeftIcon />
      </Link>
      {vol && <BookCover volumeId={vid} bookHash={vol.source_sha256} seriesName={vol.series_name} ordinal={vol.ordinal} size="thumb" />}
      <div className="min-w-0 flex-1 basis-48">
        {vol && (
          <Overline>
            {vol.series_name} · {t('cover.volume', { n: vol.ordinal })}
          </Overline>
        )}
        <h1 className="text-title">{title}</h1>
      </div>
      {actions && <div className="flex flex-wrap items-center gap-2">{actions}</div>}
    </header>
  )
}
