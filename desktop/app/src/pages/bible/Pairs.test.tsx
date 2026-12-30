// @vitest-environment happy-dom
// A pair the translation words its own way: one click takes its words, one keeps the notebook's.
import '@testing-library/jest-dom/vitest'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import type { Schemas } from '../../api/client'
import i18n from '../../i18n'
import type { Editing } from './editing'
import { PairRow } from './Pairs'
import type { Notebook } from './useNotebook'

const row = (more: Partial<Schemas['AddressRow']> = {}): Schemas['AddressRow'] => ({
  key: 'mei>kai@0.0.0', src: 'mei', dst: 'kai', src_name: 'Mei', dst_name: 'Kai', self_term: 'tao', other_term: 'mày',
  call_name: '', volume: null, chapter: null, relation: null, relation_label: '', terms_from: 'llm', source: '', status: 'confirmed',
  lines: 9, needs_review: true, doubt: '', suggestion: { self_term: 'tôi', other_term: 'cậu', lines: 22, total: 23 }, ...more,
})
const settleWords = vi.fn(async (_key: string, _pair: { self_term: string; other_term: string }) => undefined)

beforeEach(async () => {
  await i18n.changeLanguage('en')
  settleWords.mockClear()
})
afterEach(cleanup)

const show = (r: Schemas['AddressRow']) =>
  render(
    <QueryClientProvider client={new QueryClient()}>
      <PairRow row={r} book={{ settleWords } as unknown as Notebook} editing={{ go: vi.fn() } as unknown as Editing} />
    </QueryClientProvider>,
  )

it.each([
  ['Use tôi / cậu', { suggestion: row().suggestion }, 'tôi', 'cậu'],
  ['Keep tao / mày', { suggestion: row().suggestion }, 'tao', 'mày'],
  ['Mei → Kai: that’s right', { suggestion: null, doubt: 'honorific' }, 'tao', 'mày'],
])('"%s" settles the pair', async (button, more, self_term, other_term) => {
  show(row(more))
  fireEvent.click(screen.getByRole('button', { name: button }))
  await waitFor(() => expect(settleWords).toHaveBeenCalledOnce())
  expect(settleWords.mock.calls[0]).toMatchObject(['mei>kai@0.0.0', { self_term, other_term }])
})

it('offers only to edit a settled pair, and says who is spoken to and from which volume', () => {
  show(row({ suggestion: null, needs_review: false, volume: 2, chapter: 1, dst: '*group', dst_name: '*group' }))
  expect(screen.getAllByRole('button').map((b) => b.getAttribute('aria-label'))).toEqual(['Edit Mei → everyone (from volume 2, chapter 1)'])
  expect(screen.getByText(/from volume 2, chapter 1/)).toBeInTheDocument()
})
