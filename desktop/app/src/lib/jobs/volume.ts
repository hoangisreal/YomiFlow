// Hooks shared by the volume screens.
import { queryOptions, useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useParams } from '@tanstack/react-router'
import { useTranslation } from 'react-i18next'
import { api, unwrap, type Schemas } from '../../api/client'
import { useConfirm } from '../ui/confirm'
import { usd } from '../text/format'
import { withSpares } from './costQuestion'

export type JobKind = Schemas['JobBody']['kind']
/** Every kind a job row can carry: the volume kinds plus the series queues (lib/seriesQueue). */
export type JobRowKind = JobKind | 'series-queue' | 'series-auto'
/** The two ways the one-button run treats the notebook and the AI review (ADR-0025). */
export type RunMode = 'pipeline' | 'auto'

// Kinds that call an AI model: always confirmed first ("say what it costs", ADR-0013).
const PAID = new Set<JobKind>(['prescan', 'translate', 'refine', 'pronoun-fix', 'auto-review', 'resolve-issues', 'scene', 'bible-retranslate', 'segments', 'pipeline', 'auto', 'sample', 'reference-learn', 'caption', 'notebook-suggest'])

// Kinds that translate lines without a plan on screen: a spare model may get some of them. A whole
// run, a trial and the series queue name the spares in their own questions.
const TRANSLATES = new Set<JobKind>(['translate', 'pronoun-fix', 'auto-review', 'resolve-issues', 'scene', 'bible-retranslate', 'segments'])

export function useVid(): number {
  const { vid } = useParams({ strict: false }) as { vid?: string }
  return Number(vid)
}

export function useStartJob(vid: number) {
  const { t } = useTranslation()
  const qc = useQueryClient()
  const confirm = useConfirm()
  const saveBudget = async (usd: number) => {
    unwrap(await (await api()).PUT('/api/v1/settings/budget', { body: { budget_usd: usd } }))
    void qc.invalidateQueries({ queryKey: ['budget'] })
  }
  return useMutation({
    // ``ask``: the cost question, worded with the plan's range and cap (default: generic); a list
    // is asked in order and any "no" stops.
    // ``budget``: the volume cap in USD, editable in the last question (saved before the start).
    mutationFn: async ({
      ask,
      budget,
      ...job
    }: Partial<Schemas['JobBody']> & { kind: JobKind; ask?: string | string[]; budget?: number | null }) => {
      if (PAID.has(job.kind)) {
        const questions = Array.isArray(ask) ? [...ask] : [ask ?? t('volume.paid')]
        if (TRANSLATES.has(job.kind)) {
          // Asked now: the models may have been changed in Settings since the page loaded.
          const plan = await qc.fetchQuery({ ...planQuery(vid), staleTime: 0 })
          questions[0] = withSpares(questions[0], plan.translate_spares, t)
        }
        for (const [i, q] of questions.entries()) {
          const last = i === questions.length - 1
          const opts = last && budget != null ? { budget: { usd: budget, save: saveBudget } } : undefined
          if (!(await confirm(q, opts))) return null
        }
      }
      const body: Schemas['JobBody'] = {
        characters: [],
        segment_ids: [],
        note: '',
        preview: false,
        request: '',
        review_characters: false,
        ...job,
      }
      return unwrap(
        await (await api()).POST('/api/v1/volumes/{vid}/jobs', { params: { path: { vid } }, body }),
      )
    },
    onSuccess: () => void qc.invalidateQueries({ queryKey: ['volume', vid] }),
  })
}

/** The mode the page opens in: automatic, unless the reader last ran this volume step by step. */
export function firstMode(jobs: { kind: string; outcome?: string | null }[]): RunMode {
  // A comparison, a job for the notebook or a finished trial says nothing about how the book itself should run.
  const last = jobs.find((j) => !['compare', 'reference-learn', 'caption', 'notebook-suggest'].includes(j.kind) && !(j.kind === 'sample' && j.outcome === 'sample'))
  return !last || last.kind === 'auto' || last.kind === 'series-auto' ? 'auto' : 'pipeline'
}

/** Which plan prices the page: a running job decides its mode (also after a reload), else the chosen one. */
export function planMode(runningKind: string | undefined, chosen: RunMode): RunMode {
  if (!runningKind) return chosen
  return runningKind === 'auto' || runningKind === 'series-auto' ? 'auto' : 'pipeline'
}

const planQuery = (vid: number, mode: RunMode = 'pipeline', startOver?: 'keep' | 'reread') =>
  queryOptions({
    queryKey: ['volume', vid, 'plan', mode, startOver ?? null],
    queryFn: async () =>
      unwrap(
        await (await api()).GET('/api/v1/volumes/{vid}/plan', { params: { path: { vid }, query: { mode, start_over: startOver } } }),
      ),
  })

/** What the one-button run (and each paid step) will cost, take and stop at. */
export function usePlan(vid: number, mode: RunMode = 'pipeline', startOver?: 'keep' | 'reread') {
  return useQuery(planQuery(vid, mode, startOver))
}

type StepPrices = { step_usd?: Record<string, number | null> } | undefined

/** "≈ 0,12 US$" for a paid step's button, or null when there is nothing to quote (no known
 * price: a subscription, an unpriced model; or a free step such as a dry run). */
export function stepPrice(plan: StepPrices, step: string, lang: string): string | null {
  const v = plan?.step_usd?.[step]
  return v == null || v <= 0 ? null : `≈ ${usd(v, lang)}`
}

/** Drop Aozora furigana marks (``｜base《reading》``) from stored Japanese chapter titles. */
export function plainChapterTitle(title: string): string {
  return title.replace(/《[^》]*》|｜/g, '')
}

/** Estimate textarea rows for the side-by-side column (~38 chars/line on desktop windows) so
 * wrapped Vietnamese text with inline ``<tN/>`` tags does not get clipped in a tiny scrollbox. */
export function estimateRows(text: string, charsPerLine = 38): number {
  const lines = text.split('\n').reduce((n, line) => n + Math.max(1, Math.ceil(line.length / charsPerLine)), 0)
  return Math.min(18, Math.max(2, lines))
}

export const askRoute = async (vid: number) =>
  unwrap(await (await api()).GET('/api/v1/volumes/{vid}/route', { params: { path: { vid } } }))

/** The models of the step that translates now; null while none does, or none in this app. */
export function useLiveRoute(vid: number, active: boolean): Schemas['RouteView'] | null {
  const { data } = useQuery({
    queryKey: ['route', vid],
    enabled: active,
    // No event tells that such a step began or ended, nor that a switch waits.
    refetchInterval: 3000,
    queryFn: () => askRoute(vid),
  })
  return active && data?.running ? data : null
}
