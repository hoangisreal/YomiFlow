import { Link } from '@tanstack/react-router'
import { memo, useEffect, useRef, type MouseEvent } from 'react'
import { useTranslation } from 'react-i18next'
import type { Schemas } from '../../api/client'
import { BookCover } from '../../components/BookCover'
import { StatusChip } from '../../components/ui'
import { useVolumeJob } from '../../lib/jobs/jobs'
import { volumeStatus } from '../../lib/jobs/status'
import { QueueButton, QueueNote } from './QueueButton'

export type Volume = Schemas['VolumeCard']

export function Shelf({ series, volumes, index, added }: { series: string; volumes: Volume[]; index: number; added: number | null }) {
  const { t } = useTranslation()
  return (
    <section aria-label={series} className={`animate-rise stagger-${Math.min(index, 7)} max-w-full min-w-0`}>
      <header className="mb-4 flex flex-wrap items-baseline gap-x-3 gap-y-2 px-2">
        <h2 className="text-heading">{series}</h2>
        <span className="text-xs text-ink-muted">{t('library.count', { count: volumes.length })}</span>
        {volumes.length > 1 && volumes[0] && <QueueButton seriesId={volumes[0].series_id} volumes={volumes} />}
      </header>
      <ul className="flex flex-wrap gap-7 border-b-[3px] border-shelf px-2 pb-3.5 shadow-shelf">
        {[...volumes]
          .sort((a, b) => a.ordinal - b.ordinal)
          .map((v) => (
            <li key={v.id}>
              <ShelfBook vol={v} fresh={v.id === added} />
            </li>
          ))}
      </ul>
      <QueueNote volumes={volumes} />
    </section>
  )
}

/** Memoised: the shelf renders again whenever any job moves on, its other books do not. */
export const ShelfBook = memo(function ShelfBook({ vol, fresh, showSeries = false }: { vol: Volume; fresh: boolean; showSeries?: boolean }) {
  const { t } = useTranslation()
  const job = useVolumeJob(vol.id)
  const status = volumeStatus(vol, job, t)
  const ref = useRef<HTMLAnchorElement>(null)
  useEffect(() => {
    if (fresh) ref.current?.scrollIntoView({ block: 'nearest', behavior: 'smooth' })
  }, [fresh])
  // Only the clicked cover carries the shared view-transition name (one per page at a time),
  // so it is the one that grows into the volume page's hero cover (§7).
  const onClick = (e: MouseEvent<HTMLAnchorElement>) =>
    e.currentTarget.querySelector('[data-cover]')?.classList.add('vt-cover')

  return (
    <Link
      ref={ref}
      to="/v/$vid"
      params={{ vid: String(vol.id) }}
      onClick={onClick}
      className={`group block w-[104px] rounded-md outline-offset-4 md:w-[120px] ${fresh ? 'animate-rise' : ''}`}
    >
      <div
        data-cover
        className="transition duration-250 ease-out-soft group-hover:-translate-y-1.5 group-hover:-rotate-[1.5deg] group-focus-visible:-translate-y-1.5 group-focus-visible:-rotate-[1.5deg] [&>div]:transition-shadow [&>div]:duration-250 group-hover:[&>div]:shadow-cover-lift group-focus-visible:[&>div]:shadow-cover-lift"
      >
        <BookCover volumeId={vol.id} seriesName={vol.series_name} ordinal={vol.ordinal} hasCover={vol.has_cover} size="shelf" />
      </div>
      {/* Accessible name: "{title}, {volume}, {status}" (§4.6). */}
      {showSeries && <p className="mt-2 truncate text-[11px] font-medium text-ink-muted">{vol.series_name}</p>}
      <p className={`${showSeries ? 'mt-0.5' : 'mt-2.5'} line-clamp-2 text-[13px] leading-[18px] font-medium`}>{vol.title}</p>
      <span className="sr-only">, {t('cover.volume', { n: vol.ordinal })}, </span>
      <StatusChip tone={status.tone} plain className="mt-0.5">
        {status.label}
      </StatusChip>
    </Link>
  )
})
