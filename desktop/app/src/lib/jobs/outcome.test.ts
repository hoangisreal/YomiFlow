import { afterEach, describe, expect, it } from 'vitest'
import i18n from '../../i18n'
import { finishedNotice, jobMessage, needsReview, stoppedOnErrors } from './outcome'

const job = (outcome: string | null, data: Record<string, number | string> = {}, message = 'thông điệp gốc') => ({
  outcome,
  outcome_data: data,
  message,
})

describe('job outcome', () => {
  afterEach(() => void i18n.changeLanguage('vi'))

  it('renders the outcome in the app language', async () => {
    await i18n.changeLanguage('en')
    const done = job('translate', { written: 3, cached: 1, failed: 0 })
    expect(jobMessage(done, i18n.t)).toBe('Translated 3 segments, 1 from cache, 0 failed')
    await i18n.changeLanguage('vi')
    expect(jobMessage(done, i18n.t)).toBe('Dịch 3 đoạn, lấy từ cache 1, lỗi 0')
  })

  it('says how an automatic run ended, with its counts', async () => {
    const data = { written: 40, fixed: 3, dismissed: 1, escalated: 0, open: 0, redo_written: 2 }
    await i18n.changeLanguage('en')
    expect(jobMessage(job('auto_done', data), i18n.t)).toBe(
      'Automatic run done: translated 40 segments, AI fixed 3, dismissed 1, retranslated 2, nothing left to inspect',
    )
    expect(jobMessage(job('auto_done_open', { ...data, open: 4 }), i18n.t)).toContain('remaining findings: 4')
    expect(jobMessage(job('queue_auto_done', { translated: 2, open: 5 }), i18n.t)).toBe(
      'Series automatic run done: 2 volumes, remaining findings: 5',
    )
    await i18n.changeLanguage('vi')
    expect(jobMessage(job('auto_done_open', { ...data, open: 4 }), i18n.t)).toBe(
      'Tự động xong: dịch 40 đoạn, AI sửa 3, bỏ qua 1, dịch lại 2, còn 4 chỗ cần xem',
    )
    expect(jobMessage(job('queue_auto_done', { translated: 2, open: 5 }), i18n.t)).toBe(
      'Tự động xong cả bộ: 2 tập, còn 5 chỗ cần xem',
    )
  })

  it('names the exported file, and the segments left in the original', async () => {
    const data = { file: 'S 1.epub', written: 40, fixed: 3, dismissed: 1, escalated: 0, open: 2, redo_written: 2, failed: 2 }
    await i18n.changeLanguage('en')
    expect(jobMessage(job('auto_exported', data), i18n.t)).toContain('exported “S 1.epub”')
    expect(jobMessage(job('auto_exported_missing', data), i18n.t)).toContain('no model could translate 2 segments')
    expect(jobMessage(job('pipeline_done_missing', data), i18n.t)).toContain('translate 2 more')
    expect(jobMessage(job('queue_done_missing', { translated: 2, failed: 2 }), i18n.t)).toContain('2 segments could not')
  })

  it('names the trial chapter', async () => {
    await i18n.changeLanguage('en')
    const trial = job('sample', { chapter: 'Chapter One', written: 12, failed: 0 })
    expect(jobMessage(trial, i18n.t)).toBe('Trial of “Chapter One”: 12 segments, 0 failed. Read it, then continue with the whole volume.')
  })

  it('translates the progress of a running job', async () => {
    await i18n.changeLanguage('en')
    expect(jobMessage(job(null, {}, 'cảnh 2/8'), i18n.t)).toBe('Scene 2 of 8')
  })

  it('falls back to the server message for a job without (or with an unknown) outcome', () => {
    expect(jobMessage(job(null, {}, 'đang dịch chương 2'), i18n.t)).toBe('đang dịch chương 2')
    expect(jobMessage(job('from_a_newer_sidecar'), i18n.t)).toBe('thông điệp gốc')
  })

  it('says a failed job’s coded error in the app language', async () => {
    await i18n.changeLanguage('en')
    const failed = job('error', { detail: 'FormatError: sách có DRM', error_code: 'drm' })
    expect(jobMessage(failed, i18n.t)).toBe(
      'Error: The book has DRM: YomiFlow does not remove DRM. Use only DRM-free books you own',
    )
    const timeout = job('llm_error', { detail: 'x', error_code: 'llm_timeout', name: 'agy', seconds: 900 })
    expect(jobMessage(timeout, i18n.t)).toBe('Model error: agy did not answer within 900 seconds')
    const unknown = job('error', { detail: 'lỗi: mới', error_code: 'from_a_newer_sidecar' })
    expect(jobMessage(unknown, i18n.t)).toBe('Error: lỗi: mới')
  })

  it('tells a stop for review or errors from a finished book', () => {
    expect(needsReview(job('pipeline_review'))).toBe(true)
    expect(needsReview(job('pipeline_review_pairs', { pairs: 2 }))).toBe(true)
    expect(stoppedOnErrors(job('pipeline_failed', { failed: 4 }))).toBe(true)
    expect(needsReview(job('pipeline_done')) || stoppedOnErrors(job('pipeline_done'))).toBe(false)
    expect(needsReview(job(null))).toBe(false)
  })

  it('still reads a run that ended before outcomes were recorded', () => {
    expect(needsReview(job(null, {}, 'chờ xem 2 cặp xưng hô bị đánh dấu ở trang Sổ tay, …'))).toBe(true)
    expect(stoppedOnErrors(job(null, {}, 'dừng sau bước dịch: 3 đoạn lỗi; bấm dịch tiếp để thử lại'))).toBe(true)
    expect(stoppedOnErrors(job(null, {}, 'xong: dịch 40 đoạn'))).toBe(false)
  })
})

describe('finishedNotice', () => {
  const job = (over: object) => ({ kind: 'segments', status: 'done', message: '', outcome: 'segments', ...over })
  it.each([
    ['a failure stays', job({ status: 'failed', outcome: 'budget' }), false, 'failed'],
    ['a stop stays', job({ status: 'cancelled', outcome: 'cancelled' }), false, 'attention'],
    ['a job that did nothing stays', job({ outcome: 'segments_skipped' }), false, 'attention'],
    ['a run waiting for the notebook stays', job({ kind: 'pipeline', outcome: 'pipeline_review' }), false, 'attention'],
    ['a new success shows', job({ outcome_data: { failed: 0 } }), true, 'done'],
    ['a new partial success stands out', job({ outcome_data: { failed: 2 } }), true, 'attention'],
    ['an old success is quiet', job({ outcome_data: { failed: 2 } }), false, null],
    ['the whole run says "Translated" already', job({ kind: 'pipeline', outcome: 'pipeline_done' }), true, null],
    ['an automatic run is finished', job({ kind: 'auto', outcome: 'auto_done' }), true, null],
    ['an automatic run with findings stands out', job({ kind: 'auto', outcome: 'auto_done_open' }), true, 'attention'],
    ['its open findings stay worth a look later', job({ kind: 'auto', outcome: 'auto_done_open' }), false, 'attention'],
    ['the exported file is named once', job({ kind: 'auto', outcome: 'auto_exported' }), true, 'done'],
    ['and not again later', job({ kind: 'auto', outcome: 'auto_exported' }), false, null],
    ['segments left in the original stay in view', job({ kind: 'auto', outcome: 'auto_exported_missing' }), false, 'attention'],
    ['a book that needs a look stays in view', job({ kind: 'auto', outcome: 'auto_exported_check' }), false, 'attention'],
    ['also after the pipeline', job({ kind: 'pipeline', outcome: 'pipeline_done_missing' }), false, 'attention'],
    ['failed lines in automatic mode still stop the run', job({ kind: 'auto', outcome: 'pipeline_failed' }), true, 'attention'],
    ['a running job has its own panel', job({ status: 'running', outcome: null }), true, null],
  ])('%s', (_name, row, fresh, want) => {
    expect(finishedNotice(row, fresh)).toBe(want)
  })
})
