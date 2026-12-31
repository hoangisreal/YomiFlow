// Batch fixes for one volume: find & replace in the translation (a hand edit, so it locks the
// lines), suggestions drawn from the reader's repeated hand edits, and the post-translation
// replacement rules (applied to machine text on every write). All preview first; the server
// recomputes the targets from the query, never trusting the page.
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useState, type FormEvent } from 'react'
import { useTranslation } from 'react-i18next'
import { api, unwrap, unwrapVoid, type Schemas } from '../api/client'
import { Badge, BOX, Button, Card, ErrorBox, Loading, Page } from '../components/ui'
import { VolumeCrumb } from '../components/VolumeCrumb'
import { useConfirm } from '../lib/ui/confirm'
import { errorText } from '../lib/text/errors'
import { stripTags } from '../lib/text/text'
import { useVid } from '../lib/jobs/volume'

type Query = Schemas['ReplaceQuery']
type RuleInput = Schemas['RuleInput']
type Suggestion = Schemas['Suggestion']

const FIELD = BOX

export function Tools() {
  const { t } = useTranslation()
  const vid = useVid()
  // Shared so a rule added from a suggestion opens the rules' own preview right away.
  const check = useRulesCheck(vid)
  return (
    <Page className="space-y-6">
      <VolumeCrumb vid={vid} title={t('tools.title')} />
      <FindReplace vid={vid} />
      <Suggestions vid={vid} check={check} />
      <Rules vid={vid} check={check} />
    </Page>
  )
}

// Rules act on new machine text automatically; this runs them over what is already there.
function useRulesCheck(vid: number) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async (write: boolean) =>
      unwrap(
        await (await api()).POST('/api/v1/volumes/{vid}/rules/apply', { params: { path: { vid }, query: { write } } }),
      ),
    onSuccess: (r) => r.written && void qc.invalidateQueries({ queryKey: ['volume', vid] }),
  })
}

type RulesCheck = ReturnType<typeof useRulesCheck>

function Check({ label, checked, onChange }: { label: string; checked: boolean; onChange: (v: boolean) => void }) {
  return (
    <label className="inline-flex min-h-9 cursor-pointer items-center gap-2 text-sm">
      <input type="checkbox" className="size-4 accent-moss" checked={checked} onChange={(e) => onChange(e.target.checked)} />
      {label}
    </label>
  )
}

function FindReplace({ vid }: { vid: number }) {
  const { t } = useTranslation()
  const qc = useQueryClient()
  const confirm = useConfirm()
  const [q, setQ] = useState<Query>({ find: '', replace: '', ignore_case: false, whole_word: false, scope: 'volume' })
  // The preview belongs to the query it was made from; editing the query hides it.
  const [shown, setShown] = useState<Query | null>(null)
  // A replace is not a hand edit unless asked: unlocked lines may be translated again later.
  const [lock, setLock] = useState(false)
  const preview = useMutation({
    mutationFn: async (query: Query) =>
      unwrap(await (await api()).POST('/api/v1/volumes/{vid}/replace/preview', { params: { path: { vid } }, body: query })),
    onSuccess: (_d, query) => setShown(query),
  })
  const apply = useMutation({
    mutationFn: async (query: Query) => {
      const hits = preview.data?.matches.filter((m) => !m.error) ?? []
      if (!(await confirm(t(lock ? 'tools.replaceAskLock' : 'tools.replaceAsk', { count: hits.length })))) return null
      const done = unwrap(
        await (await api()).POST('/api/v1/volumes/{vid}/replace/apply', {
          params: { path: { vid } },
          body: {
            query,
            segment_ids: hits.map((m) => m.segment_id),
            lock,
            before: Object.fromEntries(hits.map((m) => [m.segment_id, m.before])),
          },
        }),
      )
      // Only a truncated preview leaves lines behind; otherwise what "still matches" is just
      // the replaced lines again (e.g. "Rin" → "Rin-chan").
      return { ...done, partial: preview.data?.truncated ?? false }
    },
    onSuccess: (r) => {
      if (!r) return
      setShown(null)
      void qc.invalidateQueries({ queryKey: ['volume'] })
    },
  })
  const set = (patch: Partial<Query>) => {
    setQ({ ...q, ...patch })
    setShown(null)
  }
  const submit = (e: FormEvent) => {
    e.preventDefault()
    if (q.find) preview.mutate(q)
  }
  // `q` is replaced by every edit: a preview that came late belongs to an older one.
  const current = shown === q ? shown : null
  const matches = current ? (preview.data?.matches ?? []) : []
  const skipped = matches.filter((m) => m.error).length

  return (
    <Card title={t('tools.replace')}>
      <form onSubmit={submit} className="space-y-3">
        <div className="flex flex-wrap gap-2">
          <input aria-label={t('tools.find')} placeholder={t('tools.find')} value={q.find} onChange={(e) => set({ find: e.target.value })} className={`${FIELD} min-w-56 flex-1`} />
          <input aria-label={t('tools.with')} placeholder={t('tools.with')} value={q.replace} onChange={(e) => set({ replace: e.target.value })} className={`${FIELD} min-w-56 flex-1`} />
        </div>
        <div className="flex flex-wrap items-center gap-4">
          <Check label={t('tools.caseSensitive')} checked={!q.ignore_case} onChange={(v) => set({ ignore_case: !v })} />
          <Check label={t('tools.wholeWord')} checked={q.whole_word} onChange={(v) => set({ whole_word: v })} />
          <Check label={t('tools.wholeSeries')} checked={q.scope === 'series'} onChange={(v) => set({ scope: v ? 'series' : 'volume' })} />
          <span className="flex-1" />
          <Button type="submit" variant="ghost" disabled={!q.find || preview.isPending}>
            {t('tools.preview')}
          </Button>
        </div>
      </form>
      {preview.isError && <ErrorBox error={preview.error} />}
      {apply.isError && <ErrorBox error={apply.error} />}
      {apply.data && (
        <p className="mt-3 text-sm">
          {t('tools.replaced', { count: apply.data.applied, skipped: apply.data.skipped })}
          {apply.data.partial && apply.data.preview.matches.some((m) => !m.error) && (
            <span className="ml-1 text-amber">
              {t('tools.remaining', { count: apply.data.preview.matches.filter((m) => !m.error).length })}
            </span>
          )}
        </p>
      )}
      {current && (
        <div className="mt-4 space-y-3">
          <p className="text-sm text-ink-muted">
            {matches.length ? t('tools.found', { count: matches.length - skipped }) : t('tools.noneFound')}
            {skipped > 0 && ` · ${t('tools.foundSkipped', { count: skipped })}`}
            {preview.data?.truncated && ` ${t('tools.truncated')}`}
          </p>
          <ul className="max-h-96 divide-y divide-line overflow-auto text-sm">
            {matches.map((m) => (
              <li key={m.segment_id} className="py-2">
                <span className="mr-2 text-xs text-ink-muted">#{m.ordinal}</span>
                {m.error ? (
                  <span title={m.error}>
                    <Badge tone="amber">{t('tools.cannotReplace')}</Badge>
                  </span>
                ) : (
                  <>
                    <del className="text-ink-muted">{stripTags(m.before)}</del>
                    <span className="mx-1 text-ink-muted">→</span>
                    <span className="font-serif">{stripTags(m.after)}</span>
                  </>
                )}
              </li>
            ))}
          </ul>
          {matches.some((m) => !m.error) && (
            <div className="flex flex-wrap items-center gap-4">
              <Button onClick={() => apply.mutate(current)} disabled={apply.isPending}>
                {t('tools.apply')}
              </Button>
              <Check label={t('tools.lockEdits')} checked={lock} onChange={setLock} />
            </div>
          )}
        </div>
      )}
    </Card>
  )
}

const EMPTY_RULE: RuleInput = { pattern: '', replacement: '', is_regex: false, case_sensitive: false, enabled: true, note: '' }

function Rules({ vid, check }: { vid: number; check: RulesCheck }) {
  const { t } = useTranslation()
  const qc = useQueryClient()
  const confirm = useConfirm()
  const [draft, setDraft] = useState<RuleInput>(EMPTY_RULE)
  const [global, setGlobal] = useState(false)
  const key = ['volume', vid, 'rules']
  const rules = useQuery({
    queryKey: key,
    queryFn: async () => unwrap(await (await api()).GET('/api/v1/volumes/{vid}/rules', { params: { path: { vid } } })),
  })
  // Any rule change makes a shown preview (and its Write button) describe other rules: drop it.
  const refresh = () => {
    check.reset()
    void qc.invalidateQueries({ queryKey: key })
  }
  const add = useMutation({
    mutationFn: async () =>
      unwrap(
        await (await api()).POST('/api/v1/volumes/{vid}/rules', {
          params: { path: { vid }, query: { scope: global ? 'global' : 'series' } },
          body: draft,
        }),
      ),
    onSuccess: () => {
      setDraft(EMPTY_RULE)
      refresh()
    },
  })
  const toggle = useMutation({
    mutationFn: async (r: Schemas['RuleRow']) =>
      unwrap(
        await (await api()).PUT('/api/v1/rules/{rule_id}', {
          params: { path: { rule_id: r.id } },
          body: { pattern: r.pattern, replacement: r.replacement, is_regex: r.is_regex, case_sensitive: r.case_sensitive, note: r.note, enabled: !r.enabled },
        }),
      ),
    onSuccess: refresh,
  })
  const remove = useMutation({
    mutationFn: async (id: number) => {
      if (!(await confirm(t('tools.ruleDeleteAsk')))) return
      unwrapVoid(await (await api()).DELETE('/api/v1/rules/{rule_id}', { params: { path: { rule_id: id } } }))
    },
    onSuccess: refresh,
  })
  // Ask before mutating, so cancelling keeps the preview on screen.
  const write = async () => {
    if (await confirm(t('tools.rulesWriteAsk', { count: check.data?.changes.length ?? 0 }))) check.mutate(true)
  }

  return (
    <Card title={t('tools.rules')}>
      <p className="mb-3 text-sm text-ink-muted">{t('tools.rulesHint')}</p>
      {rules.isPending && <Loading />}
      {rules.isError && <ErrorBox error={rules.error} />}
      {rules.data && rules.data.rules.length === 0 && <p className="text-sm text-ink-muted">{t('tools.noRules')}</p>}
      <ul className="divide-y divide-line text-sm">
        {rules.data?.rules.map((r) => (
          <li key={r.id} className={`flex flex-wrap items-center gap-3 py-2 ${r.enabled ? '' : 'opacity-50'}`}>
            <input type="checkbox" className="size-4 accent-moss" aria-label={t('tools.ruleOn')} checked={r.enabled} onChange={() => toggle.mutate(r)} />
            <code className="rounded bg-paper-sunk px-1.5 py-0.5">{r.pattern}</code>
            <span className="text-ink-muted">→</span>
            <code className="rounded bg-paper-sunk px-1.5 py-0.5">{r.replacement || '∅'}</code>
            {r.is_regex && <Badge>regex</Badge>}
            {r.series_id === null && <Badge tone="indigo">{t('tools.everySeries')}</Badge>}
            <span className="flex-1 truncate text-ink-muted">{r.note}</span>
            <Button variant="ghost" onClick={() => remove.mutate(r.id)}>
              {t('tools.ruleDelete')}
            </Button>
            {r.enabled && r.problem && (
              <p className="basis-full text-amber">
                {t('tools.ruleSkipped', { reason: errorText(r.problem.code, r.problem.params, r.problem.detail) })}
              </p>
            )}
          </li>
        ))}
      </ul>
      <form
        className="mt-4 flex flex-wrap items-center gap-2"
        onSubmit={(e) => {
          e.preventDefault()
          if (draft.pattern) add.mutate()
        }}
      >
        <input aria-label={t('tools.pattern')} placeholder={t('tools.pattern')} value={draft.pattern} onChange={(e) => setDraft({ ...draft, pattern: e.target.value })} className={`${FIELD} w-48`} />
        <input aria-label={t('tools.replacement')} placeholder={t('tools.replacement')} value={draft.replacement} onChange={(e) => setDraft({ ...draft, replacement: e.target.value })} className={`${FIELD} w-48`} />
        <input aria-label={t('tools.note')} placeholder={t('tools.note')} value={draft.note} onChange={(e) => setDraft({ ...draft, note: e.target.value })} className={`${FIELD} min-w-40 flex-1`} />
        <Check label={t('tools.caseSensitive')} checked={draft.case_sensitive} onChange={(v) => setDraft({ ...draft, case_sensitive: v })} />
        <Check label={t('tools.everySeries')} checked={global} onChange={setGlobal} />
        <details className="text-sm">
          <summary className="cursor-pointer text-ink-muted hover:text-ink">{t('tools.advanced')}</summary>
          <Check label={t('tools.regex')} checked={draft.is_regex} onChange={(v) => setDraft({ ...draft, is_regex: v })} />
        </details>
        <Button type="submit" variant="ghost" disabled={!draft.pattern || add.isPending}>
          {t('tools.addRule')}
        </Button>
      </form>
      {add.isError && <ErrorBox error={add.error} />}
      {(toggle.isError || remove.isError) && <ErrorBox error={toggle.error ?? remove.error} />}
      <div className="mt-4 flex flex-wrap items-center gap-3 border-t border-line pt-4 text-sm">
        <Button variant="ghost" onClick={() => check.mutate(false)} disabled={check.isPending}>
          {t('tools.rulesCheck')}
        </Button>
        {check.data && !check.data.written && (
          <>
            <span>{t('tools.rulesWould', { count: check.data.changes.length })}</span>
            {check.data.changes.length > 0 && (
              <Button onClick={() => void write()} disabled={check.isPending}>
                {t('tools.rulesWrite')}
              </Button>
            )}
          </>
        )}
        {check.data?.written && <span>{t('tools.rulesWritten', { count: check.data.changes.length })}</span>}
      </div>
      {check.isError && <ErrorBox error={check.error} />}
      {check.data && !check.data.written && check.data.changes.length > 0 && (
        <ul className="mt-3 max-h-72 divide-y divide-line overflow-auto text-sm">
          {check.data.changes.slice(0, 200).map((c) => (
            <li key={c.segment_id} className="py-2">
              <del className="text-ink-muted">{stripTags(c.before)}</del>
              <span className="mx-1 text-ink-muted">→</span>
              <span className="font-serif">{stripTags(c.after)}</span>
            </li>
          ))}
        </ul>
      )}
    </Card>
  )
}

// Repeated hand edits of the series (free, offline). The page sends back only which change was
// picked; the server finds it again and builds the rule or the notebook entry itself.
function Suggestions({ vid, check }: { vid: number; check: RulesCheck }) {
  const { t } = useTranslation()
  const qc = useQueryClient()
  const key = ['volume', vid, 'rule-suggestions']
  const list = useQuery({
    queryKey: key,
    queryFn: async () =>
      unwrap(await (await api()).GET('/api/v1/volumes/{vid}/rule-suggestions', { params: { path: { vid } } })),
  })
  const pick = (s: Suggestion) => ({ old: s.old, new: s.new })
  const toRule = useMutation({
    mutationFn: async (s: Suggestion) =>
      unwrap(await (await api()).POST('/api/v1/volumes/{vid}/rule-suggestions/rule', { params: { path: { vid } }, body: pick(s) })),
    onMutate: () => {
      toTerm.reset()
      dismiss.reset()
    },
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: key })
      void qc.invalidateQueries({ queryKey: ['volume', vid, 'rules'] })
      check.mutate(false)
    },
  })
  const toTerm = useMutation({
    mutationFn: async (s: Suggestion) =>
      unwrap(
        await (await api()).POST('/api/v1/volumes/{vid}/rule-suggestions/glossary', { params: { path: { vid } }, body: pick(s) }),
      ),
    onMutate: () => {
      toRule.reset()
      dismiss.reset()
    },
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: key })
      void qc.invalidateQueries({ queryKey: ['volume', vid, 'bible'] })
    },
  })
  const dismiss = useMutation({
    mutationFn: async (s: Suggestion) =>
      unwrapVoid(
        await (await api()).POST('/api/v1/volumes/{vid}/rule-suggestions/dismiss', { params: { path: { vid } }, body: pick(s) }),
      ),
    onMutate: () => {
      toRule.reset()
      toTerm.reset()
    },
    onSuccess: () => void qc.invalidateQueries({ queryKey: key }),
  })
  const busy = toRule.isPending || toTerm.isPending || dismiss.isPending
  const error = toRule.error ?? toTerm.error ?? dismiss.error

  return (
    <Card title={t('tools.suggestions')}>
      <p className="mb-3 text-sm text-ink-muted">{t('tools.suggestionsHint')}</p>
      {list.isPending && <Loading />}
      {list.isError && <ErrorBox error={list.error} />}
      {list.data && list.data.suggestions.length === 0 && (
        <p className="text-sm text-ink-muted">{t('tools.noSuggestions', { count: list.data.edited_lines })}</p>
      )}
      {toRule.data && (
        <p className="mb-3 text-sm">{t('tools.suggestionRuleAdded', { old: toRule.variables.old, new: toRule.variables.new })}</p>
      )}
      {toTerm.data && (
        <p className="mb-3 text-sm">{t('tools.suggestionTermAdded', { source: toTerm.data.source, target: toTerm.data.target })}</p>
      )}
      {error && <ErrorBox error={error} />}
      <ul className="divide-y divide-line text-sm">
        {list.data?.suggestions.map((s) => (
          <li key={`${s.old}→${s.new}`} className="space-y-2 py-3">
            <div className="flex flex-wrap items-center gap-2">
              <del className="text-ink-muted">{s.old}</del>
              <span className="text-ink-muted">→</span>
              <span className="font-serif font-medium">{s.new || '∅'}</span>
              <Badge tone="indigo">{t('tools.suggestionCount', { count: s.count })}</Badge>
              {s.also_changes > 0 && <Badge tone="amber">{t('tools.suggestionAlso', { count: s.also_changes })}</Badge>}
              {s.source_term && <Badge>{t('tools.suggestionTerm', { term: s.source_term })}</Badge>}
            </div>
            <ul className="space-y-1 text-xs text-ink-muted">
              {s.examples.map((e) => (
                <li key={e.segment_id}>
                  <del>{e.before}</del>
                  <span className="mx-1">→</span>
                  <span className="font-serif text-ink">{e.after}</span>
                </li>
              ))}
            </ul>
            <div className="flex flex-wrap gap-2">
              <Button variant="ghost" onClick={() => toRule.mutate(s)} disabled={busy}>
                {t('tools.suggestionToRule')}
              </Button>
              {s.source_term && (
                <Button variant="ghost" onClick={() => toTerm.mutate(s)} disabled={busy}>
                  {t('tools.suggestionToNotebook')}
                </Button>
              )}
              <Button variant="ghost" onClick={() => dismiss.mutate(s)} disabled={busy}>
                {t('tools.suggestionDismiss')}
              </Button>
            </div>
          </li>
        ))}
      </ul>
    </Card>
  )
}
