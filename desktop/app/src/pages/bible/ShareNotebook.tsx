// The whole notebook as a file, and one from somebody else taken over entry by entry: nothing of
// it is stored before it is ticked here.
import { useMutation, useQuery } from '@tanstack/react-query'
import { useRef, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { isTauri } from '@tauri-apps/api/core'
import { api, ApiError, unwrap } from '../../api/client'
import { Button, ErrorBox, Loading, Panel } from '../../components/ui'
import { download } from '../../lib/desktop/download'
import { EntryPicker, type Entry } from './EntryPicker'
import type { Change, Notebook } from './useNotebook'

const MAX_BYTES = 8_000_000 // the core refuses more than 2 million characters; this is not even read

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
        {save.data && <p role="status" className="break-all">{t('volume.savedTo', { path: save.data })}</p>}
        {(save.isError || open.isError) && <ErrorBox error={save.error ?? open.error} />}
        {take.isError && <ErrorBox error={moved ? new Error(t('bible.share.changedMeanwhile')) : take.error} />}
        {file && preview.isPending && <Loading />}
        {file && preview.isError && <ErrorBox error={preview.error} />}
        {file && preview.data && (
          <EntryPicker
            texts="share"
            name={file.name}
            entries={preview.data.diff.entries}
            // The reader's own words stay unless they say otherwise; a style note speaks for a whole series.
            wanted={(e) => (e.state === 'new' || e.state === 'adds') && e.kind !== 'style'}
            picked={picked}
            onPick={(more) => setPicked((now) => ({ ...now, ...more }))}
            take={take}
            onClose={() => setFile(null)}
          >
            <p>
              <span className="font-semibold break-all">{file.name}</span>
              {preview.data.series && ` · ${t('bible.share.series', { name: preview.data.series })}`}
              {preview.data.diff.same > 0 && ` · ${t('bible.share.same', { count: preview.data.diff.same })}`}
            </p>
          </EntryPicker>
        )}
      </div>
    </Panel>
  )
}
