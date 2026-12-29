import { useMutation, useQueryClient } from '@tanstack/react-query'
import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import { api, unwrap, type Schemas } from '../../api/client'
import { LockIcon } from '../../components/icons'
import { Button, ErrorBox, StatusChip } from '../../components/ui'
import { FromReference } from './InlineEdit'

type Relation = Schemas['Relation']
type AddressRow = Schemas['AddressRow']

// Choices of an address relation; their words are in i18n (bible.bond/age/tone), the same
// wording as bible/xungho.py *_LABELS (the server sends only the combined label).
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

export function AddressLine({
  row,
  revision,
  vid,
}: {
  row: AddressRow
  revision: string
  vid: number
}) {
  const { t } = useTranslation()
  const qc = useQueryClient()
  const known: Relation = row.relation ?? { bond: 'unknown', age: 'unknown', tone: 'unknown' }
  // Only what is chosen here: the rest follows the notebook, which a job or another page changes.
  const [chosen, setChosen] = useState<Partial<Relation>>({})
  const rel: Relation = { ...known, ...chosen }
  const save = useMutation({
    mutationFn: async (relation: Relation) =>
      unwrap(
        await (await api()).PUT('/api/v1/volumes/{vid}/bible/address', {
          params: { path: { vid } },
          body: { key: row.key, relation, revision },
        }),
      ),
    onSuccess: async (_saved, relation) => {
      await qc.invalidateQueries({ queryKey: ['volume', vid] })
      // Saved: the notebook's own from here on. Something chosen meanwhile stays.
      setChosen((now) => ({
        ...(now.bond !== relation.bond && { bond: now.bond }),
        ...(now.age !== relation.age && { age: now.age }),
        ...(now.tone !== relation.tone && { tone: now.tone }),
      }))
    },
  })
  // The translation's own pair, or the notebook's again: both settle the question.
  const words = useMutation({
    mutationFn: async (pair: { self_term: string; other_term: string }) =>
      unwrap(
        await (await api()).PUT('/api/v1/volumes/{vid}/bible/address/words', {
          params: { path: { vid } },
          body: { key: row.key, self_term: pair.self_term, other_term: pair.other_term, revision },
        }),
      ),
    onSuccess: () => void qc.invalidateQueries({ queryKey: ['volume', vid] }),
  })
  const offer = row.suggestion
  const said = (pair: { self_term: string; other_term: string }) => ({ words: `${pair.self_term} / ${pair.other_term}` })
  const select = <K extends keyof Relation>(field: K, choices: Relation[K][]) => (
    <select
      aria-label={t(`bible.relationPart.${String(field)}`, { defaultValue: String(field) })}
      value={rel[field]}
      onChange={(e) => setChosen({ ...chosen, [field]: e.target.value as Relation[K] })}
      className="h-9 min-w-36 flex-1 basis-36 rounded-lg border border-line bg-paper-raised px-2 text-xs text-ink focus:border-moss focus:outline-none focus-visible:outline-2 focus-visible:outline-focus"
    >
      {choices.map((k) => (
        <option key={k} value={k}>
          {t(`bible.${String(field)}.${String(k)}`, { defaultValue: String(k) })}
        </option>
      ))}
    </select>
  )
  const dirty = (['bond', 'age', 'tone'] as const).some((part) => rel[part] !== known[part])
  return (
    <>
    <tr className={`${offer ? '' : 'border-b border-line'} align-top transition-colors duration-150 ${dirty ? 'bg-paper-sunk' : 'hover:bg-paper-sunk/60'}`}>
      <td className="py-3 pr-4">
        <span className="font-medium">{row.src_name}</span> <span className="text-ink-muted">→</span> {row.dst_name}
        {row.chapter !== null && <span className="block text-xs text-ink-muted">{t('bible.from', { volume: row.volume, n: row.chapter })}</span>}
        {row.doubt && <span className="block text-xs text-amber">{row.doubt}</span>}
      </td>
      <td className="py-3 pr-4">
        {row.self_term} / {row.other_term}
        {row.call_name && <span className="text-ink-muted"> ({row.call_name})</span>}
        {row.terms_from === 'reference' && (
          <span className="block">
            <FromReference evidence={[]} />
          </span>
        )}
      </td>
      <td className="py-2 pr-4">
        <div className="flex flex-wrap gap-1.5">
          {select('bond', BOND)}
          {select('age', AGE)}
          {select('tone', TONE)}
        </div>
      </td>
      <td className="space-y-2 py-3">
        {row.needs_review ? (
          <StatusChip tone="running">{t('bible.review')}</StatusChip>
        ) : (
          <StatusChip tone={row.status === 'proposed' ? 'idle' : 'done'}>
            {row.status === 'pinned' && <LockIcon className="size-3.5" />}
            {t(`bible.status.${row.status}`, { defaultValue: row.status })}
          </StatusChip>
        )}
        {!dirty && !offer && row.doubt && (
          // Agreeing with the relation as it stands is a decision too: it clears the doubt.
          <Button variant="ghost" onClick={() => save.mutate(rel)} disabled={save.isPending}>
            {t('bible.keepRelation')}
          </Button>
        )}
        {dirty && (
          <Button onClick={() => save.mutate(rel)} disabled={save.isPending}>
            {t('bible.setRelation')}
          </Button>
        )}
        {save.isError && <ErrorBox error={save.error} />}
      </td>
    </tr>
    {offer && (
      // A row of its own: the columns are too narrow for a sentence and two buttons.
      <tr className="border-b border-line">
        <td colSpan={4} className="pb-3">
          <span className="flex flex-wrap items-center gap-x-4 gap-y-2">
            <span className="text-amber">{t('bible.spoken', { ...said(offer), lines: offer.lines, total: offer.total })}</span>
            <Button size="sm" onClick={() => words.mutate(offer)} disabled={dirty || words.isPending}>
              {t('bible.takeWords', said(offer))}
            </Button>
            <Button size="sm" variant="ghost" onClick={() => words.mutate(row)} disabled={dirty || words.isPending}>
              {t('bible.keepWords', said(row))}
            </Button>
          </span>
          {words.isError && <ErrorBox error={words.error} />}
        </td>
      </tr>
    )}
    </>
  )
}
