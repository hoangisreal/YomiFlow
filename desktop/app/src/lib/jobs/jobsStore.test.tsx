// @vitest-environment happy-dom
import { act, cleanup, render } from '@testing-library/react'
import { afterEach, describe, expect, it } from 'vitest'
import { JobsContext, jobsStore, useBusyVolumes, useVolumeJob, type JobEvent } from './jobs'

const event = (id: number, volume: number, progress: number, status = 'running'): JobEvent => ({
  job: {
    id, volume_id: volume, kind: 'translate', status, progress, message: '',
    started_at: '2026-12-25T04:00:00.000Z', finished_at: null, outcome: null, outcome_data: {},
  },
  volume_cost_usd: 0,
  volume_cost: { calls: 0, input_tokens: 0, output_tokens: 0, cache_hit_tokens: 0, cache_miss_tokens: 0, cost_usd: 0 },
})

afterEach(cleanup)

describe('live jobs', () => {
  it('render only the volume whose job moved', () => {
    const renders: Record<string, number> = { 1: 0, 2: 0, shelf: 0 }
    function Book({ id }: { id: number }) {
      useVolumeJob(id)
      renders[id] += 1
      return null
    }
    function Shelf() {
      useBusyVolumes()
      renders.shelf += 1
      return null
    }
    const store = jobsStore({ jobs: { 7: event(7, 1, 0.1) } })
    render(
      <JobsContext.Provider value={store}>
        <Shelf />
        <Book id={1} />
        <Book id={2} />
      </JobsContext.Provider>,
    )
    const tick = (e: JobEvent) => act(() => store.update((s) => ({ ...s, jobs: { ...s.jobs, [e.job.id]: e } })))
    tick(event(7, 1, 0.2))
    tick(event(7, 1, 0.3))
    expect(renders).toEqual({ 1: 3, 2: 1, shelf: 1 })
    tick(event(7, 1, 1, 'done'))
    expect(renders).toEqual({ 1: 4, 2: 1, shelf: 2 })
  })
})
