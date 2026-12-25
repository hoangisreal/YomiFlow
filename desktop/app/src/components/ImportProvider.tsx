// The one import queue of the app: books go on being imported when the page changes.
import { useQueryClient } from '@tanstack/react-query'
import { useMemo, useRef, useState, type ReactNode } from 'react'
import { useTranslation } from 'react-i18next'
import { api, unwrap, unwrapVoid, upload } from '../api/client'
import { ACCEPT, booksOf, canPickFolder, opened, type Found } from '../lib/library/dropped'
import { importQueue, type Incoming } from '../lib/library/importQueue'
import { ImportsContext, type Imports } from '../lib/library/imports'
import type { Volume } from '../lib/library/shelves'
import { ImportSheet } from './ImportSheet'

export function ImportProvider({ children }: { children: ReactNode }) {
  const { t } = useTranslation()
  const qc = useQueryClient()
  const [open, setOpen] = useState(false)
  const [note, setNote] = useState<'cut' | 'none' | null>(null)
  const files = useRef<HTMLInputElement>(null)
  const folder = useRef<HTMLInputElement>(null)
  const [queue] = useState(() =>
    importQueue({
      read: async (book) => {
        const file = await opened(book)
        const form = new FormData()
        form.set('file', file, file.name)
        return upload<Incoming>('/api/v1/imports', form)
      },
      commit: async (incoming_id, body) =>
        unwrap(await (await api()).POST('/api/v1/imports/{incoming_id}/commit', { params: { path: { incoming_id } }, body }))
          .volume_id,
      drop: async (incoming_id) =>
        unwrapVoid(await (await api()).DELETE('/api/v1/imports/{incoming_id}', { params: { path: { incoming_id } } })),
      books: () => qc.getQueryData<Volume[]>(['volumes']) ?? [],
      onImported: () => void qc.invalidateQueries({ queryKey: ['volumes'] }),
      onDoubt: () => setOpen(true),
    }),
  )
  const imports = useMemo<Imports>(
    () => ({
      queue,
      take: (found, into = null) =>
        void found.then((books) => {
          setNote(books.cut ? 'cut' : books.files.length === 0 ? 'none' : null)
          // Files for a shelf ask only when something is in doubt (onDoubt).
          if (into === null || books.cut || books.files.length === 0) setOpen(true)
          else if (queue.get().items.length === 0) setOpen(false)
          if (books.files.length) queue.add(books.files, into)
        }),
      pickFiles: () => files.current?.click(),
      pickFolder: canPickFolder() ? () => folder.current?.click() : null,
      show: () => setOpen(true),
    }),
    [queue],
  )
  const chosen = (input: HTMLInputElement, found: (all: File[]) => Found) => {
    const all = Array.from(input.files ?? [])
    input.value = '' // picking the same file again must fire onChange again
    if (all.length) imports.take(Promise.resolve(found(all)))
  }

  return (
    <ImportsContext.Provider value={imports}>
      {children}
      <input
        ref={files}
        type="file"
        multiple
        hidden
        aria-label={t('library.file')}
        accept={ACCEPT}
        onChange={(e) => chosen(e.currentTarget, (all) => ({ files: all, cut: false }))}
      />
      <input
        ref={(el) => {
          folder.current = el
          el?.setAttribute('webkitdirectory', '')
        }}
        type="file"
        hidden
        aria-label={t('imports.pickFolder')}
        onChange={(e) => chosen(e.currentTarget, booksOf)}
      />
      {open && (
        <ImportSheet
          note={note}
          onClose={() => {
            setOpen(false)
            setNote(null)
          }}
        />
      )}
    </ImportsContext.Provider>
  )
}
