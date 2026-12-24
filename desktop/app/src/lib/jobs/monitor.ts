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
}

// The same line as progress.ts's STEP_MESSAGE, but keeping its Vietnamese step label.
const STEP = /^\d+\/\d+ ([^:]+): (.*)$/

// Exact review headings and the nested refine / Auto-Resolve / scoring sub-progress.
const REVIEW_DETAIL =
  /^(?:tổng duyệt AI|tự xử lý cảnh báo QA|dịch lại dòng còn lỗi QA|rà nhất quán toàn tập|chấm điểm chất lượng|biên tập độc lập|biên tập:|tự sửa:|chấm chương )/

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
