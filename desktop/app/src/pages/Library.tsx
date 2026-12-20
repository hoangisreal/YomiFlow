// Bookshelf ("Tủ sách"): one shelf per series, each volume a cover.
// Drop books anywhere in the window (or press "Add book") and a side sheet takes the details.
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Link } from '@tanstack/react-router'
import { useEffect, useRef, useState, type FormEvent, type MouseEvent } from 'react'
import { useTranslation } from 'react-i18next'
import { api, unwrap, upload, type Schemas } from '../api/client'
import { BookCover } from '../components/BookCover'
import { PlusIcon, SearchIcon, XIcon } from '../components/icons'
import { NotConnected } from '../components/NotConnected'
import { Button, ErrorBox, INPUT, Page, SELECT, StatusChip } from '../components/ui'
import { useConfirm } from '../lib/confirm'
import { usd } from '../lib/format'
import { ACTIVE, useJobs, useVolumeJob } from '../lib/jobs'
import { jobMessage } from '../lib/outcome'
import { notReady, useReadiness, type StageReadiness } from '../lib/readiness'
import { byRecent, useRecent } from '../lib/recent'
import { matches } from '../lib/search'
import { latestQueueJob, queueQuestions, queueStop } from '../lib/seriesQueue'
import { matchesLibraryFilter, volumeStatus, type LibraryFilter } from '../lib/status'

const ACCEPT = '.epub,.txt,.mobi,.azw3,.docx,.fb2,.odt,.rtf'
const FILTERS: readonly LibraryFilter[] = ['all', 'active', 'issues', 'done']
type Volume = Schemas['VolumeCard']

export function Library() {
  const { t } = useTranslation()
  const [query, setQuery] = useState('')
  const [filter, setFilter] = useState<LibraryFilter>('all')
  const [files, setFiles] = useState<File[]>([])
  const [sheet, setSheet] = useState(false)
  const [added, setAdded] = useState<number | null>(null)
  const picker = useRef<HTMLInputElement>(null)
  const { jobs } = useJobs()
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

  const all = volumes.data ?? []
  const liveJob = (vid: number) =>
    Object.values(jobs).find((e) => e.job.volume_id === vid && ACTIVE.has(e.job.status))
  // Same matching as quick search: "ban dich" finds "Bản dịch".
  const searched = query.trim() ? all.filter((v) => matches(`${v.title} ${v.series_name}`, query)) : all
  const filterCounts: Record<LibraryFilter, number> = {
    all: searched.length,
    active: searched.filter((v) => matchesLibraryFilter(v, liveJob(v.id), 'active')).length,
    issues: searched.filter((v) => matchesLibraryFilter(v, liveJob(v.id), 'issues')).length,
    done: searched.filter((v) => matchesLibraryFilter(v, liveJob(v.id), 'done')).length,
  }
  const shown = filter === 'all' ? searched : searched.filter((v) => matchesLibraryFilter(v, liveJob(v.id), filter))
  const bySeries = new Map<string, Volume[]>()
  for (const v of shown) bySeries.set(v.series_name, [...(bySeries.get(v.series_name) ?? []), v])
  // The series opened last comes first (§4.6); the rest by name.
  const allShelves = byRecent([...bySeries.entries()], useRecent())
  const multiShelves = allShelves.filter(([, vols]) => vols.length > 1)
  const standaloneVols = allShelves.filter(([, vols]) => vols.length === 1).flatMap(([, vols]) => vols)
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

function Shelf({ series, volumes, index, added }: { series: string; volumes: Volume[]; index: number; added: number | null }) {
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

/** "Dịch cả bộ" (ADR-0021): the plan's cost question (and an optional series budget), then
 * one series job. It stops at the first notebook not yet approved: there is no auto-approve. */
function QueueButton({ seriesId, volumes }: { seriesId: number; volumes: Volume[] }) {
  const { t, i18n } = useTranslation()
  const confirm = useConfirm()
  const qc = useQueryClient()
  const { jobs } = useJobs()
  const [missing, setMissing] = useState<StageReadiness[]>([])
  const [nothing, setNothing] = useState(false)
  const ids = volumes.map((v) => v.id)
  const busy = Object.values(jobs).some((e) => ids.includes(e.job.volume_id) && ACTIVE.has(e.job.status))
  const start = useMutation({
    mutationFn: async () => {
      setMissing([])
      setNothing(false)
      const plan = unwrap(
        await (await api()).GET('/api/v1/series/{series_id}/queue/plan', { params: { path: { series_id: seriesId } } }),
      )
      if (!plan.ready) {
        setMissing(plan.not_ready)
        return null
      }
      if (plan.volumes.length === 0) {
        setNothing(true)
        return null
      }
      let budget: number | null = null
      const questions = queueQuestions(plan, t, i18n.language)
      for (const [i, q] of questions.entries()) {
        const cap =
          i === questions.length - 1
            ? {
                label: t('library.queueCap'),
                hint: t('library.queueCapHint', { spent: usd(plan.spent_usd, i18n.language) }),
                onValue: (v: number | null) => {
                  budget = v
                },
              }
            : undefined
        if (!(await confirm(q, { cap }))) return null
      }
      return unwrap(
        await (await api()).POST('/api/v1/series/{series_id}/queue', {
          params: { path: { series_id: seriesId } },
          body: { budget_usd: budget },
        }),
      )
    },
    onSuccess: () => void qc.invalidateQueries({ queryKey: ['volumes'] }),
  })
  return (
    <>
      <Button
        size="sm"
        variant="ghost"
        className="ml-auto"
        disabled={busy || start.isPending}
        pending={start.isPending}
        onClick={() => start.mutate()}
      >
        {t('library.queue')}
      </Button>
      {(missing.length > 0 || nothing || start.isError) && (
        <div className="basis-full">
          {missing.length > 0 && <NotConnected rows={missing} />}
          {nothing && <p className="text-sm text-ink-muted">{t('library.queueNothing')}</p>}
          {start.isError && <ErrorBox error={start.error} />}
        </div>
      )}
    </>
  )
}

/** Under the shelf: where the series queue is, or why it stopped and where to go next. */
function QueueNote({ volumes }: { volumes: Volume[] }) {
  const { t } = useTranslation()
  const { jobs } = useJobs()
  const ids = volumes.map((v) => v.id)
  const live = latestQueueJob(jobs, ids)
  if (live && ACTIVE.has(live.status)) {
    const ordinal = volumes.find((v) => v.id === live.volume_id)?.ordinal ?? '?'
    return (
      <p role="status" className="mt-2 px-2 text-sm text-amber tabular-nums">
        {t('library.queueRunning', { ordinal, pct: Math.round(live.progress * 100) })}
      </p>
    )
  }
  const stop = queueStop(jobs, ids)
  if (!stop) return null
  const ordinal = volumes.find((v) => v.id === stop.volumeId)?.ordinal ?? stop.job.outcome_data?.ordinal
  const failed = stop.job.status === 'failed'
  const link = 'font-medium underline underline-offset-4'
  return (
    <div
      role="status"
      className={`mt-3 max-w-prose rounded-[10px] px-4 py-3 text-sm ${failed ? 'bg-rust-soft text-rust' : 'bg-amber-soft text-amber'}`}
    >
      <p>{jobMessage(stop.job, t)}</p>
      {stop.page === 'bible' ? (
        <Link className={link} to="/v/$vid/bible" params={{ vid: String(stop.volumeId) }}>
          {t('library.openNotebook', { ordinal })}
        </Link>
      ) : (
        <Link className={link} to="/v/$vid" params={{ vid: String(stop.volumeId) }}>
          {t('library.openVolume', { ordinal })}
        </Link>
      )}
    </div>
  )
}

function ShelfBook({ vol, fresh, showSeries = false }: { vol: Volume; fresh: boolean; showSeries?: boolean }) {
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

/** The book's language at import (ADR-0018); "auto" lets the app read it from the book. */
const SOURCE_LANG_CHOICES = ['auto', 'en', 'ja'] as const
type SourceLangChoice = (typeof SOURCE_LANG_CHOICES)[number]

function Field({
  label,
  value,
  onChange,
  inputMode,
}: {
  label: string
  value: string
  onChange: (v: string) => void
  inputMode?: 'numeric' | 'text'
}) {
  return (
    <label className="block text-sm">
      <span className="mb-1.5 block font-medium">{label}</span>
      <input inputMode={inputMode} value={value} onChange={(e) => onChange(e.target.value)} className={INPUT} />
    </label>
  )
}

/** The import side sheet. One file: series, volume and (advanced) encoding and language. Several
 * files: each is imported in turn with its series guessed from the book. */
function ImportSheet({
  open,
  files,
  onFiles,
  onClose,
  onImported,
}: {
  open: boolean
  files: File[]
  onFiles: (f: File[]) => void
  onClose: () => void
  onImported: (volumeId: number) => void
}) {
  const { t } = useTranslation()
  const qc = useQueryClient()
  const dialog = useRef<HTMLDialogElement>(null)
  const picker = useRef<HTMLInputElement>(null)
  const [series, setSeries] = useState('')
  const [volume, setVolume] = useState('')
  const [encoding, setEncoding] = useState('')
  const [sourceLang, setSourceLang] = useState<SourceLangChoice>('auto')
  const [done, setDone] = useState(0)
  const single = files.length <= 1
  const mutation = useMutation({
    mutationFn: async () => {
      if (!files.length) throw new Error(t('library.noFile'))
      let last = 0
      setDone(0)
      const failed: { file: File; why: string }[] = []
      for (const file of files) {
        const form = new FormData()
        form.set('file', file, file.name)
        form.set('series', single ? series : '') // empty: guessed from the book
        if (single && volume) form.set('volume', volume)
        if (encoding) form.set('encoding', encoding)
        if (sourceLang !== 'auto') form.set('source_lang', sourceLang)
        // One bad file does not stop the others. Only the failures stay in the list: retrying
        // the whole list would stop at the first book, now "already imported".
        try {
          last = (await upload<Schemas['Imported']>('/api/v1/volumes/import', form)).volume_id
        } catch (err) {
          failed.push({ file, why: err instanceof Error ? err.message : String(err) })
        }
        setDone((n) => n + 1)
      }
      if (failed.length) {
        onFiles(failed.map((f) => f.file))
        throw new Error(failed.map((f) => `${f.file.name}: ${f.why}`).join('\n'))
      }
      return last
    },
    onSuccess: (last) => {
      setSeries('')
      setVolume('')
      setEncoding('')
      setSourceLang('auto')
      onImported(last)
    },
    onSettled: () => void qc.invalidateQueries({ queryKey: ['volumes'] }),
  })

  const reset = mutation.reset // stable, so only the open flag drives the dialog
  useEffect(() => {
    const d = dialog.current
    if (!d) return
    if (open && !d.open) {
      reset()
      d.showModal()
    } else if (!open && d.open) {
      d.close()
    }
  }, [open, reset])

  function onSubmit(e: FormEvent) {
    e.preventDefault()
    mutation.mutate()
  }

  return (
    <dialog
      ref={dialog}
      aria-labelledby="import-title"
      onCancel={(e) => {
        e.preventDefault()
        onClose()
      }}
      onClick={(e) => e.target === e.currentTarget && onClose()}
      className="m-0 ml-auto h-dvh max-h-none w-[420px] max-w-full animate-sheet border-l border-line bg-paper-raised p-0 text-ink"
    >
      <form onSubmit={onSubmit} className="flex h-full flex-col">
        <header className="flex items-center justify-between border-b border-line px-6 py-4">
          <h2 id="import-title" className="text-heading">
            {t('library.import')}
          </h2>
          <Button variant="quiet" size="icon" aria-label={t('common.close')} onClick={onClose}>
            <XIcon />
          </Button>
        </header>
        <div className="flex-1 space-y-5 overflow-y-auto px-6 py-5">
          <div className="flex items-center gap-3 rounded-[10px] border border-dashed border-line bg-paper p-4">
            <p className="min-w-0 flex-1 truncate text-sm font-medium" title={files.map((f) => f.name).join('\n')}>
              {files.length === 0
                ? t('library.noFile')
                : single
                  ? files[0]?.name
                  : t('library.files', { count: files.length })}
            </p>
            <Button variant="ghost" size="sm" onClick={() => picker.current?.click()}>
              {t('library.chooseFile')}
            </Button>
            <input
              ref={picker}
              type="file"
              multiple
              className="sr-only"
              tabIndex={-1}
              aria-hidden
              accept={ACCEPT}
              onChange={(e) => {
                onFiles(Array.from(e.target.files ?? []))
                e.target.value = ''
              }}
            />
          </div>
          <p className="-mt-3 text-xs text-ink-muted">{t('library.file')}</p>
          {single ? (
            <>
              <Field label={t('library.series')} value={series} onChange={setSeries} />
              <Field label={t('library.volume')} value={volume} onChange={setVolume} inputMode="numeric" />
            </>
          ) : (
            <p className="text-sm text-ink-muted">{t('library.manyHint')}</p>
          )}
          <details className="text-sm">
            <summary className="cursor-pointer py-1 text-ink-muted hover:text-ink">{t('library.advanced')}</summary>
            <div className="space-y-4 pt-3">
              <Field label={t('library.encoding')} value={encoding} onChange={setEncoding} />
              <label className="block text-sm">
                <span className="mb-1.5 block font-medium">{t('library.sourceLang')}</span>
                <select
                  value={sourceLang}
                  onChange={(e) => setSourceLang(e.target.value as SourceLangChoice)}
                  className={`${SELECT} w-full`}
                >
                  {SOURCE_LANG_CHOICES.map((lang) => (
                    <option key={lang} value={lang}>
                      {t(`library.sourceLangs.${lang}`)}
                    </option>
                  ))}
                </select>
                <span className="mt-1.5 block text-xs text-ink-muted">{t('library.sourceLangHint')}</span>
              </label>
            </div>
          </details>
          {mutation.isPending && !single && (
            <p role="status" className="text-sm text-ink-muted">
              {t('library.progress', { done, total: files.length })}
            </p>
          )}
          {mutation.isError && <ErrorBox error={mutation.error} />}
        </div>
        <footer className="flex justify-end gap-2 border-t border-line px-6 py-4">
          <Button variant="ghost" onClick={onClose}>
            {t('common.cancel')}
          </Button>
          <Button type="submit" disabled={!files.length || mutation.isPending} pending={mutation.isPending}>
            {mutation.isPending ? t('library.importing') : t('library.import')}
          </Button>
        </footer>
      </form>
    </dialog>
  )
}
