// @vitest-environment happy-dom
import '@testing-library/jest-dom/vitest'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { act, cleanup, fireEvent, render, screen, within } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import i18n from '../i18n'
import { importQueue, type ImportAs, type Incoming } from '../lib/library/importQueue'
import { ImportsContext } from '../lib/library/imports'
import { ImportCard, ImportSheet } from './ImportSheet'

vi.mock('../api/client', async (real) => ({
  ...(await real<typeof import('../api/client')>()),
  api: async () => ({ GET: async () => ({ data: [], response: new Response() }) }),
}))

const settle = () => act(async () => void (await new Promise((ok) => setTimeout(ok, 5))))
let commits: ImportAs[] = []

async function table(names: string[]) {
  commits = []
  const queue = importQueue({
    read: async (file): Promise<Incoming> => ({
      id: file.name, name: file.name, kind: 'txt', title: file.name, series: 'Guessed', known_series: false,
      volume: Number.parseInt(file.name, 10), same_book: null, has_cover: false, language_warning: false,
    }),
    commit: async (_, body) => commits.push(body),
    drop: async () => undefined, books: () => [], onImported: () => undefined, onDoubt: () => undefined,
  })
  const onClose = vi.fn()
  queue.add(names.map((n) => new File(['x'], n)))
  render(
    <QueryClientProvider client={new QueryClient()}>
      <ImportsContext.Provider value={{ queue, take: vi.fn(), pickFiles: vi.fn(), pickFolder: null, show: vi.fn() }}>
        <ImportSheet note={null} onClose={onClose} />
        <ImportCard folded={false} />
      </ImportsContext.Provider>
    </QueryClientProvider>,
  )
  await settle()
  return { queue, onClose }
}

beforeEach(() => void i18n.changeLanguage('en'))
afterEach(cleanup)

it('takes a series typed for all books without picking it from the list', async () => {
  const { onClose } = await table(['1.txt', '2.txt'])
  const all = screen.getByRole('combobox', { name: 'One series for all selected books' })
  fireEvent.focus(all)
  fireEvent.change(all, { target: { value: 'Typed' } })
  fireEvent.blur(all)
  fireEvent.click(screen.getByRole('button', { name: 'Import 2 books' }))
  await settle()
  expect(commits.map((c) => [c.series, c.volume])).toEqual([['Typed', 1], ['Typed', 2]])
  expect(onClose).toHaveBeenCalled()
})

it('Enter in a field imports nothing', async () => {
  await table(['1.txt'])
  const number = within(screen.getByRole('listitem', { name: '1.txt' })).getByLabelText('Volume number')
  expect(fireEvent.keyDown(number, { key: 'Enter' })).toBe(false) // the form is not submitted
})

it('the card says what waits', async () => {
  await table(['1.txt', '2.txt'])
  expect(screen.getByRole('button', { name: 'Add book: 2 books to check', hidden: true })).toBeInTheDocument()
})
