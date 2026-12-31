// The table of books that wait to be imported: what each one is, where it goes, what is unclear.
// Closing it stops nothing; the card in the sidebar (ImportCard) brings it back.
import { useQuery } from '@tanstack/react-query'
import { memo, useEffect, useMemo, useRef, useState, type FormEvent } from 'react'
import { useTranslation } from 'react-i18next'
import { api, unwrap } from '../api/client'
import { BLOCKING, doubts, type Doubt, type Edit, type ImportItem, type ImportQueue } from '../lib/library/importQueue'
import { useImportQueue, useImports } from '../lib/library/imports'
import type { Volume } from '../lib/library/shelves'
import { inTurn, loadCover, useNear } from '../lib/ui/cover'
import { AlertIcon, BookIcon, SpinnerIcon, XIcon } from './icons'
import { SearchSelect } from './SearchSelect'
import { Button, INPUT, Progress, SELECT } from './ui'

/** The book's language at import (ADR-0018); "auto" lets the app read it from the book. */
const SOURCE_LANG_CHOICES = ['auto', 'en', 'ja'] as const
type SourceLangChoice = (typeof SOURCE_LANG_CHOICES)[number]

const NO_BOOKS: Volume[] = []

export function ImportSheet({ note, onClose }: { note: 'cut' | 'none' | null; onClose: () => void }) {
  const { t } = useTranslation()
  const { queue, pickFiles, pickFolder } = useImports()
  const items = useImportQueue((q) => q.items)
  const done = useImportQueue((q) => q.done)
  const total = useImportQueue((q) => q.total)
  const dialog = useRef<HTMLDialogElement>(null)
  const [encoding, setEncoding] = useState('')
  const [sourceLang, setSourceLang] = useState<SourceLangChoice>('auto')
  const books = useQuery({
    queryKey: ['volumes'],
    queryFn: async () => unwrap(await (await api()).GET('/api/v1/volumes')),
  }).data ?? NO_BOOKS
  const series = useMemo(() => [...new Set(books.map((b) => b.series_name))].sort((a, b) => a.localeCompare(b)), [books])
  const unclear = useMemo(() => doubts(items, books), [items, books])

  const open = items.filter((i) => i.incoming && (i.state === 'ready' || i.state === 'failed'))
  const chosen = open.filter((i) => i.chosen)
  const running = items.some((i) => i.state === 'waiting' || i.state === 'importing')
  const reading = items.some((i) => i.state === 'reading')
  const blocked = chosen.some((i) => BLOCKING.has(unclear.get(i.key)!))
  const hasText = items.some((i) => i.incoming?.kind === 'txt')

  useEffect(() => {
    const el = dialog.current
    if (el && !el.open) el.showModal()
    return () => el?.close()
  }, [])
  // Everything is on the shelf: nothing left to show.
  const had = useRef(false)
  useEffect(() => {
    if (items.length) had.current = true
    else if (had.current) onClose()
  }, [items.length, onClose])

  function onSubmit(e: FormEvent) {
    e.preventDefault()
    if (!chosen.length || blocked) return
    queue.start(chosen.map((i) => i.key), { encoding: encoding.trim() || null, source_lang: sourceLang })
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
      className="m-0 ml-auto h-dvh max-h-none w-[min(820px,100vw)] max-w-full animate-sheet border-l border-line bg-paper-raised p-0 text-ink"
    >
      <form onSubmit={onSubmit} className="flex h-full flex-col">
        <header className="flex items-center gap-3 border-b border-line px-6 py-4">
          <h2 id="import-title" className="min-w-0 flex-1 text-heading">
            {t('library.import')}
          </h2>
          <Button variant="ghost" size="sm" onClick={pickFiles}>
            {t('imports.moreFiles')}
          </Button>
          {pickFolder && (
            <Button variant="ghost" size="sm" onClick={pickFolder}>
              {t('imports.pickFolder')}
            </Button>
          )}
          <Button variant="quiet" size="icon" aria-label={t('common.close')} onClick={onClose}>
            <XIcon />
          </Button>
        </header>
        <div className="flex-1 overflow-y-auto px-6 py-5">
          {note && (
            <p role="status" className="mb-4 text-sm text-amber">
              {t(`imports.note.${note}`)}
            </p>
          )}
          {open.length > 1 && (
            <div className="mb-5 flex flex-wrap items-center gap-3">
              <span className="text-sm font-medium">{t('imports.seriesForAll')}</span>
              <SearchSelect
                label={t('imports.seriesForAll')}
                value=""
                options={series}
                onChange={(name) => queue.edit(new Set(chosen.map((i) => i.key)), { series: name })}
                placeholder={t('shelf.seriesPlaceholder')}
                typedLabel={(name) => t('shelf.newSeries', { name })}
                empty={t('shelf.noSeries')}
                keepTyped
                className="w-72 max-w-full"
              />
            </div>
          )}
          <ul aria-label={t('imports.list')} className="divide-y divide-line">
            {items.map((i) => (
              <Row key={i.key} item={i} doubt={unclear.get(i.key)} series={series} queue={queue} />
            ))}
          </ul>
          {items.length > 0 && (
            <div className="mt-5 flex flex-wrap items-start gap-x-6 gap-y-4 border-t border-line pt-5 pb-40 text-sm">
              <label className="block">
                <span className="mb-1.5 block font-medium">{t('library.sourceLang')}</span>
                <select
                  value={sourceLang}
                  onChange={(e) => setSourceLang(e.target.value as SourceLangChoice)}
                  className={`${SELECT} w-52`}
                >
                  {SOURCE_LANG_CHOICES.map((lang) => (
                    <option key={lang} value={lang}>
                      {t(`library.sourceLangs.${lang}`)}
                    </option>
                  ))}
                </select>
                <span className="mt-1.5 block max-w-80 text-xs text-ink-muted">{t('library.sourceLangHint')}</span>
              </label>
              {hasText && (
                <label className="block w-64">
                  <span className="mb-1.5 block font-medium">{t('library.encoding')}</span>
                  <input value={encoding} onChange={(e) => setEncoding(e.target.value)} className={INPUT} />
                </label>
              )}
            </div>
          )}
        </div>
        <footer className="flex flex-wrap items-center justify-end gap-3 border-t border-line px-6 py-4">
          <p role="status" className="min-w-0 flex-1 text-sm text-ink-muted">
            {running
              ? t('imports.progress', { done, total })
              : reading
                ? t('imports.reading')
                : blocked
                  ? t('imports.blocked')
                  : ''}
          </p>
          {items.length > 0 && !running && (
            <Button variant="quietDanger" onClick={() => queue.remove(new Set(items.map((i) => i.key)))}>
              {t('imports.dropAll', { count: items.length })}
            </Button>
          )}
          {items.some((i) => i.state === 'waiting') && (
            <Button variant="ghost" onClick={queue.hold}>
              {t('imports.hold')}
            </Button>
          )}
          <Button type="submit" disabled={!chosen.length || blocked}>
            {t('imports.start', { count: chosen.length })}
          </Button>
        </footer>
      </form>
    </dialog>
  )
}

const Row = memo(function Row({
  item,
  doubt,
  series,
  queue,
}: {
  item: ImportItem
  doubt: Doubt | undefined
  series: readonly string[]
  queue: ImportQueue
}) {
  const { t } = useTranslation()
  const { key, incoming, state } = item
  const busy = state === 'waiting' || state === 'importing'
  const edit = (patch: Edit) => queue.edit(new Set([key]), patch)
  const same = incoming?.same_book
  return (
    <li
      aria-label={item.name}
      // Enter confirms what was typed; only the button imports every book.
      onKeyDown={(e) => {
        if (e.key === 'Enter' && e.target instanceof HTMLInputElement) e.preventDefault()
      }}
      className="flex items-start gap-3 py-4 first:pt-0"
    >
      <input
        type="checkbox"
        checked={item.chosen}
        disabled={!incoming || busy}
        onChange={(e) => edit({ chosen: e.target.checked })}
        aria-label={t('imports.choose', { name: item.title || item.name })}
        className="mt-9 size-4 shrink-0 accent-moss"
      />
      <Cover id={incoming?.has_cover ? incoming.id : null} />
      <div className="min-w-0 flex-1">
        {incoming ? (
          <fieldset disabled={busy} className={`flex flex-wrap gap-3 ${item.chosen ? '' : 'opacity-60'}`}>
            <label className="min-w-0 flex-[2_1_220px] text-xs text-ink-muted">
              <span className="mb-1 block">{t('shelf.title')}</span>
              <input value={item.title} onChange={(e) => edit({ title: e.target.value })} className={INPUT} />
            </label>
            <div className="min-w-0 flex-[1_1_180px] text-xs text-ink-muted">
              <span aria-hidden className="mb-1 block">
                {t('shelf.series')}
              </span>
              <SearchSelect
                label={t('shelf.series')}
                value={item.series}
                options={series}
                onChange={(name) => edit({ series: name })}
                placeholder={t('shelf.seriesPlaceholder')}
                typedLabel={(name) => t('shelf.newSeries', { name })}
                empty={t('shelf.noSeries')}
                keepTyped
              />
            </div>
            <label className="w-20 text-xs text-ink-muted">
              <span className="mb-1 block">{t('shelf.number')}</span>
              <input
                value={item.volume}
                inputMode="numeric"
                placeholder={t('imports.auto')}
                aria-invalid={doubt !== undefined && BLOCKING.has(doubt)}
                onChange={(e) => edit({ volume: e.target.value })}
                className={INPUT}
              />
            </label>
          </fieldset>
        ) : (
          <p className="truncate pt-7 text-sm font-medium">{item.name}</p>
        )}
        <div className="mt-1.5 text-xs">
          {incoming && <p className="truncate text-ink-muted">{item.name}</p>}
          {state === 'reading' && <Busy text={t('imports.reading')} />}
          {state === 'waiting' && <p className="text-ink-muted">{t('imports.waiting')}</p>}
          {state === 'importing' && <Busy text={t('imports.importing')} />}
          {item.error && (
            <p role="alert" className="flex items-start gap-1.5 text-rust">
              <AlertIcon className="mt-0.5 size-3.5 shrink-0" />
              <span className="min-w-0 whitespace-pre-line">{item.error}</span>
            </p>
          )}
          {!busy && incoming?.language_warning && <p role="alert" className="text-amber">{t('imports.languageWarning')}</p>}
          {!busy && doubt && (
            <p className={BLOCKING.has(doubt) && item.chosen ? 'text-rust' : 'text-amber'}>
              {doubt === 'same_book' && same
                ? t('imports.doubt.same_book', { series: same.series_name, n: same.ordinal })
                : doubt === 'other_series'
                  ? t('imports.doubt.other_series', { series: incoming?.series })
                  : t(`imports.doubt.${doubt}`, { series: item.series, n: item.volume })}
            </p>
          )}
        </div>
        {state === 'failed' && !incoming && (
          <Button variant="ghost" size="sm" className="mt-2" onClick={() => queue.reread(key)}>
            {t('common.retry')}
          </Button>
        )}
      </div>
      <Button
        variant="quiet"
        size="icon"
        className="mt-6"
        disabled={state === 'importing'}
        aria-label={t('imports.remove', { name: item.title || item.name })}
        onClick={() => queue.remove(new Set([key]))}
      >
        <XIcon />
      </Button>
    </li>
  )
})

const Busy = ({ text }: { text: string }) => (
  <p className="flex items-center gap-1.5 text-ink-muted">
    <SpinnerIcon className="size-3.5" />
    {text}
  </p>
)

/** The cover of a waiting book; a plain page while there is none. */
function Cover({ id }: { id: string | null }) {
  const box = useRef<HTMLDivElement>(null)
  const near = useNear(box)
  const [url, setUrl] = useState<string | null>(null)
  useEffect(() => {
    if (!id || !near) return
    let made: string | null = null
    let gone = false
    void inTurn(() => (gone ? Promise.resolve(null) : loadCover(`/api/v1/imports/${id}/cover`, 48)))
      .then((found) => {
        made = found
        if (gone) free()
        else setUrl(found)
      })
      .catch(() => undefined) // the plain page stays
    const free = () => made && URL.revokeObjectURL(made)
    return () => {
      gone = true
      free()
      setUrl(null)
    }
  }, [id, near])
  return (
    <div
      ref={box}
      className="cover-radius mt-5 flex aspect-[2/3] w-12 shrink-0 items-center justify-center overflow-hidden bg-paper-sunk text-ink-muted"
    >
      {url ? <img src={url} alt="" className="size-full object-cover" /> : <BookIcon />}
    </div>
  )
}

/** In the sidebar while books are read, wait for an answer or are imported. */
export function ImportCard({ folded }: { folded: boolean }) {
  const { t } = useTranslation()
  const { show } = useImports()
  const items = useImportQueue((q) => q.items)
  const done = useImportQueue((q) => q.done)
  const total = useImportQueue((q) => q.total)
  if (items.length === 0) return null
  const failed = items.filter((i) => i.state === 'failed').length
  const waits = items.filter((i) => i.state === 'ready').length
  const working = items.length > failed + waits
  const text = working
    ? t('imports.progress', { done, total })
    : failed
      ? t('imports.failed', { count: failed })
      : t('imports.waits', { count: waits })
  return (
    <button
      type="button"
      onClick={show}
      title={folded ? text : undefined}
      aria-label={`${t('library.import')}: ${text}`}
      className={`animate-rise rounded-[10px] bg-paper-sunk text-left hover:bg-line max-[899px]:fixed max-[899px]:right-4 max-[899px]:bottom-16 max-[899px]:z-20 max-[899px]:shadow-lg ${folded ? 'min-[900px]:w-11 min-[900px]:px-1.5 min-[900px]:py-2 min-[900px]:text-center max-[899px]:p-3.5' : 'p-3.5'}`}
    >
      <span className={`block text-xs ${failed ? 'text-rust' : 'text-amber'} ${folded ? 'min-[900px]:hidden' : ''}`}>
        {t('library.import')}
      </span>
      <span role="status" className={`block text-[13px] font-semibold ${folded ? 'min-[900px]:hidden' : ''}`}>
        {text}
      </span>
      {folded && (
        <span aria-hidden className="hidden text-[11px] font-semibold text-amber tabular-nums min-[900px]:block">
          {working ? `${done}/${total}` : failed + waits}
        </span>
      )}
      {working && <Progress value={(done / Math.max(1, total)) * 100} tone="running" className="mt-2" label={text} />}
    </button>
  )
}
