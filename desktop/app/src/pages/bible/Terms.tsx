import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import type { Schemas } from '../../api/client'
import { Panel, StatusChip } from '../../components/ui'
import { matches } from '../../lib/text/search'
import { fromLines, NEW, toLines, useEntryForm, useEntryGone, type Editing } from './editing'
import { EditButton, EntryFormBox, Field, FromReference, ListBar } from './entries'
import type { Bible, Notebook } from './useNotebook'

type Term = NonNullable<Bible['glossary']>[number]

export function Terms({
  book,
  editing,
  usage,
}: {
  book: Notebook
  editing: Editing
  usage: Schemas['NotebookUsage'] | undefined
}) {
  const { t } = useTranslation()
  const [query, setQuery] = useState('')
  const [only, setOnly] = useState(false)
  const terms = book.view.bible.glossary ?? []
  useEntryGone(editing, (source) => terms.some((g) => g.source === source))
  const used = new Map((usage?.entries ?? []).filter((e) => e.kind === 'term').map((e) => [e.key, e]))
  const proposed = terms.filter((g) => g.status === 'proposed').length
  const shown = terms.filter(
    (g) =>
      g.source === editing.open ||
      ((!only || !proposed || g.status === 'proposed') && matches([g.source, g.target, ...(g.aliases ?? [])].join(' '), query)),
  )
  return (
    <>
      {usage && usage.nested.length > 0 && (
        <div role="note" className="rounded-(--radius-card) bg-amber-soft px-5 py-4 text-sm text-amber">
          <p className="font-semibold">{t('bible.nestedTitle')}</p>
          <ul>
            {usage.nested.map((n) => (
              <li key={`${n.inner}|${n.outer}`}>{t('bible.nested', { inner: n.inner, outer: n.outer })}</li>
            ))}
          </ul>
        </div>
      )}
      <Panel>
        <ListBar
          editing={editing}
          search={t('bible.findTerm')}
          query={query}
          onQuery={setQuery}
          waiting={proposed ? t('bible.proposedOnly', { count: proposed }) : null}
          only={only}
          onOnly={setOnly}
          add={t('bible.addTerm')}
        />
        {editing.open === NEW && <TermForm book={book} editing={editing} />}
        {terms.length === 0 && editing.open !== NEW && <p className="text-sm text-ink-muted">{t('bible.noGlossary')}</p>}
        {terms.length > 0 && shown.length === 0 && <p className="text-sm text-ink-muted">{t('bible.noMatch')}</p>}
        <ul className="divide-y divide-line">
          {shown.map((g) => {
            if (editing.open === g.source) {
              return (
                <li key={g.source} className="py-3">
                  <TermForm book={book} editing={editing} g={g} />
                </li>
              )
            }
            const u = used.get(g.source)
            return (
              <li key={g.source} className="flex items-center gap-3 py-2 text-sm">
                <div className="min-w-0 flex-1">
                  <p>
                    <span className="font-medium">{g.source}</span>
                    {g.aliases?.length ? <span className="text-ink-muted"> ({g.aliases.join(', ')})</span> : null}
                    <span className="text-ink-muted" aria-hidden>
                      {' → '}
                    </span>
                    <span className="sr-only">: </span>
                    <span>{g.target}</span>
                    {u && <span className="text-xs text-ink-muted"> · {t('bible.lines', { count: u.hits })}</span>}
                    {u?.missing ? <span className="text-xs text-rust"> · {t('bible.missing', { count: u.missing })}</span> : null}
                  </p>
                  {g.note && <p className="truncate text-xs text-ink-muted" title={g.note}>{g.note}</p>}
                </div>
                {g.origin === 'reference' && <FromReference evidence={g.evidence ?? []} />}
                {g.status === 'proposed' && <StatusChip tone="idle">{t('bible.status.proposed')}</StatusChip>}
                <EditButton editing={editing} id={g.source} label={t('bible.editEntry', { name: g.source })} />
              </li>
            )
          })}
        </ul>
        {terms.length > 0 && <p className="mt-3 text-xs text-ink-muted">{t('bible.termNote')}</p>}
      </Panel>
    </>
  )
}

function TermForm({ book, editing, g }: { book: Notebook; editing: Editing; g?: Term }) {
  const { t } = useTranslation()
  const form = useEntryForm({
    editing,
    current: { source: g?.source ?? '', target: g?.target ?? '', aliases: toLines(g?.aliases), note: g?.note ?? '' },
    required: ['source', 'target'],
    save: async ({ aliases, ...text }) => {
      await book.change([
        {
          kind: 'term',
          op: g ? 'edit' : 'add',
          ...(g && { key: g.source }),
          ...text,
          ...(aliases !== undefined && { aliases: fromLines(aliases) }),
        },
      ])
      return g && text.source // its key: the button to go back to has it too
    },
  })
  return (
    <EntryFormBox
      form={form}
      editing={editing}
      label={g ? t('bible.editEntry', { name: g.source }) : t('bible.addTerm')}
      onDelete={g && (() => book.remove({ kind: 'term', op: 'delete', key: g.source }, t('bible.deleted', { name: g.source })))}
    >
      <div className="grid gap-3 sm:grid-cols-2">
        <Field form={form} name="source" label={t('bible.source')} autoFocus={!g} />
        <Field form={form} name="target" label={t('bible.target')} autoFocus={Boolean(g)} />
        <Field form={form} name="aliases" label={t('bible.termAliases')} hint={t('bible.termAliasesHint')} rows={2} max={4000} />
        <Field form={form} name="note" label={t('bible.entryNote')} hint={t('bible.termNoteHint')} rows={2} max={2000} />
      </div>
    </EntryFormBox>
  )
}
