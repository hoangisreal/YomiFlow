// @vitest-environment happy-dom
import '@testing-library/jest-dom/vitest'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { I18nextProvider } from 'react-i18next'
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest'
import i18n from '../../i18n'
import { JobsContext, jobsStore, type JobEvent, type JobRow } from '../../lib/jobs/jobs'
import { ConfirmProvider } from '../../components/ConfirmProvider'
import { QueueButton, QueueNote } from './QueueButton'
import type { Volume } from '../../lib/library/shelves'

let onlyBooks = false // the plan of a series with nothing left but its EPUBs
const calls: { method: string; url: string; body: unknown }[] = []

vi.mock('../../lib/desktop/sidecar', () => ({ sidecar: async () => ({ base: 'http://127.0.0.1:1', token: 't' }) }))

const card = (id: number, ordinal: number): Volume => ({
  id, ordinal, series_id: 1, series_name: 'Saga', title: `V${ordinal}`, source_path: '', source_sha256: '',
  status: 'imported', created_at: '2026-12-22T04:00:00.000Z', pipeline_version: 9, archived_at: null,
  source_lang: 'en', segments: 4, translated: 0, open_issues: 0, exported: false, has_cover: false,
})
const volumes = [card(1, 1), card(2, 2)]

const plan = {
  series_id: 1, series_name: 'Saga', volumes: [1, 2],
  low_usd: 0.85, high_usd: 1.3, low_minutes: 10, high_minutes: 20,
  spent_usd: 0, cap_usd: 5, unpriced: [], spares: [], quota: [], ready: true, not_ready: [], local: false, mode: 'pipeline' as const,
}

beforeAll(() => {
  HTMLDialogElement.prototype.showModal ??= function showModal(this: HTMLDialogElement) { this.setAttribute('open', '') }
  HTMLDialogElement.prototype.close ??= function close(this: HTMLDialogElement) { this.removeAttribute('open') }
})

beforeEach(async () => {
  await i18n.changeLanguage('en')
  calls.length = 0
  onlyBooks = false
  vi.stubGlobal('fetch', async (req: Request) => {
    const url = new URL(req.url)
    const path = url.pathname.replace('/api/v1', '')
    const body = req.method === 'GET' ? null : await req.clone().json().catch(() => null)
    calls.push({ method: req.method, url: `${path}${url.search}`, body })
    let out: unknown
    if (req.method === 'GET' && path === '/series/1/queue/plan') {
      const auto = url.searchParams.get('mode') === 'auto'
      out = auto
        ? { ...plan, mode: 'auto', ...(onlyBooks ? { low_usd: 0, high_usd: 0, export_only: 2 } : { low_usd: 2, high_usd: 3 }) }
        : { ...plan, mode: 'pipeline' }
    } else if (req.method === 'POST' && path === '/series/1/queue') {
      out = { job_id: 1, already_running: false }
    }
    return new Response(JSON.stringify(out ?? { detail: 'nf' }), {
      status: out === undefined ? 404 : 200,
      headers: { 'content-type': 'application/json' },
    })
  })
})

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

function show() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false, refetchOnWindowFocus: false } } })
  return render(
    <QueryClientProvider client={qc}>
      <I18nextProvider i18n={i18n}>
        <ConfirmProvider>
          <QueueButton seriesId={1} volumes={volumes} />
        </ConfirmProvider>
      </I18nextProvider>
    </QueryClientProvider>,
  )
}

describe('QueueButton', () => {
  it('runs step by step when asked and posts its mode', async () => {
    show()
    const group = await screen.findByRole('group', { name: i18n.t('library.queueMode') })
    fireEvent.click(within(group).getByRole('button', { name: i18n.t('library.queueModes.pipeline') }))
    fireEvent.click(screen.getByRole('button', { name: i18n.t('library.queue') }))
    const dialog = await screen.findByRole('dialog', { name: i18n.t('common.confirm') })
    expect(dialog).toHaveTextContent('stops at the first volume')
    fireEvent.click(within(dialog).getByRole('button', { name: i18n.t('common.confirm') }))
    await waitFor(() =>
      expect(calls.at(-1)).toMatchObject({
        method: 'POST',
        url: '/series/1/queue',
        body: { mode: 'pipeline', budget_usd: null },
      }),
    )
  })

  it('opens on the automatic queue, explains its scope and posts mode auto with the series budget', async () => {
    show()
    const group = await screen.findByRole('group', { name: i18n.t('library.queueMode') })
    // Every shelf has this button: a plan each when the app opens kept the covers waiting for seconds.
    expect(calls).toEqual([])
    expect(within(group).getByRole('button', { name: i18n.t('library.queueModes.auto') })).toHaveAttribute('aria-pressed', 'true')
    fireEvent.click(screen.getByRole('button', { name: i18n.t('library.queue') }))
    const dialog = await screen.findByRole('dialog', { name: i18n.t('common.confirm') })
    expect(dialog).toHaveTextContent(
      i18n.t('library.queueAskAuto', { series: 'Saga', count: 2, range: '$2.00–$3.00', time: '10 min–20 min' }),
    )
    const cap = within(dialog).getByRole('textbox', { name: i18n.t('library.queueCap') })
    fireEvent.change(cap, { target: { value: '4' } })
    fireEvent.click(within(dialog).getByRole('button', { name: i18n.t('common.confirm') }))
    await waitFor(() =>
      expect(calls.at(-1)).toMatchObject({
        method: 'POST',
        url: '/series/1/queue',
        body: { mode: 'auto', budget_usd: 4, export_only: false, volume_ids: [1, 2] },
      }),
    )
  })

  it('asks for no budget when only EPUBs are left, and holds the server to what it said', async () => {
    onlyBooks = true
    show()
    fireEvent.click(await screen.findByRole('button', { name: i18n.t('library.queue') }))
    const dialog = await screen.findByRole('dialog', { name: i18n.t('common.confirm') })
    expect(dialog).toHaveTextContent('nothing is charged')
    expect(within(dialog).queryByRole('textbox')).toBeNull()
    fireEvent.click(within(dialog).getByRole('button', { name: i18n.t('common.confirm') }))
    await waitFor(() =>
      expect(calls.at(-1)).toMatchObject({ method: 'POST', body: { mode: 'auto', budget_usd: null, export_only: true } }),
    )
  })
})

describe('QueueNote', () => {
  const event = (over: Partial<JobRow>): JobEvent => ({
    job: {
      id: 7, volume_id: 2, kind: 'series-auto', status: 'running', progress: 0.5, message: '',
      started_at: '2026-12-22T04:00:00.000Z', finished_at: null, outcome: null, outcome_data: {}, ...over,
    },
    volume_cost_usd: 0,
    volume_cost: { calls: 0, input_tokens: 0, output_tokens: 0, cache_hit_tokens: 0, cache_miss_tokens: 0, cost_usd: 0 },
  })
  const withJobs = (jobs: Record<number, JobEvent>) => (
    <JobsContext.Provider value={jobsStore({ jobs })}>
      <I18nextProvider i18n={i18n}>
        <QueueNote volumes={volumes} />
      </I18nextProvider>
    </JobsContext.Provider>
  )

  it('shows an automatic series job running and hides a finished automatic queue', () => {
    const { rerender } = render(withJobs({ 7: event({}) }))
    expect(screen.getByRole('status')).toHaveTextContent(i18n.t('library.queueRunning', { ordinal: 2, pct: 50 }))
    rerender(withJobs({ 7: event({ status: 'done', outcome: 'queue_auto_done', outcome_data: { translated: 2, open: 3 } }) }))
    expect(screen.queryByRole('status')).toBeNull()
  })
})
