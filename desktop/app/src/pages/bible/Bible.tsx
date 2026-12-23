// Series notebook: characters, the A→B address review (a relation picks the
// words through xungho.toml), glossary, and the approve step the translation queue waits for.
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useTranslation } from 'react-i18next'
import { api, unwrap, type Schemas } from '../../api/client'
import { CheckIcon } from '../../components/icons'
import { Button, ErrorBox, Loading, Page, Panel, SELECT, StatusChip } from '../../components/ui'
import { ReferencePanel } from '../../components/ReferencePanel'
import { VolumeCrumb } from '../../components/VolumeCrumb'
import { withNameVi, withTarget } from '../../lib/text/bible'
import { useVolumeJob } from '../../lib/jobs/jobs'
import { stepPrice, usePlan, useStartJob, useVid } from '../../lib/jobs/volume'
import { AddressLine } from './AddressLine'
import { CharacterCard } from './CharacterCard'
import { FromReference, InlineEdit } from './InlineEdit'
import { StyleNotes } from './StyleNotes'
import { Termsets } from './Termsets'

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
