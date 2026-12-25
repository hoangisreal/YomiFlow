// @vitest-environment happy-dom
import { act, cleanup, render } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'

const shell = vi.hoisted(() => ({ onShellDrag: vi.fn(), listDropped: vi.fn(), readDropped: vi.fn() }))
vi.mock('../../lib/desktop/drops', () => shell)

import type { ShellDrag } from '../../lib/desktop/drops'
import type { Found } from '../../lib/library/dropped'
import { useWindowDrop } from './useWindowDrop'

let drag: (d: ShellDrag) => void
const stop = vi.fn()
shell.onShellDrag.mockImplementation((handler: (d: ShellDrag) => void) => {
  drag = handler
  return stop
})

const onDrop = vi.fn<(found: Promise<Found>, shelf: number | null) => void>()
function Page() {
  const over = useWindowDrop(onDrop)
  return (
    <>
      <output>{over ? `over ${over.shelf}` : 'none'}</output>
      <section data-shelf="7">
        <p>book</p>
      </section>
    </>
  )
}

afterEach(() => {
  cleanup()
  vi.clearAllMocks()
})

it('takes files that only the shell sees, on the shelf under them', async () => {
  const { container, getByText, unmount } = render(<Page />)
  const shown = () => container.querySelector('output')?.textContent
  document.elementFromPoint = (x) => (x < 100 ? getByText('book') : document.body)

  act(() => drag({ type: 'over', x: 10, y: 10 }))
  expect(shown()).toBe('over 7')
  act(() => drag({ type: 'over', x: 200, y: 10 }))
  expect(shown()).toBe('over null')
  act(() => drag({ type: 'leave' }))
  expect(shown()).toBe('none')
  expect(onDrop).not.toHaveBeenCalled()

  shell.listDropped.mockResolvedValue({ files: [{ id: 4, path: 'v1.epub' }], cut: false })
  act(() => drag({ type: 'drop', x: 10, y: 10 }))
  expect(shown()).toBe('none')
  expect(onDrop).toHaveBeenCalledOnce()
  const [found, shelf] = onDrop.mock.calls[0]!
  expect(shelf).toBe(7)
  expect((await found).files.map((f) => f.name)).toEqual(['v1.epub'])
  unmount()
  expect(stop).toHaveBeenCalledOnce()
})
