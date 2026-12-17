import { afterEach, describe, expect, it } from 'vitest'
import i18n from '../i18n'
import { jobMessage, needsReview, stoppedOnErrors } from './outcome'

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
