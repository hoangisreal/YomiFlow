// @vitest-environment happy-dom
import '@testing-library/jest-dom/vitest'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import type { ReactNode } from 'react'
import { I18nextProvider } from 'react-i18next'
import { afterEach, describe, expect, it, vi } from 'vitest'
import i18n from '../i18n'
import type { AuditReport, ChapterAuditScore } from '../lib/ui/features'
import { ReviewReportCard } from './ReviewReportCard'

const api = vi.hoisted(() => ({ report: null as unknown, start: vi.fn() }))

vi.mock('../lib/ui/features', () => ({
  getReviewReport: vi.fn(async () => ({ report: api.report, actions: [] })),
}))
vi.mock('../lib/jobs/volume', () => ({
  useStartJob: () => ({ mutate: api.start, isPending: false, isError: false, error: null }),
}))
vi.mock('@tanstack/react-router', () => ({
  Link: ({ children }: { children: ReactNode }) => <a href="#x">{children}</a>,
}))

const scores = (n: number | null) => ({
  overall_score: n,
  terminology_score: n,
  consistency_score: n,
  style_score: n,
})
const chapter = (id: number, n: number | null): ChapterAuditScore => ({
  chapter_id: id,
  ordinal: id,
  title: `C${id}`,
  open_issues: 0,
  note: '',
  highlights: [],
  ...scores(n),
})

async function show(report: Partial<AuditReport>, estimateUsd?: number | null) {
  api.report = {
    volume_id: 1,
    model: 'm',
    ran_at: '',
    verdict: 'ready',
    auto_fixed: 0,
    auto_dismissed: 0,
    editor_edits: 0,
    escalated: 0,
    open_issues: 0,
    auto_cycle: false,
    redo_rounds: 0,
    redo_written: 0,
    ...report,
  }
  await i18n.changeLanguage('en')
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <I18nextProvider i18n={i18n}>
        <ReviewReportCard vid={1} busy={false} estimateUsd={estimateUsd} />
      </I18nextProvider>
    </QueryClientProvider>,
  )
}

describe('ReviewReportCard', () => {
  afterEach(cleanup)

  it('says how many chapters the model did not score and shows no score for them', async () => {
    await show({ ...scores(90), chapters_unscored: 1, chapters: [chapter(1, 90), chapter(2, null)] })
    expect(await screen.findByText('90/100')).toBeInTheDocument()
    expect(screen.getByText(/did not score: 1 of 2/)).toBeInTheDocument()
    expect(screen.getByText('Not scored')).toBeInTheDocument()
    expect(document.body).not.toHaveTextContent('null')
  })

  it('shows no number at all when nothing was scored', async () => {
    await show({
      ...scores(null),
      verdict: 'needs_attention',
      chapters_unscored: 1,
      chapters: [chapter(1, null)],
    })
    expect(await screen.findAllByText('Not scored')).toHaveLength(2)
    expect(document.body).not.toHaveTextContent('/100')
    expect(screen.queryByText('Style (40%)')).not.toBeInTheDocument()
  })

  it('still shows a report stored before chapters could go unscored', async () => {
    await show({ ...scores(92), chapters: [chapter(1, 92)] })
    expect(await screen.findByText('92/100')).toBeInTheDocument()
    expect(screen.queryByText(/did not score/)).not.toBeInTheDocument()
  })

  it('quotes a price before the review, and none for a subscription or a local model', async () => {
    for (const [usd, said] of [[0.018, '$0.018'], [0, null], [null, null]] as const) {
      await show({ ...scores(90) }, usd)
      fireEvent.click(await screen.findByRole('button', { name: i18n.t('review.rerun') }))
      const ask = (api.start.mock.lastCall?.[0] as { ask: string } | undefined)?.ask
      if (said) expect(ask).toContain(said)
      else expect(ask).toBe(i18n.t('review.confirmAsk'))
      cleanup()
    }
  })

  it('says how many lines the automatic cycle retranslated', async () => {
    await show({ ...scores(90), auto_cycle: true, redo_rounds: 1, redo_written: 12 })
    expect(await screen.findByText('The automatic cycle retranslated 12 lines')).toBeInTheDocument()
  })

  it('says nothing about retranslated lines when the run redid none', async () => {
    await show({ ...scores(90) })
    expect(await screen.findByText('90/100')).toBeInTheDocument()
    expect(screen.queryByText(/automatic cycle retranslated/)).not.toBeInTheDocument()
  })
})
