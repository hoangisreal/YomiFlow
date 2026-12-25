// Bookshelf ("Tủ sách"): one shelf per series, each volume a cover.
// Drop books anywhere in the window (or press "Add book") and a side sheet takes the details.
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useEffect, useMemo, useRef, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { api, unwrap } from '../../api/client'
import { PlusIcon, SearchIcon } from '../../components/icons'
import { NotConnected } from '../../components/NotConnected'
import { Button, ErrorBox, Page } from '../../components/ui'
import { useBusyVolumes } from '../../lib/jobs/jobs'
import { notReady, useReadiness } from '../../lib/jobs/readiness'
import { byRecent, useRecent } from '../../lib/ui/recent'
import { matches } from '../../lib/text/search'
import { matchesLibraryFilter, type LibraryFilter } from '../../lib/jobs/status'
import { ACCEPT, ImportSheet } from './ImportSheet'
import { Shelf, ShelfBook, type Volume } from './Shelf'

const NO_BOOKS: Volume[] = [] // one array, so an empty library does not look new every time
const FILTERS: readonly LibraryFilter[] = ['all', 'active', 'issues', 'done']

export function Library() {
  const { t } = useTranslation()
  const [query, setQuery] = useState('')
  const [filter, setFilter] = useState<LibraryFilter>('all')
  const [files, setFiles] = useState<File[]>([])
  const [sheet, setSheet] = useState(false)
  const [added, setAdded] = useState<number | null>(null)
  const picker = useRef<HTMLInputElement>(null)
  const busy = useBusyVolumes()
  const volumes = useQuery({
    queryKey: ['volumes'],
    queryFn: async () => unwrap(await (await api()).GET('/api/v1/volumes')),
  })
  // A first run lands here: say before the first book that translating needs a key.
  const missing = notReady(useReadiness().data)

  const openWith = (picked: File[]) => {
    setFiles(picked)
    setSheet(true)
  }
  const dragging = useWindowDrop(openWith)

  const all = volumes.data ?? NO_BOOKS
  const recent = useRecent()
  const { searched, shown, filterCounts, multiShelves, standaloneVols } = useMemo(() => {
    const live = new Set(busy.split(','))
    const is = (v: Volume, f: LibraryFilter) => matchesLibraryFilter(v, live.has(String(v.id)), f)
    // Same matching as quick search: "ban dich" finds "Bản dịch".
    const searched = query.trim() ? all.filter((v) => matches(`${v.title} ${v.series_name}`, query)) : all
    const filterCounts = Object.fromEntries(
      FILTERS.map((f) => [f, searched.filter((v) => is(v, f)).length]),
    ) as Record<LibraryFilter, number>
    const shown = searched.filter((v) => is(v, filter))
    const bySeries = new Map<string, Volume[]>()
    for (const v of shown) {
      const shelf = bySeries.get(v.series_name)
      if (shelf) shelf.push(v)
      else bySeries.set(v.series_name, [v])
    }
    // The series opened last comes first (§4.6); the rest by name.
    const allShelves = byRecent([...bySeries.entries()], recent)
    return {
      searched,
      shown,
      filterCounts,
      multiShelves: allShelves.filter(([, vols]) => vols.length > 1),
      standaloneVols: allShelves.filter(([, vols]) => vols.length === 1).flatMap(([, vols]) => vols),
    }
  }, [all, busy, filter, query, recent])
  const seriesCount = new Set(all.map((v) => v.series_name)).size

  return (
    <Page>
      <header className="mb-8 flex flex-wrap items-end justify-between gap-x-8 gap-y-4">
        <div className="min-w-0">
          <h1 className="text-display">{t('library.title')}</h1>
          <p className="mt-1 text-sm text-ink-muted">
            {all.length > 0
              ? t('library.subtitle', { volumes: all.length, series: seriesCount })
              : t('library.dropHint')}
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
              const picked = Array.from(e.target.files ?? [])
              e.target.value = '' // picking the same file again must fire onChange again
              if (picked.length) openWith(picked)
            }}
          />
        </div>
      </header>

      {all.length > 0 && (
        <div role="group" aria-label={t('library.title')} className="mb-6 flex flex-wrap gap-2">
          {FILTERS.map((id) => {
            const active = filter === id
            return (
              <button
                key={id}
                type="button"
                aria-pressed={active}
                onClick={() => setFilter(id)}
                className={`inline-flex h-8 items-center gap-1.5 rounded-full border px-3.5 text-[13px] font-medium transition-colors duration-150 ${
                  active
                    ? 'border-moss bg-moss text-on-moss'
                    : 'border-line bg-paper-raised text-ink-muted hover:bg-paper-sunk hover:text-ink'
                }`}
              >
                <span>{t(`library.filters.${id}`)}</span>
                <span className={`text-xs tabular-nums ${active ? 'opacity-85' : 'text-ink-muted'}`}>{filterCounts[id]}</span>
              </button>
            )
          })}
        </div>
      )}
      {missing.length > 0 && (
        <div className="mb-6">
          <NotConnected rows={missing} />
        </div>
      )}
      {volumes.isPending && <ShelvesSkeleton />}
      {volumes.isError && <ErrorBox error={volumes.error} onRetry={() => void volumes.refetch()} />}
      {volumes.data?.length === 0 && <EmptyLibrary onAdd={() => picker.current?.click()} />}
      {all.length > 0 && shown.length === 0 && (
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

      <div className="space-y-9">
        {multiShelves.length > 0 && (
          <div className="flex flex-wrap items-start gap-x-14 gap-y-8">
            {multiShelves.map(([series, vols], i) => (
              <Shelf key={series} series={series} volumes={vols} index={i} added={added} />
            ))}
          </div>
        )}
        {standaloneVols.length > 0 && (
          <section
            aria-label={t('library.standalone')}
            className={`animate-rise stagger-${Math.min(multiShelves.length, 7)} max-w-full min-w-0`}
          >
            {multiShelves.length > 0 && (
              <header className="mb-4 flex flex-wrap items-baseline gap-x-3 gap-y-2 px-2">
                <h2 className="text-heading">{t('library.standalone')}</h2>
                <span className="text-xs text-ink-muted">{t('library.count', { count: standaloneVols.length })}</span>
              </header>
            )}
            <ul className="grid grid-cols-[repeat(auto-fill,minmax(120px,1fr))] gap-x-6 gap-y-7 border-b-[3px] border-shelf px-2 pb-4 shadow-shelf">
              {standaloneVols.map((v) => (
                <li key={v.id}>
                  <ShelfBook vol={v} fresh={v.id === added} showSeries={v.series_name !== v.title} />
                </li>
              ))}
            </ul>
          </section>
        )}
      </div>

      <Removed />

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

/** "Đã gỡ": removed volumes (nothing was deleted), each with a Restore button. Hidden when empty. */
function Removed() {
  const { t } = useTranslation()
  const qc = useQueryClient()
  const [open, setOpen] = useState(false)
  const removed = useQuery({
    queryKey: ['volumes', 'removed'],
    queryFn: async () => unwrap(await (await api()).GET('/api/v1/volumes/removed')),
  })
  const restore = useMutation({
    mutationFn: async (vid: number) =>
      unwrap(await (await api()).POST('/api/v1/volumes/{vid}/restore', { params: { path: { vid } } })),
    onSuccess: () => void qc.invalidateQueries({ queryKey: ['volumes'] }),
  })
  const rows = removed.data ?? []
  if (rows.length === 0) return null
  return (
    <section className="mt-12 border-t border-line pt-4">
      <button
        type="button"
        aria-expanded={open}
        onClick={() => setOpen(!open)}
        className="flex min-h-11 items-center gap-2 text-sm font-medium text-ink-muted hover:text-ink"
      >
        {t('library.removed', { count: rows.length })} {open ? '−' : '+'}
      </button>
      {open && (
        <ul className="mt-2 divide-y divide-line text-sm">
          {rows.map((v) => (
            <li key={v.id} className="flex flex-wrap items-center justify-between gap-3 py-2">
              <span>
                <span className="font-medium">{v.series_name}</span> · T{v.ordinal} · {v.title}
              </span>
              <Button size="sm" variant="ghost" disabled={restore.isPending} onClick={() => restore.mutate(v.id)}>
                {t('library.restore')}
              </Button>
            </li>
          ))}
        </ul>
      )}
      {restore.isError && <ErrorBox error={restore.error} />}
    </section>
  )
}

function ShelvesSkeleton() {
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

function EmptyLibrary({ onAdd }: { onAdd: () => void }) {
  const { t } = useTranslation()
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
      <Button onClick={onAdd}>
        <PlusIcon />
        {t('library.import')}
      </Button>
    </div>
  )
}

/** True while files are dragged over the window; calls onDrop with the dropped files. */
function useWindowDrop(onDrop: (files: File[]) => void): boolean {
  const [over, setOver] = useState(false)
  const latest = useRef(onDrop)
  useEffect(() => {
    latest.current = onDrop
  })
  useEffect(() => {
    let depth = 0 // dragenter/leave fire for every child crossed
    const hasFiles = (e: DragEvent) => Boolean(e.dataTransfer?.types.includes('Files'))
    const enter = (e: DragEvent) => {
      if (!hasFiles(e)) return
      depth += 1
      setOver(true)
    }
    const leave = (e: DragEvent) => {
      if (!hasFiles(e)) return
      depth = Math.max(0, depth - 1)
      if (depth === 0) setOver(false)
    }
    const overFn = (e: DragEvent) => {
      if (hasFiles(e)) e.preventDefault() // allows the drop; otherwise the WebView opens the file
    }
    const drop = (e: DragEvent) => {
      if (!hasFiles(e)) return
      e.preventDefault()
      depth = 0
      setOver(false)
      const dropped = Array.from(e.dataTransfer?.files ?? [])
      if (dropped.length) latest.current(dropped)
    }
    window.addEventListener('dragenter', enter)
    window.addEventListener('dragleave', leave)
    window.addEventListener('dragover', overFn)
    window.addEventListener('drop', drop)
    return () => {
      window.removeEventListener('dragenter', enter)
      window.removeEventListener('dragleave', leave)
      window.removeEventListener('dragover', overFn)
      window.removeEventListener('drop', drop)
    }
  }, [])
  return over
}
