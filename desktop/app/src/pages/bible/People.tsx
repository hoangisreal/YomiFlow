import { useMutation } from '@tanstack/react-query'
import { api, unwrap, type Schemas } from '../../api/client'
import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import { Button, ErrorBox, SELECT, Panel, StatusChip } from '../../components/ui'
import { matches } from '../../lib/text/search'
import { useConfirm } from '../../lib/ui/confirm'
import { toneIndex } from '../../lib/ui/cover'
import { fromLines, NEW, toLines, useEntryForm, useEntryGone, type Editing } from './editing'
import { EditButton, EntryFormBox, Field, FromReference, ListBar } from './entries'
import type { Bible, Notebook } from './useNotebook'

export type Person = NonNullable<Bible['characters']>[number]
const GENDERS = ['unknown', 'female', 'male', 'other'] as const

export function People({ book, editing, hits }: { book: Notebook; editing: Editing; hits: (id: string) => number | undefined }) {
  const { t } = useTranslation()
  const [query, setQuery] = useState('')
  const [only, setOnly] = useState(false)
  const people = book.view.bible.characters ?? []
  useEntryGone(editing, (id) => people.some((c) => c.id === id))
  const proposed = people.filter((c) => c.status === 'proposed').length
  const shown = people.filter(
    (c) =>
      c.id === editing.open ||
      ((!only || !proposed || c.status === 'proposed') && matches([c.name, c.name_vi, ...(c.aliases ?? [])].join(' '), query)),
  )
  return (
    <Panel>
      <ListBar
        editing={editing}
        search={t('bible.findPerson')}
        query={query}
        onQuery={setQuery}
        waiting={proposed ? t('bible.proposedOnly', { count: proposed }) : null}
        only={only}
        onOnly={setOnly}
        add={t('bible.addPerson')}
      />
      {!editing.open && people.length > 0 && <Identity key={book.view.revision} book={book} people={people} />}
      {editing.open === NEW && <PersonForm book={book} editing={editing} />}
      {people.length > 0 && shown.length === 0 && <p className="text-sm text-ink-muted">{t('bible.noMatch')}</p>}
      <ul className="divide-y divide-line">
        {shown.map((c) =>
          editing.open === c.id ? (
            <li key={c.id} className="py-3">
              <PersonForm book={book} editing={editing} c={c} />
            </li>
          ) : (
            <li key={c.id} className="flex items-center gap-3 py-2 text-sm">
              <span
                aria-hidden
                className={`tone-${toneIndex(c.name)} tone-bg flex size-8 shrink-0 items-center justify-center rounded-full font-serif text-sm font-semibold text-[#fffdf8]`}
              >
                {[...c.name.trim()][0]?.toLocaleUpperCase() ?? '?'}
              </span>
              <div className="min-w-0 flex-1">
                <p>
                  <span className="font-semibold">{c.name}</span>
                  {c.name_vi && c.name_vi !== c.name && <span> → {c.name_vi}</span>}
                  <span className="text-xs text-ink-muted">
                    {c.gender !== 'unknown' && ` · ${t(`bible.genders.${c.gender}`)}`}
                    {hits(c.id) !== undefined && ` · ${t('bible.lines', { count: hits(c.id) })}`}
                  </span>
                </p>
                {c.descriptor && <p className="truncate text-xs text-ink-muted" title={c.descriptor}>{c.descriptor}</p>}
              </div>
              {c.origin === 'reference' && <FromReference evidence={c.evidence ?? []} />}
              {c.status === 'proposed' && <StatusChip tone="idle">{t('bible.status.proposed')}</StatusChip>}
              <EditButton editing={editing} id={c.id} label={t('bible.editEntry', { name: c.name })} />
            </li>
          ),
        )}
      </ul>
    </Panel>
  )
}

function PersonForm({ book, editing, c }: { book: Notebook; editing: Editing; c?: Person }) {
  const { t } = useTranslation()
  const confirm = useConfirm()
  const form = useEntryForm({
    editing,
    current: {
      name: c?.name ?? '',
      name_vi: c?.name_vi ?? '',
      gender: c?.gender ?? 'unknown',
      aliases: toLines(c?.aliases),
      narrator_self: c?.narrator_self ?? '',
      ref_in_narration: c?.ref_in_narration ?? '',
      descriptor: c?.descriptor ?? '',
      notes: c?.notes ?? '',
    },
    required: ['name'],
    save: ({ aliases, gender, ...text }) =>
      book.change([
        {
          kind: 'person',
          op: c ? 'edit' : 'add',
          ...(c && { key: c.id }),
          ...text,
          ...(gender && { gender: gender as Person['gender'] }),
          ...(aliases !== undefined && { aliases: fromLines(aliases) }),
        },
      ]),
  })
  const remove = async (gone: Person) => {
    const { edges, pov } = book.view.bible
    const pairs = (edges ?? []).filter((e) => e.src === gone.id || e.dst === gone.id).length
    const chapters = new Set((pov ?? []).filter((p) => p.character === gone.id).map((p) => `${p.volume}:${p.chapter}`)).size
    if (pairs + chapters > 0 && !(await confirm(t('bible.deletePersonAsk', { name: gone.name, pairs, chapters })))) return false
    return book.remove({ kind: 'person', op: 'delete', key: gone.id }, t('bible.deleted', { name: gone.name }))
  }
  return (
    <EntryFormBox form={form} editing={editing} label={c ? t('bible.editEntry', { name: c.name }) : t('bible.addPerson')} onDelete={c && (() => remove(c))}>
      <div className="grid gap-3 sm:grid-cols-3">
        <Field form={form} name="name" label={t('bible.name')} autoFocus />
        <Field form={form} name="name_vi" label={t('bible.nameVi')} />
        <Field form={form} name="gender" label={t('bible.gender')} choices={GENDERS.map((g) => ({ value: g, label: t(`bible.genders.${g}`) }))} />
      </div>
      <div className="grid gap-3 sm:grid-cols-2">
        <Field form={form} name="narrator_self" label={t('bible.narratorSelf')} hint={t('bible.narratorSelfHint')} max={40} />
        <Field form={form} name="ref_in_narration" label={t('bible.refInNarration')} hint={t('bible.refInNarrationHint')} max={40} />
      </div>
      <details open={Boolean(c?.aliases?.length || c?.notes)}>
        <summary className="cursor-pointer text-xs font-medium text-ink-muted">{t('bible.moreFields')}</summary>
        <div className="mt-3 grid gap-3 sm:grid-cols-2">
          <Field form={form} name="aliases" label={t('bible.aliases')} hint={t('bible.aliasesHint')} rows={3} max={4000} />
          <Field form={form} name="descriptor" label={t('bible.descriptor')} rows={3} max={2000} />
          <Field form={form} name="notes" label={t('bible.entryNote')} rows={2} max={2000} />
        </div>
      </details>
    </EntryFormBox>
  )
}

function Identity({ book, people }: { book: Notebook; people: Person[] }) {
  const { t } = useTranslation()
  const confirm = useConfirm()
  const [source, setSource] = useState('')
  const [mode, setMode] = useState<'merge' | 'split'>('merge')
  const [target, setTarget] = useState('')
  const from = people.find(c => c.id === source)
  const options = mode === 'merge'
    ? people.filter(c => c.id !== source).map(c => [c.id, c.name])
    : (from?.aliases ?? []).map(alias => [alias, alias])
  const preview = useMutation({
    mutationFn: async () => unwrap(await (await api()).POST('/api/v1/volumes/{vid}/bible/identity/preview', {
      params: { path: { vid: book.vid } }, body: { source, target, mode, revision: book.view.revision },
    })) as Schemas['IdentityPreview'],
  })
  const plan = preview.data
  const apply = useMutation({
    mutationFn: async () => {
      if (!plan || !await confirm(t(mode === 'merge' ? 'bible.mergeConfirm' : 'bible.splitConfirm'))) return
      await book.applyIdentity(plan, t(mode === 'merge' ? 'bible.merged' : 'bible.splitDone'))
    },
  })
  const busy = preview.isPending || apply.isPending
  return (
    <details className="my-3 text-sm">
      <summary className="cursor-pointer font-medium text-moss">{t('bible.identity')}</summary>
      <fieldset disabled={busy} className="mt-3 flex flex-wrap items-center gap-2">
        <select className={SELECT} aria-label={t('bible.fromPerson')} value={source} onChange={e => {
          setSource(e.target.value); setTarget(''); preview.reset()
        }}>
          <option value="">{t('bible.fromPerson')}</option>
          {people.map(c => <option key={c.id} value={c.id}>{c.name}</option>)}
        </select>
        <select className={SELECT} aria-label={t('bible.identity')} value={mode} onChange={e => {
          setMode(e.target.value === 'split' ? 'split' : 'merge'); setTarget(''); preview.reset()
        }}>
          <option value="merge">{t('bible.mergeInto')}</option>
          <option value="split">{t('bible.splitOff')}</option>
        </select>
        <select className={SELECT} aria-label={t('bible.targetPerson')} disabled={!from} value={target} onChange={e => {
          setTarget(e.target.value); preview.reset()
        }}>
          <option value="">{t('bible.targetPerson')}</option>
          {options.map(([value, label]) => <option key={value} value={value}>{label}</option>)}
        </select>
        <Button size="sm" disabled={!target || busy} onClick={() => preview.mutate()}>{t('bible.previewIdentity')}</Button>
      </fieldset>
      {preview.isError && <ErrorBox error={preview.error} />}
      {plan && (
        <div className="mt-3 space-y-2 rounded-lg bg-paper-sunk p-3">
          <p>{t('bible.identityImpact', { names: plan.aliases.join(', '), lines: plan.dialogue, pov: plan.narrations })}</p>
          <p>{t('bible.identityRelations', { pairs: plan.relations.join('; ') || '—', terms: plan.terms.join(', ') || '—' })}</p>
          <p>{t(mode === 'merge' ? 'bible.mergeConfirm' : 'bible.splitConfirm')}</p>
          {plan.conflicts.length > 0 && <p className="text-amber">{t('bible.identityConflict', { pairs: plan.conflicts.join('; ') })}</p>}
          <Button size="sm" disabled={busy} onClick={() => apply.mutate()}>{t('bible.applyIdentity')}</Button>
          {apply.isError && <ErrorBox error={apply.error} />}
        </div>
      )}
    </details>
  )
}
