// @vitest-environment happy-dom
// The app's own router, pages and providers over a faked sidecar: what a user sees when moving
// between pages, which tests of single components miss.
import '@testing-library/jest-dom/vitest'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { RouterProvider } from '@tanstack/react-router'
import { emit } from '@tauri-apps/api/event'
import { clearMocks, mockIPC } from '@tauri-apps/api/mocks'
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { Schemas } from '../api/client'
import { ConfirmProvider } from '../components/ConfirmProvider'
import { ImportProvider } from '../components/ImportProvider'
import { JobsProvider } from '../components/JobsProvider'
import i18n from '../i18n'
import type { JobRow } from '../lib/jobs/jobs'
import { router } from '../router'

const sse = vi.hoisted(() => ({ onEvent: null as ((ev: { event: string; data: string }) => void) | null }))
vi.mock('../lib/desktop/sidecar', () => ({ sidecar: async () => ({ base: 'http://127.0.0.1:1', token: 't' }) }))
vi.mock('../lib/jobs/sse', () => ({
  streamEvents: async (opts: { onEvent: (ev: { event: string; data: string }) => void }) => {
    sse.onEvent = opts.onEvent
  },
}))

const volume = {
  id: 1, series_id: 1, series_name: 'Fixture', ordinal: 1, title: 'Fixture Book', source_path: '', source_sha256: '',
  status: 'translated', created_at: '2026-12-22T04:00:00.000Z', pipeline_version: 9, archived_at: null, source_lang: 'en',
}
const LINES = 4
let jobSeq = 100
const jobRow = (over: Partial<JobRow> = {}): JobRow => ({
  id: (jobSeq += 1), volume_id: 1, kind: 'segments', status: 'done', progress: 1, message: 'x',
  started_at: '2026-12-22T04:05:00.000Z', finished_at: '2026-12-22T04:06:00.000Z',
  outcome: 'segments', outcome_data: { written: 3, failed: 0 }, ...over,
})
const line = (id: number, chapter = 1) => ({
  segment: {
    id, volume_id: 1, chapter_id: chapter, scene_id: 1, ordinal: id, doc_path: 'a.xhtml', doc_index: id, kind: 'p',
    source_text: `Line ${id}.`, plain_text: `Line ${id}.`, source_hash: String(id),
  },
  translation: {
    segment_id: id, text: `Dòng ${id}.`, origin: 'llm', model: 'm', cache_key: null, notes: '', flag: null,
    human_locked: false, locked_at: null as string | null, updated_at: '2026-12-22T04:05:00.000Z', raw_text: null,
  },
  issues: [] as unknown[],
  translator_note: null,
})

const USAGE = { input_tokens: 100, cache_hit_tokens: 80, output_tokens: 10, reasoning_tokens: 0, latency_ms: 1500, cost_usd: 0.01 }
const freshDb = () => ({
  jobs: [] as JobRow[],
  checksCut: false,
  logs: {} as Record<number, Schemas['JobLogRow'][]>,
  translated: LINES,
  empty: false, // nothing on the shelf yet
  missing: [] as { stage: string; model: string; connection: string; label: string; status: string }[],
  leftOut: 0, // lines no model could translate
  pending: [] as string[],
  compare: null as Schemas['CompareRun'] | null,
  history: [] as JobRow[],
  calls: [] as Schemas['JobCall'][],
  rules: [] as Schemas['RuleView'][],
  chapters: [{ id: 1, title: 'One' }],
  matches: [] as object[], // of a find and replace
  dismissable: true, // false: the sidecar refuses to drop a finding
  issues: (_limit: number): unknown => ({ total: 0, kinds: [], resolvable: 0, segment_ids: [], items: [] }),
  examples: [] as { source: string; target: string }[],
  notes: false, // translator's notes on for the series
  revision: 1, // of the notebook: every write must name it
  down: false, // the sidecar answers everything with an error
  pairs: { revision: '', rows: [] as Schemas['AddressRow'][] }, // revision '' = the notebook's
  people: [
    { id: 'rin', name: 'Rin', name_vi: 'Rin', code: 'RI', gender: 'female' },
    { id: 'tom', name: 'Tom', name_vi: '', code: 'TO', gender: 'unknown' },
  ] as Record<string, unknown>[],
  edges: [{ src: 'rin', dst: 'tom', self_term: 'tớ', other_term: 'cậu' }],
  shared: [] as (Omit<Partial<Schemas['SharedEntry']>, 'changes'> & { key: string; changes?: object[] })[], // what a shared file says that the notebook does not
  proposal: null as Record<string, unknown> | null, // what a model proposed for the notebook
  askPrice: { model: 'a:one', usd: 0.02 as number | null, quota: false },
  route: null as Schemas['RouteView'] | null, // null: no step translates
  segments: Array.from({ length: LINES }, (_, i) => line(i + 1)),
  plan: {
    volume_id: 1, model: 'deepseek:x', low_usd: 0.1, high_usd: 0.2, low_minutes: 1, high_minutes: 2, cap_usd: 5,
    spent_usd: 0, needs_prescan: false, unpriced: [], spares: [] as string[], translate_spares: [] as string[], quota: [] as string[], sample_quota: [] as string[], ready: true, sample_ready: true, not_ready: [] as never[], local: false,
    sample_low_usd: 0.1, sample_high_usd: 0.1, step_usd: {},
    mode: 'pipeline',
  },
})
let db = freshDb()
let writes: { method: string; path: string; body: unknown }[] = []
let fetched: string[] = []

const bibleView = () => ({
  bible: {
    series: 'Fixture', style_notes: '', edges: db.edges, glossary: [], pov: [], proposals: [], address_style: 'modern',
    translator_notes: db.notes, style_examples: db.examples,
    characters: db.people,
  },
  revision: `r${db.revision}`,
  volume: 3,
  approved: true,
  pending_characters: db.pending,
})

function answer(method: string, path: string, body: Record<string, unknown> | null, query: URLSearchParams): unknown {
  const saved = /^\/segments\/(\d+)$/.exec(path)
  if (method === 'PUT' && saved) {
    const row = db.segments[Number(saved[1]) - 1]
    if (body?.seen !== null && body?.seen !== row.translation.text) return { code: 'line_changed', detail: 'x' }
    row.translation = { ...row.translation, text: String(body?.text).trim(), origin: 'human', human_locked: true }
    return row
  }
  if (path === '/volumes' && db.empty) return []
  if (method === 'POST' && path === '/imports/sample') {
    db.empty = false
    return { volume_id: 1, chapters: 1, segments: LINES, source_lang: 'en' }
  }
  if (path === '/volumes') return [{ ...volume, segments: LINES, translated: db.translated, open_issues: 0, exported: false, has_cover: false }]
  if (path === '/settings/budget') return body
  if (method === 'PUT' && path === '/stage-models') return body
  if (method === 'PUT' && path === '/volumes/1/route') return (db.route = { ...db.route!, pending: body?.models as string[] })
  if (method === 'POST' && path === '/volumes/1/compare/pick') {
    const run = db.compare!
    const sides = run.labels.map((label, i) => ({ label, model: run.models[i]!, effort: run.efforts[i], cost_usd: 0.1, failed: 0, seconds: 65, picks: 0 }))
    const winner = sides.find((x) => x.label === body?.choice)?.model ?? null
    db.compare = { ...run, verdict: { run_id: 7, volume_id: 1, chapter: 'One', choice: body?.choice as never, winner, sides, picked_at: '' } }
    return db.compare.verdict
  }
  if (method === 'PUT' && path === '/volumes/1/bible/style') {
    db.pending = ['rin'] // the server keeps what an edit left to redo
    return { revision: 'r2', address_style: 'classic', changed_edges: 1, changed_characters: ['rin'] }
  }
  if (path.startsWith('/volumes/1/bible/proposal')) {
    if (method === 'DELETE' && path.endsWith(`/${db.proposal?.id}`)) db.proposal = null
    return { revision: `r${db.revision}`, proposal: db.proposal, ...db.askPrice }
  }
  if (path === '/volumes/1/bible/identity/preview') {
    return {
      bible: { ...bibleView().bible, characters: [db.people[1]] }, revision: 'r1',
      dialogue: 2, aliases: ['Rin'], narrations: 0, terms: [], relations: ['rin>tom'], conflicts: ['rin>tom'],
    }
  }
  if (path === '/volumes/1/bible/share/preview') {
    if (body?.text === 'hello') return { code: 'share_not_notebook', detail: 'x' }
    const entries = db.shared.map((e) => ({ kind: 'person', state: 'new', fields: [], needs: [], changes: [], code: '', params: {}, ...e }))
    return { revision: `r${db.revision}`, series: 'Theirs', diff: { entries, same: 2 } }
  }
  if (path === '/volumes/1/bible/changes' || (method === 'PUT' && path === '/volumes/1/bible')) {
    if (body?.revision !== `r${db.revision}`) return { code: 'bible_changed', detail: 'x' }
    if (method === 'PUT') {
      db.people = (body.bible as { characters: typeof db.people }).characters
      db.examples = (body.bible as { style_examples: typeof db.examples }).style_examples
    }
    for (const { kind: _kind, op, key, ...fields } of (body.changes ?? []) as Record<string, unknown>[]) {
      if (op === 'edit') db.people = db.people.map((c) => (c.id === key ? { ...c, ...fields } : c))
      if (op === 'add') db.people = [...db.people, { ...db.people[0], ...fields, id: 'added' } as (typeof db.people)[number]]
      if (op === 'delete') db.people = db.people.filter((c) => c.id !== key)
    }
    return { revision: `r${++db.revision}`, changed_characters: [] }
  }
  if (path === '/volumes/1/bible/pending/dismiss') {
    const gone = (body?.characters ?? []) as string[]
    db.pending = db.pending.filter((c) => !gone.includes(c))
    return bibleView()
  }
  if (method === 'POST' && /^\/issues\/\d+\/resolve$/.test(path)) return db.dismissable ? {} : undefined
  if (path === '/volumes/1/replace/preview') return { matches: db.matches, truncated: false }
  if (method === 'POST' && path === '/volumes/1/jobs') return { job_id: 1, already_running: false }
  if (method === 'POST' && /^\/jobs\/\d+\/stop$/.test(path)) return db.jobs[0]
  if (method === 'POST' && /^\/jobs\/\d+\/report$/.test(path)) return { path: 'Downloads/report.txt' }
  if (method === 'GET' && /^\/jobs\/\d+\/calls$/.test(path)) {
    const failed = query.get('failed') === 'true'
    return { calls: db.calls.filter((c) => !failed || c.error), has_more: false, totals: { ...USAGE, calls: 2, failed: 1 } }
  }
  const logJob = /^\/jobs\/(\d+)\/log$/.exec(path)
  if (method === 'GET' && logJob) {
    return { entries: db.logs[Number(logJob[1])] ?? [], has_more: false }
  }
  const get: Record<string, () => unknown> = {
    '/volumes/1': () => ({
      volume, chapters: db.chapters.map((c) => ({ ...c, volume_id: 1, ordinal: c.id, doc_path: 'a.xhtml', token_estimate: 9 })),
      segments: LINES, translated: db.translated, open_issues: 0, stale: 0, dry_run: 0, left_out: db.leftOut, uncovered: [],
      cost: { calls: 0, input_tokens: 0, output_tokens: 0, cache_hit_tokens: 0, cache_miss_tokens: 0, cost_usd: 0 },
      jobs: db.jobs, checks_cut: db.checksCut, running_job: null,
      chapter_progress: db.chapters.map((c) => ({
        chapter_id: c.id, segments: LINES, translated: db.translated,
        open_issues: db.segments.filter((l) => l.segment.chapter_id === c.id).flatMap((l) => l.issues).length,
      })),
    }),
    '/volumes/1/plan': () =>
      query.get('mode') === 'auto'
        ? { ...db.plan, mode: 'auto', low_usd: 0.31, high_usd: 0.42, low_minutes: 3, high_minutes: 4, cap_usd: 7 }
        : { ...db.plan, mode: 'pipeline' },
    '/volumes/1/bible': bibleView,
    '/volumes/1/route': () => db.route ?? { running: false, models: ['a:one'], active: null, pending: null },
    '/connections': () => ['a', 'b', 'c'].map((id) => ({
      id, label: id.toUpperCase(), kind: 'plan', group: 'plan', status: 'ready', suggested_models: [`${id}-model`],
      badge: '', base_url: null, custom: false, docs_url: '', key_url: '', note: '', preset: null, safety: '', secret: null,
    })),
    '/volumes/1/bible/usage': () => ({ entries: [], nested: [] }),
    '/volumes/1/bible/address': () => ({ revision: db.pairs.revision || `r${db.revision}`, rows: db.pairs.rows }),
    '/volumes/1/segments': () => db.segments.filter((l) => query.has('q')
      ? l.translation.text.includes(query.get('q')!)
      : !query.has('chapter') || l.segment.chapter_id === Number(query.get('chapter'))),
    '/volumes/1/step-costs': () => [{ step: 'translate', ...USAGE, calls: 2, failed: 1, seconds: 3 }],
    '/volumes/1/failed-lines': () => [
      {
        segment_id: 2, chapter: 'One', source: 'Line 2.', has_old_text: false,
        tries: [{ segment_id: 2, created_at: '2026-12-22T04:05:12.000Z', model: 'm', error: 'thiếu đoạn này' }],
      },
    ],
    '/jobs': () => ({ jobs: db.history, has_more: false }),
    '/volumes/1/qa-rules': () => [],
    '/volumes/1/review-report': () => ({ report: null, actions: [] }),
    '/volumes/1/issues/page': () => db.issues(Number(query.get('limit'))),
    '/volumes/1/rules': () => ({ series_id: 1, rules: db.rules }),
    '/volumes/1/rule-suggestions': () => ({ edited_lines: 0, suggestions: [] }),
    '/volumes/1/illustrations': () => ['one', 'two'],
    '/volumes/1/export': () => ({
      report: null, downloadable: false, file_name: 'Fixture - T01 (vi).epub', file_name_bilingual: 'Fixture - T01 (vi) (song ngữ).epub',
    }),
    '/volumes/1/compare': () => ({ run: db.compare, series_last: null }),
    '/stage-models': () => ({ translate: 'a:one', prescan_map: 'a:one', prescan_reduce: 'a:one', fallback: null, translate_chain: ['c:three'] }),
    '/settings/thinking': () => ({ thinking: 'off' }),
    '/readiness': () => db.missing,
    '/fonts': () => [],
    '/settings/export-style': () => ({ font_preset: 'book', text_align: 'default' }),
  }
  return get[path]?.()
}

const settle = () => act(async () => { await new Promise((r) => setTimeout(r, 30)) })
const go = async (to: string, search: Record<string, number> = {}) => {
  await act(async () => { await router.navigate({ to, search } as never) })
  await settle()
}

async function open(to: string, search: Record<string, number> = {}) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false, refetchOnWindowFocus: false, staleTime: 5000 } } })
  render(
    <QueryClientProvider client={qc}>
      <JobsProvider>
        <ConfirmProvider>
          <ImportProvider>
            <RouterProvider router={router} />
          </ImportProvider>
        </ConfirmProvider>
      </JobsProvider>
    </QueryClientProvider>,
  )
  await settle()
  await go(to, search)
}

/** The sidecar's event for a job, after its row is what the volume summary returns. */
async function jobEvent(job: JobRow) {
  db.jobs = [job, ...db.jobs.filter((j) => j.id !== job.id)]
  await act(async () =>
    sse.onEvent!({
      event: 'job',
      data: JSON.stringify({
        job,
        volume_cost_usd: 1,
        volume_cost: { calls: 1, input_tokens: 10, output_tokens: 5, cache_hit_tokens: 0, cache_miss_tokens: 0, cost_usd: 1 },
      }),
    }),
  )
  await settle()
}

beforeEach(async () => {
  await i18n.changeLanguage('en')
  db = freshDb()
  writes = []
  fetched = []
  HTMLDialogElement.prototype.showModal ??= function showModal(this: HTMLDialogElement) { this.setAttribute('open', '') }
  vi.stubGlobal('fetch', async (req: Request) => {
    if (typeof req === 'string' && String(req).includes('/illustrations/')) return new Response(new Blob(['image']))
    const url = new URL(req.url)
    const path = url.pathname.replace('/api/v1', '')
    fetched.push(`${path}${url.search}`)
    const body = req.method === 'GET' ? null : ((await req.clone().json().catch(() => null)) as Record<string, unknown> | null)
    if (req.method !== 'GET') writes.push({ method: req.method, path, body })
    if (db.down) return new Response('{"detail":"down"}', { status: 500, headers: { 'content-type': 'application/json' } })
    const out = await answer(req.method, path, body, url.searchParams)
    return new Response(JSON.stringify(out ?? { detail: 'nf' }), {
      status: out === undefined ? 404 : ['line_changed', 'bible_changed', 'share_not_notebook'].includes((out as { code?: string }).code ?? '') ? 409 : 200,
      headers: { 'content-type': 'application/json' },
    })
  })
})
afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

describe('a finished volume tells how its last job ended', () => {
  const done = () => screen.findByText(i18n.t('flow.done'))

  it('shows a failed job, also when the volume is opened later', async () => {
    const job = jobRow({ status: 'running', outcome: null })
    await open('/v/1')
    await done()
    await jobEvent(job)
    const failed = { ...job, status: 'failed', outcome: 'budget', outcome_data: { detail: 'cap 5 USD' } }
    await jobEvent(failed)
    await done()
    expect(screen.getByRole('status')).toHaveTextContent('Over budget: cap 5 USD')
    expect(screen.getByRole('status')).toHaveTextContent('Retranslate selected lines')
    await go('/settings')
    await go('/v/1')
    expect(await screen.findByRole('status')).toHaveTextContent('Over budget')
  })

  it('shows a job that skipped every line', async () => {
    db.jobs = [jobRow({ outcome: 'segments_skipped', outcome_data: { locked: 2, untranslated: 0, missing: 0 } })]
    await open('/v/1')
    await done()
    expect(screen.getByRole('status')).toHaveTextContent('No line retranslated: 2 hand-edited')
  })

  it('shows the counts of a line job that just finished, once', async () => {
    const job = jobRow({ status: 'running', outcome: null })
    await open('/v/1')
    await jobEvent(job)
    await go('/settings') // it ends while another page is open
    await jobEvent({ ...job, status: 'done', outcome: 'segments' })
    await go('/v/1')
    expect(await screen.findByRole('status')).toHaveTextContent('Retranslated 3 lines, 0 failed')
    await go('/settings')
    await go('/v/1')
    await done()
    expect(screen.queryByRole('status')).toBeNull()
  })

  it('says nothing about an old success', async () => {
    db.jobs = [jobRow()]
    await open('/v/1')
    await jobEvent(db.jobs[0]) // the stream's first snapshot lists old jobs too
    await done()
    expect(screen.queryByRole('status')).toBeNull()
  })
})

describe('"nothing left to look at" is said only when it is known', () => {
  const heading = (key: string) => screen.queryByRole('heading', { name: i18n.t(key) })

  it('not while the list of findings loads', async () => {
    const waiting: (() => void)[] = [] // one request per group
    db.issues = () => new Promise((r) => waiting.push(() => r({ total: 0, kinds: [], resolvable: 0, segment_ids: [], items: [] })))
    await open('/v/1')
    await screen.findByText(i18n.t('flow.done'))
    expect(heading('flow.nothingToLook')).toBeNull()
    await act(async () => waiting.forEach((send) => send()))
    await waitFor(() => expect(heading('flow.nothingToLook')).toBeVisible())
  })

  it('not when the last run stopped before its checks, which can be run from here', async () => {
    db.jobs = [jobRow({ kind: 'pipeline', status: 'cancelled', outcome: 'cancelled' })]
    db.checksCut = true
    await open('/v/1')
    await waitFor(() => expect(heading('flow.unchecked')).toBeVisible())
    expect(heading('flow.nothingToLook')).toBeNull()
    fireEvent.click(within(heading('flow.unchecked')!.parentElement!).getByRole('button', { name: i18n.t('volume.actions.qa') }))
    await settle()
    expect(writes.at(-1)).toMatchObject({ path: '/volumes/1/jobs', body: { kind: 'qa' } })
  })
})

it('a stop shows on every screen until the job has really ended', async () => {
  const job = jobRow({ kind: 'pipeline', status: 'running', outcome: null, message: '2/5 Dịch: cảnh 3/9' })
  await open('/v/1')
  await jobEvent(job)
  fireEvent.click(await screen.findByRole('button', { name: i18n.t('flow.pause') }))
  await settle()
  expect(writes.at(-1)).toMatchObject({ method: 'POST', path: `/jobs/${job.id}/stop` })
  // The page and the job card in the sidebar.
  expect(screen.getAllByRole('button', { name: i18n.t('jobs.stopping') })).toHaveLength(2)
  screen.getAllByRole('button', { name: i18n.t('jobs.stopping') }).forEach((b) => expect(b).toBeDisabled())
  expect(screen.getByText(i18n.t('flow.stoppingHint'))).toBeVisible()
  await go('/settings')
  await go('/v/1')
  expect(await screen.findByText(i18n.t('flow.stoppingHint'))).toBeVisible() // still, after a look elsewhere
  await jobEvent({ ...job, status: 'cancelled', outcome: 'cancelled' })
  expect(screen.queryByText(i18n.t('flow.stoppingHint'))).toBeNull()
  expect(screen.queryByRole('button', { name: i18n.t('jobs.stopping') })).toBeNull()
})

describe('the run monitor', () => {
  it('opens a job from the history with its calls, steps, failed lines and a report', async () => {
    const old = jobRow({ id: 5, kind: 'translate', status: 'done', started_at: '2026-12-20T04:05:00.000Z', finished_at: '2026-12-20T04:09:00.000Z' })
    db.history = [old]
    const call = {
      ...USAGE, id: 1, created_at: '2026-12-20T04:06:00.000Z', volume_id: 1, chapter: 3, purpose: 'translate.scene', step: 'translate',
      provider: 'p', model: 'good', attempts: 1, error: null, error_code: null, error_detail: null,
    }
    db.calls = [call, { ...call, id: 2, model: 'bad', attempts: 3, error: 'AccountError', error_detail: 'HTTP 402 no credit' }]
    await open('/monitor')
    fireEvent.click(await screen.findByRole('button', { name: new RegExp(i18n.t('volume.actions.translate')) }))
    const show = (title: string) => fireEvent.click(screen.getByText(title))
    show(i18n.t('monitor.everyCall'))
    expect(await screen.findByText('p:good')).toBeVisible()
    expect(screen.getByText(/HTTP 402 no credit/)).toBeVisible()
    fireEvent.click(screen.getByRole('checkbox', { name: i18n.t('monitor.onlyFailed') }))
    await waitFor(() => expect(screen.queryByText('p:good')).toBeNull())
    expect(await screen.findByText('p:bad')).toBeVisible()
    show(i18n.t('monitor.byStep'))
    expect((await screen.findAllByText('80%')).length).toBeGreaterThan(0)
    show(i18n.t('monitor.failedLines'))
    expect(await screen.findByText('thiếu đoạn này')).toBeVisible()
    fireEvent.click(screen.getByRole('button', { name: i18n.t('monitor.saveReport') }))
    expect(await screen.findByText(i18n.t('monitor.reportSaved', { path: 'Downloads/report.txt' }))).toBeVisible()
    expect(writes.at(-1)).toMatchObject({ method: 'POST', path: '/jobs/5/report' })
  })

  const running = () =>
    jobRow({
      kind: 'pipeline',
      status: 'running',
      outcome: null,
      progress: 0.42,
      message: '2/5 Dịch: cảnh 3/9',
      started_at: '2026-12-22T04:05:00.000Z',
      finished_at: null,
    })
  const log = (id: number, jobId: number, message: string) => ({
    id,
    job_id: jobId,
    at: '2026-12-22T04:05:10.000Z',
    progress: 0.3,
    message,
  })

  it('shows the persisted log and live details on the volume page', async () => {
    const job = running()
    db.logs[job.id] = [log(1, job.id, '1/5 Đọc trước: map 2/4'), log(2, job.id, '2/5 Dịch: cảnh 3/9')]
    await open('/v/1')
    await jobEvent(job)
    expect(
      await screen.findByRole('heading', {
        name: new RegExp(i18n.t('flow.running', { kind: i18n.t('volume.actions.pipeline') })),
      }),
    ).toBeVisible()
    expect(await screen.findByText('Reading chapter 2 of 4')).toBeVisible()
    expect(fetched.some((url) => url.startsWith(`/jobs/${job.id}/log`))).toBe(true)
  })

  it('switches the model of a running translation and keeps the spares still ahead', async () => {
    const button = () => screen.queryByRole('button', { name: i18n.t('monitor.switch.open') })
    await open('/monitor')
    await jobEvent(running())
    expect(button()).toBeNull() // reading ahead: no translation to switch
    cleanup()
    // `a:one` ran out of money, `b:two` translates, `c:three` is the only spare left.
    db.route = { running: true, models: ['a:one', 'b:two', 'c:three'], active: 'b:two', pending: null }
    await open('/monitor')
    await jobEvent(running())
    fireEvent.click(button()!)
    await settle()
    const submit = () => screen.getByRole('button', { name: i18n.t('monitor.switch.submit') })
    const provider = () => screen.getByRole('combobox', { name: new RegExp(i18n.t('models.provider')) })
    expect(provider()).toHaveValue('b')
    expect(submit()).toBeDisabled() // the model that translates already
    // The step ends while the question is open: nothing is left to switch.
    const translating = db.route
    db.route = null
    await waitFor(() => expect(screen.getByRole('dialog')).toHaveTextContent(i18n.t('errors.route_job_ended')), { timeout: 4000 })
    expect(submit()).toBeDisabled()
    db.route = translating
    await waitFor(() => expect(screen.getByRole('dialog')).not.toHaveTextContent(i18n.t('errors.route_job_ended')), { timeout: 4000 })
    fireEvent.change(provider(), { target: { value: 'a' } })
    fireEvent.click(submit())
    await settle()
    const sent = () => writes.filter((w) => w.path === '/volumes/1/route').map((w) => w.body)
    expect(sent()).toEqual([{ models: ['a:a-model', 'c:three'] }])
    expect(screen.queryByRole('dialog')).toBeNull()
    expect(screen.getByText(i18n.t('monitor.switch.pending', { model: 'a:a-model' }))).toBeVisible()
    // Another window switched meanwhile and used up the spare: it does not come back from here.
    // (Before this page asks again, which it does every 3 seconds.)
    fireEvent.click(button()!)
    await settle()
    const before = db.route
    db.route = { running: true, models: ['c:three'], active: 'c:three', pending: null }
    fireEvent.change(provider(), { target: { value: 'b' } })
    fireEvent.click(submit())
    await settle()
    expect(sent().at(-1)).toEqual({ models: ['b:b-model'] })
    db.route = before
    await waitFor(() => expect(screen.getByText(i18n.t('monitor.switch.pending', { model: 'a:a-model' }))).toBeVisible(), { timeout: 4000 })
    // Changed again before the next scene: what waits is replaced, and a spare picked is not listed twice.
    fireEvent.click(button()!)
    await settle()
    expect(provider()).toHaveValue('a')
    fireEvent.change(provider(), { target: { value: 'c' } })
    fireEvent.change(screen.getByRole('combobox', { name: new RegExp(i18n.t('models.model') + '$') }), { target: { value: 'three' } })
    fireEvent.keyDown(screen.getByRole('combobox', { name: new RegExp(i18n.t('models.model') + '$') }), { key: 'Enter' })
    await settle()
    fireEvent.click(submit())
    await settle()
    expect(sent().at(-1)).toEqual({ models: ['c:three'] })
    fireEvent.click(button()!)
    await settle()
    fireEvent.change(provider(), { target: { value: 'a' } })
    fireEvent.click(submit())
    await settle()
    expect(sent().at(-1)).toEqual({ models: ['a:a-model', 'c:three'] })
  }, 20_000)

  it('names the model that translates now, also when a later step starts over', async () => {
    db.route = { running: true, models: ['a:one'], active: 'a:one', pending: null }
    await open('/monitor')
    const job = { ...running(), message: '3/5 Soát xưng hô: cảnh 1/2' }
    await jobEvent(job)
    // The translate step was switched to b:two; fixing pronouns goes by the settings again.
    await act(async () =>
      sse.onEvent!({ event: 'route', data: JSON.stringify({ volume_id: 1, reason: 'user', model: 'b:two', route: ['b:two'], at: '2026-12-22T04:05:30.000Z' }) }),
    )
    await settle()
    expect(screen.getByText(i18n.t('monitor.modelNow', { model: 'a:one' }))).toBeVisible()
  })

  it('does not offer to switch a trial run to a real model', async () => {
    db.route = { running: true, models: ['echo:echo'], active: 'echo:echo', pending: null }
    await open('/monitor')
    await jobEvent(running())
    expect(screen.queryByRole('button', { name: i18n.t('monitor.switch.open') })).toBeNull()
  })

  it('lists the running job on Monitor and opens a finished job log', async () => {
    await open('/monitor')
    expect(screen.getByRole('heading', { name: i18n.t('monitor.title') })).toBeVisible()
    expect(screen.getByText(i18n.t('monitor.none'))).toBeVisible()
    const job = running()
    db.logs[job.id] = [log(1, job.id, '1/5 Đọc trước: map 2/4'), log(2, job.id, '2/5 Dịch: cảnh 3/9')]
    await jobEvent(job)
    expect(
      await screen.findByRole('link', { name: `${i18n.t('nav.monitor')} (1)` }),
    ).toBeVisible()
    expect(
      await screen.findByRole('heading', {
        name: new RegExp(i18n.t('flow.running', { kind: i18n.t('volume.actions.pipeline') })),
      }),
    ).toBeVisible()
    const done = jobRow({
      ...job,
      status: 'done',
      progress: 1,
      outcome: 'translate',
      outcome_data: { written: 1, cached: 0, failed: 0 },
      message: 'xong',
      finished_at: '2026-12-22T04:06:00.000Z',
    })
    db.logs[job.id] = [
      log(1, job.id, '1/5 Đọc trước: map 2/4'),
      log(2, job.id, '2/5 Dịch: cảnh 3/9'),
      { ...log(3, job.id, 'xong'), progress: 1 },
    ]
    await jobEvent(done)
    const recent = (await screen.findByRole('heading', { name: i18n.t('monitor.recent') })).parentElement!
    fireEvent.click(within(recent).getByRole('button', { name: /Translate this volume/ }))
    await settle()
    expect(await screen.findByRole('heading', { name: i18n.t('monitor.log') })).toBeVisible()
    expect(await screen.findByText('Reading chapter 2 of 4')).toBeVisible()
    expect(fetched.some((url) => url.startsWith(`/jobs/${job.id}/log`))).toBe(true)
  })
})

describe('the notebook', () => {
  const button = (name: string) => screen.getByRole('button', { name })
  const edit = (name: string) => button(i18n.t('bible.editEntry', { name }))
  const field = (label: 'nameVi' | 'name') => screen.getByLabelText(i18n.t(`bible.${label}`))
  const write = (el: HTMLElement, value: string) => fireEvent.change(el, { target: { value } })
  const asks = (text: string) => screen.findByRole('dialog').then((d) => expect(d).toHaveTextContent(text))
  const say = async (word: 'confirm' | 'cancel') => {
    fireEvent.click(within(await screen.findByRole('dialog')).getByRole('button', { name: i18n.t(`common.${word}`) }))
    await settle()
  }
  const editTom = async () => {
    await open('/v/1/bible')
    fireEvent.click(await screen.findByRole('button', { name: i18n.t('bible.editEntry', { name: 'Tom' }) }))
    write(field('nameVi'), ' Tôm ')
  }

  it('saves only the field that was typed in, and gives the focus back', async () => {
    await editTom()
    fireEvent.click(button(i18n.t('bible.save')))
    await settle()
    expect(writes).toEqual([
      { method: 'POST', path: '/volumes/1/bible/changes', body: { revision: 'r1', changes: [{ kind: 'person', op: 'edit', key: 'tom', name_vi: 'Tôm' }] } },
    ])
    expect(screen.getByText('→ Tôm')).toBeVisible()
    expect(edit('Tom')).toHaveFocus()
  })

  it('keeps what was typed when the notebook changed meanwhile, and saves on the second press', async () => {
    await editTom()
    db.revision = 5 // a job finished
    db.people = db.people.map((c) => (c.id === 'tom' ? { ...c, name_vi: 'Tom ơi', gender: 'male' } : c))
    fireEvent.click(button(i18n.t('bible.save')))
    await settle()
    expect(screen.getByText(new RegExp(i18n.t('bible.changedMeanwhile')))).toBeVisible()
    expect(field('nameVi')).toHaveValue(' Tôm ')
    expect(screen.getByText(i18n.t('bible.nowReads', { value: 'Tom ơi' }))).toBeVisible()
    fireEvent.click(button(i18n.t('bible.save')))
    await settle()
    expect(db.people[1]).toMatchObject({ name_vi: 'Tôm', gender: 'male' })
  })

  it('keeps what was typed when the entry was deleted meanwhile, to be added again', async () => {
    await editTom()
    db.revision = 5
    db.people = db.people.filter((c) => c.id !== 'tom')
    fireEvent.click(button(i18n.t('bible.save')))
    await settle()
    expect(screen.getByText(new RegExp(i18n.t('bible.entryGone')))).toBeVisible()
    expect(field('name')).toHaveValue('Tom')
    expect(field('nameVi')).toHaveValue(' Tôm ')
    fireEvent.click(button(i18n.t('bible.save')))
    await settle()
    expect(writes.at(-1)!.body).toEqual({ revision: 'r5', changes: [{ kind: 'person', op: 'add', name: 'Tom', name_vi: 'Tôm' }] })
  })

  it('keeps the form and what was typed when the save and the reload after it fail', async () => {
    await editTom()
    db.down = true
    fireEvent.click(button(i18n.t('bible.save')))
    await settle()
    expect(field('nameVi')).toHaveValue(' Tôm ')
    db.down = false
    fireEvent.click(button(i18n.t('bible.save')))
    await settle()
    expect(db.people[1]).toMatchObject({ name_vi: 'Tôm' })
  })

  const pair: Schemas['AddressRow'] = {
    key: 'rin>tom@0.0.0', src: 'rin', dst: 'tom', src_name: 'Rin', dst_name: 'Tom', self_term: 'tớ', other_term: 'cậu', call_name: '',
    volume: null, chapter: null, relation: null, relation_label: '', terms_from: 'llm', source: '', status: 'confirmed', lines: 1,
    needs_review: true, doubt: '', suggestion: null,
  }

  it('saves no pair that was read from an older notebook than the page shows', async () => {
    db.pairs = { revision: 'r0', rows: [pair] }
    await open('/v/1/bible')
    db.pairs.revision = ''
    fireEvent.click(await screen.findByRole('button', { name: i18n.t('bible.rightPair', { pair: 'Rin → Tom' }) }))
    await settle()
    expect(writes).toEqual([])
    fireEvent.click(button(i18n.t('bible.rightPair', { pair: 'Rin → Tom' })))
    await settle()
    expect(writes).toMatchObject([{ method: 'PUT', path: '/volumes/1/bible/address/words', body: { revision: 'r1' } }])
  })

  it.each([[null, true], [3, false]])('a pair from volume %s: deleting it in volume 3 asks first: %s', async (volume, asked) => {
    db.pairs.rows = [{ ...pair, volume, chapter: volume && 1 }]
    await open('/v/1/bible')
    fireEvent.click((await screen.findAllByRole('button', { name: /^Edit Rin → Tom/ }))[0])
    fireEvent.click(button(i18n.t('bible.delete')))
    if (asked) {
      await asks(i18n.t('bible.deletePairAsk', { name: 'Rin → Tom', volume: 3 }))
      expect(writes).toEqual([])
      await say('confirm')
    }
    await settle()
    expect(writes).toMatchObject([{ body: { changes: [{ kind: 'pair', op: 'delete', key: 'rin>tom@0.0.0' }] } }])
  })

  it('takes no words while an entry is being saved, and opens no other one', async () => {
    await editTom()
    fireEvent.click(button(i18n.t('bible.save')))
    write(field('nameVi'), 'Tôm và nữa')
    fireEvent.click(edit('Rin'))
    expect(field('nameVi')).toHaveValue(' Tôm ')
    await settle()
    expect(writes).toHaveLength(1)
    expect(db.people[1]).toMatchObject({ name_vi: 'Tôm' })
    expect(screen.queryByLabelText(i18n.t('bible.name'))).toBeNull()
  })

  it('pressing Add twice keeps the form and still asks before it goes', async () => {
    await open('/v/1/bible')
    fireEvent.click(await screen.findByRole('button', { name: i18n.t('bible.addPerson') }))
    await settle()
    write(field('name'), 'Kael')
    fireEvent.click(button(i18n.t('bible.addPerson')))
    await settle()
    expect(field('name')).toHaveValue('Kael')
    fireEvent.click(screen.getByRole('tab', { name: `${i18n.t('bible.tabs.terms')} (0)` }))
    await asks(i18n.t('bible.leaveUnsaved'))
    await say('cancel')
    expect(field('name')).toHaveValue('Kael')
  })

  it('asks before typed text goes: another entry, another tab, another page', async () => {
    await editTom()
    const lost = i18n.t('bible.leaveUnsaved')
    fireEvent.click(edit('Rin'))
    await asks(lost)
    await say('cancel')
    fireEvent.click(screen.getByRole('tab', { name: `${i18n.t('bible.tabs.terms')} (0)` }))
    await asks(lost)
    await say('cancel')
    expect(field('nameVi')).toHaveValue(' Tôm ')
    void router.navigate({ to: '/settings' })
    await asks(lost)
    await say('cancel')
    expect(field('nameVi')).toHaveValue(' Tôm ')
    fireEvent.click(edit('Rin'))
    await say('confirm')
    expect(field('name')).toHaveValue('Rin')
    expect(writes).toEqual([])
  })

  it('shows merge conflicts before confirmation, then offers undo', async () => {
    await open('/v/1/bible')
    fireEvent.click(await screen.findByText(i18n.t('bible.identity')))
    fireEvent.change(screen.getByLabelText(i18n.t('bible.fromPerson')), { target: { value: 'rin' } })
    fireEvent.change(screen.getByLabelText(i18n.t('bible.targetPerson')), { target: { value: 'tom' } })
    fireEvent.click(button(i18n.t('bible.previewIdentity')))
    expect(await screen.findByText(i18n.t('bible.identityConflict', { pairs: 'rin>tom' }))).toBeVisible()
    expect(writes).toMatchObject([{ path: '/volumes/1/bible/identity/preview', body: {
      source: 'rin', target: 'tom', mode: 'merge', revision: 'r1',
    } }])
    fireEvent.click(button(i18n.t('bible.applyIdentity')))
    await say('cancel')
    expect(db.people).toHaveLength(2)
    fireEvent.click(button(i18n.t('bible.applyIdentity')))
    await say('confirm')
    expect(db.people).toHaveLength(1)
    fireEvent.click(button(i18n.t('bible.undo')))
    await settle()
    expect(db.people.map(c => c.id)).toEqual(['rin', 'tom'])
  })

  it('uses a hand edit as a style example and removes it without changing the line', async () => {
    db.segments[1].translation.human_locked = true
    await open('/v/1/bible')
    fireEvent.click(await screen.findByRole('tab', { name: i18n.t('bible.tabs.style') }))
    fireEvent.click(await screen.findByRole('button', { name: i18n.t('bible.exampleAdd') }))
    fireEvent.change(await screen.findByLabelText(i18n.t('bible.exampleSelect')), { target: { value: '2' } })
    expect(fetched).toContain('/volumes/1/segments?status=hand')
    fireEvent.click(button(i18n.t('bible.save')))
    await settle()
    expect(db.examples).toEqual([{ source: 'Line 2.', target: 'Dòng 2.' }])
    fireEvent.click(button(i18n.t('bible.exampleRemove')))
    await settle()
    expect(db.examples).toEqual([])
    expect(db.segments[1].translation.human_locked).toBe(true)
  })

  it('deletes a person after saying what goes with them, and takes it back', async () => {
    const before = db.people
    await open('/v/1/bible')
    const remove = async () => {
      fireEvent.click(await screen.findByRole('button', { name: i18n.t('bible.editEntry', { name: 'Rin' }) }))
      fireEvent.click(button(i18n.t('bible.delete')))
      await asks(i18n.t('bible.deletePersonAsk', { name: 'Rin', pairs: 1, chapters: 0 }))
    }
    await remove()
    await say('cancel')
    expect(writes).toEqual([])
    expect(field('name')).toHaveValue('Rin') // still open
    fireEvent.click(button(i18n.t('bible.cancel')))
    await settle()
    await remove()
    await say('confirm')
    expect(db.people.map((c) => c.id)).toEqual(['tom'])
    expect(button(i18n.t('bible.undo'))).toHaveFocus()
    fireEvent.click(button(i18n.t('bible.undo')))
    await settle()
    expect(writes.at(-1)).toMatchObject({ method: 'PUT', path: '/volumes/1/bible', body: { revision: 'r2' } })
    expect(db.people).toEqual(before)
    expect(screen.queryByRole('button', { name: i18n.t('bible.undo') })).toBeNull()
  })

  describe('from a shared file', () => {
    const mira = { kind: 'person', op: 'add', name: 'Mira' } as const
    const miraToTom = { kind: 'pair', op: 'add', src: 'Mira', dst: 'tom', self_term: 'em', other_term: 'anh' } as const
    const later = { ...miraToTom, self_term: 'tớ', start: { volume: 3, chapter: 2, segment: 1 } } as const
    const stages = [
      { name: 'self_term', mine: '', theirs: 'em', start: null },
      { name: 'self_term', mine: 'em', theirs: 'tớ', start: later.start },
    ]
    const tomName = { kind: 'person', op: 'edit', key: 'tom', name_vi: 'Tôm' } as const
    const rinName = { kind: 'person', op: 'edit', key: 'rin', name_vi: 'Lâm' } as const
    const style = { kind: 'style', text: 'Câu ngắn.' } as const
    const box = (name: RegExp) => screen.getByRole('checkbox', { name })
    const take = (count: number) => button(i18n.t('bible.share.take', { count }))
    const pick = async (text: string) => {
      fireEvent.click(await screen.findByRole('tab', { name: i18n.t('bible.tabs.files') }))
      await settle()
      const input = document.querySelector('input[type="file"][accept*="json"]')!
      fireEvent.change(input, { target: { files: [new File([text], 'theirs.json')] } })
      await settle()
    }
    beforeEach(() => {
      db.shared = [
        { key: 'mira', label: 'Mira', changes: [mira] },
        { key: 'pair', label: 'Mira → Tom', kind: 'pair', needs: ['mira'], changes: [miraToTom, later], fields: stages },
        { key: 'tom', label: 'Tom', state: 'adds', fields: [{ name: 'name_vi', mine: '', theirs: 'Tôm' }], changes: [tomName] },
        { key: 'rin', label: 'Rin', state: 'differs', fields: [{ name: 'name_vi', mine: 'Rin', theirs: 'Lâm' }], changes: [rinName] },
        { key: 'style', label: '', kind: 'style', fields: [{ name: 'style_notes', mine: '', theirs: 'Câu ngắn.' }], changes: [style] },
        { key: 'ghost', label: 'Ghost → Tom', kind: 'pair', state: 'unusable', code: 'change_pair_self' },
      ]
    })
    const changes = () => writes.filter((w) => w.path.endsWith('/bible/changes')).map((w) => w.body)

    it('ticks what fills gaps, never what differs or the style, and takes it in one save that can be undone', async () => {
      await open('/v/1/bible')
      await pick('{}')
      expect(screen.getAllByRole('checkbox').map((b) => (b as HTMLInputElement).checked)).toEqual([true, true, false, true, false, false])
      expect(box(/Ghost/)).toBeDisabled()
      expect(screen.getByText(new RegExp(i18n.t('errors.change_pair_self')))).toBeVisible()
      expect(changes()).toEqual([])
      expect(box(/^Mira → Tom/)).toHaveAccessibleName(new RegExp(`em.*${i18n.t('bible.from', { volume: 3, n: 2 }).replace(/[()]/g, '.')}.*tớ`))
      const before = db.people
      fireEvent.click(box(/^Rin/))
      fireEvent.click(take(4))
      await settle()
      expect(changes()).toEqual([{ revision: 'r1', changes: [mira, miraToTom, later, tomName, rinName] }])
      fireEvent.click(button(i18n.t('bible.undo')))
      await settle()
      expect(writes.filter((w) => w.method === 'PUT')).toMatchObject([{ path: '/volumes/1/bible', body: { revision: 'r2' } }])
      expect(db.people).toEqual(before)
    })

    it('leaves out a pair whose new person is not taken', async () => {
      await open('/v/1/bible')
      await pick('{}')
      fireEvent.click(box(/^Mira(?! →)/))
      expect(box(/^Mira → Tom/)).toBeDisabled()
      expect(box(/^Mira → Tom/)).not.toBeChecked()
      fireEvent.click(take(1))
      await settle()
      expect(changes()).toEqual([{ revision: 'r1', changes: [tomName] }])
    })

    it('compares again when the notebook changed meanwhile, and says so', async () => {
      await open('/v/1/bible')
      await pick('{}')
      fireEvent.click(box(/^Mira(?! →)/)) // not wanted, and still not after the list is compared again
      db.revision = 5
      fireEvent.click(take(1))
      await settle()
      const moved = new RegExp(i18n.t('bible.share.changedMeanwhile'))
      expect(screen.getByText(moved)).toBeVisible()
      fireEvent.click(take(1))
      await settle()
      expect(changes().at(-1)).toEqual({ revision: 'r5', changes: [tomName] })
      expect(screen.queryByText(moved)).toBeNull()
    })

    it('says why another file cannot be opened', async () => {
      await open('/v/1/bible')
      await pick('hello')
      expect(screen.getByText(new RegExp(i18n.t('errors.share_not_notebook')))).toBeVisible()
      expect(screen.queryByRole('checkbox')).toBeNull()
    })
  })

  describe('from what a model proposes', () => {
    const text = (key: string, params = {}) => i18n.t(`bible.ask.${key}`, params)
    const entry = (more: object) => ({ kind: 'person', state: 'new', fields: [], needs: [], changes: [], code: '', params: {}, ...more })
    const kael = { kind: 'person', op: 'add', name: 'Kael' } as const
    const tomName = { kind: 'person', op: 'edit', key: 'tom', name_vi: '' } as const
    const stage = { kind: 'pair', op: 'delete', key: 'tom>rin@2.1.1' } as const
    const noRin = { kind: 'person', op: 'delete', key: 'rin' } as const
    const box = (name: RegExp) => screen.getByRole('checkbox', { name })
    const openTab = async () => {
      await open('/v/1/bible')
      fireEvent.click(await screen.findByRole('tab', { name: i18n.t('bible.tabs.ask') }))
      await waitFor(() => expect(fetched).toContain('/volumes/1/bible/proposal'))
      await settle()
    }
    const proposed = () => {
      db.proposal = {
        id: 'p1', malformed: 0, at: '2026-12-30T01:00:00Z', request: 'Rin is gone', answer: 'Kael is new.', dry_run: false, model: 'm', cost_usd: 0.02,
        entries: [
          entry({ key: 'kael', label: 'Kael', changes: [kael] }),
          entry({ key: 'tom', label: 'Tom', state: 'differs', fields: [{ name: 'name_vi', mine: 'Tôm', theirs: '' }], changes: [tomName] }),
          entry({ key: 'rin', label: 'Rin', state: 'deleted', fields: [{ name: 'pairs', mine: '2', theirs: '' }, { name: 'chapters', mine: '3', theirs: '' }], changes: [noRin] }),
          entry({ key: 'stage', label: 'Kim → Rin', kind: 'pair', state: 'deleted', fields: [{ name: 'self_term', mine: 'em', theirs: 'tớ' }], changes: [stage] }),
          entry({ key: 'x', label: 'Ghost', state: 'unusable', code: 'proposal_entry_missing', params: { name: 'Ghost' } }),
        ],
      }
    }
    const saves = () => writes.filter((w) => w.path.endsWith('/bible/changes')).map((w) => w.body)
    const jobs = () => writes.filter((w) => w.path === '/volumes/1/jobs')

    it('says the price before it sends the request, and sends nothing on "no"', async () => {
      await openTab()
      const send = () => screen.getByRole('button', { name: new RegExp(text('send')) })
      expect(send()).toBeDisabled()
      write(screen.getByLabelText(text('request')), 'Kael is new')
      expect(send()).toHaveTextContent('0.02')
      fireEvent.click(send())
      expect(await screen.findByRole('dialog')).toHaveTextContent('0.02')
      await say('cancel')
      expect(jobs()).toEqual([])
      fireEvent.click(send())
      await say('confirm')
      expect(jobs()).toMatchObject([{ body: { kind: 'notebook-suggest', request: 'Kael is new', model: db.askPrice.model } }])
    })

    it('asks about the plan, not about money, when a plan pays', async () => {
      db.askPrice = { model: 'Gemini', usd: 0, quota: true }
      await openTab()
      write(screen.getByLabelText(text('request')), 'Kael is new')
      fireEvent.click(screen.getByRole('button', { name: new RegExp(text('send')) }))
      await asks(text('confirmQuota', { model: 'Gemini' }))
    })

    it('keeps the request and the ticks on another tab, and starts a new answer with its own', async () => {
      proposed()
      await openTab()
      write(screen.getByLabelText(text('request')), 'more')
      fireEvent.click(await screen.findByRole('checkbox', { name: /^Kael/ }))
      for (const part of ['files', 'ask'] as const) {
        fireEvent.click(screen.getByRole('tab', { name: i18n.t(`bible.tabs.${part}`) }))
        await settle()
      }
      expect(screen.getByLabelText(text('request'))).toHaveValue('more')
      expect(await screen.findByRole('checkbox', { name: /^Kael/ })).not.toBeChecked()
      db.proposal = { ...db.proposal!, id: 'p2' }
      const send = () => screen.getByRole('button', { name: new RegExp(text('send')) })
      fireEvent.click(send()) // asks what is waiting now
      await asks(text('replaces'))
      await say('cancel')
      expect(box(/^Kael/)).toBeChecked()
    })

    it('says why the job it started failed', async () => {
      await openTab()
      write(screen.getByLabelText(text('request')), 'Kael is new')
      fireEvent.click(screen.getByRole('button', { name: new RegExp(text('send')) }))
      await say('confirm')
      const job = jobRow({ id: 1, kind: 'notebook-suggest', status: 'running', outcome: null })
      await jobEvent(job)
      await jobEvent({ ...job, status: 'failed', outcome: 'budget', outcome_data: { detail: 'cap 5 USD' } })
      expect(screen.getByText(/Over budget: cap 5 USD/)).toBeVisible()
    })

    it('asks twice when the price is unknown, and names the model', async () => {
      db.askPrice = { model: 'x:odd', usd: null, quota: false }
      await openTab()
      write(screen.getByLabelText(text('request')), 'Kael is new')
      fireEvent.click(screen.getByRole('button', { name: new RegExp(text('send')) }))
      await say('confirm')
      await asks(text('confirmUnpriced', { model: 'x:odd' }))
      expect(jobs()).toEqual([])
      await say('confirm')
      expect(jobs()).toHaveLength(1)
    })

    it('leaves a deletion to the reader, and saves only what is ticked', async () => {
      proposed()
      await openTab()
      expect(screen.getByText('Kael is new.')).toBeVisible()
      expect(box(/^Kael/)).toBeChecked()
      expect(box(/^Tom/)).toBeChecked()
      expect(box(/^Tom/)).toHaveAccessibleName(new RegExp(`Tôm.*${text('cleared').replace(/[()]/g, '.')}`))
      expect(box(/^Rin/)).not.toBeChecked()
      expect(box(/^Rin/)).toHaveAccessibleName(new RegExp(`${text('pairsToo', { count: 2 })}.*${text('chaptersToo', { count: 3 })}`))
      expect(box(/^Kim → Rin/)).not.toBeChecked()
      expect(box(/^Kim → Rin/)).toHaveAccessibleName(/em → tớ/)
      expect(box(/^Ghost/)).toBeDisabled()
      expect(saves()).toEqual([])
      fireEvent.click(box(/^Tom/))
      fireEvent.click(button(text('take', { count: 1 })))
      await settle()
      expect(saves()).toEqual([{ revision: 'r1', changes: [kael] }])
      expect(button(i18n.t('bible.undo'))).toBeVisible()
    })

    it('says so when the notebook changed meanwhile, and can be discarded', async () => {
      proposed()
      await openTab()
      db.revision = 5
      fireEvent.click(button(text('take', { count: 2 })))
      await settle()
      expect(screen.getByText(new RegExp(i18n.t('bible.changedMeanwhile')))).toBeVisible()
      fireEvent.click(button(text('close')))
      await settle()
      expect(writes.at(-1)).toMatchObject({ method: 'DELETE', path: '/volumes/1/bible/proposal/p1' })
      expect(screen.queryByRole('checkbox')).toBeNull()
    })
  })

  it('offers no undo that would take back a later change', async () => {
    await open('/v/1/bible')
    db.edges = []
    fireEvent.click(await screen.findByRole('button', { name: i18n.t('bible.editEntry', { name: 'Rin' }) }))
    fireEvent.click(button(i18n.t('bible.delete')))
    await say('confirm')
    fireEvent.click(edit('Tom'))
    write(field('nameVi'), 'Tôm')
    fireEvent.click(button(i18n.t('bible.save')))
    await settle()
    expect(screen.queryByRole('button', { name: i18n.t('bible.undo') })).toBeNull()
  })
})

describe('the offer to retranslate after a notebook change', () => {
  const offer = () => screen.queryByRole('button', { name: i18n.t('bible.retranslate') })
  const change = async () => {
    await open('/v/1/bible')
    fireEvent.click(await screen.findByRole('tab', { name: i18n.t('bible.tabs.style') }))
    fireEvent.change(await screen.findByDisplayValue(i18n.t('bible.styles.modern')), { target: { value: 'classic' } })
    fireEvent.click(await screen.findByRole('button', { name: i18n.t('common.confirm') }))
    await waitFor(() => expect(offer()).toBeVisible())
  }

  it('is still there after leaving the page and after a restart', async () => {
    await change()
    await go('/v/1/editor')
    await go('/v/1/bible')
    await waitFor(() => expect(offer()).toBeVisible())
    cleanup() // a new app with an empty cache
    await open('/v/1/bible')
    await waitFor(() => expect(offer()).toBeVisible())
  })

  it('starts the job for those characters, hides while it runs and ends with it', async () => {
    await change()
    fireEvent.click(offer()!)
    fireEvent.click(within(await screen.findByRole('dialog', { name: i18n.t('common.confirm') })).getByRole('button', { name: i18n.t('common.confirm') }))
    await settle()
    expect(writes.at(-1)).toMatchObject({ path: '/volumes/1/jobs', body: { kind: 'bible-retranslate', characters: ['rin'] } })
    const job = jobRow({ kind: 'bible-retranslate', status: 'running', outcome: null })
    await jobEvent(job)
    expect(offer()).toBeNull()
    await jobEvent({ ...job, status: 'failed', outcome: 'budget' }) // nothing was redone
    expect(offer()).toBeVisible()
    await jobEvent({ ...job, id: job.id + 1000, status: 'running' })
    db.pending = []
    await jobEvent({ ...job, id: job.id + 1000, status: 'done', outcome: 'bible_retranslate' })
    expect(offer()).toBeNull()
  })

  it('can be dismissed', async () => {
    await change()
    fireEvent.click(screen.getByRole('button', { name: 'Keep the old text' }))
    await waitFor(() => expect(offer()).toBeNull())
    expect(writes.at(-1)).toEqual({ method: 'POST', path: '/volumes/1/bible/pending/dismiss', body: { characters: ['rin'] } })
    await go('/v/1/editor')
    await go('/v/1/bible')
    expect(offer()).toBeNull()
  })
})

describe('the steps above a volume', () => {
  const steps = () => within(screen.getByRole('list', { name: i18n.t('volume.stepsLabel') }))

  it('leave the check open when the last run stopped before it', async () => {
    db.jobs = [jobRow({ kind: 'pipeline', status: 'cancelled', outcome: 'cancelled' })]
    db.checksCut = true
    await open('/v/1')
    await screen.findByText(i18n.t('flow.done'))
    expect(steps().getByText(i18n.t('flow.steps.qa')).closest('li')).toHaveAttribute('aria-current', 'step')
    db.jobs = [jobRow({ kind: 'qa', outcome: 'qa', outcome_data: { issues: 0 } }), ...db.jobs]
    db.checksCut = false
    await jobEvent(db.jobs[0]!)
    expect(steps().getByText(i18n.t('flow.steps.qa')).closest('li')).not.toHaveAttribute('aria-current')
  })

  it('show no moving bar before anything ran, nor an export of the untouched book', async () => {
    db.translated = 0
    db.plan.needs_prescan = true
    await open('/v/1')
    await screen.findByRole('group', { name: i18n.t('flow.modeLabel') })
    expect(steps().getByText(i18n.t('flow.steps.prescan')).closest('li')).toHaveAttribute('aria-current', 'step')
    expect(steps().getByText(i18n.t('flow.steps.prescan')).closest('ol')!.querySelector('progress')).toBeNull()
    expect(screen.queryByRole('button', { name: i18n.t('volume.export') })).toBeNull()
  })
})

describe('the inbox', () => {
  const issue = (id: number, code: string) => ({
    id, volume_id: 1, segment_id: id, code, severity: 'warning', message: `Lỗi ${id}`, status: 'open', created_at: '',
  })
  beforeEach(() => {
    db.segments[0]!.translation.text = 'Câu <t1>nghiêng</t1>.'
    db.issues = () => ({
      total: 2, segment_ids: [1, 2], resolvable: 6,
      kinds: [{ code: 'length', severity: 'warning', issues: 5, lines: 5 }, { code: 'english', severity: 'warning', issues: 2, lines: 2 }],
      items: [issue(1, 'english'), issue(2, 'length')].map((i) => ({ issue: i, line: db.segments[i.id - 1], before: null, after: null })),
    })
  })
  const row = (text: string) => screen.getByText(text).closest('li')!

  it('quotes the line, and offers the same actions in the same order as the finished volume', async () => {
    await open('/v/1/inbox')
    const mine = within(row('Câu nghiêng.'))
    const actions = [...row('Câu nghiêng.').querySelectorAll('a, button')].map((el) => el.textContent)
    expect(actions).toEqual(['flow.fix', 'flow.ignore', 'flow.keep'].map((k) => i18n.t(k)))
    expect(mine.getByRole('link')).toHaveAttribute('href', expect.stringContaining('segment=1'))
  })

  it('asks for no more rows than the server gives, and says what is left', async () => {
    const first = db.issues(100) as Schemas['IssuePage']
    const asked: number[] = []
    db.issues = (limit) => {
      asked.push(limit)
      return { ...first, total: 3000 }
    }
    await open('/v/1/inbox')
    const limits = [100, 600, 1100, 1600, 2000]
    for (const n of limits.keys()) {
      await waitFor(() => expect(asked).toEqual(limits.slice(0, n + 1)))
      if (n === limits.length - 1) break
      const more = await screen.findByRole('button', { name: /^Show more/ })
      await waitFor(() => expect(more).toBeEnabled())
      fireEvent.click(more)
    }
    expect(await screen.findByText(i18n.t('inbox.moreHidden', { count: 2998 }))).toBeVisible()
    expect(screen.queryByRole('button', { name: /^Show more/ })).toBeNull()
    // Settling one makes room for the next, which only the server has.
    fireEvent.click(within(row('Câu nghiêng.')).getByRole('button', { name: i18n.t('flow.ignore') }))
    await waitFor(() => expect(asked).toEqual([...limits, 2000]))
  })

  it('says at the row that a finding could not be dropped', async () => {
    db.dismissable = false
    await open('/v/1/inbox')
    fireEvent.click(within(row('Câu nghiêng.')).getByRole('button', { name: i18n.t('flow.ignore') }))
    expect(await within(row('Câu nghiêng.')).findByRole('alert')).toBeVisible()
    expect(within(row('Dòng 2.')).queryByRole('alert')).toBeNull()
  })

  it('names all the findings and the price before the AI takes them on', async () => {
    db.plan.step_usd = { 'resolve-issues': 0.04 }
    await open('/v/1/inbox')
    fireEvent.change(screen.getByRole('combobox', { name: i18n.t('inbox.all') }), { target: { value: 'english' } })
    await settle()
    // Of 5 + 2 the job leaves one out, whatever the filter shows.
    fireEvent.click(screen.getByRole('button', { name: /^Let the AI handle 6/ }))
    const ask = await screen.findByRole('dialog')
    expect(ask).toHaveTextContent('looks at 6 open places')
    expect(ask).toHaveTextContent('≈ $0.040')
    expect(writes).toEqual([])
    fireEvent.click(within(ask).getByRole('button', { name: i18n.t('common.confirm') }))
    await settle()
    expect(writes.at(-1)).toMatchObject({ path: '/volumes/1/jobs', body: { kind: 'resolve-issues' } })
  })

  it('does not praise a volume whose checks never ran, and runs them as a job', async () => {
    db.issues = freshDb().issues
    db.jobs = [jobRow({ kind: 'pipeline', status: 'cancelled', outcome: 'cancelled' })]
    db.checksCut = true
    await open('/v/1/inbox')
    expect(await screen.findByText(i18n.t('flow.unchecked'))).toBeVisible()
    expect(screen.queryByText(i18n.t('inbox.empty'))).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: i18n.t('volume.actions.qa') }))
    await settle()
    expect(writes.at(-1)).toMatchObject({ path: '/volumes/1/jobs', body: { kind: 'qa' } })
  })
})

it('find and replace says how many lines it changes and how many it leaves', async () => {
  db.matches = [
    { segment_id: 1, ordinal: 1, before: 'a', after: 'b', error: '' },
    { segment_id: 2, ordinal: 2, before: 'a', after: '', error: 'empty' },
    { segment_id: 3, ordinal: 3, before: 'a', after: 'b', error: '' },
  ]
  await open('/v/1/tools')
  const find = within(screen.getByLabelText(i18n.t('tools.find')).closest('form')!)
  // The same words as in the rules below, and on: the search has always told "Rin" from "rin".
  expect(find.getByRole('checkbox', { name: i18n.t('tools.caseSensitive') })).toBeChecked()
  fireEvent.click(find.getByRole('checkbox', { name: i18n.t('tools.caseSensitive') }))
  fireEvent.change(screen.getByLabelText(i18n.t('tools.find')), { target: { value: 'a' } })
  fireEvent.click(find.getByRole('button', { name: i18n.t('tools.preview') }))
  expect(await screen.findByText('2 lines will change · 1 skipped')).toBeVisible()
  expect(writes.at(-1)).toMatchObject({ body: { find: 'a', ignore_case: true } })
})

describe('"next issue"', () => {
  let shown: string[] = []
  beforeEach(() => {
    shown = []
    vi.spyOn(Element.prototype, 'scrollIntoView').mockImplementation(function scroll(this: Element) { shown.push(this.id) })
    // Chapter 1 has two flagged lines, 2 none, 3 one.
    db.chapters = [{ id: 1, title: 'One' }, { id: 2, title: 'Two' }, { id: 3, title: 'Three' }]
    db.segments = [line(1), line(2), line(3), line(4, 2), line(5, 3), line(6, 3)]
    for (const n of [0, 2, 5]) db.segments[n]!.issues = [{ id: n, code: 'length', severity: 'warning', message: 'Dài', segment_id: n + 1 }]
  })
  const press = async () => {
    fireEvent.click(screen.getByRole('button', { name: /Next issue$/ }))
    await settle()
  }

  it('resumes a later chapter, but a search result opens its own chapter and line', async () => {
    const key = 'yomiflow.reader.1.'
    localStorage.setItem(key, JSON.stringify({ chapter: 2, segment: 4, offset: -37 }))
    try {
      await open('/v/1/editor')
      expect(document.getElementById('para-4')).not.toBeNull()
      fireEvent.click(screen.getByRole('button', { name: i18n.t('reader.find') }))
      const input = screen.getByLabelText(i18n.t('reader.findHint'))
      fireEvent.change(input, { target: { value: 'Dòng 6' } })
      fireEvent.submit(input.closest('form')!)
      fireEvent.click(await screen.findByRole('link', { name: /Three · 6/ }))
      await settle()
      expect(document.getElementById('seg-6')).not.toBeNull()
      expect(router.state.location.search).toMatchObject({ chapter: 3, segment: 6 })
      expect(writes).toEqual([])
    } finally {
      await go('/v/1')
      localStorage.removeItem(key)
    }
  })

  it('goes on to the next chapter that has any, and round again', async () => {
    await open('/v/1/editor', { chapter: 1 })
    for (let i = 0; i < 4; i += 1) await press()
    expect(shown).toEqual(['para-1', 'para-3', 'para-6', 'para-1'])
  })

  it('goes on after the line a link opened, and does not skip one when a line is mended', async () => {
    await open('/v/1/editor', { chapter: 1, segment: 1 })
    fireEvent.click(await screen.findByText(i18n.t('reader.side')))
    await settle()
    shown = []
    await press()
    expect(shown).toEqual(['seg-3'])
    db.segments[2]!.issues = []
    await jobEvent(jobRow({ outcome: 'segments' })) // the page loads its lines again
    await press()
    expect(shown.at(-1)).toBe('seg-6')
  })
})

it('a finished volume leads to its EPUB from the first card', async () => {
  const seen: string[] = []
  Element.prototype.scrollIntoView = function (this: Element) { seen.push(this.id) }
  await open('/v/1')
  fireEvent.click(await screen.findByRole('button', { name: i18n.t('flow.getBook') }))
  expect(seen).toEqual(['export'])
  const panel = document.getElementById('export')!
  expect(within(panel).getByRole('button', { name: i18n.t('volume.export') })).toBeVisible()
})

it('automatic mode shows one automatic run with its own cost question', async () => {
  db.translated = 0
  await open('/v/1')
  const group = await screen.findByRole('group', { name: i18n.t('flow.modeLabel') })
  expect(within(group).getByRole('button', { name: i18n.t('flow.modes.auto') })).toHaveAttribute('aria-pressed', 'true')
  fireEvent.click(within(group).getByRole('button', { name: i18n.t('flow.modes.pipeline') }))
  expect(within(group).getByRole('button', { name: i18n.t('flow.modes.pipeline') })).toHaveAttribute('aria-pressed', 'true')
  expect(screen.getByRole('checkbox', { name: /Review characters before translating/ })).toBeVisible()
  expect(screen.getByRole('button', { name: i18n.t('flow.try') })).toBeVisible()
  expect(screen.getAllByRole('link', { name: i18n.t('flow.compare') }).length).toBeGreaterThan(0)
  fireEvent.click(within(group).getByRole('button', { name: i18n.t('flow.modes.auto') }))
  await waitFor(() => expect(fetched).toContain('/volumes/1/plan?mode=auto'))
  await waitFor(() => expect(within(group).getByRole('button', { name: i18n.t('flow.modes.auto') })).toHaveAttribute('aria-pressed', 'true'))
  expect(screen.getByText(i18n.t('flow.modeHints.auto'))).toBeVisible()
  expect(screen.getByText(i18n.t('flow.howAuto'), { exact: false })).toBeVisible()
  expect(screen.queryByRole('checkbox', { name: /Review characters before translating/ })).toBeNull()
  expect(screen.getByRole('button', { name: i18n.t('flow.try') })).toBeVisible()
  expect(screen.getAllByRole('link', { name: i18n.t('flow.compare') }).length).toBeGreaterThan(0)
  expect(screen.queryByText(i18n.t('volume.more'))).toBeNull()
  const run = await screen.findByRole('button', { name: new RegExp(`^${i18n.t('flow.startAuto')}`) })
  await waitFor(() => expect(run).toBeEnabled())
  fireEvent.click(run)
  const dialog = await screen.findByRole('dialog', { name: i18n.t('common.confirm') })
  expect(dialog).toHaveTextContent(i18n.t('flow.askAuto', { range: '$0.31–$0.42', time: '3 min–4 min', cap: '$7.00' }))
  fireEvent.click(within(dialog).getByRole('button', { name: i18n.t('common.confirm') }))
  await waitFor(() =>
    expect(writes.at(-1)).toMatchObject({
      method: 'POST',
      path: '/volumes/1/jobs',
      body: { kind: 'auto', review_characters: false },
    }),
  )
})

it('a running automatic job prices the automatic plan, also after a reload', async () => {
  db.translated = 0
  await open('/v/1')
  const job = jobRow({
    kind: 'auto',
    status: 'running',
    outcome: null,
    progress: 0.4,
    message: '5/5 Soát lỗi: tự xử lý cảnh báo QA',
  })
  await jobEvent(job)
  expect(await screen.findByText(i18n.t('flow.running', { kind: i18n.t('volume.actions.auto') }))).toBeVisible()
  expect(screen.getByText(i18n.t('jobs.progress.resolveIssues'))).toBeVisible()
  await waitFor(() => expect(fetched).toContain('/volumes/1/plan?mode=auto'))
  expect(await screen.findByText(/cap \$7\.00/)).toBeVisible()
})

it('an automatic run with open findings says so on the finished volume', async () => {
  db.jobs = [
    jobRow({
      kind: 'auto',
      outcome: 'auto_done_open',
      outcome_data: { written: LINES, fixed: 2, dismissed: 1, escalated: 1, open: 3, redo_written: 2 },
    }),
  ]
  await open('/v/1')
  await screen.findByText(i18n.t('flow.done'))
  const status = await screen.findByRole('status')
  expect(status).toHaveTextContent(
    i18n.t('jobs.outcome.auto_done_open', { written: LINES, fixed: 2, dismissed: 1, escalated: 1, open: 3, redo_written: 2 }),
  )
})

it('a book done but for a few lines is finished, says how many, and can try them again', async () => {
  db.translated = LINES - 1
  db.leftOut = 1
  await open('/v/1')
  expect(await screen.findByText(i18n.t('flow.doneMissing', { count: 1 }))).toBeVisible()
  expect(screen.getByText(i18n.t('flow.missingNote', { count: 1 }))).toBeVisible()
  fireEvent.click(screen.getByRole('button', { name: i18n.t('flow.retryMissing', { count: 1 }) }))
  expect(await screen.findByText(i18n.t('flow.retryMissingAsk', { count: 1 }))).toBeVisible()
})

it('every question that sends lines to be translated again names the spare models of that moment', async () => {
  db.translated = LINES - 1
  db.leftOut = 1
  db.pending = ['rin']
  const asked = async (button: string) => {
    fireEvent.click(await screen.findByRole('button', { name: button }))
    const dialog = await screen.findByRole('dialog', { name: i18n.t('common.confirm') })
    const said = dialog.textContent
    fireEvent.click(within(dialog).getByRole('button', { name: i18n.t('common.cancel') }))
    await settle()
    return said
  }
  await open('/v/1')
  const retry = i18n.t('flow.retryMissing', { count: 1 })
  expect(await asked(retry)).not.toContain('gemini:g')
  db.plan = { ...db.plan, translate_spares: ['gemini:g'] } // chosen in Settings since
  const said = i18n.t('flow.spares', { models: 'gemini:g' })
  expect(await asked(retry)).toContain(said)
  fireEvent.click(await screen.findByText(i18n.t('volume.more')))
  expect(await asked(i18n.t('volume.actions.pronoun-fix'))).toContain(said)
  expect(await asked(i18n.t('volume.actions.refine'))).not.toContain(said) // never leaves its model
  await go('/v/1/bible')
  expect(await asked(i18n.t('bible.retranslate'))).toContain(said)
})

it('starting over says what stays, prices the notebook choice, and asks once', async () => {
  db.jobs = [jobRow({ kind: 'auto', outcome: 'auto_exported', outcome_data: {} })]
  await open('/v/1')
  fireEvent.click(await screen.findByText(i18n.t('volume.more')))
  fireEvent.click(await screen.findByRole('button', { name: i18n.t('startOver.title') }))
  expect(screen.getByText(i18n.t('startOver.what'))).toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: i18n.t('startOver.reread') }))
  await waitFor(() => expect(fetched.some((f) => f.includes('start_over=reread') && f.includes('mode=auto'))).toBe(true))
  const go = screen.getByRole('button', { name: new RegExp(i18n.t('startOver.start')) })
  await waitFor(() => expect(go).toBeEnabled())
  fireEvent.click(go)
  fireEvent.click(await screen.findByRole('button', { name: i18n.t('common.confirm') }))
  await waitFor(() => expect(writes.at(-1)?.body).toMatchObject({ kind: 'auto', start_over: 'reread' }))
})

it('a comparison of three models stays blind until the pick, then offers the winner', async () => {
  db.compare = {
    run_id: 7, volume_id: 1, chapter_id: 1, chapter: 'One', created_at: '', labels: ['A', 'B', 'C'],
    models: ['a:one', 'b:two', 'c:three'], efforts: ['off', 'off', 'high'], dropouts: [{ model: 'd:four', reason: 'hết hạn mức' }], cost_usd: 0.3,
    lines: [
      { segment_id: 1, source: 'Line 1.', texts: ['Một A.', 'Một B.', 'Một C.'] },
      { segment_id: 2, source: 'Line 2.', texts: ['Hai A.', null, 'Hai C.'] },
    ],
    verdict: null,
  }
  await open('/v/1/compare')
  expect(await screen.findByText('Một C.')).toBeInTheDocument()
  expect(screen.getByText(i18n.t('compare.dropout', { model: 'd:four', reason: 'hết hạn mức' }))).toBeInTheDocument()
  expect(screen.queryByRole('table')).toBeNull()
  const likes = screen.getAllByRole('button', { name: i18n.t('compare.like', { side: 'C' }) })
  fireEvent.click(likes[0]!)
  fireEvent.click(likes[1]!)
  fireEvent.click(likes[1]!) // a second press takes it back
  fireEvent.click(screen.getByRole('button', { name: new RegExp(i18n.t('compare.pick', { side: 'C' }) + ' ?1$') }))
  const table = await screen.findByRole('table')
  expect(writes.at(-1)?.body).toEqual({ run_id: 7, choice: 'C', line_picks: { 1: 'C' } })
  const high = i18n.t('effort.show', { level: i18n.t('effort.levels.high') })
  expect(within(table).getByText(`c:three · ${high}`)).toBeInTheDocument()
  fireEvent.click(await screen.findByRole('button', { name: i18n.t('compare.use') }))
  // The winner leaves the backup list it was in, and translates at the effort it won with.
  await waitFor(() =>
    expect(writes.at(-1)?.body).toMatchObject({ translate: 'c:three', translate_chain: [], effort: { translate: 'high' } }),
  )
  expect(await screen.findByText(i18n.t('compare.inUse'))).toBeInTheDocument()
})

it('starting over with a model of unknown price promises no stop at a cap', async () => {
  db.plan.unpriced = ['x:y'] as never[]
  await open('/v/1')
  fireEvent.click(await screen.findByText(i18n.t('volume.more')))
  fireEvent.click(await screen.findByRole('button', { name: i18n.t('startOver.title') }))
  const go = screen.getByRole('button', { name: new RegExp(i18n.t('startOver.start')) })
  await waitFor(() => expect(go).toBeEnabled())
  fireEvent.click(go)
  expect(await screen.findByText(/The price of x:y is not known in advance/)).toBeVisible()
  expect(screen.queryByText(/stopping when this volume has cost/)).toBeNull()
})

it('the last step of an automatic run is the export', async () => {
  db.translated = LINES
  await open('/v/1')
  await jobEvent(jobRow({ kind: 'auto', status: 'running', outcome: null, progress: 0.99, message: '6/6 Xuất EPUB: bắt đầu' }))
  const steps = await screen.findByRole('list', { name: i18n.t('volume.stepsLabel') })
  await waitFor(() => expect(steps.querySelector('[aria-current="step"]')).toHaveTextContent(i18n.t('flow.steps.export')))
})

it('the start question says that a cap typed there holds for every volume', async () => {
  db.translated = 0
  await open('/v/1')
  for (const [lang, label, note] of [
    ['en', 'Spending cap per volume (USD)', /applies to every volume from now on/],
    ['vi', 'Trần chi tiêu mỗi tập (USD)', /áp dụng cho mọi tập từ giờ/],
  ] as const) {
    await act(async () => { await i18n.changeLanguage(lang) })
    fireEvent.click(screen.getByRole('button', { name: new RegExp(`^${i18n.t('flow.startAuto')}`) }))
    const field = await screen.findByRole('textbox', { name: label })
    expect(field).toHaveAccessibleDescription(note)
    fireEvent.click(screen.getByRole('button', { name: i18n.t('common.cancel') }))
    await settle()
  }
})

it('a run on this machine names the models elsewhere that may get its failed lines', async () => {
  db.translated = 0
  db.plan = { ...db.plan, model: 'ollama:qwen3', low_usd: 0, high_usd: 0, spares: ['gemini:g'], translate_spares: ['gemini:g', 'review:r'] }
  await open('/v/1')
  const said = i18n.t('flow.spares', { models: 'gemini:g' })
  expect((await screen.findAllByText(said))[0]).toBeInTheDocument()
  expect(screen.queryByText(new RegExp(i18n.t('flow.local')))).toBeNull()
  // A trial never reviews: the review model, priced in the whole run, is a spare there.
  const trial = i18n.t('flow.spares', { models: 'gemini:g, review:r' })
  for (const [name, names] of [[i18n.t('flow.try'), trial], [i18n.t('flow.startAuto'), said]] as const) {
    fireEvent.click(await screen.findByRole('button', { name: new RegExp(`^${name}`) }))
    const dialog = await screen.findByRole('dialog', { name: i18n.t('common.confirm') })
    expect(dialog).toHaveTextContent(names)
    fireEvent.click(within(dialog).getByRole('button', { name: i18n.t('common.cancel') }))
    await settle()
  }
  expect(writes).toEqual([]) // a "no" starts nothing
})

it('a subscription is not free, not of unknown price, and no cap stops it', async () => {
  db.translated = 0
  db.plan = { ...db.plan, model: 'codex-cli:g', low_usd: 0, high_usd: 0, quota: ['codex-cli:g'] }
  await open('/v/1')
  const note = i18n.t('flow.quotaNote', { models: 'codex-cli:g' })
  const question = async (button: string) => {
    fireEvent.click(await screen.findByRole('button', { name: new RegExp(`^${button}`) }))
    const dialog = await screen.findByRole('dialog', { name: i18n.t('common.confirm') })
    const said = dialog.textContent
    fireEvent.click(within(dialog).getByRole('button', { name: i18n.t('common.cancel') }))
    await settle()
    return said
  }
  expect((await screen.findAllByText(note))[0]).toBeInTheDocument()
  // Automatic mode has a paid model beside it here: its price and its cap stay in the question.
  const auto = await question(i18n.t('flow.startAuto'))
  for (const part of [note, '$0.31–$0.42', '$7.00']) expect(auto).toContain(part)
  fireEvent.click(screen.getByRole('button', { name: i18n.t('flow.modes.pipeline') }))
  await waitFor(() => expect(screen.queryByText(i18n.t('flow.capNote'))).toBeNull())
  expect(screen.queryByText(new RegExp(i18n.t('flow.unpriced')))).toBeNull()
  const steps = await question(i18n.t('flow.start'))
  expect(steps).toContain('the spending cap cannot stop this part')
  expect(steps).not.toContain('Charged to your AI provider account')
})

it('a stored rule that is skipped on every line says so and why', async () => {
  const rule = { series_id: null, ordinal: 1, replacement: 'x', is_regex: true, case_sensitive: false, enabled: true, note: '' }
  const problem = { detail: 'chậm', code: 'rule_unsafe_regex', params: {} }
  db.rules = [
    { ...rule, id: 1, pattern: '(ab|a|b)*!', problem },
    { ...rule, id: 2, pattern: 'fine', problem: null },
    { ...rule, id: 3, pattern: '(a+)+', enabled: false, problem }, // off anyway: nothing to say
  ]
  await open('/v/1/tools')
  expect(await screen.findByText(/^This rule does not run: Regular expression may run far too slowly/)).toBeVisible()
  expect(screen.getAllByText(/does not run/)).toHaveLength(1)
})

it('shows a paid caption failure only beside the requested illustration', async () => {
  await open('/v/1')
  const details = (await screen.findAllByText('Illustration captions'))[0].closest('details')!
  details.open = true
  fireEvent(details, new Event('toggle'))
  const panel = within(details)
  const button = await panel.findByRole('button', { name: 'Translate text in image' })
  await waitFor(() => expect(button).toBeEnabled())
  fireEvent.click(button)
  fireEvent.click(await screen.findByRole('button', { name: 'Confirm' }))
  await settle()
  expect(writes.at(-1)?.body).toMatchObject({ kind: 'caption', request: 'one' })
  await jobEvent(jobRow({ id: 1, kind: 'caption', status: 'failed', outcome: null, message: 'Image failed' }))
  expect(await panel.findByText(/Image failed/)).toBeVisible()
  fireEvent.change(panel.getByRole('combobox'), { target: { value: 'two' } })
  expect(panel.queryByText(/Image failed/)).toBeNull()
})

it('the export panel names the file the export will really write', async () => {
  await open('/v/1')
  expect((await screen.findAllByText('Expected file: Fixture - T01 (vi).epub'))[0]).toBeInTheDocument()
  fireEvent.change(screen.getAllByPlaceholderText('Fixture Book')[0], { target: { value: 'Tên khác 1/2?' } })
  fireEvent.click(screen.getAllByRole('checkbox', { name: new RegExp(`^${i18n.t('volume.exportBilingual').replace(/[()+]/g, '\\$&')}`) })[0])
  expect(screen.getAllByText('Expected file: Fixture - T01 (vi) (song ngữ).epub')[0]).toBeInTheDocument()
  expect(screen.queryByText(/Tên khác/)).toBeNull()
})

it('a trial stays possible when only the review model is not connected', async () => {
  db.translated = 0
  const missing = [{ stage: 'translate', model: 'deepseek:pro', connection: 'deepseek', label: 'DeepSeek', status: 'missing_key' }]
  db.plan = { ...db.plan, ready: false, sample_ready: true, not_ready: missing as never[] }
  await open('/v/1')
  expect(await screen.findByRole('button', { name: 'Try the first chapter' })).toBeEnabled()
  cleanup()
  db.plan = { ...db.plan, sample_ready: false } // the translating model itself: nothing can start
  await open('/v/1')
  await screen.findByText(i18n.t('connect.title'))
  expect(screen.queryByRole('button', { name: 'Try the first chapter' })).toBeNull()
})

it('with no key at all, the page asks for one in a line and names no model', async () => {
  db.translated = 0
  const missing = ['translate', 'prescan_map', 'prescan_reduce'].map((stage) => ({
    stage, model: 'deepseek:deepseek-flash', connection: 'deepseek', label: 'DeepSeek', status: 'missing_key',
  }))
  db.plan = { ...db.plan, ready: false, sample_ready: false, not_ready: missing as never[] }
  await open('/v/1')
  const note = (await screen.findByText(i18n.t('connect.title'))).closest('[role="status"]')!
  expect(note).toHaveTextContent('Add an API key in Settings')
  expect(note).not.toHaveTextContent(/deepseek/i)
})

it('side by side, a save does not scroll back to the line the link named', async () => {
  const scrolled: string[] = []
  vi.spyOn(Element.prototype, 'scrollIntoView').mockImplementation(function scroll(this: Element) {
    if (this.id.startsWith('seg-')) scrolled.push(this.id)
  })
  vi.stubGlobal('IntersectionObserver', undefined) // nothing is laid out here: every line counts as near
  await open('/v/1/editor', { chapter: 1, segment: 1 })
  fireEvent.click(await screen.findByText(i18n.t('reader.side')))
  await settle()
  expect(new Set(scrolled)).toEqual(new Set(['seg-1']))
  scrolled.length = 0
  for (const id of [2, 3]) {
    const box = document.querySelector<HTMLTextAreaElement>(`#seg-${id} textarea`)!
    fireEvent.focus(box)
    fireEvent.change(box, { target: { value: `Sửa ${id}.` } })
    fireEvent.click(screen.getByRole('button', { name: i18n.t('editor.save') }))
    await waitFor(() => expect(db.segments[id - 1].translation.human_locked).toBe(true))
    await settle()
  }
  expect(scrolled).toEqual([])
  await go('/v/1/editor', { chapter: 1, segment: 4 }) // another target still scrolls
  expect(scrolled).toEqual(['seg-4'])
})

describe('what is typed is never dropped without a word', () => {
  const box = (id: number) => document.querySelector<HTMLTextAreaElement>(`#seg-${id} textarea`)!
  const type = (el: Element, value: string) => fireEvent.change(el, { target: { value } })
  const para = (id: number) => document.querySelector(`#para-${id} > p`)!
  /** A finished volume with one finding, its quick fix open. */
  const openQuickFix = async () => {
    const issue = { id: 9, segment_id: 2, code: 'length', severity: 'error', message: 'ngắn', resolved: false }
    db.issues = () => ({
      total: 1, kinds: [{ code: 'length', severity: 'error', issues: 1, lines: 1 }], resolvable: 1, segment_ids: [2],
      items: [{ issue, line: db.segments[1], before: null, after: null }],
    })
    await open('/v/1')
    fireEvent.click((await screen.findAllByRole('button', { name: i18n.t('flow.fix') }))[0]!)
    return () => screen.getAllByRole('textbox', { name: i18n.t('flow.saveEdit') })[0]!
  }
  /** The sidecar answers PUTs to `path` only once the returned function is called. */
  const hold = (path: string) => {
    const answerNow = globalThis.fetch
    let release = () => {}
    const gate = new Promise<void>((r) => (release = r))
    vi.stubGlobal('fetch', async (req: Request) => {
      if (req.method === 'PUT' && req.url.endsWith(path)) await gate
      return answerNow(req)
    })
    return async () => {
      release()
      await settle()
    }
  }

  it('keeps the words typed while a line is being saved', async () => {
    vi.stubGlobal('IntersectionObserver', undefined) // nothing is laid out here: every line counts as near
    await open('/v/1/editor', { chapter: 1 })
    fireEvent.click(await screen.findByText(i18n.t('reader.side')))
    const release = hold('/segments/2')
    type(box(2), 'Sửa lần một.')
    fireEvent.click(screen.getByRole('button', { name: i18n.t('editor.save') }))
    await settle()
    type(box(2), 'Sửa lần một. Thêm nữa.')
    await release()
    expect(db.segments[1].translation.text).toBe('Sửa lần một.')
    expect(box(2)).toHaveValue('Sửa lần một. Thêm nữa.')
    // Still an unsaved edit, of the text just saved: nobody else rewrote the line.
    expect(screen.getByRole('button', { name: i18n.t('editor.save') })).toBeVisible()
    expect(screen.queryByText(i18n.t('editor.changedMeanwhile'))).toBeNull()
  })

  it('sends one save for a key pressed twice at once', async () => {
    await open('/v/1/editor', { chapter: 1 })
    fireEvent.click(para(1))
    const release = hold('/segments/1')
    type(box(1), 'Một.')
    act(() => {
      for (let i = 0; i < 2; i++) {
        box(1).dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', ctrlKey: true, bubbles: true }))
      }
    })
    await release()
    expect(writes.filter((w) => w.path === '/segments/1')).toHaveLength(1)
  })

  it('sends no second save of a line while the first is on its way', async () => {
    await open('/v/1/editor', { chapter: 1 })
    fireEvent.click(para(1))
    const release = hold('/segments/1')
    type(box(1), 'Lần một. ')
    fireEvent.keyDown(box(1), { key: 'Enter', ctrlKey: true })
    await settle()
    fireEvent.click(para(2)) // closed and opened again meanwhile
    fireEvent.click(para(1))
    type(box(1), 'Lần hai.')
    fireEvent.keyDown(box(1), { key: 'Enter', ctrlKey: true })
    await release()
    expect(db.segments[0].translation.text).toBe('Lần một.')
    expect(box(1)).toHaveValue('Lần hai.') // kept, and not saved
    fireEvent.keyDown(box(1), { key: 'Enter', ctrlKey: true })
    await settle()
    expect(db.segments[0].translation.text).toBe('Lần hai.')
  })

  it('refuses to write over what another window saved, until the reader has seen it', async () => {
    vi.stubGlobal('IntersectionObserver', undefined)
    await open('/v/1/editor', { chapter: 1 })
    fireEvent.click(await screen.findByText(i18n.t('reader.side')))
    type(box(2), 'Của tôi.')
    db.segments[1] = { ...db.segments[1], translation: { ...db.segments[1].translation, text: 'Ở cửa sổ kia.' } }
    fireEvent.click(screen.getByRole('button', { name: i18n.t('editor.save') }))
    await settle()
    expect(db.segments[1].translation.text).toBe('Ở cửa sổ kia.')
    expect(box(2)).toHaveValue('Của tôi.')
    expect(await screen.findByText(i18n.t('editor.changedMeanwhile'))).toBeVisible()
    fireEvent.click(screen.getByRole('button', { name: i18n.t('editor.save') }))
    await settle()
    expect(db.segments[1].translation.text).toBe('Của tôi.')
  })

  it('in the reading view, moves on after a save only if nothing more was typed', async () => {
    await open('/v/1/editor', { chapter: 1 })
    fireEvent.click(para(1))
    const release = hold('/segments/1')
    type(box(1), 'Sửa.')
    fireEvent.keyDown(box(1), { key: 'Enter', ctrlKey: true })
    await settle()
    type(box(1), 'Sửa. Thêm.')
    await release()
    expect(box(1)).toHaveValue('Sửa. Thêm.')
    fireEvent.keyDown(box(1), { key: 'Enter', ctrlKey: true })
    await settle()
    expect(db.segments[0].translation.text).toBe('Sửa. Thêm.')
    expect(box(1)).toBeNull()
    expect(box(2)).toBeVisible()
  })

  it('keeps a refused quick fix in reach, and replaces the other text once told', async () => {
    const quick = await openQuickFix()
    type(quick(), 'Của tôi.')
    db.segments[1] = { ...db.segments[1], translation: { ...db.segments[1].translation, text: 'Ở cửa sổ kia.' } }
    db.issues = () => ({ total: 0, kinds: [], resolvable: 0, segment_ids: [], items: [] }) // the other window's text has nothing wrong
    const press = async () => {
      fireEvent.click(screen.getAllByRole('button', { name: i18n.t('flow.saveEdit') })[0]!)
      await settle()
    }
    await press()
    expect(db.segments[1].translation.text).toBe('Ở cửa sổ kia.')
    expect(quick()).toHaveValue('Của tôi.')
    expect(screen.getByRole('alert')).toHaveTextContent(i18n.t('errors.line_changed'))
    await press()
    expect(db.segments[1].translation.text).toBe('Của tôi.')
  })

  it('takes no words while a quick fix is being saved: its row may go away then', async () => {
    const quick = await openQuickFix()
    const release = hold('/segments/2')
    type(quick(), 'Sửa lần một.')
    fireEvent.click(screen.getAllByRole('button', { name: i18n.t('flow.saveEdit') })[0]!)
    await settle()
    expect(quick()).toHaveAttribute('readonly')
    await release()
    expect(db.segments[1].translation.text).toBe('Sửa lần một.')
    expect(quick()).not.toHaveAttribute('readonly')
    expect(quick()).toHaveValue('Sửa lần một.')
  })

  it('keeps what another finding of the same line has been given meanwhile', async () => {
    const quick = await openQuickFix()
    const release = hold('/segments/2')
    type(quick(), 'Sửa lần một.')
    fireEvent.click(screen.getAllByRole('button', { name: i18n.t('flow.saveEdit') })[0]!)
    await settle()
    fireEvent.click(screen.getAllByRole('button', { name: i18n.t('flow.fix') })[1]!)
    type(screen.getAllByRole('textbox', { name: i18n.t('flow.saveEdit') })[1]!, 'Sửa lần hai.')
    await release()
    expect(quick()).toHaveValue('Sửa lần hai.')
  })

  it('keeps a quick fix while a job takes the findings off the page', async () => {
    const quick = await openQuickFix()
    type(quick(), 'Sửa dở.')
    const job = jobRow({ kind: 'qa', status: 'running', outcome: null })
    await jobEvent(job)
    expect(screen.queryByRole('textbox', { name: i18n.t('flow.saveEdit') })).toBeNull()
    await jobEvent({ ...job, status: 'done' })
    await screen.findByText(i18n.t('flow.done'))
    await settle()
    expect(quick()).toHaveValue('Sửa dở.')
    fireEvent.change(quick(), { target: { value: 'Dòng 2.' } }) // taken back: leaving asks nothing
    await go('/settings')
    expect(router.state.location.pathname).toBe('/settings')
  })

  it('asks before leaving a quick fix that is not saved', async () => {
    const quick = await openQuickFix()
    type(quick(), 'Sửa dở.')
    void router.navigate({ to: '/settings' })
    await settle()
    expect(screen.getByRole('dialog')).toHaveTextContent(i18n.t('editor.leaveUnsaved', { count: 1 }))
    expect(router.state.location.pathname).toBe('/v/1')
    fireEvent.click(screen.getByRole('button', { name: i18n.t('common.confirm') }))
    await settle()
    expect(router.state.location.pathname).toBe('/settings')
  })

  it('keeps a paid preview across paragraphs without saving or locking the line', async () => {
    await open('/v/1/editor', { chapter: 1 })
    fireEvent.click(para(1))
    fireEvent.click(screen.getByText(i18n.t('editor.redoLine')))
    type(screen.getByLabelText(i18n.t('editor.redoHint')), 'Use a softer voice')
    fireEvent.click(screen.getByText(i18n.t('editor.redoPreview')))
    fireEvent.click(await screen.findByRole('button', { name: i18n.t('common.confirm') }))
    await settle()
    expect(writes).toMatchObject([{ path: '/volumes/1/jobs', body: {
      kind: 'segments', segment_ids: [1], preview: true, note: 'Use a softer voice',
    } }])
    fireEvent.click(para(2))
    await jobEvent(jobRow({ id: 1, outcome_data: { preview: 'Dòng thử.' } }))
    fireEvent.click(para(1))
    fireEvent.click(screen.getByText(i18n.t('editor.redoLine')))
    fireEvent.click(await screen.findByRole('button', { name: i18n.t('editor.redoUse') }))
    expect(box(1)).toHaveValue('Dòng thử.')
    expect(db.segments[0].translation).toMatchObject({ text: 'Dòng 1.', human_locked: false })
    type(box(1), 'Dòng 1.')
  })

  it("keeps a half-typed translator's note when another paragraph opens", async () => {
    db.notes = true
    await open('/v/1/editor', { chapter: 1 })
    fireEvent.click(para(1))
    fireEvent.click(screen.getByRole('button', { name: i18n.t('editor.noteAdd') }))
    type(screen.getByRole('textbox', { name: i18n.t('editor.note') }), 'Chú thích dở')
    fireEvent.click(para(2))
    expect(within(document.querySelector('#para-1')!).getByText(i18n.t('reader.unsaved'))).toBeVisible()
    fireEvent.click(para(1))
    expect(screen.getByRole('textbox', { name: i18n.t('editor.note') })).toHaveValue('Chú thích dở')
    // Leaving the editor asks for a note as it does for a line.
    fireEvent.click(screen.getByRole('link', { name: 'Fixture Book' }))
    await settle()
    expect(screen.getByRole('dialog')).toHaveTextContent(i18n.t('editor.leaveUnsaved', { count: 1 }))
    fireEvent.click(screen.getByRole('button', { name: i18n.t('common.confirm') }))
    await settle()
  })

  it('asks before the window closes over an edit that is not saved', async () => {
    // The shell's half (closing.rs): it asks only while told so, once each time.
    let unsaved = false
    let closed = 0
    mockIPC((cmd, args) => {
      if (cmd === 'set_unsaved') unsaved = (args as { unsaved: boolean }).unsaved
      if (cmd === 'close_window') closed += 1
    }, { shouldMockEvents: true })
    vi.stubGlobal('isTauri', true)
    const pressX = async () => {
      const ask = unsaved
      unsaved = false
      if (ask) await act(() => emit('close-asked'))
      await settle()
      return ask
    }
    try {
      await open('/v/1/editor', { chapter: 1 })
      expect(await pressX()).toBe(false) // nothing to lose
      fireEvent.click(para(1))
      type(box(1), 'Sửa dở.')
      await settle()
      await pressX()
      expect(screen.getByRole('dialog')).toHaveTextContent(i18n.t('editor.leaveUnsaved', { count: 1 }))
      fireEvent.click(screen.getByRole('button', { name: i18n.t('common.cancel') }))
      await settle()
      expect(closed).toBe(0)
      expect(box(1)).toHaveValue('Sửa dở.')
      await pressX()
      expect(await pressX()).toBe(true) // pressed again over the open question
      expect(closed).toBe(0)
      fireEvent.click(screen.getByRole('button', { name: i18n.t('common.confirm') }))
      await settle()
      expect(closed).toBe(1)
      type(box(1), 'Dòng 1.') // taken back
      await settle()
      expect(await pressX()).toBe(false)
    } finally {
      cleanup()
      await settle()
      vi.unstubAllGlobals()
      clearMocks()
    }
  })

  it('does not ask about a note box opened and left as it was', async () => {
    db.notes = true
    await open('/v/1/editor', { chapter: 1 })
    fireEvent.click(para(1))
    fireEvent.click(screen.getByRole('button', { name: i18n.t('editor.noteAdd') }))
    fireEvent.click(screen.getByRole('link', { name: 'Fixture Book' }))
    await settle()
    expect(router.state.location.pathname).toBe('/v/1')
  })
})

it('a save in the editor does not load every line of the book again', async () => {
  await open('/v/1/editor', { segment: 2 }) // a link that names no chapter: the book is searched once
  const whole = () => fetched.filter((path) => path === '/volumes/1/segments').length
  expect(whole()).toBe(1)
  const box = () => document.querySelector<HTMLTextAreaElement>('#seg-2 textarea')!
  fireEvent.change(box(), { target: { value: 'Sửa.' } })
  fireEvent.click(screen.getByRole('button', { name: i18n.t('editor.save') }))
  await settle()
  expect(db.segments[1].translation.text).toBe('Sửa.')
  expect(whole()).toBe(1)
})

it('a preview that comes after the search was changed is not offered for writing', async () => {
  let release = () => {}
  const gate = new Promise<void>((r) => (release = r))
  const other = globalThis.fetch
  vi.stubGlobal('fetch', async (req: Request) => {
    if (!req.url.endsWith('/replace/preview')) return other(req)
    await gate
    const match = { segment_id: 1, chapter: 'One', ordinal: 1, before: 'Rin', after: 'Lin', error: null, human_locked: false }
    return new Response(JSON.stringify({ matches: [match], truncated: false }), { headers: { 'content-type': 'application/json' } })
  })
  await open('/v/1/tools')
  const find = await screen.findByRole('textbox', { name: i18n.t('tools.find') })
  fireEvent.change(find, { target: { value: 'Rin' } })
  fireEvent.submit(find.closest('form')!)
  await settle()
  fireEvent.change(find, { target: { value: 'Rina' } })
  release()
  await settle()
  expect(screen.queryByText('Lin')).toBeNull()
  expect(screen.queryByRole('button', { name: i18n.t('tools.apply', { count: 1 }) })).toBeNull()
})

it('writes a replacement only over the text its preview showed', async () => {
  const sent: unknown[] = []
  const other = globalThis.fetch
  vi.stubGlobal('fetch', async (req: Request) => {
    const match = { segment_id: 1, volume_id: 1, ordinal: 1, before: 'Rin đây.', after: 'Lin đây.', error: null }
    let out: unknown = { matches: [match], truncated: false }
    if (req.url.endsWith('/replace/apply')) {
      sent.push(await req.json())
      out = { applied: 1, skipped: 0, preview: { matches: [], truncated: false } }
    } else if (!req.url.endsWith('/replace/preview')) return other(req)
    return new Response(JSON.stringify(out), { headers: { 'content-type': 'application/json' } })
  })
  await open('/v/1/tools')
  const find = await screen.findByRole('textbox', { name: i18n.t('tools.find') })
  fireEvent.change(find, { target: { value: 'Rin' } })
  fireEvent.submit(find.closest('form')!)
  await settle()
  fireEvent.click(screen.getByRole('button', { name: i18n.t('tools.apply', { count: 1 }) }))
  await settle()
  fireEvent.click(screen.getByRole('button', { name: i18n.t('common.confirm') }))
  await settle()
  expect(sent).toMatchObject([{ segment_ids: [1], before: { 1: 'Rin đây.' } }])
})

it('what was typed for one volume is not there in the next one', async () => {
  const same = globalThis.fetch
  vi.stubGlobal('fetch', (req: Request) => same(new Request(req.url.replace('/volumes/2', '/volumes/1'), req)))
  await open('/v/1/tools')
  const find = () => screen.findByRole('textbox', { name: i18n.t('tools.find') })
  fireEvent.change(await find(), { target: { value: 'Rin' } })
  await go('/v/2/tools')
  expect(await find()).toHaveValue('')
})

it('the reader shows an ampersand as one, not as its code', async () => {
  db.segments[0].translation.text = '<t1>Hỏi &amp; đáp</t1> &lt;3'
  await open('/v/1/editor', { chapter: 1 })
  expect(document.querySelector('#para-1 > p')).toHaveTextContent('Hỏi & đáp <3')
})

describe('an empty shelf', () => {
  const key = { stage: 'translate', model: 'deepseek:x', connection: 'deepseek', label: 'DeepSeek', status: 'missing_key' }
  beforeEach(() => {
    db.empty = true
    db.translated = 0
  })

  it.each(['en', 'vi'])('opens the sample with nothing connected, and starts nothing (%s)', async (lang) => {
    await i18n.changeLanguage(lang)
    db.missing = [key]
    await open('/')
    expect(screen.getByRole('heading', { name: i18n.t('library.ways.title') })).toBeVisible()
    for (const way of ['api', 'local', 'plan']) expect(screen.getByText(i18n.t(`library.ways.${way}`))).toBeVisible()
    // What it takes is said once, not as a warning above the shelf as well.
    expect(screen.queryByText(i18n.t('connect.body'))).toBeNull()
    const sample = screen.getByRole('button', { name: i18n.t('library.sample') })
    expect(sample).toHaveAccessibleDescription(i18n.t('library.sampleHint'))
    fireEvent.click(sample)
    await settle()
    expect(router.state.location.pathname).toBe('/v/1')
    expect(writes).toEqual([{ method: 'POST', path: '/imports/sample', body: null }])
  })

  it('does not explain a choice that was made', async () => {
    await open('/')
    expect(screen.getByRole('button', { name: 'Look at a sample' })).toBeVisible()
    expect(screen.queryByText('When you want to translate')).toBeNull()
  })

  it('says that a chosen program is not running instead of offering the choice again', async () => {
    db.missing = [{ ...key, model: 'ollama:x', connection: 'ollama', label: 'Ollama', status: 'not_running' }]
    await open('/')
    expect(screen.getByText('Ollama is not running')).toBeVisible()
    expect(screen.queryByText('When you want to translate')).toBeNull()
  })
})

describe('a file dropped on the window', () => {
  const fire = (type: string, types: string[], target: Element = document.body) => {
    const e = new Event(type, { bubbles: true, cancelable: true })
    Object.assign(e, { dataTransfer: { types, files: [] } })
    act(() => void target.dispatchEvent(e))
    return e.defaultPrevented
  }

  it.each(['/', '/v/1', '/v/1/bible', '/v/1/editor', '/settings'])('never opens in place of the app (%s)', async (path) => {
    await open(path)
    expect(fire('dragover', ['Files'])).toBe(true)
    expect(fire('drop', ['Files'])).toBe(true)
  })

  it('leaves dragged text and file inputs alone', async () => {
    await open('/settings')
    expect(fire('drop', ['text/plain'])).toBe(false)
    const input = document.createElement('input')
    input.type = 'file'
    document.body.append(input)
    expect(fire('dragover', ['Files'], input)).toBe(false)
    expect(fire('drop', ['Files'], input)).toBe(false)
    input.remove()
  })
})
