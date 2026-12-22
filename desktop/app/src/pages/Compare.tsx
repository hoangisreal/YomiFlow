// Blind model comparison (ADR-0020): the sample chapter translated by two models, shown as A and
// B in an order the server drew; the reader picks the better one (or "about the same") and only
// then learns which model wrote which side and what each cost. The volume's translation is
// untouched, so this works before, during or after translating the volume.
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Link } from '@tanstack/react-router'
import type { TFunction } from 'i18next'
import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import { api, unwrap, type Schemas } from '../api/client'
import { Button, ErrorBox, Loading, Page, Panel, Progress } from '../components/ui'
import { VolumeCrumb } from '../components/VolumeCrumb'
import { compareStep, pairReady, suggestSecondModel } from '../lib/compare'
import { useConfirm } from '../lib/confirm'
import { usd } from '../lib/format'
import { useVolumeJob, type JobEvent } from '../lib/jobs'
import { jobMessage } from '../lib/outcome'
import { progressText } from '../lib/progress'
import { stripTags } from '../lib/text'
import { useVid } from '../lib/volume'
import { ModelPicker } from './settings/StageModels'
import { useConnections } from './settings/useConnections'

type Run = Schemas['CompareRun']
type Verdict = Schemas['CompareVerdict']
type Plan = Schemas['ComparePlan']
type Choice = Schemas['PickBody']['choice']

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
        ? t('compare.seriesLast', { chapter: v.chapter, model: v.winner })
        : t('compare.seriesLastSame', { chapter: v.chapter, a: v.A.model, b: v.B.model })}
    </p>
  )
}

function money(value: number | null | undefined, lang: string): string | null {
  return value === null || value === undefined ? null : usd(value, lang)
}

/** "0,10–0,20 US$", or what stands in for a price: on this machine, free, unknown. */
function rangeWords(p: Plan, t: TFunction, lang: string): { range: string; trial: string | null } {
  if (p.local) return { range: t('flow.local'), trial: null }
  const low = money(p.low_usd, lang)
  const high = money(p.high_usd, lang)
  if (!low || !high) return { range: t('flow.unpriced'), trial: null }
  if (p.high_usd === 0) return { range: t('flow.free'), trial: null }
  const tl = money(p.sample_low_usd, lang)
  const th = money(p.sample_high_usd, lang)
  return { range: `${low}–${high}`, trial: tl && th ? `${tl}–${th}` : null }
}

/** Two model pickers (the Settings ones), the price, and the one cost question. */
function Picker({ vid, busy, onStarted }: { vid: number; busy: boolean; onStarted: () => void }) {
  const { t, i18n } = useTranslation()
  const qc = useQueryClient()
  const confirm = useConfirm()
  const conns = useConnections()
  const saved = useQuery({
    queryKey: ['stage-models'],
    queryFn: async () => unwrap(await (await api()).GET('/api/v1/stage-models')),
  })
  const [draftA, setA] = useState<string | null>(null)
  const [draftB, setB] = useState<string | null>(null)
  // Start from the volume's own model and either its first backup model or another distinct
  // model available right away (so a single multi-model provider like agy does not leave B blank).
  const list = conns.data ?? []
  const a = draftA ?? saved.data?.translate ?? ''
  const atA = a.indexOf(':')
  const providerA = atA > 0 ? a.slice(0, atA) : ''
  const connA = list.find((c) => c.id === providerA)
  const listableA = Boolean(
    connA &&
      connA.status === 'ready' &&
      (connA.kind === 'acp_agent' || connA.kind === 'chatgpt_plan' || (connA.base_url && (connA.kind === 'api_key' || connA.kind === 'local'))),
  )
  const listedA = useQuery({
    queryKey: ['models', providerA],
    enabled: listableA,
    staleTime: 10 * 60_000,
    retry: false,
    queryFn: async () =>
      unwrap(await (await api()).GET('/api/v1/connections/{conn_id}/models', { params: { path: { conn_id: providerA } } })),
  })
  const fallbackB = saved.data?.translate_chain?.[0] || suggestSecondModel(a, listedA.data?.models ?? [], list)
  const b = draftB ?? fallbackB
  const ready = pairReady(a, b)
  const plan = useQuery({
    queryKey: ['volume', vid, 'compare-plan', a, b],
    enabled: ready,
    retry: false,
    queryFn: async () =>
      unwrap(
        await (await api()).GET('/api/v1/volumes/{vid}/compare/plan', {
          params: { path: { vid }, query: { route_a: a, route_b: b } },
        }),
      ),
  })
  const p = ready ? plan.data : undefined
  const words = p ? rangeWords(p, t, i18n.language) : null
  const start = useMutation({
    mutationFn: async () => {
      if (!p || !words) return null
      const questions =
        p.unpriced.length > 0
          ? [
              t('flow.askUnpriced', { models: p.unpriced.join(', ') }),
              t('flow.askUnpricedAgain', { models: p.unpriced.join(', ') }),
            ]
          : [t('compare.ask', { chapter: p.chapter, range: words.range })]
      for (const question of questions) {
        if (!(await confirm(question))) return null
      }
      return unwrap(
        await (await api()).POST('/api/v1/volumes/{vid}/compare', {
          params: { path: { vid } },
          body: { route_a: a, route_b: b },
        }),
      )
    },
    onSuccess: (r) => {
      if (!r) return
      onStarted()
      void qc.invalidateQueries({ queryKey: ['volume', vid] })
    },
  })

  if (saved.isPending || conns.isPending) return <Loading />
  if (saved.isError) return <ErrorBox error={saved.error} onRetry={() => void saved.refetch()} />
  if (conns.isError) return <ErrorBox error={conns.error} onRetry={() => void conns.refetch()} />
  return (
    <Panel>
      <div className="space-y-4 text-sm">
        <ModelPicker label={t('compare.first')} value={a} conns={list} onChange={setA} />
        <ModelPicker label={t('compare.second')} value={b} conns={list} onChange={setB} />
        {b.trim() === '' && <p className="text-ink-muted">{t('compare.pickSecond')}</p>}
        <p className="text-ink-muted">{t('compare.shuffled')}</p>
        {a.trim() !== '' && a.trim() === b.trim() && <p className="text-amber">{t('errors.compare_same_model', { model: a })}</p>}
        {plan.isError && ready && <ErrorBox error={plan.error} />}
        {p && words && (
          <div className="space-y-1">
            <p>{t('compare.chapter', { chapter: p.chapter })}</p>
            <p>{words.trial ? t('compare.estimate', { range: words.range, trial: words.trial }) : t('compare.estimatePlain', { range: words.range })}</p>
            {p.needs_prescan && <p className="text-ink-muted">{t('compare.readAhead')}</p>}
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

/** The comparison job: which of the two translations runs (never which side or model), and Stop. */
function Running({ job }: { job: JobEvent }) {
  const { t, i18n } = useTranslation()
  const stop = useMutation({
    mutationFn: async () =>
      unwrap(await (await api()).POST('/api/v1/jobs/{job_id}/stop', { params: { path: { job_id: job.job.id } } })),
  })
  const step = compareStep(job.job.message)
  const what = step === 'prescan' ? t('compare.stepPrescan') : step ? t('compare.stepSide', { n: step }) : ''
  return (
    <Panel>
      <div aria-live="polite" className="space-y-2 text-sm">
        <p className="text-[17px] leading-6 font-semibold">{t('compare.running', { step: what })}</p>
        <Progress value={Math.round(job.job.progress * 100)} tone="running" />
        <p className="text-ink-muted tabular-nums">
          {Math.round(job.job.progress * 100)}% · {progressText(job.job.message, t)} ·{' '}
          {t('flow.spent', { usd: usd(job.volume_cost_usd, i18n.language) })}
        </p>
        <Button variant="ghost" onClick={() => stop.mutate()} disabled={stop.isPending} pending={stop.isPending}>
          {t('flow.pause')}
        </Button>
        {stop.isError && <ErrorBox error={stop.error} />}
      </div>
    </Panel>
  )
}

/** Both versions line by line, the pick, and after it the reveal. */
function Result({ vid, run }: { vid: number; run: Run }) {
  const { t, i18n } = useTranslation()
  const qc = useQueryClient()
  const pick = useMutation({
    mutationFn: async (choice: Choice) =>
      unwrap(
        await (await api()).POST('/api/v1/volumes/{vid}/compare/pick', {
          params: { path: { vid } },
          body: { run_id: run.run_id, choice },
        }),
      ),
    onSuccess: () => void qc.invalidateQueries({ queryKey: ['volume', vid, 'compare'] }),
  })
  const verdict = run.verdict
  const cell = (text: string | null | undefined) =>
    text ? (
      <p className="text-reading-vi whitespace-pre-wrap">{stripTags(text)}</p>
    ) : (
      <p className="text-sm text-rust">{t('compare.missing')}</p>
    )
  return (
    <section className="space-y-4">
      <div className="space-y-1 text-sm">
        <p className="font-semibold">{t('compare.chapter', { chapter: run.chapter })}</p>
        <p className="text-ink-muted">{t('compare.pair', { a: run.models[0], b: run.models[1] })}</p>
        <p className="text-ink-muted">{t('compare.total', { cost: usd(run.cost_usd, i18n.language) })}</p>
      </div>
      {verdict && <Reveal v={verdict} />}
      <div className="grid grid-cols-2 gap-7 px-3 text-overline text-ink-muted">
        <span>{verdict ? `${t('compare.side', { side: 'A' })} · ${verdict.A.model}` : t('compare.side', { side: 'A' })}</span>
        <span>{verdict ? `${t('compare.side', { side: 'B' })} · ${verdict.B.model}` : t('compare.side', { side: 'B' })}</span>
      </div>
      <ul>
        {run.lines.map((line) => (
          <li key={line.segment_id} className="border-b border-line px-3 py-4">
            <p className="text-reading-en text-sm whitespace-pre-wrap text-ink-muted">{line.source}</p>
            <div className="mt-2 grid grid-cols-2 gap-7">
              {cell(line.a)}
              {cell(line.b)}
            </div>
          </li>
        ))}
      </ul>
      {!verdict && (
        <div className="sticky bottom-0 border-t border-line bg-paper py-4">
          <div className="flex flex-wrap items-center gap-3">
            <p className="mr-auto font-semibold">{t('compare.question')}</p>
            {(['A', 'B', 'same'] as const).map((c) => (
              <Button
                key={c}
                variant={c === 'same' ? 'ghost' : 'primary'}
                disabled={pick.isPending}
                onClick={() => pick.mutate(c)}
              >
                {t(c === 'A' ? 'compare.pickA' : c === 'B' ? 'compare.pickB' : 'compare.pickSame')}
              </Button>
            ))}
          </div>
          {pick.isError && <ErrorBox error={pick.error} />}
        </div>
      )}
    </section>
  )
}

function Reveal({ v }: { v: Verdict }) {
  const { t, i18n } = useTranslation()
  const side = (s: 'A' | 'B') => {
    const d = v[s]
    const cost = usd(d.cost_usd, i18n.language)
    const failed = d.failed ? ` · ${t('compare.failed', { count: d.failed })}` : ''
    return `${t('compare.reveal', { side: s, model: d.model, cost })}${failed}`
  }
  return (
    <Panel>
      <div role="status" className="space-y-1 text-sm">
        <p className="text-[17px] leading-6 font-semibold">
          {v.choice === 'same' ? t('compare.same') : t('compare.winner', { side: v.choice, model: v.winner ?? '' })}
        </p>
        <p>{side('A')}</p>
        <p>{side('B')}</p>
        {v.winner && (
          <p className="text-ink-muted">
            {t('compare.useHint')}{' '}
            <Link className={LINK} to="/settings">
              {t('compare.openSettings')}
            </Link>
          </p>
        )}
      </div>
    </Panel>
  )
}
