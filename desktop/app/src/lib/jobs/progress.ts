// A running job's progress line, in the app's language. The sidecar reports a short Vietnamese or
// English text (it is also what the CLI prints); these are its fixed forms, from
// prescan/phase1.py, translate/run_base.py, pipeline.py and services.RetryNotice. Anything else
// is shown as sent.
import type { TFunction } from 'i18next'

/** pipeline.py: "2/5 Dịch: <detail of the step>" — the step is shown by the stepper. */
export const STEP_MESSAGE = /^(\d+)\/(\d+) [^:]+: (.*)$/

const FORMS: [RegExp, string, (m: RegExpExecArray) => Record<string, number>][] = [
  [/^cảnh (\d+)\/(\d+)$/, 'scene', (m) => ({ done: Number(m[1]), total: Number(m[2]) })],
  [/^dịch riêng câu lỗi (\d+)\/(\d+)$/, 'rescue', (m) => ({ done: Number(m[1]), total: Number(m[2]) })],
  [/^map (\d+)\/(\d+)$/, 'chapters', (m) => ({ done: Number(m[1]), total: Number(m[2]) })],
  [/^cast list$/, 'cast', () => ({})],
  [/^reduce$/, 'reduce', () => ({})],
  [/^done$/, 'done', () => ({})],
  [/^bắt đầu$/, 'starting', () => ({})],
  [/^xong$/, 'done', () => ({})],
  [
    /^mất kết nối tới model, thử lại lần (\d+)\/(\d+)$/,
    'retryLost',
    (m) => ({ attempt: Number(m[1]), total: Number(m[2]) }),
  ],
  [
    /^model bận, thử lại lần (\d+)\/(\d+)$/,
    'retryBusy',
    (m) => ({ attempt: Number(m[1]), total: Number(m[2]) }),
  ],
  // services.learn_from_reference (ADR-0017): one batch of paired paragraphs.
  [/^học (\d+)\/(\d+)$/, 'learn', (m) => ({ done: Number(m[1]), total: Number(m[2]) })],
  [/^chờ giờ thấp điểm DeepSeek \(~(\d+) phút\)$/, 'offpeak', (m) => ({ minutes: Number(m[1]) })],
  [/^tổng duyệt AI$/, 'aiReview', () => ({})],
  // services.review: the automatic mode's bounded AI review and redo pass.
  [/^tự xử lý cảnh báo QA$/, 'resolveIssues', () => ({})],
  [/^dịch lại dòng còn lỗi QA$/, 'redoQa', () => ({})],
  [/^rà nhất quán toàn tập$/, 'consistency', () => ({})],
  [/^chấm điểm chất lượng$/, 'scoring', () => ({})],
  // Nested progress of the automatic review's editor refine and Auto-Resolve pass.
  [/^biên tập độc lập$/, 'editorRefineStart', () => ({})],
  [
    /^lượt (\d+)\/(\d+): cảnh (\d+)\/(\d+)$/,
    'resolveScene',
    (m) => ({ round: Number(m[1]), rounds: Number(m[2]), done: Number(m[3]), total: Number(m[4]) }),
  ],
  [/^đọc soát cả tập$/, 'reading', () => ({})],
  [/^đọc soát phần (\d+)\/(\d+)$/, 'readingPart', (m) => ({ done: Number(m[1]), total: Number(m[2]) })],
  [/^chấm chương (\d+)\/(\d+)$/, 'scoringChapter', (m) => ({ done: Number(m[1]), total: Number(m[2]) })],
]

// pipeline.LABELS → flow.steps. A step that has said nothing yet ("5/5 Soát lỗi: bắt đầu") is
// named: "Starting…" at 97 % read as if the run began again.
const STEP_STARTS = /^(?!1\/)\d+\/\d+ ([^:]+): bắt đầu$/
const STEPS: Record<string, string> = {
  Dịch: 'translate',
  'Soát xưng hô': 'pronoun-fix',
  'Biên tập lại': 'refine',
  'Soát lỗi': 'qa',
  'Xuất EPUB': 'export',
}

/** The detail of a progress message (without the pipeline's "2/5 Step:" prefix), translated. */
export function progressText(message: string, t: TFunction): string {
  const wait = /^chờ (mạng|hạn mức) · thử lại @(\d+)$/.exec(message)
  if (wait) {
    const time = new Date(Number(wait[2]) * 1000).toLocaleTimeString()
    return t(wait[1] === 'mạng' ? 'jobs.waitNetwork' : 'jobs.waitQuota', { time })
  }
  const started = STEPS[STEP_STARTS.exec(message)?.[1] ?? '']
  if (started) return t('jobs.progress.step', { step: t(`flow.steps.${started}`) })
  const step = STEP_MESSAGE.exec(message)
  const detail = step ? step[3] : message
  const nested = /^(tự sửa|biên tập): (.*)$/.exec(detail)
  if (nested) {
    const key = nested[1] === 'tự sửa' ? 'resolveFix' : 'editorRefine'
    return t(`jobs.progress.${key}`, { detail: progressText(nested[2], t) })
  }
  for (const [re, key, values] of FORMS) {
    const m = re.exec(detail)
    if (m) return t(`jobs.progress.${key}`, values(m))
  }
  return detail
}
