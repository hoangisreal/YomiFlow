// What a running job is doing right now, read from its one-line progress message. The core's
// Vietnamese labels are fixed (lib/jobs/progress.ts reads the same forms); a step we do not
// know falls back to the job kind, never to a made-up model.
import type { JobRow } from './jobs'

export type Stage = 'prescan' | 'translate' | 'pronoun-fix' | 'refine' | 'qa' | 'review' | 'export' | 'other'

export interface Activity {
  stage: Stage
  detail: string
  counter: { kind: 'map' | 'scene'; done: number; total: number } | null
  retrying: boolean
}

export interface PlanModels {
  stage_models?: Record<string, string>
}

export interface RouteChoice {
  model: string
  at: string
}

const STEP_LABELS: Record<string, Stage> = {
  'Đọc trước': 'prescan',
  Dịch: 'translate',
  'Soát xưng hô': 'pronoun-fix',
  'Biên tập lại': 'refine',
  'Soát lỗi': 'qa',
  'Xuất EPUB': 'export',
}

const KIND_STAGE: Record<string, Stage> = {
  prescan: 'prescan',
  translate: 'translate',
  'pronoun-fix': 'pronoun-fix',
  refine: 'refine',
  qa: 'qa',
  segments: 'translate',
  scene: 'translate',
  'bible-retranslate': 'translate',
  'auto-review': 'review',
  'resolve-issues': 'review',
  pipeline: 'prescan',
  sample: 'prescan',
  auto: 'prescan',
  'series-queue': 'prescan',
  'series-auto': 'prescan',
  'reference-learn': 'other',
  caption: 'other',
  'notebook-suggest': 'other',
}

// The same line as progress.ts's STEP_MESSAGE, but keeping its Vietnamese step label.
const STEP = /^\d+\/\d+ ([^:]+): (.*)$/

// Exact review headings and the nested refine / Auto-Resolve / scoring sub-progress.
const REVIEW_DETAIL =
  /^(?:tổng duyệt AI|tự xử lý cảnh báo QA|dịch lại dòng còn lỗi QA|rà nhất quán toàn tập|chấm điểm chất lượng|biên tập độc lập|biên tập:|tự sửa:|chấm chương |đọc soát )/

const RETRY = /(thử lại lần|chờ giờ thấp điểm)/

/** The current stage, its detail, a chapter/scene counter and whether it is waiting to retry. */
export function activity(job: JobRow): Activity {
  const m = STEP.exec(job.message)
  const label = m?.[1]
  const detail = m ? m[2] : job.message
  let stage: Stage = (label ? STEP_LABELS[label] : undefined) ?? KIND_STAGE[job.kind] ?? 'other'
  if (REVIEW_DETAIL.test(detail) && (stage === 'qa' || m === null)) stage = 'review'
  const scene = /^cảnh (\d+)\/(\d+)$/.exec(detail)
  const map = /^map (\d+)\/(\d+)$/.exec(detail)
  const counter = scene
    ? { kind: 'scene' as const, done: Number(scene[1]), total: Number(scene[2]) }
    : map
      ? { kind: 'map' as const, done: Number(map[1]), total: Number(map[2]) }
      : null
  return { stage, detail, counter, retrying: RETRY.test(detail) }
}

/** The model the current stage is calling, when the plan names one; a switch since this job
 * started takes over the translation stages. */
export function modelInUse(
  job: JobRow,
  plan: PlanModels | undefined,
  route?: RouteChoice,
): string | null {
  const models = plan?.stage_models ?? {}
  const current = activity(job)
  const switched =
    route !== undefined &&
    route.model !== '' &&
    Date.parse(route.at) >= Date.parse(job.started_at)
  if (switched && (current.stage === 'translate' || current.stage === 'pronoun-fix')) {
    return route.model
  }
  switch (current.stage) {
    case 'prescan':
      return current.detail === 'reduce'
        ? (models.prescan_reduce ?? null)
        : (models.prescan_map ?? null)
    case 'translate':
    case 'pronoun-fix':
      return models.translate ?? null
    case 'refine':
      return models.refine ?? models.translate ?? null
    case 'review':
      return models.review ?? null
    default:
      return null
  }
}

interface PlanCost extends PlanModels {
  unpriced: string[]
  quota: string[]
  high_usd: number | null
  sample_quota?: string[]
  sample_high_usd?: number | null
}

const WHOLE_RUNS = new Set(['pipeline', 'auto', 'series-queue', 'series-auto'])
const STAGE_KEYS: Partial<Record<Stage, string[]>> = {
  prescan: ['prescan_map', 'prescan_reduce'],
  translate: ['translate'],
  'pronoun-fix': ['translate'],
  refine: ['refine'],
  review: ['review'],
}

/** What a job's spending line may say. ``uncounted``: models it uses whose cost the figure lacks.
 * ``headline``: what to say while the ledger has no money yet ("quota": there will be none, so no
 * cap either). A plan is about the whole run: a trial or a single step is judged by its own
 * models, not by one it never calls. */
export function spending(
  kind: string,
  p: PlanCost | undefined,
  spent: number,
): { headline: 'spent' | 'provider' | 'quota'; uncounted: string[] } {
  if (!p) return { headline: 'spent', uncounted: [] }
  const whole = WHOLE_RUNS.has(kind)
  const trial = kind === 'sample'
  const step = trial ? [] : (STAGE_KEYS[KIND_STAGE[kind] ?? 'other'] ?? [])
  // "a + b": two models share the edit step (the combined mode).
  const used = new Set(step.flatMap((key) => p.stage_models?.[key]?.split(' + ') ?? [undefined]))
  const quota = whole ? p.quota : trial ? (p.sample_quota ?? []) : p.quota.filter((m) => used.has(m))
  // A trial has a price when its models do; the list of the unknown ones is the whole run's.
  const unknown = whole || (trial && p.sample_high_usd == null) ? p.unpriced : p.unpriced.filter((m) => used.has(m))
  const uncounted = [...unknown, ...quota]
  if (spent > 0) return { headline: 'spent', uncounted }
  if (unknown.length > 0) return { headline: 'provider', uncounted }
  const high = whole ? p.high_usd : p.sample_high_usd
  const free = whole || trial ? high === 0 : [...used].every((m) => m !== undefined && quota.includes(m))
  return { headline: quota.length > 0 && free ? 'quota' : 'spent', uncounted }
}
