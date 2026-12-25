// Bookshelf ("Tủ sách"): one shelf per series, each volume a cover. Books and shelves are dragged
// where they belong (useShelfDrag), or put there from the "⋯" menus (Dialogs).
// Drop files anywhere in the window (or press "Add book") and a side sheet takes the details.
import { useQuery } from '@tanstack/react-query'
import { useEffect, useMemo, useRef, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { api, unwrap } from '../../api/client'
import { PlusIcon, SearchIcon } from '../../components/icons'
import { Menu, type MenuAt } from '../../components/Menu'
import { NotConnected } from '../../components/NotConnected'
import { Button, ErrorBox, Page } from '../../components/ui'
import { useBusyVolumes } from '../../lib/jobs/jobs'
import { notReady, useReadiness } from '../../lib/jobs/readiness'
import { LIBRARY_FILTERS, matchesLibraryFilter, type LibraryFilter } from '../../lib/jobs/status'
import type { Numbers } from '../../lib/library/arrange'
import { useDragView, type Target } from '../../lib/library/dragView'
import { movedTo, shelvesOf, span, type ShelfOf, type Volume } from '../../lib/library/shelves'
import { useLibraryView } from '../../lib/library/view'
import { matches } from '../../lib/text/search'
import { useRecent } from '../../lib/ui/recent'
import { useStable } from '../../lib/ui/stable'
import { NoticeBar, SelectionBar, ViewBar } from './Bars'
import { Dialogs, type Open } from './Dialogs'
import { EmptyLibrary, ShelvesSkeleton } from './Empty'
import { ACCEPT, ImportSheet } from './ImportSheet'
import { Removed } from './Removed'
import { Books, Shelf, type ShelfActions } from './Shelf'
import { useArrange } from './useArrange'
import { useShelfDrag } from './useShelfDrag'
import { useWindowDrop } from './useWindowDrop'

const NO_BOOKS: Volume[] = [] // one array, so an empty library does not look new every time
const NONE: ReadonlySet<number> = new Set()

export function Library() {
  const { t } = useTranslation()
  const [query, setQuery] = useState('')
  const [filter, setFilter] = useState<LibraryFilter>('all')
  const [files, setFiles] = useState<File[]>([])
  const [sheet, setSheet] = useState(false)
  const [added, setAdded] = useState<number | null>(null)
  const [picked, setPicked] = useState<ReadonlySet<number>>(NONE)
  const [lastPicked, setLastPicked] = useState(0)
  const [menu, setMenu] = useState<MenuAt | null>(null)
  const [dialog, setDialog] = useState<Open | null>(null)
  const picker = useRef<HTMLInputElement>(null)
  const room = useRef<HTMLDivElement>(null)
  const busy = useBusyVolumes()
  const { sort, layout, folded } = useLibraryView()
  const recent = useRecent()
  const volumes = useQuery({
    queryKey: ['volumes'],
    queryFn: async () => unwrap(await (await api()).GET('/api/v1/volumes')),
  })
  // A first run lands here: say before the first book that translating needs a key.
  const missing = notReady(useReadiness().data)

  const openWith = (chosen: File[]) => {
    setFiles(chosen)
    setSheet(true)
  }
  const dragging = useWindowDrop(openWith)

  const all = volumes.data ?? NO_BOOKS
  const arranging = useArrange(all)
  const shelves = useMemo(() => shelvesOf(all, sort, recent), [all, sort, recent])
  const { searched, shown, filterCounts, multi, lone } = useMemo(() => {
    const live = new Set(busy.split(','))
    const is = (v: Volume, f: LibraryFilter) => matchesLibraryFilter(v, live.has(String(v.id)), f)
    // Same matching as quick search: "ban dich" finds "Bản dịch".
    const searched = query.trim() ? all.filter((v) => matches(`${v.title} ${v.series_name}`, query)) : all
    const filterCounts = Object.fromEntries(
      LIBRARY_FILTERS.map((f) => [f, searched.filter((v) => is(v, f)).length]),
    ) as Record<LibraryFilter, number>
    const shown = new Set(searched.filter((v) => is(v, filter)).map((v) => v.id))
    // A series keeps its shelf however few of its volumes match.
    const multi = shelves
      .filter((s) => s.volumes.length > 1)
      .map((shelf) => ({ shelf, books: shelf.volumes.filter((v) => shown.has(v.id)) }))
      .filter(({ books }) => books.length > 0)
    const lone = shelves.filter((s) => s.volumes.length === 1 && shown.has(s.volumes[0].id)).map((s) => s.volumes[0])
    return { searched, shown, filterCounts, multi, lone }
  }, [all, busy, filter, query, shelves])
  const whole = shown.size === all.length // nothing is filtered out: the page shows every place

  // What is gone or hidden is not selected any more, wherever that came from.
  const selected = useMemo(() => {
    const left = [...picked].filter((id) => shown.has(id))
    return left.length === picked.size ? picked : new Set(left)
  }, [picked, shown])
  const clear = () => setPicked(NONE)
  const selecting = selected.size > 0
  useEffect(() => {
    if (!selecting) return
    const key = (e: KeyboardEvent) => {
      if (e.key === 'Escape' && !e.defaultPrevented && !document.querySelector('dialog[open]')) setPicked(NONE)
    }
    window.addEventListener('keydown', key)
    return () => window.removeEventListener('keydown', key)
  }, [selecting])

  const onSelect = useStable((id: number, range: boolean) => {
    const order = [...multi.flatMap(({ shelf, books }) => (folded.includes(shelf.id) ? [] : books)), ...lone].map((v) => v.id)
    const next = new Set(selected)
    if (range && selected.size > 0) span(order, lastPicked, id).forEach((v) => next.add(v))
    else if (!next.delete(id)) next.add(id)
    setPicked(next)
    setLastPicked(id)
  })
  const after = (change: Promise<boolean>) => void arranging.told(change.then((done) => done && clear()))
  const seriesSize = (id: number) => shelves.find((s) => s.id === id)?.volumes.length ?? 0
  const canDetach = (ids: ReadonlySet<number>) => all.some((v) => ids.has(v.id) && seriesSize(v.series_id) > 1)
  const detach = (ids: ReadonlySet<number>) =>
    after(arranging.detach(new Set(all.filter((v) => ids.has(v.id) && seriesSize(v.series_id) > 1).map((v) => v.id))))

  const onBookMenu = useStable((vol: Volume, x: number, y: number, from: HTMLElement) => {
    // On a selected book the menu is about all of them, as dragging is.
    const ids = selected.has(vol.id) ? selected : new Set([vol.id])
    const one = ids.size === 1
    setMenu({
      x,
      y,
      from,
      label: t('shelf.menuBook', { title: vol.title }),
      items: [
        ...(one ? [{ label: t('shelf.edit'), onPick: () => setDialog({ kind: 'edit', vol }) }] : []),
        { label: t('shelf.move'), onPick: () => setDialog({ kind: 'move', ids }) },
        ...(canDetach(ids) ? [{ label: t('shelf.detach'), onPick: () => detach(ids) }] : []),
        ...(one ? [{ label: t(selected.has(vol.id) ? 'shelf.unselect' : 'shelf.select'), onPick: () => onSelect(vol.id, false) }] : []),
        { label: t('library.remove'), danger: true, onPick: () => after(arranging.remove(ids)) },
      ],
    })
  })
  const onShelfMenu = useStable((shelf: ShelfOf, x: number, y: number, from: HTMLElement) => {
    const order = multi.map((m) => m.shelf.id)
    const at = order.indexOf(shelf.id)
    const step = (to: number) => ({
      disabled: !whole || to < 0 || to >= order.length,
      onPick: () => void arranging.told(arranging.order(movedTo(order, shelf.id, to))),
    })
    setMenu({
      x,
      y,
      from,
      label: t('shelf.menuSeries', { series: shelf.name }),
      items: [
        { label: t('shelf.rename'), onPick: () => setDialog({ kind: 'rename', shelf }) },
        { label: t('shelf.merge'), onPick: () => setDialog({ kind: 'merge', shelf }) },
        { label: t('shelf.selectAll'), onPick: () => setPicked(new Set([...selected, ...shelf.volumes.map((v) => v.id)])) },
        { label: t('shelf.up'), ...step(at - 1) },
        { label: t('shelf.down'), ...step(at + 1) },
      ],
    })
  })
  const actions = useMemo<ShelfActions>(() => ({ onSelect, onBookMenu, onShelfMenu }), [onSelect, onBookMenu, onShelfMenu])
  const closeMenu = useStable(() => setMenu(null))

  const onBooks = (target: Target, ids: ReadonlySet<number>, numbers: Numbers) => {
    if (target.kind === 'alone') return detach(ids)
    if (target.kind === 'pair') {
      const partner = all.find((v) => v.id === target.book)
      if (partner) setDialog({ kind: 'create', ids, target: partner })
      return
    }
    const to = shelves.find((s) => s.id === target.series)
    if (to) after(arranging.place(numbers, ids, to))
  }
  useShelfDrag(room, {
    shelves,
    selected,
    canOrder: whole,
    rows: layout === 'list',
    onBooks,
    onShelves: (ids) => void arranging.told(arranging.order(ids)),
  })
  const toLone = useDragView((v) => v.target?.kind === 'alone')

  return (
    <Page>
      <header className="mb-8 flex flex-wrap items-end justify-between gap-x-8 gap-y-4">
        <div className="min-w-0">
          <h1 className="text-display">{t('library.title')}</h1>
          <p className="mt-1 text-sm text-ink-muted">
            {all.length > 0 ? t('library.subtitle', { volumes: all.length, series: shelves.length }) : t('library.dropHint')}
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-3">
          {all.length > 0 && (
            <label className="relative block">
              <span className="sr-only">{t('library.search')}</span>
              <SearchIcon className="pointer-events-none absolute top-1/2 left-4 size-4 -translate-y-1/2 text-ink-muted" />
              <input
                type="search"
                value={query}
                onChange={(e) => setQuery(e.target.value)}
                placeholder={t('library.search')}
                className="h-11 w-64 rounded-full border border-line bg-paper-raised pr-4 pl-10 text-sm text-ink placeholder:text-ink-muted/70 focus:border-moss focus:outline-none focus-visible:outline-2 focus-visible:outline-focus"
              />
            </label>
          )}
          <Button onClick={() => picker.current?.click()}>
            <PlusIcon />
            {t('library.import')}
          </Button>
          <input
            ref={picker}
            type="file"
            multiple
            className="sr-only"
            tabIndex={-1}
            aria-label={t('library.file')}
            accept={ACCEPT}
            onChange={(e) => {
              const chosen = Array.from(e.target.files ?? [])
              e.target.value = '' // picking the same file again must fire onChange again
              if (chosen.length) openWith(chosen)
            }}
          />
        </div>
      </header>

      {all.length > 0 && <ViewBar filter={filter} counts={filterCounts} onFilter={setFilter} />}
      {missing.length > 0 && (
        <div className="mb-6">
          <NotConnected rows={missing} />
        </div>
      )}
      {volumes.isPending && <ShelvesSkeleton />}
      {volumes.isError && <ErrorBox error={volumes.error} onRetry={() => void volumes.refetch()} />}
      {volumes.data?.length === 0 && <EmptyLibrary onAdd={() => picker.current?.click()} />}
      {all.length > 0 && shown.size === 0 && (
        <div className="flex flex-wrap items-center gap-3 py-10 text-ink-muted">
          <p>{query.trim() && searched.length === 0 ? t('library.noMatch', { q: query.trim() }) : t('library.noFilterMatch')}</p>
          {query.trim() && (
            <Button variant="quiet" onClick={() => setQuery('')}>
              {t('library.clearSearch')}
            </Button>
          )}
          {filter !== 'all' && (
            <Button variant="quiet" onClick={() => setFilter('all')}>
              {t('library.clearFilter')}
            </Button>
          )}
        </div>
      )}

      <div ref={room} className="space-y-9">
        {multi.length > 0 && (
          <div className="flex flex-wrap items-start gap-x-14 gap-y-8">
            {multi.map(({ shelf, books }, i) => (
              <Shelf
                key={shelf.id}
                shelf={shelf}
                shown={books}
                index={i}
                folded={folded.includes(shelf.id)}
                canOrder={whole}
                layout={layout}
                selected={selected}
                added={added}
                actions={actions}
              />
            ))}
          </div>
        )}
        {lone.length > 0 && (
          <section
            data-loose
            aria-label={t('library.standalone')}
            className={`animate-rise stagger-${Math.min(multi.length, 7)} max-w-full min-w-0`}
          >
            {multi.length > 0 && (
              <header className="mb-4 flex flex-wrap items-baseline gap-x-3 gap-y-2 px-2">
                <h2 className="text-heading">{t('library.standalone')}</h2>
                <span className="text-xs text-ink-muted">{t('library.count', { count: lone.length })}</span>
              </header>
            )}
            <Books
              wide
              volumes={lone}
              layout={layout}
              selected={selected}
              added={added}
              actions={actions}
              className={toLone ? 'rounded-t-lg outline-2 outline-offset-8 outline-moss/45' : ''}
            />
          </section>
        )}
      </div>

      <Removed />

      {(selecting || arranging.notice) && (
        <div className="pointer-events-none sticky bottom-4 z-30 mt-8 flex flex-col items-center gap-2 max-[899px]:bottom-20">
          {arranging.notice && <NoticeBar notice={arranging.notice} onUndo={arranging.undo} onDismiss={arranging.dismiss} />}
          {selecting && (
            <SelectionBar
              count={selected.size}
              canDetach={canDetach(selected)}
              onMove={() => setDialog({ kind: 'move', ids: selected })}
              onDetach={() => detach(selected)}
              onRemove={() => after(arranging.remove(selected))}
              onClear={clear}
            />
          )}
        </div>
      )}
      {menu && <Menu at={menu} onClose={closeMenu} />}
      {dialog && (
        <Dialogs open={dialog} shelves={shelves} arranging={arranging} onClose={() => setDialog(null)} onDone={clear} />
      )}

      {/* Never blocks the keyboard: pointer-events none, and "Add book" is always there. */}
      {dragging && (
        <div className="pointer-events-none fixed inset-0 z-50 flex animate-fade-fast items-center justify-center bg-paper/90 p-8">
          <div className="flex size-full flex-col items-center justify-center gap-3 rounded-2xl border-2 border-dashed border-moss text-moss">
            <PlusIcon className="size-10" />
            <p className="text-heading">{t('library.dropHere')}</p>
          </div>
        </div>
      )}

      <ImportSheet
        open={sheet}
        files={files}
        onFiles={setFiles}
        onClose={() => setSheet(false)}
        onImported={(id) => {
          setSheet(false)
          setFiles([])
          setAdded(id)
        }}
      />
    </Page>
  )
}
