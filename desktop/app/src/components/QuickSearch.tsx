// Quick search (Ctrl/⌘+K): jump to a volume, a page of the open volume, a chapter of any volume,
// the shelf or Settings by typing. An in-page <dialog> (never a native one), a combobox over a listbox:
// arrows move, Enter opens, Esc closes.
import { useQuery } from '@tanstack/react-query'
import { useNavigate } from '@tanstack/react-router'
import { useEffect, useId, useRef, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { api, unwrap } from '../api/client'
import { search } from '../lib/text/search'
import { plainChapterTitle } from '../lib/jobs/volume'
import { SearchIcon } from './icons'

const SHOWN = 30

interface Item {
  key: string
  label: string
  hint: string
  go: () => void
}

export function QuickSearch({ open, onClose, vid }: { open: boolean; onClose: () => void; vid: number | null }) {
  const { t } = useTranslation()
  const navigate = useNavigate()
  const dialog = useRef<HTMLDialogElement>(null)
  const input = useRef<HTMLInputElement>(null)
  const [query, setQuery] = useState('')
  const [at, setAt] = useState(0)
  const listId = useId()
  // The shelf's and the open volume's queries: no request of their own where those are shown.
  const volumes = useQuery({
    queryKey: ['volumes'],
    queryFn: async () => unwrap(await (await api()).GET('/api/v1/volumes')),
    enabled: open,
  })
  const summary = useQuery({
    queryKey: ['volume', vid, 'summary'],
    queryFn: async () => unwrap(await (await api()).GET('/api/v1/volumes/{vid}', { params: { path: { vid: vid ?? 0 } } })),
    enabled: open && vid !== null,
  })
  // Every volume's chapters, so a chapter of a book that is not open is found too.
  const chapters = useQuery({
    queryKey: ['chapters'],
    queryFn: async () => unwrap(await (await api()).GET('/api/v1/chapters')),
    enabled: open,
  })

  useEffect(() => {
    const d = dialog.current
    if (!d) return
    if (open && !d.open) {
      setQuery('')
      setAt(0)
      d.showModal()
      input.current?.focus()
    } else if (!open && d.open) {
      d.close()
    }
  }, [open])

  const done = (go: () => void) => () => {
    onClose()
    go()
  }
  const items: Item[] = []
  const place = t('search.place')
  items.push(
    { key: 'shelf', label: t('nav.library'), hint: place, go: done(() => void navigate({ to: '/' })) },
    { key: 'settings', label: t('nav.settings'), hint: place, go: done(() => void navigate({ to: '/settings' })) },
  )
  const s = summary.data
  if (vid !== null && s) {
    const params = { vid: String(vid) }
    const here = s.volume.title
    items.push(
      { key: 'v-overview', label: t('nav.overview'), hint: here, go: done(() => void navigate({ to: '/v/$vid', params })) },
      { key: 'v-editor', label: t('nav.translation'), hint: here, go: done(() => void navigate({ to: '/v/$vid/editor', params })) },
      { key: 'v-bible', label: t('nav.notebook'), hint: here, go: done(() => void navigate({ to: '/v/$vid/bible', params })) },
      { key: 'v-inbox', label: t('nav.inbox'), hint: here, go: done(() => void navigate({ to: '/v/$vid/inbox', params })) },
      { key: 'v-tools', label: t('nav.tools'), hint: here, go: done(() => void navigate({ to: '/v/$vid/tools', params })) },
      ...s.chapters.map((c) => ({
        key: `c-${c.id}`,
        label: plainChapterTitle(c.title).trim() || t('search.chapter', { n: c.ordinal }),
        hint: `${t('search.chapterOf')} · ${here}`,
        go: done(() => void navigate({ to: '/v/$vid/editor', params, search: { chapter: c.id } })),
      })),
    )
  }
  for (const v of volumes.data ?? []) {
    items.push({
      key: `v-${v.id}`,
      label: v.title,
      hint: `${v.series_name} · ${t('cover.volume', { n: v.ordinal })}`,
      go: done(() => void navigate({ to: '/v/$vid', params: { vid: String(v.id) } })),
    })
  }
  // Other volumes' chapters come last: an empty query still opens on places and books.
  const titles = new Map((volumes.data ?? []).map((v) => [v.id, v.title]))
  for (const c of chapters.data ?? []) {
    const title = titles.get(c.volume_id)
    if (c.volume_id === vid || title === undefined) continue
    items.push({
      key: `c-${c.id}`,
      label: plainChapterTitle(c.title).trim() || t('search.chapter', { n: c.ordinal }),
      hint: `${t('search.chapterOf')} · ${title}`,
      go: done(() => void navigate({ to: '/v/$vid/editor', params: { vid: String(c.volume_id) }, search: { chapter: c.id } })),
    })
  }
  // Ranked: a place or book named by the query comes before a chapter that only mentions it.
  const found = search(items, query, (i) => `${i.label} ${i.hint}`).slice(0, SHOWN)
  const current = Math.min(at, Math.max(found.length - 1, 0))

  return (
    <dialog
      ref={dialog}
      aria-label={t('nav.search')}
      onCancel={(e) => {
        e.preventDefault()
        onClose()
      }}
      onClick={(e) => e.target === dialog.current && onClose()} // a click on the backdrop
      className="m-auto mt-[12vh] w-[min(560px,calc(100vw-2rem))] animate-pop overflow-hidden rounded-2xl border border-line bg-paper-raised p-0 text-ink shadow-xl"
    >
      <div className="flex items-center gap-3 border-b border-line px-4">
        <SearchIcon className="size-[18px] shrink-0 text-ink-muted" />
        <input
          ref={input}
          role="combobox"
          aria-expanded
          aria-controls={listId}
          aria-activedescendant={found[current] ? `${listId}-${current}` : undefined}
          aria-label={t('nav.search')}
          placeholder={t('search.placeholder')}
          value={query}
          onChange={(e) => {
            setQuery(e.target.value)
            setAt(0)
          }}
          onKeyDown={(e) => {
            if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
              e.preventDefault()
              const step = e.key === 'ArrowDown' ? 1 : -1
              setAt((current + step + found.length) % Math.max(found.length, 1))
            } else if (e.key === 'Enter' && found[current]) {
              e.preventDefault()
              found[current].go()
            }
          }}
          className="h-14 min-w-0 flex-1 bg-transparent text-base outline-none placeholder:text-ink-muted"
        />
        <kbd className="rounded border border-line px-1.5 text-[11px] text-ink-muted">Esc</kbd>
      </div>
      <ul id={listId} role="listbox" aria-label={t('nav.search')} className="max-h-[50vh] overflow-y-auto p-2">
        {found.map((item, i) => (
          <li
            key={item.key}
            id={`${listId}-${i}`}
            role="option"
            aria-selected={i === current}
            onMouseMove={() => setAt(i)}
            onClick={item.go}
            className={`flex cursor-pointer items-baseline justify-between gap-4 rounded-lg px-3 py-2.5 text-sm ${i === current ? 'bg-paper-sunk text-ink' : 'text-ink-muted'}`}
          >
            <span className="min-w-0 truncate font-medium text-ink">{item.label}</span>
            <span className="shrink-0 truncate text-xs">{item.hint}</span>
          </li>
        ))}
        {found.length === 0 && <li className="px-3 py-6 text-center text-sm text-ink-muted">{t('search.none')}</li>}
      </ul>
    </dialog>
  )
}
