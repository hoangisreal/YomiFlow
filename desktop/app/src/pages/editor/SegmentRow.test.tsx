// @vitest-environment happy-dom
// Side by side, only the lines near the view have their boxes; the others show their text.
import '@testing-library/jest-dom/vitest'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { act, cleanup, fireEvent, render } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import '../../i18n'
import { type SegmentView, useDrafts } from './drafts'
import { SegmentRow } from './SegmentRow'

const HEIGHT = 232
const LINES = [1, 2, 3, 4].map(
  (id) =>
    ({
      segment: { id, ordinal: id, plain_text: `Line ${id}.`, source_text: `Line ${id}.` },
      translation: { text: `Dòng ${id}.`, origin: 'llm', model: 'm', human_locked: false },
      issues: [],
      translator_note: null,
    }) as unknown as SegmentView,
)

function Lines({ lines = LINES, focused }: { lines?: SegmentView[]; focused?: number }) {
  const [drafts, setDraft] = useDrafts()
  const [notes, setNoteDraft] = useDrafts()
  return lines.map((view) => {
    const id = view.segment.id
    return (
      <SegmentRow
        key={id} view={view} vid={1} focused={focused === id} notesOn={false} lazy
        edit={drafts.get(id) ?? null} setDraft={setDraft} noteEdit={notes.get(id) ?? null} setNoteDraft={setNoteDraft}
      />
    )
  })
}

// happy-dom lays nothing out, so the test says which lines are near the view.
let near: (id: number) => boolean
const report = new Map<Element, () => void>()
const scroll = (next: typeof near) =>
  act(() => {
    near = next
    report.forEach((tell) => tell())
  })

function open(first: typeof near, focused?: number) {
  near = first
  const client = new QueryClient()
  const page = (lines?: SegmentView[]) => (
    <QueryClientProvider client={client}>
      <main>
        <ul>
          <Lines lines={lines} focused={focused} />
        </ul>
      </main>
    </QueryClientProvider>
  )
  const { rerender } = render(page())
  return (lines: SegmentView[]) => rerender(page(lines))
}

const row = (id: number) => document.getElementById(`seg-${id}`)!
const box = (id: number) => row(id).querySelector('textarea')

beforeEach(() => {
  vi.stubGlobal(
    'IntersectionObserver',
    class {
      tell: (entries: object[]) => void
      constructor(tell: (entries: object[]) => void) {
        this.tell = tell
      }
      observe(el: Element) {
        const id = Number(el.id.slice('seg-'.length))
        report.set(el, () => this.tell([{ target: el, isIntersecting: near(id), boundingClientRect: { height: HEIGHT } }]))
        report.get(el)!()
      }
      unobserve(el: Element) {
        report.delete(el)
      }
    },
  )
})
afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
})

it('follows the scrolling, and a line that left keeps its height', () => {
  open((id) => id <= 2)
  expect(box(2)).toBeVisible()
  expect(box(3)).toBeNull()
  expect(row(3)).toHaveTextContent('Line 3.')
  expect(row(3)).toHaveTextContent('Dòng 3.')
  scroll((id) => id >= 3)
  expect(box(3)).toBeVisible()
  expect(box(2)).toBeNull()
  expect(row(2).querySelector('svg')).toHaveAttribute('height', String(HEIGHT - 32))
})

it('keeps a line somebody types in or has used', () => {
  open(() => true)
  fireEvent.change(box(1)!, { target: { value: 'Sửa dở.' } })
  act(() => box(2)!.focus())
  fireEvent.pointerDown(box(3)!) // its history may be open, a save may be running
  scroll(() => false)
  expect(box(1)).toHaveValue('Sửa dở.')
  expect(box(2)).toBeVisible()
  expect(box(3)).toBeVisible()
  expect(box(4)).toBeNull()
})

it('moves on with Ctrl+Enter to a line that has no box yet', () => {
  open((id) => id === 1)
  act(() => box(1)!.focus())
  fireEvent.keyDown(box(1)!, { key: 'Enter', ctrlKey: true })
  expect(box(2)).toHaveFocus()
})

it('opens the line a link names, however far it is', () => {
  open(() => false, 4)
  expect(box(4)).toHaveFocus()
  expect(box(3)).toBeNull()
})

it('shows what a job wrote into a line out of view', () => {
  const update = open(() => false)
  update(LINES.map((v) => (v.segment.id === 3 ? { ...v, translation: { ...v.translation!, text: 'Dòng dịch lại.' } } : v)))
  expect(row(3)).toHaveTextContent('Dòng dịch lại.')
})

it('shows what a job wrote into a line whose edit was taken back', () => {
  const update = open(() => true)
  fireEvent.change(box(3)!, { target: { value: 'Dòng 3. Thêm' } })
  fireEvent.change(box(3)!, { target: { value: 'Dòng 3.' } })
  update(LINES.map((v) => (v.segment.id === 3 ? { ...v, translation: { ...v.translation!, text: 'Dòng dịch lại.' } } : v)))
  expect(box(3)).toHaveValue('Dòng dịch lại.')
})
