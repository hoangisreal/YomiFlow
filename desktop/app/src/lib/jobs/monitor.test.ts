import { describe, expect, it } from 'vitest'
import type { JobRow } from './jobs'
import { activity, modelInUse } from './monitor'

const job = (kind: string, message: string, startedAt = '2026-12-24T10:00:00.000Z'): JobRow =>
  ({
    id: 1,
    volume_id: 1,
    kind,
    status: 'running',
    progress: 0.5,
    message,
    started_at: startedAt,
    finished_at: null,
  }) as JobRow

const models = {
  stage_models: {
    prescan_map: 'deepseek:flash',
    prescan_reduce: 'deepseek:pro',
    translate: 'deepseek:translate',
    review: 'anthropic:review',
    refine: 'openai:refine',
  },
}

describe('monitor activity', () => {
  it('reads the step, the scene counter and the current model from a pipeline line', () => {
    const row = job('pipeline', '2/5 Dịch: cảnh 3/20')
    expect(activity(row)).toMatchObject({
      stage: 'translate',
      detail: 'cảnh 3/20',
      counter: { kind: 'scene', done: 3, total: 20 },
      retrying: false,
    })
    expect(modelInUse(row, models)).toBe('deepseek:translate')
  })

  it('uses the map model until the reduce call, and the review model for AI review details', () => {
    expect(activity(job('pipeline', '1/5 Đọc trước: map 2/12')).counter).toEqual({
      kind: 'map',
      done: 2,
      total: 12,
    })
    expect(modelInUse(job('pipeline', '1/5 Đọc trước: map 2/12'), models)).toBe('deepseek:flash')
    expect(modelInUse(job('pipeline', '1/5 Đọc trước: reduce'), models)).toBe('deepseek:pro')
    const review = job('auto', '5/5 Soát lỗi: tổng duyệt AI')
    expect(activity(review).stage).toBe('review')
    expect(modelInUse(review, models)).toBe('anthropic:review')
  })

  it('falls back to the job kind for direct jobs and flags retries', () => {
    const translate = job('translate', 'cảnh 4/20')
    expect(modelInUse(translate, models)).toBe('deepseek:translate')
    expect(activity(job('translate', 'model bận, thử lại lần 2/3')).retrying).toBe(true)
    expect(modelInUse(job('qa', 'bắt đầu'), models)).toBeNull()
    expect(modelInUse(job('auto-review', 'chấm điểm chất lượng'), models)).toBe('anthropic:review')
  })

  it('follows the nested review sub-progress and leaves comparison models alone', () => {
    const resolve = job('auto', '5/5 Soát lỗi: tự sửa: lượt 1/2: cảnh 2/5')
    expect(activity(resolve).stage).toBe('review')
    expect(modelInUse(resolve, models)).toBe('anthropic:review')
    expect(activity(job('auto', '5/5 Soát lỗi: biên tập: cảnh 2/5')).stage).toBe('review')
    const compare = job('compare', '2/3 Lượt 1: cảnh 1/2')
    expect(activity(compare).stage).toBe('other')
    expect(modelInUse(compare, models)).toBeNull()
  })

  it('prefers a route switch made after this job started, not one from an earlier job', () => {
    const row = job('translate', 'cảnh 4/20')
    const during = { model: 'openai:route', at: '2026-12-24T10:05:00.000Z' }
    const before = { model: 'openai:old', at: '2026-12-24T09:55:00.000Z' }
    expect(modelInUse(row, models, during)).toBe('openai:route')
    expect(modelInUse(row, models, before)).toBe('deepseek:translate')
  })
})
