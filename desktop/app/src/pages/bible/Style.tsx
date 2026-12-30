// How the whole series sounds: the convention for forms of address, translator's notes, and the
// style note with the templates that fill it.
import { useMutation, useQuery } from '@tanstack/react-query'
import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import { api, unwrap } from '../../api/client'
import { Button, ErrorBox, Panel, SELECT } from '../../components/ui'
import { useConfirm } from '../../lib/ui/confirm'
import { useEntryForm, type Editing } from './editing'
import { EditButton, EntryFormBox, Field } from './entries'
import type { Notebook } from './useNotebook'

const NOTES = 'style-notes'

export function Style({ book, editing }: { book: Notebook; editing: Editing }) {
  const { t } = useTranslation()
  const confirm = useConfirm()
  const { view } = book
  const b = view.bible
  const path = { vid: book.vid }
  // Re-derives every rule-decided pair; the changed characters' scenes then wait in the
  // retranslate banner like any other change of the notebook.
  const style = useMutation({
    mutationFn: async (address_style: 'modern' | 'classic') => {
      if (!(await confirm(t('bible.styleAsk')))) return
      const body = { address_style, revision: view.revision }
      await book.write(async () =>
        unwrap(await (await api()).PUT('/api/v1/volumes/{vid}/bible/style', { params: { path }, body })),
      )
    },
  })
  // ADR-0019: off by default; only lines translated afterwards change, so nothing is offered again.
  const notes = useMutation({
    mutationFn: (enabled: boolean) => {
      const body = { enabled, revision: view.revision }
      return book.write(async () =>
        unwrap(await (await api()).PUT('/api/v1/volumes/{vid}/bible/translator-notes', { params: { path }, body })),
      )
    },
  })
  const open = editing.open === NOTES
  return (
    <>
      <Panel title={t('bible.style')}>
        <select
          aria-label={t('bible.style')}
          value={b.address_style ?? 'modern'}
          disabled={style.isPending}
          onChange={(e) => style.mutate(e.target.value as 'modern' | 'classic')}
          className={SELECT}
        >
          <option value="modern">{t('bible.styles.modern')}</option>
          <option value="classic">{t('bible.styles.classic')}</option>
        </select>
        <p className="mt-2 text-xs text-ink-muted">{t('bible.styleHint')}</p>
        {style.isError && <ErrorBox error={style.error} />}
        <label className="mt-4 flex items-start gap-3 border-t border-line pt-4 text-sm">
          <input
            type="checkbox"
            className="mt-0.5 size-4 accent-moss"
            checked={b.translator_notes ?? false}
            disabled={notes.isPending}
            onChange={(e) => notes.mutate(e.target.checked)}
          />
          <span>
            <span className="font-medium">{t('bible.translatorNotes')}</span>
            <span className="block text-xs text-ink-muted">{t('bible.translatorNotesHint')}</span>
          </span>
        </label>
        {notes.isError && <ErrorBox error={notes.error} />}
      </Panel>
      <Panel
        title={t('bible.styleNotes')}
        actions={
          !open && <EditButton editing={editing} id={NOTES} label={t('bible.editEntry', { name: t('bible.styleNotes') })} />
        }
      >
        {open && <NotesForm book={book} editing={editing} />}
        {!open && b.style_notes?.trim() && <p className="text-reading-vi whitespace-pre-wrap">{b.style_notes}</p>}
        {!open && !b.style_notes?.trim() && <p className="text-sm text-ink-muted">{t('bible.noStyleNotes')}</p>}
        {!open && <Presets book={book} />}
      </Panel>
    </>
  )
}

function NotesForm({ book, editing }: { book: Notebook; editing: Editing }) {
  const { t } = useTranslation()
  const form = useEntryForm({
    editing,
    current: { text: book.view.bible.style_notes ?? '' },
    save: ({ text = '' }) => book.change([{ kind: 'style', text }]),
  })
  return (
    <EntryFormBox form={form} editing={editing} label={t('bible.styleNotes')}>
      <Field
        form={form}
        name="text"
        label={t('bible.styleNotesLabel')}
        hint={t('bible.styleNotesHint')}
        rows={8}
        max={8000}
        autoFocus
      />
    </EntryFormBox>
  )
}

function Presets({ book }: { book: Notebook }) {
  const { t } = useTranslation()
  const confirm = useConfirm()
  const [pick, setPick] = useState('')
  const presets = useQuery({
    queryKey: ['style-presets'],
    queryFn: async () => unwrap(await (await api()).GET('/api/v1/style-presets')),
  })
  const chosen = presets.data?.find((p) => p.name === pick)
  const apply = useMutation({
    mutationFn: async (mode: 'replace' | 'append') => {
      const replaces = mode === 'replace' && book.view.bible.style_notes?.trim()
      if (replaces && !(await confirm(t('bible.presetReplaceAsk')))) return
      const params = { path: { vid: book.vid, name: pick } }
      const body = { mode, revision: book.view.revision }
      await book.write(async () =>
        unwrap(await (await api()).POST('/api/v1/volumes/{vid}/style-presets/{name}/apply', { params, body })),
      )
    },
  })
  const off = !pick || apply.isPending
  return (
    <>
      <div className="mt-4 flex flex-wrap items-center gap-2 border-t border-line pt-4 text-sm">
        <select aria-label={t('bible.preset')} value={pick} onChange={(e) => setPick(e.target.value)} className={SELECT}>
          <option value="">{t('bible.presetPick')}</option>
          {presets.data?.map((p) => (
            <option key={p.name} value={p.name}>
              {p.label}
              {p.builtin ? '' : ` (${t('bible.presetMine')})`}
            </option>
          ))}
        </select>
        <Button variant="ghost" disabled={off} onClick={() => apply.mutate('replace')}>
          {t('bible.presetReplace')}
        </Button>
        <Button variant="ghost" disabled={off} onClick={() => apply.mutate('append')}>
          {t('bible.presetAppend')}
        </Button>
      </div>
      {chosen && <p className="mt-2 text-xs whitespace-pre-wrap text-ink-muted">{chosen.text}</p>}
      {presets.isError && <ErrorBox error={presets.error} />}
      {apply.isError && <ErrorBox error={apply.error} />}
    </>
  )
}
