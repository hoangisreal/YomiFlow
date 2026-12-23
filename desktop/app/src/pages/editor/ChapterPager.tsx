import { Link } from '@tanstack/react-router'
import { useTranslation } from 'react-i18next'
import { ChevronLeftIcon, ChevronRightIcon } from '../../components/icons'
import { plainChapterTitle } from '../../lib/jobs/volume'
import type { Chapter } from './EditorBar'

export function ChapterPager({
  vid,
  prev,
  next,
  onMove,
}: {
  vid: number
  prev: Chapter | undefined
  next: Chapter | undefined
  onMove: () => void
}) {
  const { t } = useTranslation()
  if (!prev && !next) return null
  return (
    <div className="mt-8 flex flex-wrap items-center justify-between gap-3 border-t border-line pt-5">
      {prev ? (
        <Link
          to="/v/$vid/editor"
          params={{ vid: String(vid) }}
          search={{ chapter: prev.id }}
          onClick={onMove}
          className="inline-flex h-10 max-w-full items-center gap-2 rounded-full border border-line px-4 text-sm font-medium text-ink hover:bg-paper-sunk"
        >
          <ChevronLeftIcon className="size-4 shrink-0" />
          <span className="truncate">{t('reader.prevChapter')}: {plainChapterTitle(prev.title) || `#${prev.ordinal}`}</span>
        </Link>
      ) : (
        <span />
      )}
      {next && (
        <Link
          to="/v/$vid/editor"
          params={{ vid: String(vid) }}
          search={{ chapter: next.id }}
          onClick={onMove}
          className="inline-flex h-10 max-w-full items-center gap-2 rounded-full border border-line px-4 text-sm font-medium text-ink hover:bg-paper-sunk"
        >
          <span className="truncate">{t('reader.nextChapter')}: {plainChapterTitle(next.title) || `#${next.ordinal}`}</span>
          <ChevronRightIcon className="size-4 shrink-0" />
        </Link>
      )}
    </div>
  )
}
