// The forms behind the "⋯" menus. They do everything dragging does, by keyboard too.
import { useMemo, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { FormDialog } from '../../components/FormDialog'
import { ResetDialog } from '../../components/ResetDialog'
import { SearchSelect } from '../../components/SearchSelect'
import { INPUT } from '../../components/ui'
import { addTo } from '../../lib/library/arrange'
import { sharedName, type ShelfOf, type Volume } from '../../lib/library/shelves'
import type { Arranging, SeriesRef } from './useArrange'

export type Open =
  | { kind: 'edit'; vol: Volume }
  | { kind: 'move'; ids: ReadonlySet<number> }
  | { kind: 'merge'; shelf: ShelfOf }
  | { kind: 'rename'; shelf: ShelfOf }
  | { kind: 'create'; ids: ReadonlySet<number>; target: Volume }
  | { kind: 'reset'; title: string; volumes: number[] }

export function Dialogs({
  open,
  shelves,
  arranging,
  onClose,
  onDone,
}: {
  open: Open
  shelves: ShelfOf[]
  arranging: Arranging
  onClose: () => void
  onDone: () => void // something changed: the selection is over
}) {
  const { t } = useTranslation()
  const props = { shelves, arranging, onClose, onDone }
  switch (open.kind) {
    case 'reset':
      return <ResetDialog title={open.title} volumes={open.volumes} onClose={onClose} onDone={onDone} />
    case 'edit':
      return <Edit {...props} vol={open.vol} />
    case 'move':
    case 'merge':
      return <Move {...props} open={open} />
    case 'rename':
      return (
        <Name
          {...props}
          title={t('shelf.rename')}
          initial={open.shelf.name}
          save={(name) => arranging.rename(open.shelf.id, open.shelf.name, name)}
        />
      )
    case 'create':
      return (
        <Name
          {...props}
          title={t('shelf.create')}
          initial={sharedName(open.target.title, titleOf(shelves, open.ids))}
          save={(name) => arranging.create(open.ids, open.target, name)}
        />
      )
  }
}

const titleOf = (shelves: ShelfOf[], ids: ReadonlySet<number>) =>
  shelves.flatMap((s) => s.volumes).find((v) => ids.has(v.id))?.title ?? ''

interface FormProps {
  shelves: ShelfOf[]
  arranging: Arranging
  onClose: () => void
  onDone: () => void
}

/** The series on the shelf with this name, or a new one. */
function seriesNamed(shelves: ShelfOf[], name: string): SeriesRef {
  const typed = name.trim()
  const found = shelves.find((s) => s.name.toLowerCase() === typed.toLowerCase())
  return found ? { id: found.id, name: found.name } : { id: null, name: typed }
}

function Name({
  title,
  initial,
  save,
  onClose,
  onDone,
}: FormProps & { title: string; initial: string; save: (name: string) => Promise<boolean> }) {
  const { t } = useTranslation()
  const [name, setName] = useState(initial)
  const typed = name.trim().replace(/\s+/g, ' ')
  return (
    <FormDialog
      title={title}
      submitLabel={t('shelf.save')}
      canSubmit={typed !== ''}
      onClose={onClose}
      onSubmit={async () => {
        const done = await save(typed)
        if (done) onDone()
        return done
      }}
    >
      <label className="block text-sm">
        <span className="mb-1.5 block font-medium">{t('shelf.seriesName')}</span>
        <input autoFocus value={name} maxLength={300} onChange={(e) => setName(e.target.value)} className={INPUT} />
      </label>
    </FormDialog>
  )
}

function SeriesField({ value, options, onChange }: { value: string; options: string[]; onChange: (name: string) => void }) {
  const { t } = useTranslation()
  return (
    <div className="text-sm">
      <span className="mb-1.5 block font-medium">{t('shelf.series')}</span>
      <SearchSelect
        label={t('shelf.series')}
        value={value}
        options={options}
        onChange={onChange}
        placeholder={t('shelf.seriesPlaceholder')}
        typedLabel={(name) => t('shelf.newSeries', { name })}
        empty={t('shelf.noSeries')}
        keepTyped
      />
    </div>
  )
}

function Edit({ vol, shelves, arranging, onClose, onDone }: FormProps & { vol: Volume }) {
  const { t } = useTranslation()
  const [title, setTitle] = useState(vol.title)
  const [number, setNumber] = useState(String(vol.ordinal))
  const [series, setSeries] = useState(vol.series_name)
  const names = useMemo(() => shelves.map((s) => s.name), [shelves])
  const ordinal = /^\d{1,4}$/.test(number.trim()) ? Number(number) : 0
  const to = series === vol.series_name ? { id: vol.series_id, name: series } : seriesNamed(shelves, series)
  const holder = shelves.find((s) => s.id === to.id)?.volumes.find((v) => v.ordinal === ordinal && v.id !== vol.id)
  return (
    <FormDialog
      title={t('shelf.edit')}
      submitLabel={t('shelf.save')}
      canSubmit={title.trim() !== '' && to.name !== '' && ordinal > 0 && !holder}
      onClose={onClose}
      onSubmit={async () => {
        const done = await arranging.edit(vol, title.trim(), ordinal, to)
        if (done) onDone()
        return done
      }}
    >
      <label className="block text-sm">
        <span className="mb-1.5 block font-medium">{t('shelf.title')}</span>
        <input value={title} maxLength={500} onChange={(e) => setTitle(e.target.value)} className={INPUT} />
      </label>
      <SeriesField value={series} options={names} onChange={setSeries} />
      <label className="block text-sm">
        <span className="mb-1.5 block font-medium">{t('shelf.number')}</span>
        <input
          inputMode="numeric"
          value={number}
          aria-invalid={ordinal === 0 || Boolean(holder)}
          onChange={(e) => setNumber(e.target.value)}
          className={INPUT}
        />
        {holder && (
          <span role="alert" className="mt-1.5 block text-rust">
            {t('shelf.numberTaken', { n: ordinal, title: holder.title })}
          </span>
        )}
      </label>
    </FormDialog>
  )
}

function Move({
  open,
  shelves,
  arranging,
  onClose,
  onDone,
}: FormProps & { open: Extract<Open, { kind: 'move' | 'merge' }> }) {
  const { t } = useTranslation()
  const [series, setSeries] = useState('')
  const merging = open.kind === 'merge' ? open.shelf : null
  const books = useMemo(
    () => (open.kind === 'merge' ? open.shelf.volumes : shelves.flatMap((s) => s.volumes).filter((v) => open.ids.has(v.id))),
    [open, shelves],
  )
  // Not the series every one of them is in already.
  const only = books.every((v) => v.series_id === books[0]?.series_id) ? books[0]?.series_id : null
  const names = useMemo(() => shelves.filter((s) => s.id !== only).map((s) => s.name), [shelves, only])
  const to = seriesNamed(shelves, series)
  const numbers = addTo(shelves.find((s) => s.id === to.id)?.volumes ?? [], books)
  const changed = books.filter((v) => (numbers.get(v.id) ?? v.ordinal) !== v.ordinal)
  return (
    <FormDialog
      title={merging ? t('shelf.mergeTitle', { series: merging.name }) : t('shelf.moveTitle', { count: books.length })}
      submitLabel={t(merging ? 'shelf.mergeDo' : 'shelf.moveDo')}
      canSubmit={to.name !== '' && to.id !== only && !(merging && to.id === null)}
      onClose={onClose}
      onSubmit={async () => {
        const done = merging ? await arranging.merge(merging.id, to) : await arranging.moveTo(new Set(books.map((v) => v.id)), to)
        if (done) onDone()
        return done
      }}
    >
      <SeriesField value={series} options={names} onChange={setSeries} />
      {merging && to.name !== '' && to.id === null && <p className="text-sm text-rust">{t('shelf.mergeOnlyExisting')}</p>}
      {to.name !== '' && changed.length > 0 && (
        <div className="text-sm text-ink-muted">
          <p>{t('shelf.newNumbers')}</p>
          <ul className="mt-1 max-h-32 overflow-y-auto">
            {changed.map((v) => (
              <li key={v.id}>{t('shelf.askLine', { from: v.ordinal, to: numbers.get(v.id), title: v.title })}</li>
            ))}
          </ul>
        </div>
      )}
    </FormDialog>
  )
}
