// @vitest-environment happy-dom
import '@testing-library/jest-dom/vitest'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import type { ReactNode } from 'react'
import { I18nextProvider } from 'react-i18next'
import { afterEach, describe, expect, it, vi } from 'vitest'
import i18n from '../i18n'
import { ConfirmContext } from '../lib/ui/confirm'
import type { AuditReport, ChapterAuditScore, ReadFinding, ReadResult } from '../lib/ui/features'
import { ReviewReportCard } from './ReviewReportCard'

const api = vi.hoisted(() => ({
  report: null as unknown,
  undoable: null as unknown,
  depth: 'sample',
  start: vi.fn(),
  apply: vi.fn(),
  applyAll: vi.fn(),
  undo: vi.fn(),
  dismiss: vi.fn(),
  confirm: vi.fn(),
}))

vi.mock('../lib/ui/features', () => ({
  applySuggestion: api.apply,
  applyAllSuggestions: api.applyAll,
  undoApplyAll: api.undo,
  dismissFinding: api.dismiss,
  getReviewReport: vi.fn(async () => ({ report: api.report, actions: [], undoable: api.undoable })),
  getReviewSettings: vi.fn(async () => ({ refine_mode: 'session', auto_review: false, review_depth: api.depth })),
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
        <ConfirmContext.Provider value={api.confirm}>
          <ReviewReportCard vid={1} busy={false} estimateUsd={estimateUsd} />
        </ConfirmContext.Provider>
      </I18nextProvider>
    </QueryClientProvider>,
  )
}

describe('ReviewReportCard', () => {
  afterEach(() => {
    cleanup()
    api.undoable = null
    api.confirm.mockReset()
  })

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
      else expect(ask).toBe(i18n.t('review.confirmAsk', { depth: i18n.t('review.askDepth.sample') }))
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

  const finding = (id: number, changes: Partial<ReadFinding> = {}): ReadFinding => ({
    segment_id: id,
    chapter_id: 1,
    chapter: 3,
    ordinal: id,
    kind: 'meaning',
    severity: 'major',
    quote: `wrong ${id}`,
    suggestion: `right ${id}`,
    reason: 'because',
    line_hash: '',
    current: '',
    source: '',
    ...changes,
  })
  const wholeRead = (changes: Partial<ReadResult>): ReadResult => ({
    lines_total: 20,
    lines_read: 20,
    dropped: 0,
    closed: 0,
    dismissed: 0,
    findings: [],
    started_at: '',
    stuck: false,
    ...changes,
  })

  it('lists the wrong lines of a volume that was read whole, and no score', async () => {
    await show({
      ...scores(null),
      verdict: 'needs_attention',
      read: wholeRead({
        lines_total: 200,
        lines_read: 150,
        closed: 1,
        findings: [finding(7), finding(9, { severity: 'minor', kind: 'style' })],
      }),
    })
    expect(await screen.findByText('Major errors: 1 · minor: 1')).toBeInTheDocument()
    expect(screen.getByText(/Read 150 of 200 lines \(75%\)/)).toHaveTextContent(/run the review again.*1 listed error is gone/)
    expect(screen.getByText('Chapter 3, line 7')).toBeInTheDocument()
    expect(screen.getByText(/right 7/)).toBeInTheDocument()
    expect(screen.getByText('Minor errors (1)')).toBeInTheDocument()
    expect(document.body).not.toHaveTextContent('/100')
    expect(document.body).not.toHaveTextContent('Not scored')
  })

  it('applies a suggested line only when asked, and says which one', async () => {
    api.apply.mockResolvedValueOnce({})
    const [first, second] = [finding(7, { current: 'now <t1>7</t1>' }), finding(8, { suggestion: '' })]
    await show({ ...scores(null), read: wholeRead({ findings: [first, second] }) })
    const button = await screen.findByRole('button', { name: 'Apply the suggested line for chapter 3, line 7' })
    expect(document.body).toHaveTextContent('Now: now 7')
    expect(screen.getAllByRole('button', { name: /Apply the suggested/ })).toHaveLength(1) // 8 has none
    expect(api.apply).not.toHaveBeenCalled()
    api.report = { ...(api.report as object), read: wholeRead({ findings: [second], closed: 1 }) }
    fireEvent.click(button)
    await vi.waitFor(() => expect(screen.getByRole('status')).toHaveTextContent('Suggested line applied. Chapter 3, line 7'))
    expect(api.apply).toHaveBeenCalledWith(1, first)
    await vi.waitFor(() => expect(screen.queryByRole('button', { name: /Apply the suggested/ })).not.toBeInTheDocument())
  })

  it('keeps the finding and says why when its line cannot be applied', async () => {
    api.apply.mockRejectedValueOnce(new Error('the line changed'))
    await show({ ...scores(null), read: wholeRead({ findings: [finding(7)] }) })
    fireEvent.click(await screen.findByRole('button', { name: /Apply the suggested/ }))
    expect(await screen.findByText(/the line changed/)).toBeInTheDocument()
    expect(screen.getByRole('status')).toBeEmptyDOMElement()
    expect(screen.getByText(/right 7/)).toBeInTheDocument()
  })

  const style = (id: number) => finding(id, { severity: 'minor', kind: 'style' })

  it('applies all of the chosen kind, only once confirmed, and says what was left', async () => {
    api.confirm.mockResolvedValueOnce(false).mockResolvedValueOnce(true)
    api.applyAll.mockResolvedValue({ applied: 1, left_to_choose: 2, refused: 0 })
    await show({ ...scores(null), ran_at: 'then', read: wholeRead({ findings: [finding(7), style(8), style(9)] }) })
    fireEvent.click(await screen.findByRole('button', { name: 'Wording (2)' }))
    expect(screen.queryByText('Chapter 3, line 7')).not.toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Apply all (lines: 2)' }))
    await vi.waitFor(() => expect(api.confirm).toHaveBeenCalledTimes(1))
    expect(api.applyAll).not.toHaveBeenCalled()
    fireEvent.click(screen.getByRole('button', { name: 'Apply all (lines: 2)' }))
    await vi.waitFor(() =>
      expect(screen.getByRole('status')).toHaveTextContent(
        'Lines applied: 1. Left for you, errors not agreeing on one suggestion: 2.',
      ),
    )
    expect(api.applyAll).toHaveBeenCalledWith(1, ['style'], 'then')
  })

  it('offers to undo the last apply all, even with nothing left in the list', async () => {
    api.undoable = { batch_id: 'b1', lines: 4 }
    api.undo.mockResolvedValueOnce({ restored: 3, kept: 1 })
    await show({ ...scores(90) }) // a later review read a sample: no list, the undo stays
    fireEvent.click(await screen.findByRole('button', { name: 'Undo the last apply all (lines: 4)' }))
    await vi.waitFor(() =>
      expect(screen.getByRole('status')).toHaveTextContent('Lines given back: 3. Kept, you edited them since: 1.'),
    )
    expect(api.undo).toHaveBeenCalledWith(1, 'b1')
  })

  it('counts the lines apply all would write, not the findings', async () => {
    const onLine = (id: number, changes: Partial<ReadFinding>) => finding(id, { segment_id: 1, ...changes })
    const twins = [finding(2, { suggestion: 'same' }), finding(2, { suggestion: 'same', kind: 'term' })]
    const clash = [onLine(1, {}), onLine(1, { kind: 'style', suggestion: 'other' })]
    await show({ ...scores(null), read: wholeRead({ findings: [...clash, ...twins] }) })
    expect(await screen.findByRole('button', { name: 'Apply all (lines: 1)' })).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Wording (1)' }))
    expect(screen.queryByRole('button', { name: /^Apply all/ })).not.toBeInTheDocument()
  })

  it('dismisses a false alarm and puts it back when asked', async () => {
    api.dismiss.mockResolvedValue(undefined)
    const wrong = finding(7, { source: 'The original.', suggestion: '' })
    await show({ ...scores(null), read: wholeRead({ findings: [wrong] }) })
    expect(await screen.findByText(/The original\./)).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Dismiss the error at chapter 3, line 7' }))
    fireEvent.click(await screen.findByRole('button', { name: 'Put back' }))
    await vi.waitFor(() => expect(screen.getByRole('status')).toHaveTextContent('back in the list'))
    expect(api.dismiss.mock.calls).toEqual([
      [1, wrong],
      [1, wrong, false],
    ])
  })

  it('says so when a whole read found nothing', async () => {
    await show({ ...scores(null), read: wholeRead({}) })
    expect(await screen.findByText('No wrong line found.')).toBeInTheDocument()
    expect(screen.queryByText(/run the review again/)).not.toBeInTheDocument()
  })

  it('says before the review whether it reads a sample or everything', async () => {
    api.depth = 'whole'
    await show({ ...scores(90) })
    const button = await screen.findByRole('button', { name: i18n.t('review.rerun') })
    await vi.waitFor(() => {
      fireEvent.click(button)
      expect((api.start.mock.lastCall?.[0] as { ask: string } | undefined)?.ask).toContain('lists every wrong line')
    })
    api.depth = 'sample'
  })
})
