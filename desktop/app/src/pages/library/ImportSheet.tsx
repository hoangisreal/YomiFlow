import { useMutation, useQueryClient } from '@tanstack/react-query'
import { useEffect, useRef, useState, type FormEvent } from 'react'
import { useTranslation } from 'react-i18next'
import { upload, type Schemas } from '../../api/client'
import { XIcon } from '../../components/icons'
import { Button, ErrorBox, INPUT, SELECT } from '../../components/ui'

export const ACCEPT = '.epub,.txt,.mobi,.azw3,.docx,.fb2,.odt,.rtf'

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
export function ImportSheet({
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
