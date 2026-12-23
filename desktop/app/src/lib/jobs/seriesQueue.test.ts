import { afterEach, describe, expect, it } from 'vitest'
import i18n from '../../i18n'
import type { JobEvent, JobRow } from './jobs'
import { needsReview } from './outcome'
import { latestQueueJob, queueQuestions, queueStop, SERIES_QUEUE } from './seriesQueue'

const row = (id: number, volume_id: number, kind: string, status: string, outcome: string | null = null, data = {}): JobEvent => ({
  job: {
    id,
    volume_id,
    kind,
    status,
    progress: 0,
    message: '',
    started_at: '2026-12-18T00:00:00Z',
    finished_at: null,
    outcome,
    outcome_data: data,
  } as JobRow,
  volume_cost_usd: 0,
})
const byId = (...events: JobEvent[]) => Object.fromEntries(events.map((e) => [e.job.id, e]))

const plan = {
  series_id: 1,
  series_name: 'Saga',
  volumes: [3, 4],
  low_usd: 0.85,
  high_usd: 1.3,
  low_minutes: 10,
  high_minutes: 20,
  spent_usd: 0,
  unpriced: [],
  ready: true,
  not_ready: [],
  local: false,
}

describe('series queue', () => {
  afterEach(() => void i18n.changeLanguage('vi'))

  it('asks once with the range, twice for an unpriced model', async () => {
    await i18n.changeLanguage('en')
    const [ask, ...rest] = queueQuestions(plan, i18n.t, 'en-US')
    expect(rest).toEqual([])
    expect(ask).toContain('“Saga”')
    expect(ask).toContain('2 volumes')
    expect(ask).toContain('$0.85–$1.30')
    expect(queueQuestions({ ...plan, unpriced: ['x:y'] }, i18n.t, 'en-US')).toHaveLength(2)
    expect(queueQuestions({ ...plan, local: true }, i18n.t, 'en-US')[0]).toContain(i18n.t('flow.local'))
  })

  it('finds the newest queue job of the shelf', () => {
    const jobs = byId(row(1, 3, SERIES_QUEUE, 'done'), row(2, 3, 'qa', 'done'), row(5, 4, SERIES_QUEUE, 'running'), row(9, 7, SERIES_QUEUE, 'done'))
    expect(latestQueueJob(jobs, [3, 4])?.id).toBe(5)
    expect(latestQueueJob(jobs, [8])).toBeUndefined()
  })

  it('points a review stop at the notebook until the reader moves on', () => {
    const review = row(4, 3, SERIES_QUEUE, 'done', 'queue_review', { volume_id: 3, ordinal: 1, title: 'V1', translated: 0 })
    expect(needsReview(review.job)).toBe(true)
    expect(queueStop(byId(review), [3, 4])).toMatchObject({ volumeId: 3, page: 'bible' })
    expect(queueStop(byId(review, row(6, 3, 'pipeline', 'running')), [3, 4])).toBeNull()
    const failed = row(4, 4, SERIES_QUEUE, 'failed', 'queue_failed', { volume_id: 4, ordinal: 2, title: 'V2' })
    expect(queueStop(byId(failed), [3, 4])).toMatchObject({ volumeId: 4, page: 'volume' })
    expect(queueStop(byId(row(4, 3, SERIES_QUEUE, 'done', 'queue_done')), [3])).toBeNull()
    expect(queueStop(byId(row(4, 3, SERIES_QUEUE, 'cancelled', 'cancelled')), [3])).toBeNull()
    expect(queueStop(byId(row(4, 3, SERIES_QUEUE, 'running')), [3])).toBeNull()
  })

  it('says each outcome in both languages', async () => {
    const data = { volume_id: 3, ordinal: 2, title: 'V2', translated: 1, failed: 4, detail: 'x' }
    for (const lang of ['vi', 'en']) {
      await i18n.changeLanguage(lang)
      for (const code of ['queue_done', 'queue_review', 'queue_failed', 'queue_failed_lines', 'queue_budget']) {
        expect(i18n.exists(`jobs.outcome.${code}`)).toBe(true)
        expect(i18n.t(`jobs.outcome.${code}`, data)).not.toContain('{{')
      }
    }
  })
})
