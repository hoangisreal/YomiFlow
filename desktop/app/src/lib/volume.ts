// Hooks shared by the volume screens.
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useParams } from '@tanstack/react-router'
import { useTranslation } from 'react-i18next'
import { api, unwrap, type Schemas } from '../api/client'
import { useConfirm } from './confirm'
import { usd } from './format'

export type JobKind = Schemas['JobBody']['kind']
/** Every kind a job row can carry: the volume kinds plus the series queue (lib/seriesQueue). */
export type JobRowKind = JobKind | 'series-queue'

// Kinds that call an AI model: always confirmed first ("say what it costs", ADR-0013).
const PAID = new Set<JobKind>(['prescan', 'translate', 'refine', 'pronoun-fix', 'auto-review', 'resolve-issues', 'scene', 'bible-retranslate', 'segments', 'pipeline', 'sample', 'reference-learn'])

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
    // is asked in order and any "no" stops (an unpriced model is asked about twice).
    // ``budget``: the volume cap in USD, editable in the last question (saved before the start).
    mutationFn: async ({
      ask,
      budget,
      ...job
    }: Partial<Schemas['JobBody']> & { kind: JobKind; ask?: string | string[]; budget?: number | null }) => {
      if (PAID.has(job.kind)) {
        const questions = Array.isArray(ask) ? ask : [ask ?? t('volume.paid')]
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

/** What the one-button run (and each paid step) will cost, take and stop at. */
export function usePlan(vid: number) {
  return useQuery({
    queryKey: ['volume', vid, 'plan'],
    queryFn: async () =>
      unwrap(await (await api()).GET('/api/v1/volumes/{vid}/plan', { params: { path: { vid } } })),
  })
}

type StepPrices = { step_usd?: Record<string, number | null> } | undefined

/** Name of a browser download of the export (the desktop shell saves the sidecar's own file
 * name). A bilingual book is marked like the sidecar marks it, so both copies can sit side by
 * side in Downloads. */
export function exportFilename(title: string, bilingual: boolean): string {
  return `${title}${bilingual ? ' (song ngữ)' : ''}.epub`
}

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
