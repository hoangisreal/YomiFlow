// Blind model comparison (ADR-0020): the sample chapter translated by two to six models, shown as
// A, B, C… in an order the server drew; the reader picks the best one (or "about the same") and
// only then learns which model wrote which side, what each cost and how long it took. The volume's translation is
// untouched, so this works before, during or after translating the volume.
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Link } from '@tanstack/react-router'
import type { TFunction } from 'i18next'
import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import { api, unwrap, type Schemas } from '../api/client'
import { Button, ErrorBox, Loading, Page, Panel, Progress } from '../components/ui'
import { VolumeCrumb } from '../components/VolumeCrumb'
import { compareStep, listReady, MAX_MODELS, repeated, suggestSecondModel, type Side, usable } from '../lib/text/compare'
import { useConfirm } from '../lib/ui/confirm'
import { duration, usd } from '../lib/text/format'
import { onlyQuota, priceRange, withQuota, withReasoning } from '../lib/jobs/costQuestion'
import { effortOf, spareEffort, withEffort, type Effort } from '../lib/jobs/stages'
import { useStopJob, useVolumeJob, type JobEvent } from '../lib/jobs/jobs'
import { jobMessage } from '../lib/jobs/outcome'
import { progressText } from '../lib/jobs/progress'
import { stripTags } from '../lib/text/text'
import { useVid } from '../lib/jobs/volume'
import { ModelPicker } from './settings/StageModels'
import { useConnections, useModelList } from './settings/useConnections'

type Run = Schemas['CompareRun']
type Verdict = Schemas['CompareVerdict']
type Plan = Schemas['ComparePlan']
type Choice = Schemas['PickBody']['choice']
type Label = Schemas['CompareRun']['labels'][number]

/** The model with its reasoning effort; comparisons made before it was stored have none. */
const named = (t: TFunction, model: string, effort: Effort | null | undefined) =>
  effort ? `${model} · ${t('effort.show', { level: t(`effort.levels.${effort}`) })}` : model

const LINK = 'font-medium text-moss underline underline-offset-4 hover:text-ink'

function useCompare(vid: number) {
  return useQuery({
    queryKey: ['volume', vid, 'compare'],
    queryFn: async () =>
      unwrap(await (await api()).GET('/api/v1/volumes/{vid}/compare', { params: { path: { vid } } })),
  })
}

export function Compare() {
  const { t } = useTranslation()
  const vid = useVid()
  const job = useVolumeJob(vid)
  const state = useCompare(vid)
  // The last result stays on screen until the reader asks for a new comparison.
  const [fresh, setFresh] = useState(false)
  const summary = useQuery({
    queryKey: ['volume', vid, 'summary'],
    queryFn: async () => unwrap(await (await api()).GET('/api/v1/volumes/{vid}', { params: { path: { vid } } })),
  })
  const last = summary.data?.jobs[0]
  const lastFailed = last && last.kind === 'compare' && last.status !== 'done' && last.status !== 'running' && last.status !== 'queued'
  const running = job?.job.kind === 'compare' ? job : undefined
  const run = state.data?.run ?? null

  return (
    <Page className="space-y-6">
      <VolumeCrumb vid={vid} title={t('compare.title')} />
      <p className="max-w-prose text-sm text-ink-muted">{t('compare.intro')}</p>
      {state.data?.series_last && <SeriesLast v={state.data.series_last} />}
      {state.isPending && <Loading />}
      {state.isError && <ErrorBox error={state.error} onRetry={() => void state.refetch()} />}
      {lastFailed && !running && (
        <p role="status" className="rounded-[10px] bg-rust-soft px-4 py-3 text-sm text-rust">
          {jobMessage(last, t)}
        </p>
      )}
      {running ? (
        <Running job={running} />
      ) : run && !fresh ? (
        <>
          <Result vid={vid} run={run} />
          <Button variant="ghost" onClick={() => setFresh(true)}>
            {t('compare.newRun')}
          </Button>
        </>
      ) : (
        state.isSuccess && <Picker vid={vid} busy={Boolean(job)} onStarted={() => setFresh(false)} />
      )}
    </Page>
  )
}

function SeriesLast({ v }: { v: Verdict }) {
  const { t } = useTranslation()
  return (
    <p className="text-sm text-ink-muted">
      {v.winner
        ? t('compare.seriesLast', { chapter: v.chapter, model: named(t, v.winner, v.winner_effort) })
        : t('compare.seriesLastSame', { chapter: v.chapter, models: v.sides.map((x) => named(t, x.model, x.effort)).join(', ') })}
    </p>
  )
}

/** The price of the comparison, and of one ordinary trial to hold it against (null: nothing to say). */
function rangeWords(p: Plan, t: TFunction, lang: string): { range: string; trial: string | null } {
  if (p.local) return { range: t('flow.local'), trial: null }
  const range = priceRange(p.low_usd, p.high_usd, p.quota, t, lang)
  const comparable = p.high_usd && p.sample_low_usd !== null && p.sample_high_usd !== null
  return { range, trial: comparable ? priceRange(p.sample_low_usd, p.sample_high_usd, [], t, lang) : null }
}

/** Two to six model pickers (the Settings ones), the price, and the one cost question. */
function Picker({ vid, busy, onStarted }: { vid: number; busy: boolean; onStarted: () => void }) {
  const { t, i18n } = useTranslation()
  const qc = useQueryClient()
  const confirm = useConfirm()
  const conns = useConnections()
  const saved = useQuery({
    queryKey: ['stage-models'],
    queryFn: async () => unwrap(await (await api()).GET('/api/v1/stage-models')),
  })
  const run = useQuery({
    queryKey: ['thinking'],
    queryFn: async () => unwrap(await (await api()).GET('/api/v1/settings/thinking')),
  })
  const [draft, setDraft] = useState<Side[] | null>(null)
  // Start from the volume's own model and either its first backup model or another distinct
  // model available right away (so a single multi-model provider like agy does not leave B blank).
  const list = conns.data ?? []
  const own = draft?.[0].spec ?? (usable(saved.data?.translate, list) || suggestSecondModel('', [], list))
  const at = own.indexOf(':')
  const listed = useModelList(list.find((c) => c.id === (at > 0 ? own.slice(0, at) : '')))
  const second = usable(saved.data?.translate_chain?.[0], list, own) || suggestSecondModel(own, listed.data?.models ?? [], list)
  // What each would translate at: the level of the Translate step, unless a backup has its own.
  const usual = saved.data && run.data ? effortOf(saved.data, 'translate', run.data.thinking) : 'off'
  const backup = saved.data ? spareEffort(saved.data, second) : null
  const routes = draft ?? [{ spec: own, effort: usual }, { spec: second, effort: backup ?? usual }]
  const set = (n: number, patch: Partial<Side>) => setDraft(routes.map((r, i) => (i === n ? { ...r, ...patch } : r)))
  const sent = { routes: routes.map((r) => r.spec), efforts: routes.map((r) => r.effort) }
  const twice = repeated(routes)
  const ready = listReady(routes)
  const plan = useQuery({
    queryKey: ['volume', vid, 'compare-plan', routes],
    enabled: ready && run.isSuccess,
    retry: false,
    queryFn: async () =>
      unwrap(
        await (await api()).GET('/api/v1/volumes/{vid}/compare/plan', {
          params: { path: { vid }, query: sent },
        }),
      ),
  })
  const p = ready ? plan.data : undefined
  const words = p ? rangeWords(p, t, i18n.language) : null
  const start = useMutation({
    mutationFn: async () => {
      if (!p || !words) return null
      const what = { chapter: p.chapter, count: routes.length }
      const ask = onlyQuota(p)
        ? t('compare.askQuota', { ...what, models: p.quota.join(', ') })
        : withQuota(
            p.unpriced.length > 0
              ? t('compare.askUnpriced', { ...what, models: p.unpriced.join(', ') })
              : withReasoning(t('compare.ask', { ...what, range: words.range }), p, t),
            p.quota,
            t,
          )
      if (!(await confirm(ask))) return null
      return unwrap(
        await (await api()).POST('/api/v1/volumes/{vid}/compare', {
          params: { path: { vid } },
          body: sent,
        }),
      )
    },
    onSuccess: (r) => {
      if (!r) return
      onStarted()
      void qc.invalidateQueries({ queryKey: ['volume', vid] })
    },
  })

  if (saved.isPending || conns.isPending || run.isPending) return <Loading />
  if (run.isError) return <ErrorBox error={run.error} onRetry={() => void run.refetch()} />
  if (saved.isError) return <ErrorBox error={saved.error} onRetry={() => void saved.refetch()} />
  if (conns.isError) return <ErrorBox error={conns.error} onRetry={() => void conns.refetch()} />
  return (
    <Panel>
      <div className="space-y-4 text-sm">
        {routes.map(({ spec, effort }, n) => (
          <div key={n} className="space-y-1">
            <ModelPicker
              label={t('compare.model', { n: n + 1 })}
              value={spec}
              conns={list}
              onChange={(v) => set(n, { spec: v })}
              effort={effort}
              onEffort={(to) => to && set(n, { effort: to })}
            />
            {routes.length > 2 && (
              <Button variant="ghost" size="sm" onClick={() => setDraft(routes.filter((_, i) => i !== n))}>
                {t('compare.remove', { n: n + 1 })}
              </Button>
            )}
          </div>
        ))}
        {routes[1]?.spec.trim() === '' && <p className="text-ink-muted">{t('compare.pickSecond')}</p>}
        {routes.length < MAX_MODELS && (
          <Button variant="ghost" size="sm" onClick={() => setDraft([...routes, { spec: '', effort: usual }])}>
            {t('compare.add')}
          </Button>
        )}
        <p className="text-ink-muted">{t('compare.shuffled')}</p>
        {twice && <p className="text-amber">{t('errors.compare_same_model', { model: twice })}</p>}
        {plan.isError && ready && <ErrorBox error={plan.error} />}
        {p && words && (
          <div className="space-y-1">
            <p>{t('compare.chapter', { chapter: p.chapter })}</p>
            <p>{words.trial ? t('compare.estimate', { range: words.range, trial: words.trial, count: routes.length }) : t('compare.estimatePlain', { range: words.range })}</p>
            {p.needs_prescan && <p className="text-ink-muted">{t('compare.readAhead')}</p>}
            {p.reasoning && p.unpriced.length === 0 && <p className="text-ink-muted">{t('flow.reasoningNote')}</p>}
            {p.quota.length > 0 && <p className="text-ink-muted">{t('flow.quotaNote', { models: p.quota.join(', ') })}</p>}
            {p.not_ready.map((r, i) => (
              <p key={i} className="text-amber">
                {t('compare.notReady', { model: r.model, status: t(`connect.status.${r.status}`, { defaultValue: r.status }) })}
              </p>
            ))}
          </div>
        )}
        <div className="flex flex-wrap items-center gap-3">
          <Button disabled={!p || !p.ready || busy || start.isPending} pending={start.isPending} onClick={() => start.mutate()}>
            {t('compare.start')}
          </Button>
          {busy && <span className="text-amber">{t('jobs.already')}</span>}
        </div>
        {start.data?.already_running && <p className="text-amber">{t('jobs.already')}</p>}
        {start.isError && <ErrorBox error={start.error} />}
      </div>
    </Panel>
  )
}

/** The comparison job: which of the translations runs (never which side or model), and Stop. */
function Running({ job }: { job: JobEvent }) {
  const { t, i18n } = useTranslation()
  const { stop, stopping, error } = useStopJob(job.job.id)
  const step = compareStep(job.job.message)
  const what = step === 'prescan' ? t('compare.stepPrescan') : step ? t('compare.stepSide', { n: step.turn, of: step.of }) : ''
  return (
    <Panel>
      <div aria-live="polite" className="space-y-2 text-sm">
        <p className="text-[17px] leading-6 font-semibold">{t('compare.running', { step: what })}</p>
        <Progress value={Math.round(job.job.progress * 100)} tone="running" />
        <p className="text-ink-muted tabular-nums">
          {Math.round(job.job.progress * 100)}% · {progressText(job.job.message, t)} ·{' '}
          {t('flow.spent', { usd: usd(job.volume_cost_usd, i18n.language) })}
        </p>
        <Button variant="ghost" onClick={stop} disabled={stopping} pending={stopping}>
          {stopping ? t('jobs.stopping') : t('flow.pause')}
        </Button>
        {error && <ErrorBox error={error} />}
      </div>
    </Panel>
  )
}

/** Both versions line by line, the pick, and after it the reveal. */
const GRID: Record<number, string> = { 2: 'grid-cols-2', 3: 'grid-cols-3' }

function Result({ vid, run }: { vid: number; run: Run }) {
  const { t, i18n } = useTranslation()
  const qc = useQueryClient()
  // The side liked best per passage, as the reader goes; the count helps with the final pick.
  const [liked, setLiked] = useState<Record<number, Label>>({})
  const pick = useMutation({
    mutationFn: async (choice: Choice) =>
      unwrap(
        await (await api()).POST('/api/v1/volumes/{vid}/compare/pick', {
          params: { path: { vid } },
          body: { run_id: run.run_id, choice, line_picks: liked },
        }),
      ),
    onSuccess: () => void qc.invalidateQueries({ queryKey: ['volume', vid, 'compare'] }),
  })
  const verdict = run.verdict
  const name = (label: Label) => {
    const side = verdict?.sides.find((x) => x.label === label)
    return t('compare.side', { side: label }) + (side ? ` · ${named(t, side.model, side.effort)}` : '')
  }
  const count = (label: Label) => Object.values(liked).filter((x) => x === label).length
  const like = (id: number, label: Label) =>
    setLiked(({ [id]: now, ...rest }) => (now === label ? rest : { ...rest, [id]: label }))
  return (
    <section className="space-y-4">
      <div className="space-y-1 text-sm">
        <p className="font-semibold">{t('compare.chapter', { chapter: run.chapter })}</p>
        <p className="text-ink-muted">{t('compare.models', { models: run.models.map((m, i) => named(t, m, run.efforts[i])).join(', ') })}</p>
        <p className="text-ink-muted">{t('compare.total', { cost: usd(run.cost_usd, i18n.language) })}</p>
        {run.dropouts.map((d) => (
          <p key={named(t, d.model, d.effort)} className="text-amber">
            {t('compare.dropout', { model: named(t, d.model, d.effort), reason: d.reason })}
          </p>
        ))}
        {!verdict && <p className="max-w-prose text-ink-muted">{t('compare.likeHint')}</p>}
      </div>
      {verdict && <Reveal v={verdict} />}
      <ul>
        {run.lines.map((line) => (
          <li key={line.segment_id} className="border-b border-line px-3 py-4">
            <p className="text-reading-en text-sm whitespace-pre-wrap text-ink-muted">{line.source}</p>
            <div className={`mt-2 grid gap-x-7 gap-y-4 ${GRID[run.labels.length] ?? 'grid-cols-2 xl:grid-cols-3'}`}>
              {run.labels.map((label, n) => {
                const text = line.texts[n]
                return (
                  <div key={label} className="min-w-0 space-y-1">
                    <div className="flex items-center justify-between gap-2 text-overline text-ink-muted">
                      <span className="min-w-0 break-words">{name(label)}</span>
                      {!verdict && text && (
                        <button
                          type="button"
                          aria-pressed={liked[line.segment_id] === label}
                          aria-label={t('compare.like', { side: label })}
                          onClick={() => like(line.segment_id, label)}
                          className={`h-7 shrink-0 rounded-full border px-2.5 ${liked[line.segment_id] === label ? 'border-moss bg-moss text-on-moss' : 'border-line hover:text-ink'}`}
                        >
                          {t('compare.likeShort')}
                        </button>
                      )}
                    </div>
                    {text ? (
                      <p className="text-reading-vi whitespace-pre-wrap">{stripTags(text)}</p>
                    ) : (
                      <p className="text-sm text-rust">{t('compare.missing')}</p>
                    )}
                  </div>
                )
              })}
            </div>
          </li>
        ))}
      </ul>
      {!verdict && (
        <div className="sticky bottom-0 border-t border-line bg-paper py-4">
          <div className="flex flex-wrap items-center gap-3">
            <p className="mr-auto font-semibold">{t('compare.question')}</p>
            {run.labels.map((label) => (
              <Button key={label} disabled={pick.isPending} onClick={() => pick.mutate(label)}>
                {t('compare.pick', { side: label })}
                {count(label) > 0 && <span className="font-normal opacity-80">{count(label)}</span>}
              </Button>
            ))}
            <Button variant="ghost" disabled={pick.isPending} onClick={() => pick.mutate('same')}>
              {t('compare.pickSame')}
            </Button>
          </div>
          {pick.isError && <ErrorBox error={pick.error} />}
        </div>
      )}
    </section>
  )
}

/** Who wrote what, once the reader has picked: a row per side, and the winner one click away. */
function Reveal({ v }: { v: Verdict }) {
  const { t, i18n } = useTranslation()
  const winner = v.sides.find((s) => s.label === v.choice)
  const head = 'px-3 py-2 text-left font-medium text-ink-muted'
  return (
    <Panel>
      <div role="status" className="space-y-3 text-sm">
        <p className="text-[17px] leading-6 font-semibold">
          {winner ? t('compare.winner', { side: winner.label, model: named(t, winner.model, winner.effort) }) : t('compare.same')}
        </p>
        <div className="overflow-x-auto">
          <table className="w-full tabular-nums">
            <thead>
              <tr className="border-b border-line">
                {(['side', 'model', 'picks', 'failed', 'time', 'cost'] as const).map((c) => (
                  <th key={c} scope="col" className={head}>{t(`compare.column.${c}`)}</th>
                ))}
              </tr>
            </thead>
            <tbody>
              {v.sides.map((s) => (
                <tr key={s.label} className={`border-b border-line ${s.label === v.choice ? 'font-semibold' : ''}`}>
                  <td className="px-3 py-2">{s.label}</td>
                  <td className="px-3 py-2 break-words">{named(t, s.model, s.effort)}</td>
                  <td className="px-3 py-2">{s.picks}</td>
                  <td className="px-3 py-2">{s.failed}</td>
                  <td className="px-3 py-2">{s.seconds == null ? '—' : duration(s.seconds, t)}</td>
                  <td className="px-3 py-2">{usd(s.cost_usd, i18n.language)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        {winner && <UseModel model={winner.model} effort={winner.effort ?? null} />}
      </div>
    </Panel>
  )
}

/** Make the winner, at its effort, the model that translates, without a trip to Settings. */
function UseModel({ model, effort }: { model: string; effort: Effort | null }) {
  const { t } = useTranslation()
  const qc = useQueryClient()
  const vid = useVid()
  const saved = useQuery({
    queryKey: ['stage-models'],
    queryFn: async () => unwrap(await (await api()).GET('/api/v1/stage-models')),
  })
  const run = useQuery({
    queryKey: ['thinking'],
    queryFn: async () => unwrap(await (await api()).GET('/api/v1/settings/thinking')),
  })
  const use = useMutation({
    mutationFn: async () => {
      if (!saved.data) return null
      const chain = (saved.data.translate_chain ?? []).filter((m) => m !== model)
      return unwrap(
        await (await api()).PUT('/api/v1/stage-models', {
          body: {
            ...(effort ? withEffort(saved.data, { translate: effort }) : saved.data),
            translate: model,
            translate_chain: chain,
          },
        }),
      )
    },
    onSuccess: (data) => {
      if (data) qc.setQueryData(['stage-models'], data)
      void qc.invalidateQueries({ queryKey: ['volume', vid] })
    },
  })
  const level = saved.data && run.data ? effortOf(saved.data, 'translate', run.data.thinking) : null
  if (saved.data?.translate === model && (!effort || effort === level)) {
    return (
      <p role="status" className="text-ink-muted">
        {t('compare.inUse')}{' '}
        <Link className={LINK} to="/v/$vid" params={{ vid: String(vid) }}>{t('compare.toVolume')}</Link>
      </p>
    )
  }
  return (
    <div className="space-y-1">
      <Button size="sm" disabled={!saved.data || use.isPending} pending={use.isPending} onClick={() => use.mutate()}>
        {t('compare.use')}
      </Button>
      <p className="text-ink-muted">{t('compare.useHint')}</p>
      {use.isError && <ErrorBox error={use.error} />}
    </div>
  )
}
