// One shelf (a series) and one book on it, as a cover or as a line of the list. Dragging is
// useShelfDrag: it finds them by data-shelf, data-book and data-drag.
import { Link } from '@tanstack/react-router'
import { memo, useEffect, useRef, type MouseEvent } from 'react'
import { useTranslation } from 'react-i18next'
import { BookCover } from '../../components/BookCover'
import { CheckIcon, ChevronDownIcon, ChevronRightIcon, MoreIcon } from '../../components/icons'
import { Button, StatusChip } from '../../components/ui'
import { useVolumeJob } from '../../lib/jobs/jobs'
import { volumeStatus } from '../../lib/jobs/status'
import { bookLook, useDragView, type BookLook } from '../../lib/library/dragView'
import type { ShelfOf, Volume } from '../../lib/library/shelves'
import { toggleFolded, type LibraryView } from '../../lib/library/view'
import { QueueButton, QueueNote } from './QueueButton'

/** What a book or a shelf can ask of the page; every function keeps its identity. */
export interface ShelfActions {
  onSelect: (id: number, range: boolean) => void
  onBookMenu: (vol: Volume, x: number, y: number, from: HTMLElement) => void
  onShelfMenu: (shelf: ShelfOf, x: number, y: number, from: HTMLElement) => void
}

interface Shown {
  layout: LibraryView['layout']
  selected: ReadonlySet<number>
  added: number | null
  actions: ShelfActions
}

export const Shelf = memo(function Shelf({
  shelf,
  shown,
  index,
  folded,
  canOrder,
  ...rest
}: Shown & { shelf: ShelfOf; shown: Volume[]; index: number; folded: boolean; canOrder: boolean }) {
  const { t } = useTranslation()
  const look = useDragView((v) =>
    v.shelf === shelf.id
      ? 'dragged'
      : v.shelfBefore === shelf.id
        ? 'before'
        : v.shelfAfter === shelf.id
          ? 'after'
          : v.target?.kind === 'shelf' && v.target.series === shelf.id
            ? 'target'
            : '',
  )
  const { actions } = rest
  return (
    <section
      aria-label={shelf.name}
      data-shelf={shelf.id}
      className={`relative animate-rise stagger-${Math.min(index, 7)} max-w-full min-w-0 transition-opacity duration-150 ${look === 'dragged' ? 'opacity-35' : ''} ${rest.layout === 'list' ? 'w-full' : ''}`}
    >
      {(look === 'before' || look === 'after') && (
        <span
          aria-hidden
          className={`absolute inset-y-0 w-1 rounded-full bg-moss ${look === 'before' ? '-left-5 max-md:-left-3' : '-right-5 max-md:-right-3'}`}
        />
      )}
      <header
        className="mb-4 flex flex-wrap items-center gap-x-3 gap-y-2 px-2"
        onContextMenu={(e) => {
          e.preventDefault()
          actions.onShelfMenu(shelf, e.clientX, e.clientY, e.currentTarget)
        }}
      >
        <span className="flex min-w-0 items-center gap-1">
          <button
            type="button"
            aria-expanded={!folded}
            aria-label={t(folded ? 'shelf.unfold' : 'shelf.fold', { series: shelf.name })}
            onClick={() => toggleFolded(shelf.id)}
            className="-ml-2 flex size-7 shrink-0 items-center justify-center rounded-full text-ink-muted hover:bg-paper-sunk hover:text-ink"
          >
            {folded ? <ChevronRightIcon /> : <ChevronDownIcon />}
          </button>
          <h2
            data-drag={canOrder ? '' : undefined}
            className={`min-w-0 text-heading ${canOrder ? 'cursor-grab touch-manipulation select-none' : ''}`}
          >
            {shelf.name}
          </h2>
        </span>
        <span className="text-xs text-ink-muted">{t('library.count', { count: shown.length })}</span>
        <QueueButton seriesId={shelf.id} volumes={shelf.volumes} />
        <Button
          variant="quiet"
          size="icon"
          aria-haspopup="menu"
          aria-label={t('shelf.menuSeries', { series: shelf.name })}
          onClick={(e) => openUnder(e, (x, y, from) => actions.onShelfMenu(shelf, x, y, from))}
        >
          <MoreIcon />
        </Button>
      </header>
      {!folded && (
        <Books {...rest} volumes={shown} className={look === 'target' ? 'rounded-t-lg outline-2 outline-offset-8 outline-moss/45' : ''} />
      )}
      {folded && look === 'target' && <div className="mx-2 h-1 rounded-full bg-moss" />}
      <QueueNote volumes={shelf.volumes} />
    </section>
  )
})

/** The books of a shelf, or the lone ones (`wide`: spread over the page). */
export function Books({
  volumes,
  layout,
  selected,
  added,
  actions,
  wide = false,
  className = '',
}: Shown & { volumes: Volume[]; wide?: boolean; className?: string }) {
  const frame =
    layout === 'list'
      ? 'flex flex-col border-b-[3px] border-shelf px-2 shadow-shelf'
      : wide
        ? 'grid grid-cols-[repeat(auto-fill,minmax(120px,1fr))] gap-x-6 gap-y-7 border-b-[3px] border-shelf px-2 pb-4 shadow-shelf'
        : 'flex flex-wrap gap-7 border-b-[3px] border-shelf px-2 pb-3.5 shadow-shelf'
  return (
    <ul className={`${frame} ${className}`}>
      {volumes.map((v) => (
        <ShelfBook
          key={v.id}
          vol={v}
          list={layout === 'list'}
          fresh={v.id === added}
          showSeries={wide && v.series_name !== v.title}
          selected={selected.has(v.id)}
          selecting={selected.size > 0}
          actions={actions}
        />
      ))}
    </ul>
  )
}

const GRID_LOOK: Record<BookLook, string> = {
  still: '',
  dragged: 'opacity-35',
  pair: 'scale-105',
  before: 'translate-x-2',
  after: '-translate-x-2',
  last: '-translate-x-2',
}
const LIST_LOOK: Record<BookLook, string> = { ...GRID_LOOK, pair: 'bg-moss/10', before: '', after: '', last: '' }

/** Memoised: the shelf renders again whenever any job moves on, its other books do not. */
const ShelfBook = memo(function ShelfBook({
  vol,
  list,
  fresh,
  showSeries,
  selected,
  selecting,
  actions,
}: {
  vol: Volume
  list: boolean
  fresh: boolean
  showSeries: boolean
  selected: boolean
  selecting: boolean
  actions: ShelfActions
}) {
  const { t } = useTranslation()
  const job = useVolumeJob(vol.id)
  const status = volumeStatus(vol, job, t)
  const look = useDragView((v) => bookLook(v, vol.id))
  const number = useDragView((v) => (v.dragged.has(vol.id) ? undefined : v.numbers.get(vol.id)))
  const ref = useRef<HTMLAnchorElement>(null)
  useEffect(() => {
    if (fresh) ref.current?.scrollIntoView({ block: 'nearest', behavior: 'smooth' })
  }, [fresh])
  const onClick = (e: MouseEvent<HTMLAnchorElement>) => {
    if (selecting || e.ctrlKey || e.metaKey || e.shiftKey) {
      e.preventDefault()
      return actions.onSelect(vol.id, e.shiftKey)
    }
    // Only the clicked cover carries the shared view-transition name (one per page at a time),
    // so it is the one that grows into the volume page's hero cover (§7).
    e.currentTarget.querySelector('[data-cover]')?.classList.add('vt-cover')
  }
  const mark = look === 'before' || look === 'last' || (list && look === 'pair')
  const tools = selecting || selected ? '' : 'opacity-0 group-data-hover/book:opacity-100 focus-visible:opacity-100'

  return (
    <li
      data-book={vol.id}
      data-drag
      onContextMenu={(e) => {
        e.preventDefault()
        actions.onBookMenu(vol, e.clientX, e.clientY, ref.current ?? e.currentTarget)
      }}
      className={`group/book relative touch-manipulation transition duration-150 ease-out-soft select-none ${list ? `flex items-center gap-2 border-t border-line py-2 first:border-t-0 ${LIST_LOOK[look]}` : GRID_LOOK[look]}`}
    >
      {mark && (
        <span
          aria-hidden
          className={`absolute rounded-full bg-moss ${list ? `inset-x-0 h-[3px] ${look === 'last' ? 'bottom-0' : 'top-0'}` : `top-0 h-[156px] w-[3px] md:h-[180px] ${look === 'last' ? 'left-[120px] md:left-[136px]' : '-left-4'}`}`}
        />
      )}
      <Link
        ref={ref}
        to="/v/$vid"
        params={{ vid: String(vol.id) }}
        draggable={false}
        onClick={onClick}
        className={`group rounded-md outline-offset-4 ${list ? 'flex min-w-0 flex-1 items-center gap-4' : 'block w-[104px] md:w-[120px]'} ${fresh ? 'animate-rise' : ''}`}
      >
        <div
          data-cover
          className={
            list
              ? 'rounded'
              : `transition duration-250 ease-out-soft group-data-hover/book:-translate-y-1.5 group-data-hover/book:-rotate-[1.5deg] group-focus-visible:-translate-y-1.5 group-focus-visible:-rotate-[1.5deg] [&>div]:transition-shadow [&>div]:duration-250 group-data-hover/book:[&>div]:shadow-cover-lift group-focus-visible:[&>div]:shadow-cover-lift ${selected || look === 'pair' ? 'cover-radius outline-3 outline-offset-2 outline-moss' : ''}`
          }
        >
          <BookCover
            volumeId={vol.id}
            bookHash={vol.source_sha256}
            seriesName={vol.series_name}
            ordinal={vol.ordinal}
            hasCover={vol.has_cover}
            size={list ? 'thumb' : 'shelf'}
          />
        </div>
        {list ? (
          <span className="flex min-w-0 flex-1 flex-wrap items-center gap-x-4 gap-y-0.5">
            <span className="w-16 shrink-0 text-[13px] text-ink-muted tabular-nums">{t('cover.volume', { n: number ?? vol.ordinal })}</span>
            <span className="min-w-40 flex-1">
              <span className="line-clamp-2 text-sm font-medium" title={vol.title}>{vol.title}</span>
              {showSeries && <span className="block truncate text-xs text-ink-muted">{vol.series_name}</span>}
            </span>
            <StatusChip tone={status.tone} plain>
              {status.label}
            </StatusChip>
          </span>
        ) : (
          <>
            {/* Accessible name: "{title}, {volume}, {status}" (§4.6). */}
            {showSeries && <p className="mt-2 truncate text-[11px] font-medium text-ink-muted">{vol.series_name}</p>}
            <p className={`${showSeries ? 'mt-0.5' : 'mt-2.5'} line-clamp-2 text-[13px] leading-[18px] font-medium`} title={vol.title}>
              {/* First, or a long title hides it; the accessible name has it after the title. */}
              <span aria-hidden className="text-ink-muted">{t('cover.volume', { n: vol.ordinal })} · </span>
              {vol.title}
            </p>
            <span className="sr-only">, {t('cover.volume', { n: vol.ordinal })}, </span>
            <StatusChip tone={status.tone} plain className="mt-0.5">
              {status.label}
            </StatusChip>
          </>
        )}
      </Link>
      {number !== undefined && !list && (
        <span className="absolute top-[124px] left-2 animate-fade-fast rounded-full bg-moss px-2.5 text-xs leading-6 font-semibold text-on-moss md:top-[148px]">
          {t('cover.volume', { n: number })}
        </span>
      )}
      <button
        type="button"
        role="checkbox"
        aria-checked={selected}
        aria-label={t('shelf.selectBook', { title: vol.title })}
        onClick={(e) => actions.onSelect(vol.id, e.shiftKey)}
        className={`flex size-7 items-center justify-center rounded-full border transition-opacity duration-150 ${list ? 'order-first shrink-0' : 'absolute top-1.5 left-2.5'} ${selected ? 'border-moss bg-moss text-on-moss' : 'border-line bg-paper-raised/95 text-transparent hover:text-ink-muted'} ${tools}`}
      >
        <CheckIcon />
      </button>
      <button
        type="button"
        aria-haspopup="menu"
        aria-label={t('shelf.menuBook', { title: vol.title })}
        onClick={(e) => openUnder(e, (x, y, from) => actions.onBookMenu(vol, x, y, from))}
        className={`flex size-7 items-center justify-center rounded-full border border-line bg-paper-raised/95 text-ink-muted transition-opacity duration-150 hover:text-ink ${list ? 'shrink-0' : 'absolute top-1.5 left-[70px] md:left-[86px]'} ${list ? '' : 'opacity-0 group-data-hover/book:opacity-100 focus-visible:opacity-100'}`}
      >
        <MoreIcon />
      </button>
    </li>
  )
})

function openUnder(e: MouseEvent<HTMLElement>, open: (x: number, y: number, from: HTMLElement) => void): void {
  const box = e.currentTarget.getBoundingClientRect()
  open(box.left, box.bottom + 4, e.currentTarget)
}
