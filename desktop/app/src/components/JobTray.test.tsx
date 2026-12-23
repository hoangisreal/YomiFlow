// @vitest-environment happy-dom
import '@testing-library/jest-dom/vitest'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { I18nextProvider } from 'react-i18next'
import { afterEach, describe, expect, it, vi } from 'vitest'
import i18n from '../i18n'
import { JobsContext } from '../lib/jobs/jobs'
import type { JobRow } from '../lib/jobs/jobs'
import { JobTray } from './JobTray'

const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } })

vi.mock('../lib/desktop/sidecar', () => ({
  sidecar: vi.fn(async () => ({ base: 'http://127.0.0.1:8765', token: 'tok' })),
}))

const job: JobRow = {
  id: 5,
  volume_id: 7,
  kind: 'translate',
  status: 'running',
  progress: 0.4,
  message: '',
  started_at: '2026-12-22T00:00:00.000Z',
  finished_at: null,
  outcome: null,
  outcome_data: {},
}

describe('JobTray', () => {
  afterEach(() => {
    cleanup()
    vi.unstubAllGlobals()
  })

  it('says why a job could not be stopped', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async (req: Request) =>
        req.url.endsWith('/stop') ? json({ detail: 'vi', code: 'job_other_window', params: {} }, 409) : json([]),
      ),
    )
    render(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <I18nextProvider i18n={i18n}>
          <JobsContext.Provider value={{ jobs: { 5: { job, volume_cost_usd: 0, volume_cost: { calls: 0, input_tokens: 0, output_tokens: 0, cache_hit_tokens: 0, cache_miss_tokens: 0, cost_usd: 0 } } }, routes: {}, ended: {} }}>
            <JobTray />
          </JobsContext.Provider>
        </I18nextProvider>
      </QueryClientProvider>,
    )
    fireEvent.click(screen.getByRole('button', { name: i18n.t('jobs.stop') }))
    expect(await screen.findByRole('alert')).toHaveTextContent(i18n.t('errors.job_other_window'))
  })
})
