import { useQuery } from '@tanstack/react-query'
import { Link } from '@tanstack/react-router'
import { useRef, useState, type ReactNode } from 'react'
import { useTranslation } from 'react-i18next'
import { api, unwrap, type Schemas } from '../../api/client'
import { BookCover } from '../../components/BookCover'
import { Button, INPUT, ErrorBox, Loading } from '../../components/ui'
import { plainChapterTitle } from '../../lib/jobs/volume'
import { stripTags } from '../../lib/text/text'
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
        <div className="flex flex-wrap items-center gap-3"><BookSearch vid={vol.id} />{children}</div>
      </div>
    </div>
  )
}

function BookSearch({ vid }: { vid: number }) {
  const { t } = useTranslation()
  const dialog = useRef<HTMLDialogElement>(null)
  const [text, setText] = useState('')
  const [query, setQuery] = useState('')
  const hits = useQuery({
    queryKey: ['volume', vid, 'find', query],
    enabled: !!query,
    queryFn: async () => unwrap(await (await api()).GET('/api/v1/volumes/{vid}/segments', {
      params: { path: { vid }, query: { q: query } },
    })),
  })
  const summary = useQuery({
    queryKey: ['volume', vid, 'summary'],
    queryFn: async () => unwrap(await (await api()).GET('/api/v1/volumes/{vid}', { params: { path: { vid } } })),
  })
  const chapters = new Map(summary.data?.chapters.map(c => [c.id, plainChapterTitle(c.title)]))
  return (
    <>
      <Button variant="ghost" size="sm" onClick={() => dialog.current?.showModal()}>{t('reader.find')}</Button>
      <dialog ref={dialog} aria-label={t('reader.find')} className="m-auto w-[min(36rem,94vw)] rounded-xl border border-line bg-paper p-5 text-ink">
        <form className="flex items-center gap-2" onSubmit={(e) => { e.preventDefault(); setQuery(text.trim().normalize()) }}>
          <input autoFocus type="search" className={INPUT} aria-label={t('reader.findHint')} placeholder={t('reader.findHint')} value={text} onChange={e => setText(e.target.value)} />
          <Button type="submit" disabled={!text.trim()}>{t('reader.find')}</Button>
          <button type="button" aria-label={t('reader.closeFind')} className="size-9 shrink-0" onClick={() => dialog.current?.close()}>×</button>
        </form>
        {query && hits.isPending && <Loading />}
        {hits.isError && <ErrorBox error={hits.error} />}
        {hits.data?.length === 0 && <p className="mt-4 text-sm text-ink-muted">{t('reader.nothing')}</p>}
        <ul className="mt-2 max-h-[55vh] divide-y divide-line overflow-y-auto">
          {hits.data?.map(({ segment: s, translation }) => (
            <li key={s.id}>
              <Link to="/v/$vid/editor" params={{ vid: String(vid) }} search={{ chapter: s.chapter_id, segment: s.id }}
                className="block rounded-lg p-3 text-sm hover:bg-paper-sunk" onClick={() => dialog.current?.close()}>
                <span className="text-xs font-medium text-moss">{chapters.get(s.chapter_id)} · {s.ordinal}</span>
                {[s.plain_text, stripTags(translation?.text ?? '')].map((line, index) => {
                  const at = line.toLowerCase().indexOf(query.toLowerCase())
                  if (at < 0) return null
                  const end = at + query.length
                  return <p key={index} className="wrap-anywhere">{at > 65 && '…'}{line.slice(Math.max(0, at - 65), at)}<mark>{line.slice(at, end)}</mark>{line.slice(end, end + 85)}{line.length > end + 85 && '…'}</p>
                })}
              </Link>
            </li>
          ))}
        </ul>
      </dialog>
    </>
  )
}
