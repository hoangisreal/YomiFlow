// @vitest-environment happy-dom
// A pair the translation words its own way: one click takes its words, one keeps the notebook's.
import '@testing-library/jest-dom/vitest'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import type { Schemas } from '../../api/client'
import i18n from '../../i18n'
import { AddressLine } from './AddressLine'

vi.mock('../../lib/desktop/sidecar', () => ({ sidecar: async () => ({ base: 'http://127.0.0.1:1', token: 't' }) }))

const row = (more: Partial<Schemas['AddressRow']> = {}): Schemas['AddressRow'] => ({
  key: 'mei>kai@0.0.0', src: 'mei', dst: 'kai', src_name: 'Mei', dst_name: 'Kai', self_term: 'tao', other_term: 'mày',
  call_name: '', volume: null, chapter: null, relation: null, relation_label: '', terms_from: 'llm', source: '', status: 'confirmed',
  lines: 9, needs_review: true, doubt: '', suggestion: { self_term: 'tôi', other_term: 'cậu', lines: 22, total: 23 }, ...more,
})

let sent: { path: string; body: unknown }[] = []

let client: QueryClient

beforeEach(async () => {
  client = new QueryClient()
  await i18n.changeLanguage('en')
  sent = []
  vi.stubGlobal('fetch', async (req: Request) => {
    sent.push({ path: new URL(req.url).pathname, body: await req.json() })
    return new Response(JSON.stringify({ revision: 'r2', changed_characters: [], row: row({ suggestion: null }) }), {
      headers: { 'content-type': 'application/json' },
    })
  })
})
afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
})

const page = (r: Schemas['AddressRow']) => (
    <QueryClientProvider client={client}>
      <table>
        <tbody>
          <AddressLine row={r} revision="r1" vid={1} />
        </tbody>
      </table>
    </QueryClientProvider>
)
const show = (r: Schemas['AddressRow']) => render(page(r))

it.each([
  ['Use tôi / cậu', 'tôi', 'cậu'],
  ['Keep tao / mày', 'tao', 'mày'],
])('"%s" settles the pair', async (button, self_term, other_term) => {
  show(row())
  expect(screen.getByText('The translation uses tôi / cậu on purpose in 22 of 23 lines')).toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: button }))
  await waitFor(() => expect(sent).toHaveLength(1))
  expect(sent[0]).toEqual({
    path: '/api/v1/volumes/1/bible/address/words',
    body: { key: 'mei>kai@0.0.0', self_term, other_term, revision: 'r1' },
  })
})

it('offers nothing without a suggestion, and says from which volume a pair counts', () => {
  show(row({ suggestion: null, volume: 2, chapter: 1 }))
  expect(screen.queryByRole('button')).toBeNull()
  expect(screen.getByText('from volume 2, chapter 1')).toBeInTheDocument()
})

it('follows a relation changed elsewhere, but for the part being chosen here', async () => {
  const known = (relation: Schemas['Relation']) => row({ suggestion: null, relation })
  const { rerender } = show(known({ bond: 'friend', age: 'same', tone: 'warm' }))
  const part = (name: string) => screen.getByRole('combobox', { name: i18n.t(`bible.relationPart.${name}`) })
  rerender(page(known({ bond: 'rival', age: 'same', tone: 'cold' })))
  expect(part('bond')).toHaveValue('rival')
  expect(screen.queryByRole('button', { name: i18n.t('bible.setRelation') })).toBeNull() // nothing to save
  fireEvent.change(part('age'), { target: { value: 'older' } })
  rerender(page(known({ bond: 'lovers', age: 'same', tone: 'cold' })))
  fireEvent.click(screen.getByRole('button', { name: i18n.t('bible.setRelation') }))
  await waitFor(() => expect(sent).toHaveLength(1))
  expect(sent[0].body).toMatchObject({ relation: { bond: 'lovers', age: 'older', tone: 'cold' } })
  // Saved: from here on every part is the notebook's again.
  await waitFor(() => expect(screen.queryByRole('button', { name: i18n.t('bible.setRelation') })).toBeNull())
  rerender(page(known({ bond: 'rival', age: 'younger', tone: 'warm' })))
  expect([part('bond'), part('age'), part('tone')].map((el) => (el as HTMLSelectElement).value)).toEqual(['rival', 'younger', 'warm'])
  expect(screen.queryByRole('button', { name: i18n.t('bible.setRelation') })).toBeNull()
})
