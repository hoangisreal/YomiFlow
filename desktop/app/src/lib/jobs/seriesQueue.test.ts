import { afterEach, describe, expect, it } from 'vitest'
import i18n from '../../i18n'
import type { JobEvent, JobRow } from './jobs'
import { needsReview } from './outcome'
import { latestQueueJob, queueQuestions, queueStop, SERIES_AUTO, SERIES_QUEUE } from './seriesQueue'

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
  volume_cost: { calls: 0, input_tokens: 0, output_tokens: 0, cache_hit_tokens: 0, cache_miss_tokens: 0, cost_usd: 0 },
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
  cap_usd: 5,
  unpriced: [],
  spares: [],
  quota: [] as string[],
  reasoning: false,
  ready: true,
  not_ready: [],
  local: false,
  mode: 'pipeline' as const,
  export_only: 0,
}

describe('series queue', () => {
  afterEach(() => void i18n.changeLanguage('vi'))

  it('asks once with the range, and once calmly for an unpriced model', async () => {
    await i18n.changeLanguage('en')
    const [ask, ...rest] = queueQuestions(plan, i18n.t, 'en-US')
    expect(rest).toEqual([])
    expect(ask).toContain('“Saga”')
    expect(ask).toContain('2 volumes')
    expect(ask).toContain('$0.85–$1.30')
    expect(queueQuestions({ ...plan, unpriced: ['x:y'] }, i18n.t, 'en-US')).toHaveLength(1)
    expect(queueQuestions({ ...plan, local: true }, i18n.t, 'en-US')[0]).toContain(i18n.t('flow.local'))
  })

  it('says that only books are left to write, without a price or a cap', async () => {
    await i18n.changeLanguage('en')
    const books = { ...plan, mode: 'auto' as const, low_usd: 0, high_usd: 0, spares: ['x:y'], export_only: 2 }
    const [ask, ...rest] = queueQuestions(books, i18n.t, 'en-US')
    expect(rest).toEqual([])
    expect(ask).toContain('No model is called')
    expect(ask).not.toMatch(/\$|x:y/)
    // One volume still needs a model: the usual question, for the whole queue.
    expect(queueQuestions({ ...books, high_usd: 1, export_only: 1 }, i18n.t, 'en-US')[0]).toContain('$')
  })

  it('asks in automatic mode with the automatic scope', async () => {
    await i18n.changeLanguage('en')
    const auto = { ...plan, mode: 'auto' as const }
    const [ask, ...rest] = queueQuestions(auto, i18n.t, 'en-US')
    expect(rest).toEqual([])
    expect(ask).toContain('automatically')
    expect(ask).toContain('AI review')
    expect(ask).toContain('already translated but not yet AI-reviewed')
    expect(ask).toContain('$0.85–$1.30')
    expect(ask).toContain('10 min–20 min')
    const unpriced = queueQuestions({ ...auto, unpriced: ['x:y'] }, i18n.t, 'en-US')
    expect(unpriced).toHaveLength(1)
    expect(unpriced[0]).toContain('automatically')
    expect(unpriced[0]).toContain('x:y')
  })

  it('quotes many small volumes as a small price, not as free', async () => {
    await i18n.changeLanguage('en')
    const [ask] = queueQuestions({ ...plan, low_usd: 0.0004, high_usd: 0.0441 }, i18n.t, 'en-US')
    expect(ask).toContain('<$0.001–$0.044')
    expect(ask).not.toContain(i18n.t('flow.free'))
  })

  it('does not promise a per-volume cap stop when the cap is off', async () => {
    await i18n.changeLanguage('en')
    const off = { ...plan, cap_usd: null }
    const [ask] = queueQuestions(off, i18n.t, 'en-US')
    expect(ask).toContain('No per-volume spending cap is set')
    expect(ask).not.toContain('stops at its own cost cap')
    const [auto] = queueQuestions({ ...plan, mode: 'auto' as const, cap_usd: null }, i18n.t, 'en-US')
    expect(auto).toContain('No per-volume spending cap is set')
    expect(auto).not.toContain('stops at its own cost cap')
  })

  it('finds the newest queue job of the shelf, in either mode', () => {
    const jobs = byId(
      row(1, 3, SERIES_QUEUE, 'done'),
      row(2, 3, 'qa', 'done'),
      row(5, 4, SERIES_QUEUE, 'running'),
      row(6, 3, SERIES_AUTO, 'running'),
      row(9, 7, SERIES_QUEUE, 'done'),
    )
    expect(latestQueueJob(jobs, [3, 4])?.id).toBe(6)
    expect(latestQueueJob(byId(row(1, 3, SERIES_AUTO, 'done')), [3])?.kind).toBe(SERIES_AUTO)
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

  it('treats an automatic queue as finished without a notebook stop and points failures at the volume', () => {
    const done = row(4, 3, SERIES_AUTO, 'done', 'queue_auto_done', { translated: 2, open: 1 })
    expect(queueStop(byId(done), [3, 4])).toBeNull()
    const failed = row(4, 4, SERIES_AUTO, 'failed', 'queue_failed_lines', {
      volume_id: 4,
      ordinal: 2,
      title: 'V2',
      failed: 2,
    })
    expect(queueStop(byId(failed), [3, 4])).toMatchObject({ volumeId: 4, page: 'volume' })
    // Automatic mode never stops for review, even if an old code were reported.
    const review = row(4, 3, SERIES_AUTO, 'done', 'queue_review', { volume_id: 3, ordinal: 1 })
    expect(queueStop(byId(review), [3, 4])).toMatchObject({ volumeId: 3, page: 'volume' })
  })

  it('promises no stop at a cap when a subscription does the work', async () => {
    await i18n.changeLanguage('en')
    for (const mode of ['pipeline', 'auto'] as const) {
      const [ask] = queueQuestions({ ...plan, mode, low_usd: 0, high_usd: 0, quota: ['codex-cli:g'] }, i18n.t, 'en-US')
      expect(ask).toContain('subscription quota of codex-cli:g')
      expect(ask).toContain('cannot stop this part')
      expect(ask).not.toMatch(/stops at its own cost cap|usage\.cost/)
      const one = queueQuestions({ ...plan, mode, volumes: [3], low_usd: 0, high_usd: 0, quota: ['c:g'] }, i18n.t, 'en-US')
      expect(one[0]).toMatch(/\(1 (unfinished )?volume, /)
      const [mixed] = queueQuestions({ ...plan, mode, quota: ['codex-cli:g'] }, i18n.t, 'en-US')
      expect(mixed).toContain('$0.85–$1.30')
      expect(mixed).toContain('codex-cli:g')
    }
  })

  it('says each outcome in both languages', async () => {
    const data = { volume_id: 3, ordinal: 2, title: 'V2', translated: 1, open: 2, failed: 4, detail: 'x' }
    for (const lang of ['vi', 'en']) {
      await i18n.changeLanguage(lang)
      for (const code of ['queue_done', 'queue_auto_done', 'queue_review', 'queue_failed', 'queue_failed_lines', 'queue_budget']) {
        expect(i18n.exists(`jobs.outcome.${code}`)).toBe(true)
        expect(i18n.t(`jobs.outcome.${code}`, data)).not.toContain('{{')
      }
    }
  })
})
