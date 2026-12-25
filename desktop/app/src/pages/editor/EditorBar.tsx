import { Link } from '@tanstack/react-router'
import type { ReactNode } from 'react'
import { useTranslation } from 'react-i18next'
import type { Schemas } from '../../api/client'
import { BookCover } from '../../components/BookCover'
import { ArrowLeftIcon } from '../../components/icons'

export type Mode = 'read' | 'side'

export type Chapter = Schemas['ChapterRow']
export type VolumeRow = Schemas['VolumeRow']

export function ModeSwitch({ mode, onChange }: { mode: Mode; onChange: (m: Mode) => void }) {
  const { t } = useTranslation()
  return (
    <div role="group" aria-label={t('reader.mode')} className="inline-flex rounded-full border border-line bg-paper p-1">
      {(['read', 'side'] as const).map((m) => (
        <button
          key={m}
          type="button"
          aria-pressed={mode === m}
          onClick={() => onChange(m)}
          className={`h-8 rounded-full px-3.5 text-[13px] font-medium transition-colors duration-150 ${mode === m ? 'bg-moss text-on-moss' : 'text-ink-muted hover:text-ink'}`}
        >
          {t(`reader.${m}`)}
        </button>
      ))}
    </div>
  )
}

/** The sticky top bar (§5.4): back to the volume, its cover, series · volume, chapter, tools. */
export function EditorBar({ vol, chapter, children }: { vol: VolumeRow; chapter: string | undefined; children: ReactNode }) {
  const { t } = useTranslation()
  return (
    // Opaque, no backdrop-blur: blurring what scrolls under it cost a full re-blur every frame.
    <div className="sticky top-0 z-10 border-b border-line bg-paper">
      <div className="mx-auto flex max-w-[1120px] flex-wrap items-center gap-x-4 gap-y-2 px-5 py-3 lg:px-12">
        <Link
          to="/v/$vid"
          params={{ vid: String(vol.id) }}
          aria-label={vol.title}
          className="-ml-2 inline-flex size-11 shrink-0 items-center justify-center rounded-full text-ink-muted hover:bg-paper-sunk hover:text-ink"
        >
          <ArrowLeftIcon />
        </Link>
        <BookCover volumeId={vol.id} bookHash={vol.source_sha256} seriesName={vol.series_name} ordinal={vol.ordinal} size="thumb" />
        <div className="min-w-0 flex-1 basis-40">
          <p className="truncate text-xs text-ink-muted">
            {vol.series_name} · {t('cover.volume', { n: vol.ordinal })}
          </p>
          <p className="truncate text-sm font-semibold">{chapter ?? t('editor.title')}</p>
        </div>
        <div className="flex flex-wrap items-center gap-3">{children}</div>
      </div>
    </div>
  )
}
