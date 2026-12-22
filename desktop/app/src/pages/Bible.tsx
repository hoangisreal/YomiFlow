// Series notebook: characters, the A→B address review (a relation picks the
// words through xungho.toml), glossary, and the approve step the translation queue waits for.
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import { api, unwrap, type Schemas } from '../api/client'
import { CheckIcon, LockIcon } from '../components/icons'
import { BOX, Button, ErrorBox, Loading, Page, Panel, SELECT, StatusChip } from '../components/ui'
import { ReferencePanel } from '../components/ReferencePanel'
import { VolumeCrumb } from '../components/VolumeCrumb'
import { withNameVi, withTarget } from '../lib/bible'
import { useConfirm } from '../lib/confirm'
import { toneIndex } from '../lib/cover'
import { useVolumeJob } from '../lib/jobs'
import { stepPrice, usePlan, useStartJob, useVid } from '../lib/volume'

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

export function Bible() {
  const { t, i18n } = useTranslation()
  const vid = useVid()
  const qc = useQueryClient()
  const bible = useQuery({
    queryKey: ['volume', vid, 'bible'],
    queryFn: async () => unwrap(await (await api()).GET('/api/v1/volumes/{vid}/bible', { params: { path: { vid } } })),
  })
  // How many of this volume's lines use each entry (and miss a confirmed term), nested names.
  const usage = useQuery({
    queryKey: ['volume', vid, 'usage'],
    queryFn: async () =>
      unwrap(await (await api()).GET('/api/v1/volumes/{vid}/bible/usage', { params: { path: { vid } } })),
  })
  const hits = new Map((usage.data?.entries ?? []).map((e) => [`${e.kind}:${e.key}`, e]))
  const review = useQuery({
    queryKey: ['volume', vid, 'address'],
    queryFn: async () =>
      unwrap(await (await api()).GET('/api/v1/volumes/{vid}/bible/address', { params: { path: { vid } } })),
  })
  const approve = useMutation({
    mutationFn: async () =>
      unwrap(await (await api()).POST('/api/v1/volumes/{vid}/bible/approve', { params: { path: { vid } } })),
    onSuccess: () => void qc.invalidateQueries({ queryKey: ['volume', vid] }),
  })
  const start = useStartJob(vid)
  const running = useVolumeJob(vid)
  const dismiss = useMutation({
    mutationFn: async (ids: string[]) =>
      unwrap(
        await (await api()).POST('/api/v1/volumes/{vid}/bible/pending/dismiss', {
          params: { path: { vid } },
          body: { characters: ids },
        }),
      ),
    onSuccess: () => void qc.invalidateQueries({ queryKey: ['volume', vid, 'bible'] }),
  })
  const prescanPrice = stepPrice(usePlan(vid).data, 'prescan', i18n.language)
  // The address convention re-derives every rule-decided pair; the changed characters' scenes
  // then wait in the retranslate banner like any other bible change.
  const style = useMutation({
    mutationFn: async (address_style: 'modern' | 'classic') =>
      unwrap(
        await (await api()).PUT('/api/v1/volumes/{vid}/bible/style', {
          params: { path: { vid } },
          body: { address_style, revision: bible.data?.revision ?? '' },
        }),
      ),
    onSuccess: () => void qc.invalidateQueries({ queryKey: ['volume', vid] }),
  })
  // Translator's notes (ADR-0019): off by default; only lines translated afterwards change, so
  // there is no retranslate banner to show.
  const notes = useMutation({
    mutationFn: async (enabled: boolean) =>
      unwrap(
        await (await api()).PUT('/api/v1/volumes/{vid}/bible/translator-notes', {
          params: { path: { vid } },
          body: { enabled, revision: bible.data?.revision ?? '' },
        }),
      ),
    onSuccess: () => void qc.invalidateQueries({ queryKey: ['volume', vid] }),
  })
  // Hand edits (a Vietnamese name, a term's target): the whole bible goes back with its
  // revision, so a Phase 1 merge or another tab's change is refused (409), never overwritten.
  const save = useMutation({
    mutationFn: async (next: typeof b) =>
      unwrap(
        await (await api()).PUT('/api/v1/volumes/{vid}/bible', {
          params: { path: { vid } },
          // What GET returned, edited: only the pair tuple's typing differs (string[] vs [a, b]).
          body: { bible: next as Schemas['Bible'], revision: bible.data?.revision ?? '' },
        }),
      ),
    onSuccess: () => void qc.invalidateQueries({ queryKey: ['volume', vid] }),
  })

  if (bible.isPending) return <Page><Loading /></Page>
  if (bible.isError) {
    return (
      <Page>
        <ErrorBox error={bible.error} onRetry={() => void bible.refetch()} />
      </Page>
    )
  }
  const b = bible.data.bible
  const characters = b.characters ?? []
  const glossary = b.glossary ?? []
  // Kept by the server until their scenes are redone, so leaving the page or closing the app
  // does not lose them. The job that redoes them is already the answer while it runs.
  const changed = running?.job.kind === 'bible-retranslate' ? [] : bible.data.pending_characters

  return (
    <Page className="space-y-6">
      <VolumeCrumb
        vid={vid}
        title={t('bible.title')}
        actions={
          bible.data.approved ? (
            <StatusChip tone="done">
              <CheckIcon className="size-3.5" />
              {t('bible.approved')}
            </StatusChip>
          ) : (
            <Button onClick={() => approve.mutate()} disabled={approve.isPending || characters.length === 0} pending={approve.isPending}>
              {t('bible.approve')}
            </Button>
          )
        }
      />
      {approve.isError && <ErrorBox error={approve.error} />}
      <label className="flex flex-wrap items-center gap-3 text-sm">
        <span className="font-medium">{t('bible.style')}</span>
        <select
          value={b.address_style ?? 'modern'}
          disabled={style.isPending}
          onChange={(e) => style.mutate(e.target.value as 'modern' | 'classic')}
          className={SELECT}
        >
          <option value="modern">{t('bible.styles.modern')}</option>
          <option value="classic">{t('bible.styles.classic')}</option>
        </select>
        <span className="text-xs text-ink-muted">{t('bible.styleHint')}</span>
      </label>
      {style.isError && <ErrorBox error={style.error} />}
      <label className="flex flex-wrap items-center gap-3 text-sm">
        <input
          type="checkbox"
          className="size-4 accent-moss"
          checked={b.translator_notes ?? false}
          disabled={notes.isPending || bible.isFetching}
          onChange={(e) => notes.mutate(e.target.checked)}
        />
        <span className="font-medium">{t('bible.translatorNotes')}</span>
        <span className="text-xs text-ink-muted">{t('bible.translatorNotesHint')}</span>
      </label>
      {notes.isError && <ErrorBox error={notes.error} />}
      {characters.length === 0 && (
        <div className="flex flex-wrap items-center gap-3 rounded-(--radius-card) bg-amber-soft px-5 py-4 text-sm text-amber">
          <span className="min-w-0 flex-1">{t('bible.noCharacters')}</span>
          <Button
            variant="ghost"
            disabled={start.isPending}
            onClick={() => start.mutate({ kind: 'prescan', ask: prescanPrice ? t('volume.paidAbout', { cost: prescanPrice }) : undefined })}
          >
            {t('volume.actions.prescan')}
            {prescanPrice && <span className="font-normal text-ink-muted">{prescanPrice}</span>}
          </Button>
        </div>
      )}
      {changed.length > 0 && (
        <div className="flex flex-wrap items-center gap-3 rounded-(--radius-card) bg-amber-soft px-5 py-4 text-sm text-amber">
          <span className="min-w-0 flex-1">{t('bible.changed', { count: changed.length })}</span>
          <Button
            disabled={start.isPending}
            onClick={() => start.mutate({ kind: 'bible-retranslate', characters: changed })}
          >
            {t('bible.retranslate')}
          </Button>
          <Button variant="ghost" disabled={dismiss.isPending} onClick={() => dismiss.mutate(changed)}>
            {t('bible.keepOld')}
          </Button>
          {start.data?.already_running && <span>{t('jobs.already')}</span>}
        </div>
      )}
      {start.isError && <ErrorBox error={start.error} />}
      {dismiss.isError && <ErrorBox error={dismiss.error} />}
      {save.isError && <ErrorBox error={save.error} />}

      {/* No characters yet: the amber notice above says so and offers the analysis. */}
      {characters.length > 0 && (
        <Panel title={t('bible.characters')}>
          <ul className="grid grid-cols-[repeat(auto-fill,minmax(240px,1fr))] gap-3">
            {characters.map((c) => (
              <CharacterCard
                key={c.id}
                c={c}
                hits={hits.get(`character:${c.id}`)?.hits}
                saving={save.isPending || bible.isFetching}
                onNameVi={(v) => save.mutateAsync(withNameVi(b, c.id, v))}
              />
            ))}
          </ul>
        </Panel>
      )}

      <Panel title={t('bible.address')}>
        {review.isPending && <Loading />}
        {review.isError && <ErrorBox error={review.error} />}
        {review.data && (
          <div className="-mx-5 overflow-x-auto px-5">
          <table className="w-full text-sm">
            <thead className="text-left text-xs font-medium tracking-wider text-ink-muted uppercase">
              <tr className="border-b border-line">
                <th className="py-2 pr-4 font-medium">A → B</th>
                <th className="pr-4 font-medium">{t('bible.selfTerm')} / {t('bible.otherTerm')}</th>
                <th className="pr-4 font-medium">{t('bible.relation')}</th>
                <th className="font-medium">{t('bible.state')}</th>
              </tr>
            </thead>
            <tbody>
              {review.data.rows.map((row) => (
                <AddressLine
                  key={row.key}
                  row={row}
                  revision={review.data.revision}
                  vid={vid}
                />
              ))}
            </tbody>
          </table>
          </div>
        )}
      </Panel>

      {usage.data && usage.data.nested.length > 0 && (
        <div role="note" className="rounded-(--radius-card) bg-amber-soft px-5 py-4 text-sm text-amber">
          <p className="font-semibold">{t('bible.nestedTitle')}</p>
          <ul>
            {usage.data.nested.map((n) => (
              <li key={`${n.inner}|${n.outer}`}>{t('bible.nested', { inner: n.inner, outer: n.outer })}</li>
            ))}
          </ul>
        </div>
      )}

      <Panel title={t('bible.glossary')}>
        {glossary.length === 0 && <p className="text-sm text-ink-muted">{t('bible.noGlossary')}</p>}
        <ul className="grid gap-x-8 text-sm sm:grid-cols-2">
          {glossary.map((g) => {
            const u = hits.get(`term:${g.source}`)
            return (
              <li key={g.source} className="flex min-h-11 flex-wrap items-center gap-x-2 gap-y-1 border-b border-line py-2">
                <span className="font-medium">{g.source}</span>
                <span className="text-ink-muted" aria-hidden>
                  →
                </span>
                <span className="sr-only">:</span>
                <InlineEdit
                  value={g.target}
                  label={t('bible.editTarget', { source: g.source })}
                  disabled={save.isPending || bible.isFetching}
                  required
                  onSave={(v) => save.mutateAsync(withTarget(b, g.source, v))}
                />
                <StatusChip tone={g.status === 'proposed' ? 'idle' : 'done'}>
                  {t(`bible.status.${g.status}`, { defaultValue: g.status })}
                </StatusChip>
                {g.origin === 'reference' && <FromReference evidence={g.evidence ?? []} />}
                {u && <span className="text-xs text-ink-muted">{t('bible.lines', { count: u.hits })}</span>}
                {u?.missing ? <span className="text-xs text-rust">{t('bible.missing', { count: u.missing })}</span> : null}
              </li>
            )
          })}
        </ul>
        {glossary.length > 0 && <p className="mt-2 text-xs text-ink-muted">{t('bible.termNote')}</p>}
        <Termsets vid={vid} />
      </Panel>

      <StyleNotes vid={vid} notes={b.style_notes ?? ''} revision={bible.data.revision} stale={bible.isFetching} />
      <ReferencePanel vid={vid} />
    </Page>
  )
}

type Character = NonNullable<Schemas['Bible']['characters']>[number]

/** §5.3: an initial in the name's tone, name, code, and a two-line description that opens. */
function CharacterCard({
  c,
  hits,
  saving,
  onNameVi,
}: {
  c: Character
  hits: number | undefined
  saving: boolean
  onNameVi: (value: string) => Promise<unknown>
}) {
  const { t } = useTranslation()
  const [open, setOpen] = useState(false)
  return (
    <li className="flex gap-3 rounded-[10px] border border-line bg-paper p-3.5 text-sm">
      <span
        aria-hidden
        className={`tone-${toneIndex(c.name)} tone-bg flex size-9 shrink-0 items-center justify-center rounded-full font-serif font-semibold text-[#fffdf8]`}
      >
        {[...c.name.trim()][0]?.toLocaleUpperCase() ?? '?'}
      </span>
      <div className="min-w-0 flex-1">
        <p className="font-semibold">{c.name}</p>
        <InlineEdit
          value={c.name_vi ?? ''}
          empty={t('bible.noNameVi')}
          label={t('bible.editNameVi', { name: c.name })}
          disabled={saving}
          onSave={onNameVi}
        />
        <p className="text-xs text-ink-muted">
          {c.code}
          {hits !== undefined && ` · ${t('bible.lines', { count: hits })}`}
        </p>
        {c.origin === 'reference' && <FromReference evidence={c.evidence ?? []} />}
        {c.descriptor && (
          <button
            type="button"
            aria-expanded={open}
            onClick={() => setOpen(!open)}
            className={`mt-1 text-left text-ink-muted ${open ? '' : 'line-clamp-2'}`}
          >
            {c.descriptor}
          </button>
        )}
      </div>
    </li>
  )
}

/** Learned from the user's own translation (ADR-0017); hovering shows the lines it came from. */
function FromReference({ evidence }: { evidence: string[] }) {
  const { t } = useTranslation()
  return (
    <StatusChip tone="idle" className="mt-1">
      <span title={evidence.length ? evidence.join('\n') : undefined}>{t('bible.fromReference')}</span>
    </StatusChip>
  )
}

const FIELD = SELECT

/** A value with a small Edit button that turns into a field + Save/Cancel (Enter / Escape). */
function InlineEdit({
  value,
  label,
  empty,
  disabled,
  required,
  onSave,
}: {
  value: string
  label: string
  empty?: string
  disabled: boolean
  required?: boolean
  onSave: (value: string) => Promise<unknown>
}) {
  const { t } = useTranslation()
  const [draft, setDraft] = useState<string | null>(null)
  if (draft === null) {
    return (
      <span className="inline-flex items-center gap-1.5">
        <span className={value ? '' : 'text-ink-muted italic'}>{value || empty}</span>
        <button
          type="button"
          aria-label={label}
          disabled={disabled}
          onClick={() => setDraft(value)}
          className="rounded px-1 text-xs font-medium text-moss underline-offset-2 hover:underline disabled:opacity-50"
        >
          {t('bible.edit')}
        </button>
      </span>
    )
  }
  const text = draft.trim()
  const ok = text !== value.trim() && (!required || text !== '')
  const commit = () => {
    if (!ok) return
    // Close only once saved: a refused save (409, 422) keeps what was typed.
    void onSave(draft).then(() => setDraft(null), () => undefined)
  }
  return (
    <span className="inline-flex flex-wrap items-center gap-1.5">
      <input
        autoFocus
        aria-label={label}
        value={draft}
        maxLength={200}
        onChange={(e) => setDraft(e.target.value)}
        onKeyDown={(e) => {
          if (e.key === 'Enter') commit()
          if (e.key === 'Escape') setDraft(null)
        }}
        className={`${BOX} h-9 w-44`}
      />
      <Button onClick={commit} disabled={!ok || disabled}>
        {t('bible.save')}
      </Button>
      <Button variant="ghost" onClick={() => setDraft(null)}>
        {t('bible.cancel')}
      </Button>
    </span>
  )
}

/** The series' style note and the genre templates that fill it (replace, or append below). */
function StyleNotes({
  vid,
  notes,
  revision,
  stale,
}: {
  vid: number
  notes: string
  revision: string
  stale: boolean
}) {
  const { t } = useTranslation()
  const qc = useQueryClient()
  const confirm = useConfirm()
  const [pick, setPick] = useState('')
  const presets = useQuery({
    queryKey: ['style-presets'],
    queryFn: async () => unwrap(await (await api()).GET('/api/v1/style-presets')),
  })
  const chosen = presets.data?.find((p) => p.name === pick)
  const apply = useMutation({
    mutationFn: async (mode: 'replace' | 'append') => {
      if (mode === 'replace' && notes.trim() && !(await confirm(t('bible.presetReplaceAsk')))) return null
      return unwrap(
        await (await api()).POST('/api/v1/volumes/{vid}/style-presets/{name}/apply', {
          params: { path: { vid, name: pick } },
          body: { mode, revision },
        }),
      )
    },
    // The whole volume: the address review carries the same bible revision, which just changed.
    onSuccess: () => void qc.invalidateQueries({ queryKey: ['volume', vid] }),
  })
  // Until the new revision is back, a second apply would send the old one (409).
  const off = !pick || apply.isPending || stale
  return (
    <Panel title={t('bible.styleNotes')}>
      {notes.trim() ? (
        <p className="text-reading-vi whitespace-pre-wrap">{notes}</p>
      ) : (
        <p className="text-sm text-ink-muted">{t('bible.noStyleNotes')}</p>
      )}
      <div className="mt-4 flex flex-wrap items-center gap-2 border-t border-line pt-4 text-sm">
        <select aria-label={t('bible.preset')} value={pick} onChange={(e) => setPick(e.target.value)} className={FIELD}>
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
    </Panel>
  )
}

/** Shared CSV glossaries in the data folder: import only adds what this series lacks. */
function Termsets({ vid }: { vid: number }) {
  const { t } = useTranslation()
  const qc = useQueryClient()
  const confirm = useConfirm()
  const [pick, setPick] = useState('')
  const [name, setName] = useState('')
  const sets = useQuery({
    queryKey: ['termsets'],
    queryFn: async () => unwrap(await (await api()).GET('/api/v1/termsets')),
  })
  const doImport = useMutation({
    mutationFn: async () =>
      unwrap(
        await (await api()).POST('/api/v1/volumes/{vid}/termsets/{name}/import', { params: { path: { vid, name: pick } } }),
      ),
    onSuccess: () => void qc.invalidateQueries({ queryKey: ['volume', vid] }),
  })
  // Same normalisation as the server's termset_path (removesuffix(".csv") then strip), so the
  // overwrite check compares the file the server will really write.
  const cleanName = (name.endsWith('.csv') ? name.slice(0, -4) : name).trim()
  const doExport = useMutation({
    mutationFn: async () => {
      const name = cleanName
      const exists = sets.data?.some((s) => s.name === name)
      if (exists && !(await confirm(t('bible.termsetOverwriteAsk', { name })))) return null
      return unwrap(
        await (await api()).POST('/api/v1/volumes/{vid}/termsets/{name}/export', {
          params: { path: { vid, name }, query: { overwrite: Boolean(exists) } },
        }),
      )
    },
    onSuccess: (r) => {
      if (!r) return
      setName('')
      void qc.invalidateQueries({ queryKey: ['termsets'] })
    },
  })
  return (
    <div className="mt-4 space-y-2 border-t border-line pt-4 text-sm">
      <p className="text-xs font-medium tracking-wider text-ink-muted uppercase">{t('bible.termsets')}</p>
      <div className="flex flex-wrap items-center gap-2">
        <select aria-label={t('bible.termsetPick')} value={pick} onChange={(e) => setPick(e.target.value)} className={FIELD}>
          <option value="">{t('bible.termsetPick')}</option>
          {sets.data?.map((s) => (
            <option key={s.name} value={s.name} disabled={s.entries < 0}>
              {s.name} · {s.entries < 0 ? t('bible.termsetBroken') : t('bible.termsetEntries', { count: s.entries })}
            </option>
          ))}
        </select>
        <Button variant="ghost" disabled={!pick || doImport.isPending} onClick={() => doImport.mutate()}>
          {t('bible.termsetImport')}
        </Button>
        <span className="mx-2 text-line" aria-hidden>
          |
        </span>
        <input aria-label={t('bible.termsetName')} placeholder={t('bible.termsetName')} value={name} onChange={(e) => setName(e.target.value)} className={`${FIELD} w-40`} />
        <Button variant="ghost" disabled={!name.trim() || doExport.isPending} onClick={() => doExport.mutate()}>
          {t('bible.termsetExport')}
        </Button>
      </div>
      {doImport.data && (
        <p>{t('bible.termsetImported', { added: doImport.data.added.length, skipped: doImport.data.skipped.length })}</p>
      )}
      {doExport.data && <p>{t('bible.termsetExported', { name: doExport.data.name, count: doExport.data.entries })}</p>}
      {(sets.isError || doImport.isError || doExport.isError) && (
        <ErrorBox error={sets.error ?? doImport.error ?? doExport.error} />
      )}
      <p className="text-xs text-ink-muted">{t('bible.termsetHint')}</p>
    </div>
  )
}

function AddressLine({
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
  const [rel, setRel] = useState<Relation>(row.relation ?? { bond: 'unknown', age: 'unknown', tone: 'unknown' })
  const save = useMutation({
    mutationFn: async () =>
      unwrap(
        await (await api()).PUT('/api/v1/volumes/{vid}/bible/address', {
          params: { path: { vid } },
          body: { key: row.key, relation: rel, revision },
        }),
      ),
    onSuccess: () => void qc.invalidateQueries({ queryKey: ['volume', vid] }),
  })
  const select = <K extends keyof Relation>(field: K, choices: Relation[K][]) => (
    <select
      aria-label={t(`bible.relationPart.${String(field)}`, { defaultValue: String(field) })}
      value={rel[field]}
      onChange={(e) => setRel({ ...rel, [field]: e.target.value as Relation[K] })}
      className="h-9 min-w-36 flex-1 basis-36 rounded-lg border border-line bg-paper-raised px-2 text-xs text-ink focus:border-moss focus:outline-none focus-visible:outline-2 focus-visible:outline-focus"
    >
      {choices.map((k) => (
        <option key={k} value={k}>
          {t(`bible.${String(field)}.${String(k)}`, { defaultValue: String(k) })}
        </option>
      ))}
    </select>
  )
  const dirty = JSON.stringify(rel) !== JSON.stringify(row.relation ?? { bond: 'unknown', age: 'unknown', tone: 'unknown' })
  return (
    <tr className={`border-b border-line align-top transition-colors duration-150 ${dirty ? 'bg-paper-sunk' : 'hover:bg-paper-sunk/60'}`}>
      <td className="py-3 pr-4">
        <span className="font-medium">{row.src_name}</span> <span className="text-ink-muted">→</span> {row.dst_name}
        {row.chapter !== null && <span className="block text-xs text-ink-muted">{t('bible.from', { n: row.chapter })}</span>}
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
        {!dirty && row.doubt && (
          // Agreeing with the relation as it stands is a decision too: it clears the doubt.
          <Button variant="ghost" onClick={() => save.mutate()} disabled={save.isPending}>
            {t('bible.keepRelation')}
          </Button>
        )}
        {dirty && (
          <Button onClick={() => save.mutate()} disabled={save.isPending}>
            {t('bible.setRelation')}
          </Button>
        )}
        {save.isError && <ErrorBox error={save.error} />}
      </td>
    </tr>
  )
}
