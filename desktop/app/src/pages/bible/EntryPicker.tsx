// A list of changes to the notebook to tick, with what each says now and would say: of a shared file
// or of what a model proposes. The parent keeps the ticks, by entry, and saves what is taken.
import { Fragment, type ReactNode } from 'react'
import { useTranslation } from 'react-i18next'
import type { Schemas } from '../../api/client'
import { Button } from '../../components/ui'
import { errorText } from '../../lib/text/errors'

export type Entry = Schemas['SharedEntry']
const STATES = ['new', 'adds', 'differs', 'deleted', 'unusable'] as const

export function EntryPicker({
  texts,
  name,
  entries,
  wanted,
  picked,
  onPick,
  take,
  onClose,
  children,
}: {
  texts: 'share' | 'ask'
  name: string
  entries: Entry[]
  /** Ticked until the reader says otherwise. */
  wanted: (e: Entry) => boolean
  picked: Record<string, boolean>
  onPick: (more: Record<string, boolean>) => void
  take: { isPending: boolean; mutate: (entries: Entry[]) => void }
  onClose: () => void
  children: ReactNode
}) {
  const { t } = useTranslation()
  const ticked = new Set(entries.filter((e) => picked[e.key] ?? wanted(e)).map((e) => e.key))
  const possible = (e: Entry) => e.changes!.length > 0 && e.needs!.every((key) => ticked.has(key))
  const on = (e: Entry) => ticked.has(e.key) && possible(e)
  const taken = entries.filter(on)
  const flip = (some: Entry[], to: boolean) => onPick(Object.fromEntries(some.map((e) => [e.key, to])))
  return (
    <section aria-label={name} className="space-y-4 border-t border-line pt-4">
      {children}
      {entries.length === 0 && <p>{t(`bible.${texts}.nothing`)}</p>}
      {STATES.map((state) => {
        const group = entries.filter((e) => e.state === state)
        if (!group.length) return null
        const all = group.every((e) => ticked.has(e.key))
        return (
          <fieldset key={state} className="min-w-0">
            <legend className="font-semibold">{t(`bible.${texts}.state.${state}`, { count: group.length })}</legend>
            {texts === 'share' && <p className="text-xs text-ink-muted">{t(`bible.share.about.${state}`)}</p>}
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
            {t(`bible.${texts}.take`, { count: taken.length })}
          </Button>
        )}
        <Button variant="ghost" disabled={take.isPending} onClick={onClose}>
          {t(`bible.${texts}.close`)}
        </Button>
      </div>
    </section>
  )
}

const place = (at?: Schemas['Anchor'] | null) => (at ? `${at.volume} ${at.chapter} ${at.segment}` : '')

function Row({ e, on, off, onFlip }: { e: Entry; on: boolean; off: boolean; onFlip: (on: boolean) => void }) {
  const { t } = useTranslation()
  const label = e.kind === 'style' ? t('bible.styleNotes') : e.label.replace('*group', t('bible.everyone'))
  // Who goes takes these along; the rest of a person who goes is no news.
  const along = e.state === 'deleted' ? e.fields.filter((f) => f.name === 'pairs' || f.name === 'chapters') : []
  const fields = e.state === 'deleted' && e.kind === 'person' ? [] : e.fields
  const value = (field: string, text: string) =>
    field === 'gender' ? t(`bible.genders.${text}`, { defaultValue: text }) : text
  return (
    <label className={`flex items-start gap-3 px-3 py-2 ${off ? 'text-ink-muted' : ''}`}>
      <input type="checkbox" className="mt-0.5 size-4 shrink-0 accent-moss" checked={on} disabled={off} onChange={(ev) => onFlip(ev.target.checked)} />
      <span className="min-w-0 flex-1">
        <span className="font-medium">{label}</span>
        <span className="block text-xs whitespace-pre-line">
          {along.map((f) => (
            <span key={f.name} className="mr-3 inline-block text-rust">
              {t(`bible.ask.${f.name}Too`, { count: Number(f.mine) })}
            </span>
          ))}
          {fields.map((f, n) => (
            <Fragment key={n}>
              {f.start && place(f.start) !== place(fields[n - 1]?.start) && (
                <span className="block text-ink-muted">{t('bible.from', { volume: f.start.volume, n: f.start.chapter })}</span>
              )}
              <span className="mr-3 inline-block">
                {e.kind !== 'style' && <span className="text-ink-muted">{t(`bible.share.field.${f.name}`, { defaultValue: f.name })}: </span>}
                {(e.state === 'differs' || e.state === 'deleted') && f.mine && (
                  <>
                    <del className="text-ink-muted">{value(f.name, f.mine)}</del>
                    {(f.theirs || e.state === 'differs') && ' → '}
                  </>
                )}
                {f.theirs ? value(f.name, f.theirs) : e.state === 'deleted' ? null : t('bible.ask.cleared')}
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
