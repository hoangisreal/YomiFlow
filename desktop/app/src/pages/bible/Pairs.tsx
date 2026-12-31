// Who calls whom what. A pair is a line of text; its choices are only there while it is edited:
// a series has a hundred pairs, and three select boxes on each could not be read.
import { useMutation } from '@tanstack/react-query'
import type { TFunction } from 'i18next'
import { useSearch } from '@tanstack/react-router'
import { useEffect, useState } from 'react'
import { useTranslation } from 'react-i18next'
import type { Schemas } from '../../api/client'
import { LockIcon } from '../../components/icons'
import { Button, ErrorBox, Panel, StatusChip } from '../../components/ui'
import { matches } from '../../lib/text/search'
import { useConfirm } from '../../lib/ui/confirm'
import { NEW, useEntryForm, useEntryGone, type Editing } from './editing'
import { EditButton, EntryFormBox, Field, FromReference, ListBar } from './entries'
import type { Notebook } from './useNotebook'

type Relation = Schemas['Relation']
type Row = Schemas['AddressRow']
type Words = { self_term: string; other_term: string }

const GROUP = '*group' // spoken to everybody
// The words are in i18n (bible.bond/age/tone), the same as in content/bible/xungho.py *_LABELS.
const BOND: Relation['bond'][] = [
  'unknown',
  'stranger',
  'classmate',
  'friend',
  'childhood_friend',
  'lovers',
  'sibling',
  'parent_child',
  'senior_junior',
  'teacher',
  'work',
  'rival',
  'master_servant',
]
const AGE: Relation['age'][] = ['unknown', 'older', 'same', 'younger']
const TONE: Relation['tone'][] = ['unknown', 'polite', 'warm', 'teasing', 'rough', 'cold']

export function Pairs({ book, editing, rows }: { book: Notebook; editing: Editing; rows: Row[] }) {
  const { t } = useTranslation()
  const pair = useSearch({ strict: false }).pair
  useEffect(() => {
    if (!pair) return
    const frame = requestAnimationFrame(() => document.getElementById(`pair-${pair}`)?.scrollIntoView({ block: 'center' }))
    return () => cancelAnimationFrame(frame)
  }, [pair])
  const [query, setQuery] = useState('')
  const [only, setOnly] = useState(false)
  useEntryGone(editing, (key) => rows.some((r) => r.key === key))
  const waiting = rows.filter((r) => r.needs_review).length
  const text = (r: Row) => [r.src_name, r.dst_name, r.self_term, r.other_term, r.call_name].join(' ')
  const shown = rows.filter(
    (r) => r.key === editing.open || ((!only || !waiting || r.needs_review) && matches(text(r), query)),
  )
  const speakers = [...new Set(shown.map((r) => r.src))]
  const nobody = (book.view.bible.characters ?? []).length === 0
  return (
    <Panel>
      <ListBar
        editing={editing}
        search={t('bible.findPair')}
        query={query}
        onQuery={setQuery}
        waiting={waiting ? t('bible.reviewOnly', { count: waiting }) : null}
        only={only}
        onOnly={setOnly}
        add={t('bible.addPair')}
      />
      {editing.open === NEW && <PairForm book={book} editing={editing} />}
      {rows.length === 0 && editing.open !== NEW && (
        <p className="text-sm text-ink-muted">{nobody ? t('bible.noPairsNoPeople') : t('bible.noPairs')}</p>
      )}
      {rows.length > 0 && shown.length === 0 && <p className="text-sm text-ink-muted">{t('bible.noMatch')}</p>}
      <div className="space-y-5">
        {speakers.map((src) => {
          const said = shown.filter((r) => r.src === src)
          const title = t('bible.saysTo', { name: said[0].src_name })
          return (
            <section key={src} aria-label={title}>
              <h3 className="border-b border-line pb-1.5 text-sm font-semibold">{title}</h3>
              <ul className="divide-y divide-line/70">
                {said.map((row) => (
                  <li key={row.key} id={`pair-${row.key}`} className={`py-2 text-sm ${pair === row.key ? "bg-amber-soft" : ""}`}>
                    {editing.open === row.key ? (
                      <PairForm book={book} editing={editing} row={row} />
                    ) : (
                      <PairRow book={book} editing={editing} row={row} />
                    )}
                  </li>
                ))}
              </ul>
            </section>
          )
        })}
      </div>
    </Panel>
  )
}

/** With where it starts: two people may have a pair for each stage of what they are. */
function pairName(t: TFunction, row: Row) {
  const pair = `${row.src_name} → ${row.dst === GROUP ? t('bible.everyone') : row.dst_name}`
  return row.chapter === null ? pair : `${pair} (${t('bible.from', { volume: row.volume, n: row.chapter })})`
}

export function PairRow({ book, editing, row }: { book: Notebook; editing: Editing; row: Row }) {
  const { t } = useTranslation()
  const dst = row.dst === GROUP ? t('bible.everyone') : row.dst_name
  const pair = pairName(t, row)
  // The translation's own pair, or the notebook's again: both settle the question.
  const settle = useMutation({ mutationFn: (words: Words) => book.settleWords(row.key, words) })
  const offer = row.suggestion
  const said = (p: Words) => ({ words: `${p.self_term} / ${p.other_term}` })
  const { bond = 'unknown', tone = 'unknown' } = row.relation ?? {}
  const relation = [
    bond !== 'unknown' ? t(`bible.bond.${bond}`) : '',
    tone !== 'unknown' ? t(`bible.tone.${tone}`) : '',
  ].filter(Boolean)
  return (
    <>
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
        <p className="min-w-0 flex-1 basis-64">
          <span className="text-ink-muted">→</span> <span className="font-medium">{dst}</span>
          {': '}
          <span>{said(row).words}</span>
          {row.call_name && <span className="text-ink-muted"> ({row.call_name})</span>}
          {relation.length > 0 && <span className="text-xs text-ink-muted"> · {relation.join(', ')}</span>}
          {row.chapter !== null && (
            <span className="text-xs text-ink-muted"> · {t('bible.from', { volume: row.volume, n: row.chapter })}</span>
          )}
        </p>
        {row.terms_from === 'reference' && <FromReference evidence={[]} />}
        {row.needs_review ? (
          <StatusChip tone="running">{t('bible.review')}</StatusChip>
        ) : (
          <StatusChip tone={row.status === 'proposed' ? 'idle' : 'done'}>
            {row.status === 'pinned' && <LockIcon className="size-3.5" />}
            {t(`bible.status.${row.status}`, { defaultValue: row.status })}
          </StatusChip>
        )}
        {row.needs_review && !offer && (
          <Button
            size="sm"
            variant="ghost"
            aria-label={t('bible.rightPair', { pair })}
            disabled={settle.isPending}
            onClick={() => settle.mutate(row)}
          >
            {t('bible.right')}
          </Button>
        )}
        <EditButton editing={editing} id={row.key} label={t('bible.editEntry', { name: pair })} />
      </div>
      {row.doubt && <p className="text-xs text-amber">{row.doubt}</p>}
      {offer && (
        <div className="mt-1 flex flex-wrap items-center gap-x-4 gap-y-2">
          <span className="text-amber">{t('bible.spoken', { ...said(offer), lines: offer.lines, total: offer.total })}</span>
          <Button size="sm" onClick={() => settle.mutate(offer)} disabled={settle.isPending}>
            {t('bible.takeWords', said(offer))}
          </Button>
          <Button size="sm" variant="ghost" onClick={() => settle.mutate(row)} disabled={settle.isPending}>
            {t('bible.keepWords', said(row))}
          </Button>
        </div>
      )}
      {settle.isError && <ErrorBox error={settle.error} />}
    </>
  )
}

function PairForm({ book, editing, row }: { book: Notebook; editing: Editing; row?: Row }) {
  const { t } = useTranslation()
  const confirm = useConfirm()
  const people = (book.view.bible.characters ?? []).map((c) => ({ value: c.id, label: c.name }))
  const nobody = { value: '', label: t('bible.pickPerson') }
  const everyone = { value: GROUP, label: t('bible.everyone') }
  const form = useEntryForm({
    editing,
    current: {
      src: row?.src ?? '',
      dst: row?.dst ?? '',
      self_term: row?.self_term ?? '',
      other_term: row?.other_term ?? '',
      call_name: row?.call_name ?? '',
      bond: row?.relation?.bond ?? 'unknown',
      age: row?.relation?.age ?? 'unknown',
      tone: row?.relation?.tone ?? 'unknown',
    },
    required: ['src', 'dst'],
    save: ({ bond, age, tone, ...rest }) => {
      // One part changed sends all three: the relation is one value to the notebook.
      const related = bond !== undefined || age !== undefined || tone !== undefined
      const relation = { bond: form.value('bond'), age: form.value('age'), tone: form.value('tone') } as Relation
      return book.change([
        {
          kind: 'pair',
          op: row ? 'edit' : 'add',
          ...(row && { key: row.key }),
          ...rest,
          ...(related && { relation }),
        },
      ])
    },
  })
  const name = row ? pairName(t, row) : ''
  // An edit starts with this volume; a deletion cannot, so the earlier ones are named first.
  const remove = async (gone: Row) => {
    const { volume } = book.view
    if ((gone.volume ?? 1) < volume && !(await confirm(t('bible.deletePairAsk', { name, volume })))) return false
    return book.remove({ kind: 'pair', op: 'delete', key: gone.key }, t('bible.deleted', { name }))
  }
  return (
    <EntryFormBox
      form={form}
      editing={editing}
      label={row ? t('bible.editEntry', { name }) : t('bible.addPair')}
      onDelete={row && (() => remove(row))}
    >
      {row ? (
        <p className="font-semibold">{name}</p>
      ) : (
        <div className="grid gap-3 sm:grid-cols-2">
          <Field form={form} name="src" label={t('bible.speaker')} choices={[nobody, ...people]} autoFocus />
          <Field form={form} name="dst" label={t('bible.listener')} choices={[nobody, ...people, everyone]} />
        </div>
      )}
      <div className="grid gap-3 sm:grid-cols-3">
        <Field form={form} name="self_term" label={t('bible.selfTerm')} max={40} autoFocus={Boolean(row)} />
        <Field form={form} name="other_term" label={t('bible.otherTerm')} max={40} />
        <Field form={form} name="call_name" label={t('bible.callName')} />
      </div>
      <p className="text-xs text-ink-muted">{t('bible.relationHint')}</p>
      <div className="grid gap-3 sm:grid-cols-3">
        <Field
          form={form}
          name="bond"
          label={t('bible.relationPart.bond')}
          choices={BOND.map((k) => ({ value: k, label: t(`bible.bond.${k}`) }))}
        />
        <Field
          form={form}
          name="age"
          label={t('bible.relationPart.age')}
          choices={AGE.map((k) => ({ value: k, label: t(`bible.age.${k}`) }))}
        />
        <Field
          form={form}
          name="tone"
          label={t('bible.relationPart.tone')}
          choices={TONE.map((k) => ({ value: k, label: t(`bible.tone.${k}`) }))}
        />
      </div>
    </EntryFormBox>
  )
}
