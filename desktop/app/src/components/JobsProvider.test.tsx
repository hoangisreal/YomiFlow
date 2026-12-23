// @vitest-environment happy-dom
import '@testing-library/jest-dom/vitest'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { cleanup, render, screen, waitFor } from '@testing-library/react'
import { I18nextProvider } from 'react-i18next'
import { afterEach, describe, expect, it, vi } from 'vitest'
import i18n from '../i18n'
import { useJobs } from '../lib/jobs/jobs'
import { JobsProvider } from './JobsProvider'

vi.mock('../lib/desktop/sidecar', () => ({
  sidecar: vi.fn(async () => ({ base: 'http://127.0.0.1:8765', token: 'tok' })),
}))

vi.mock('../lib/desktop/desktop', () => ({
  notify: vi.fn(async () => {}),
}))

const sseHandlers = vi.hoisted(() => ({
  onEvent: null as ((ev: { event: string; data: string }) => void) | null,
}))

vi.mock('../lib/jobs/sse', () => ({
  streamEvents: vi.fn(async (opts: { onEvent: (ev: { event: string; data: string }) => void }) => {
    sseHandlers.onEvent = opts.onEvent
  }),
}))

function Probe() {
  const { jobs } = useJobs()
  const ids = Object.keys(jobs)
  return <div data-testid="jobs">{ids.join(',') || 'none'}</div>
}

describe('JobsProvider', () => {
  afterEach(() => {
    cleanup()
    sseHandlers.onEvent = null
    vi.restoreAllMocks()
  })

  it('ignores malformed SSE payloads and still updates context on valid job events', async () => {
    const warn = vi.spyOn(console, 'warn').mockImplementation(() => {})
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    render(
      <QueryClientProvider client={qc}>
        <I18nextProvider i18n={i18n}>
          <JobsProvider>
            <Probe />
          </JobsProvider>
        </I18nextProvider>
      </QueryClientProvider>,
    )

    await waitFor(() => expect(sseHandlers.onEvent).not.toBeNull())
    expect(screen.getByTestId('jobs')).toHaveTextContent('none')

    // Malformed JSON must be caught and logged without crashing the stream.
    sseHandlers.onEvent!({ event: 'job', data: '{not-json' })
    sseHandlers.onEvent!({ event: 'route', data: 'broken' })
    expect(warn).toHaveBeenCalledTimes(2)
    expect(screen.getByTestId('jobs')).toHaveTextContent('none')

    sseHandlers.onEvent!({
      event: 'job',
      data: JSON.stringify({
        job: {
          id: 42,
          volume_id: 7,
          kind: 'translate',
          status: 'running',
          progress: 0.5,
          message: 'ok',
          error: null,
          outcome: null,
          outcome_data: null,
          created_at: '2026-12-21T00:00:00Z',
          updated_at: '2026-12-21T00:00:00Z',
        },
        volume_cost_usd: 0.12,
        volume_cost: { calls: 2, input_tokens: 100, output_tokens: 50, cache_hit_tokens: 0, cache_miss_tokens: 0, cost_usd: 0.12 },
      }),
    })

    await waitFor(() => expect(screen.getByTestId('jobs')).toHaveTextContent('42'))
  })
})
