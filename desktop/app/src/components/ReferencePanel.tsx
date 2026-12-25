// "Learn from an existing translation" (ADR-0017): the user adds a Vietnamese translation of this
// volume from their own disk; the sidecar pairs its paragraphs with the English, keeps only that
// pairing, and on request asks the model for names, terms and forms of address (pending review)
// or lends a few passages to the translate prompt as style examples.
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useRef, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { api, unwrap, upload, type Schemas } from '../api/client'
import { useConfirm } from '../lib/ui/confirm'
import {
  alignedPercent,
  chosenIds,
  learnPrice,
  MAX_EXAMPLES,
  otherChosenCount,
  REFERENCE_ACCEPT,
  togglePick,
} from '../lib/text/reference'
import { useStartJob } from '../lib/jobs/volume'
import { Button, ErrorBox, Loading, Panel, StatusChip } from './ui'

export function ReferencePanel({ vid }: { vid: number }) {
  const { t, i18n } = useTranslation()
  const qc = useQueryClient()
  const confirm = useConfirm()
  const picker = useRef<HTMLInputElement>(null)
  const start = useStartJob(vid)
  const ref = useQuery({
    queryKey: ['volume', vid, 'reference'],
    queryFn: async () =>
      unwrap(await (await api()).GET('/api/v1/volumes/{vid}/reference', { params: { path: { vid } } })),
  })
  const add = useMutation({
    mutationFn: async (file: File) => {
      const form = new FormData()
      form.set('file', file, file.name)
      return upload<Schemas['ReferenceView']>(`/api/v1/volumes/${vid}/reference`, form)
    },
    onSuccess: () => void qc.invalidateQueries({ queryKey: ['volume', vid] }),
  })
  const remove = useMutation({
    mutationFn: async () => {
      if (!(await confirm(t('reference.removeAsk')))) return null
      return unwrap(await (await api()).DELETE('/api/v1/volumes/{vid}/reference', { params: { path: { vid } } }))
    },
    onSuccess: () => void qc.invalidateQueries({ queryKey: ['volume', vid] }),
  })

  const view = ref.data
  const price = view ? learnPrice(view, i18n.language) : null
  const learn = () => {
    if (!view) return
    const first = t('reference.learnAsk', {
      calls: view.learn_calls,
      cost: price ?? t('volume.estimate.unknown'),
    })
    const ask = view.learn_quota
      ? t('reference.learnAskQuota', { calls: view.learn_calls, models: view.learn_quota })
      : view.learn_usd == null
        ? [first, t('flow.askUnpricedAgain', { models: t('volume.estimate.unknown') })]
        : first
    start.mutate({ kind: 'reference-learn', ask })
  }

  return (
    <Panel title={t('reference.title')}>
      <p className="text-sm text-ink-muted">{t('reference.intro')}</p>
      <p role="note" className="mt-2 rounded-lg bg-paper-sunk px-3 py-2 text-xs text-ink-muted">
        {t('reference.privacy')}
      </p>
      <input
        ref={picker}
        type="file"
        className="sr-only"
        tabIndex={-1}
        aria-hidden
        accept={REFERENCE_ACCEPT}
        onChange={(e) => {
          const file = e.target.files?.[0]
          e.target.value = '' // picking the same file again must fire onChange again
          if (file) add.mutate(file)
        }}
      />
      {ref.isPending && <Loading />}
      {ref.isError && <ErrorBox error={ref.error} onRetry={() => void ref.refetch()} />}
      {ref.isSuccess && !view && (
        <div className="mt-4">
          <Button variant="ghost" onClick={() => picker.current?.click()} disabled={add.isPending} pending={add.isPending}>
            {t('reference.add')}
          </Button>
        </div>
      )}
      {view && (
        <div className="mt-4 space-y-3 text-sm">
          <p>
            <span className="font-medium">{view.file_name}</span>
            <span className="text-ink-muted">
              {' · '}
              {t('reference.stats', {
                matched: view.stats.chapters_matched,
                chapters: view.stats.chapters_en,
                percent: alignedPercent(view.stats),
              })}
            </span>
          </p>
          {view.stale && <p className="text-amber">{t('reference.stale')}</p>}
          {view.learned_at && <p className="text-xs text-ink-muted">{t('reference.learned')}</p>}
          <div className="flex flex-wrap items-center gap-2">
            <Button onClick={learn} disabled={start.isPending || view.stale}>
              {t('reference.learn')}
              {price && <span className="font-normal opacity-80">{price}</span>}
            </Button>
            <Button variant="ghost" onClick={() => picker.current?.click()} disabled={add.isPending} pending={add.isPending}>
              {t('reference.replace')}
            </Button>
            <Button variant="ghost" onClick={() => remove.mutate()} disabled={remove.isPending}>
              {t('reference.remove')}
            </Button>
          </div>
          <p className="text-xs text-ink-muted">{t('reference.learnHint')}</p>
          {start.data?.already_running && <p>{t('jobs.already')}</p>}
          {!view.stale && <StyleExamples vid={vid} />}
        </div>
      )}
      {(add.isError || remove.isError || start.isError) && <ErrorBox error={add.error ?? remove.error ?? start.error} />}
    </Panel>
  )
}

/** Up to five passages of the user's translation that the translate prompt shows as its voice. */
function StyleExamples({ vid }: { vid: number }) {
  const { t } = useTranslation()
  const qc = useQueryClient()
  const examples = useQuery({
    queryKey: ['volume', vid, 'reference', 'examples'],
    queryFn: async () =>
      unwrap(await (await api()).GET('/api/v1/volumes/{vid}/reference/examples', { params: { path: { vid } } })),
  })
  // null = the user has not touched the ticks since the last load: show what the series uses.
  const [pick, setPick] = useState<string[] | null>(null)
  const save = useMutation({
    mutationFn: async (ids: string[] | null) =>
      unwrap(
        await (await api()).PUT('/api/v1/volumes/{vid}/reference/examples', {
          params: { path: { vid } },
          body: { ids, revision: examples.data?.revision ?? '' },
        }),
      ),
    onSuccess: () => {
      setPick(null)
      void qc.invalidateQueries({ queryKey: ['volume', vid] })
    },
  })
  if (examples.isPending) return <Loading />
  if (examples.isError) return <ErrorBox error={examples.error} onRetry={() => void examples.refetch()} />
  const data = examples.data
  const otherChosen = otherChosenCount(data)
  const ticked = pick ?? chosenIds(data)
  const busy = save.isPending || examples.isFetching
  return (
    <div className="space-y-2 border-t border-line pt-3">
      <p className="text-xs font-medium tracking-wider text-ink-muted uppercase">{t('reference.examples')}</p>
      <p className="text-xs text-ink-muted">
        {t('reference.examplesHint', { count: data.chosen.length, max: MAX_EXAMPLES })}
      </p>
      {otherChosen > 0 && (
        <p className="text-xs text-amber">{t('reference.examplesOtherVolume', { count: otherChosen })}</p>
      )}
      <div className="flex flex-wrap gap-2">
        <Button variant="ghost" size="sm" disabled={busy || data.candidates.length === 0} onClick={() => save.mutate(null)}>
          {t('reference.examplesAuto')}
        </Button>
        <Button variant="ghost" size="sm" disabled={busy || data.chosen.length === 0} onClick={() => save.mutate([])}>
          {t('reference.examplesClear')}
        </Button>
        {pick !== null && otherChosen === 0 && (
          <Button size="sm" disabled={busy} onClick={() => save.mutate(pick)}>
            {t('reference.examplesSave', { count: pick.length })}
          </Button>
        )}
      </div>
      {data.candidates.length === 0 ? (
        <p className="text-xs text-ink-muted">{t('reference.noCandidates')}</p>
      ) : (
        <details>
          <summary className="cursor-pointer text-xs text-ink-muted">
            {t('reference.candidates', { count: data.candidates.length })}
          </summary>
          <ul className="mt-2 space-y-2">
            {data.candidates.map((c) => {
              const on = ticked.includes(c.id)
              return (
                <li key={c.id} className="rounded-lg border border-line p-3">
                  <label className="flex items-start gap-2">
                    <input
                      type="checkbox"
                      checked={on}
                      disabled={busy || otherChosen > 0 || (!on && ticked.length >= MAX_EXAMPLES)}
                      onChange={() => setPick(togglePick(ticked, c.id))}
                      className="mt-1"
                    />
                    <span className="min-w-0 space-y-1">
                      <span className="block text-reading-vi">{c.target}</span>
                      <span className="block text-xs text-ink-muted">{c.source}</span>
                      <StatusChip tone="idle" plain>
                        {t('reference.candidateMeta', { chapter: c.chapter, words: c.words })}
                      </StatusChip>
                    </span>
                  </label>
                </li>
              )
            })}
          </ul>
        </details>
      )}
      {save.isError && <ErrorBox error={save.error} />}
    </div>
  )
}
