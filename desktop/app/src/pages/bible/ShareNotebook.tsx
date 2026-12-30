// The whole notebook as a file, and one from somebody else taken over entry by entry: nothing of
// it is stored before it is ticked here.
import { useMutation, useQuery } from '@tanstack/react-query'
import { Fragment, useRef, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { isTauri } from '@tauri-apps/api/core'
import { api, ApiError, unwrap, type Schemas } from '../../api/client'
import { Button, ErrorBox, Loading, Panel } from '../../components/ui'
import { download } from '../../lib/desktop/download'
import { errorText } from '../../lib/text/errors'
import type { Change, Notebook } from './useNotebook'

type Entry = Schemas['SharedEntry']
const MAX_BYTES = 8_000_000 // the core refuses more than 2 million characters; this is not even read
const STATES = ['new', 'adds', 'differs', 'unusable'] as const

export function ShareNotebook({ book }: { book: Notebook }) {
  const { t } = useTranslation()
  const picker = useRef<HTMLInputElement>(null)
  const [file, setFile] = useState<{ name: string; text: string; id: number } | null>(null)
  // Ticked or not by hand, by entry: kept when the file is compared again.
  const [picked, setPicked] = useState<Record<string, boolean>>({})
  const save = useMutation({
    mutationFn: async () => {
      if (!isTauri()) {
        await download(`/api/v1/volumes/${book.vid}/bible/share`, `${book.view.bible.series} - ${t('nav.notebook')}.json`)
        return null
      }
      return unwrap(await (await api()).POST('/api/v1/volumes/{vid}/bible/share/save', { params: { path: { vid: book.vid } } })).path
    },
  })
  const open = useMutation({
    mutationFn: async (f: File) => {
      if (f.size > MAX_BYTES) throw new ApiError(422, 'the file is too large', 'share_too_large')
      return { name: f.name, text: await f.text(), id: Date.now() }
    },
    onSuccess: (f) => {
      take.reset() // an error about the file before this one
      setPicked({})
      setFile(f)
    },
  })
  // Again for every revision of the notebook: what is ticked is what the change is made from.
  const preview = useQuery({
    queryKey: ['volume', book.vid, 'share', file?.id, book.view.revision],
    enabled: file !== null,
    queryFn: async () =>
      unwrap(
        await (await api()).POST('/api/v1/volumes/{vid}/bible/share/preview', {
          params: { path: { vid: book.vid } },
          body: { text: file!.text },
        }),
      ),
  })
  // Here, not in the preview, which starts anew when the notebook turns out to be another by now.
  const take = useMutation({
    mutationFn: (entries: Entry[]) =>
      book.undoable(entries.flatMap((e) => e.changes as Change[]), t('bible.share.taken', { count: entries.length })),
  })
  const moved = take.error instanceof ApiError && take.error.code === 'bible_changed'
  return (
    <Panel title={t('bible.share.title')}>
      <div className="space-y-4 text-sm">
        <p className="text-ink-muted">{t('bible.share.hint')}</p>
        <div className="flex flex-wrap gap-2">
          <Button variant="ghost" disabled={save.isPending} pending={save.isPending} onClick={() => save.mutate()}>
            {t('bible.share.save')}
          </Button>
          <Button variant="ghost" disabled={open.isPending} onClick={() => picker.current?.click()}>
            {t('bible.share.open')}
          </Button>
        </div>
        <input
          ref={picker}
          type="file"
          className="sr-only"
          tabIndex={-1}
          aria-hidden
          accept=".json,application/json"
          onChange={(e) => {
            const chosen = e.target.files?.[0]
            e.target.value = '' // picking the same file again must fire onChange again
            if (chosen) open.mutate(chosen)
          }}
        />
        {save.data && <p role="status" className="break-all">{t('export.savedTo', { path: save.data })}</p>}
        {(save.isError || open.isError) && <ErrorBox error={save.error ?? open.error} />}
        {take.isError && <ErrorBox error={moved ? new Error(t('bible.share.changedMeanwhile')) : take.error} />}
        {file && preview.isPending && <Loading />}
        {file && preview.isError && <ErrorBox error={preview.error} />}
        {file && preview.data && (
          <Preview take={take} name={file.name} preview={preview.data} picked={picked} onPick={(more) => setPicked((now) => ({ ...now, ...more }))} onClose={() => setFile(null)} />
        )}
      </div>
    </Panel>
  )
}

function Preview({
  take,
  name,
  preview,
  picked,
  onPick,
  onClose,
}: {
  take: { isPending: boolean; mutate: (entries: Entry[]) => void }
  name: string
  preview: Schemas['SharePreview']
  picked: Record<string, boolean>
  onPick: (more: Record<string, boolean>) => void
  onClose: () => void
}) {
  const { t } = useTranslation()
  const { entries, same } = preview.diff
  // The reader's own words stay unless they say otherwise; a style note speaks for a whole series.
  const wanted = (e: Entry) => picked[e.key] ?? ((e.state === 'new' || e.state === 'adds') && e.kind !== 'style')
  const ticked = new Set(entries.filter(wanted).map((e) => e.key))
  const possible = (e: Entry) => e.changes!.length > 0 && e.needs!.every((key) => ticked.has(key))
  const on = (e: Entry) => ticked.has(e.key) && possible(e)
  const taken = entries.filter(on)
  const flip = (some: Entry[], to: boolean) => onPick(Object.fromEntries(some.map((e) => [e.key, to])))
  return (
    <section aria-label={name} className="space-y-4 border-t border-line pt-4">
      <p>
        <span className="font-semibold break-all">{name}</span>
        {preview.series && ` · ${t('bible.share.series', { name: preview.series })}`}
        {same > 0 && ` · ${t('bible.share.same', { count: same })}`}
      </p>
      {entries.length === 0 && <p>{t('bible.share.nothing')}</p>}
      {STATES.map((state) => {
        const group = entries.filter((e) => e.state === state)
        if (!group.length) return null
        const all = group.every((e) => ticked.has(e.key))
        return (
          <fieldset key={state} className="min-w-0">
            <legend className="font-semibold">{t(`bible.share.state.${state}`, { count: group.length })}</legend>
            <p className="text-xs text-ink-muted">{t(`bible.share.about.${state}`)}</p>
            {state !== 'unusable' && group.length > 1 && (
              <Button size="sm" variant="quiet" className="mt-1" onClick={() => flip(group, !all)}>
                {all ? t('bible.share.none') : t('bible.share.all')}
              </Button>
            )}
            <ul className="mt-1 max-h-96 divide-y divide-line overflow-y-auto rounded-[10px] border border-line">
              {group.map((e) => (
                <li key={e.key}>
                  <Row e={e} on={on(e)} off={!possible(e)} onFlip={(to) => flip([e], to)} />
                </li>
              ))}
            </ul>
          </fieldset>
        )
      })}
      <div className="flex flex-wrap items-center gap-2">
        {entries.length > 0 && (
          <Button disabled={!taken.length || take.isPending} pending={take.isPending} onClick={() => take.mutate(taken)}>
            {t('bible.share.take', { count: taken.length })}
          </Button>
        )}
        <Button variant="ghost" disabled={take.isPending} onClick={onClose}>
          {t('bible.share.close')}
        </Button>
      </div>
    </section>
  )
}

const place = (at?: Schemas['Anchor'] | null) => (at ? `${at.volume} ${at.chapter} ${at.segment}` : '')

function Row({ e, on, off, onFlip }: { e: Entry; on: boolean; off: boolean; onFlip: (on: boolean) => void }) {
  const { t } = useTranslation()
  const label = e.kind === 'style' ? t('bible.styleNotes') : e.label.replace('*group', t('bible.everyone'))
  const value = (field: string, text: string) =>
    field === 'gender' ? t(`bible.genders.${text}`, { defaultValue: text }) : text
  return (
    <label className={`flex items-start gap-3 px-3 py-2 ${off ? 'text-ink-muted' : ''}`}>
      <input type="checkbox" className="mt-0.5 size-4 shrink-0 accent-moss" checked={on} disabled={off} onChange={(ev) => onFlip(ev.target.checked)} />
      <span className="min-w-0 flex-1">
        <span className="font-medium">{label}</span>
        <span className="block text-xs whitespace-pre-line">
          {e.fields.map((f, n) => (
            <Fragment key={n}>
              {f.start && place(f.start) !== place(e.fields[n - 1]?.start) && (
                <span className="block text-ink-muted">{t('bible.from', { volume: f.start.volume, n: f.start.chapter })}</span>
              )}
              <span className="mr-3 inline-block">
                {e.kind !== 'style' && <span className="text-ink-muted">{t(`bible.share.field.${f.name}`, { defaultValue: f.name })}: </span>}
              {e.state === 'differs' && f.mine && (
                <>
                  <del className="text-ink-muted">{value(f.name, f.mine)}</del> →{' '}
                </>
              )}
              {value(f.name, f.theirs)}
              </span>
            </Fragment>
          ))}
        </span>
        {e.state === 'unusable' && <span className="block text-xs text-rust">{errorText(e.code, e.params, e.code ?? '')}</span>}
        {off && e.changes!.length > 0 && <span className="block text-xs">{t('bible.share.needs')}</span>}
      </span>
    </label>
  )
}
