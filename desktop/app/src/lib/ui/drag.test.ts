// @vitest-environment happy-dom
// The gestures themselves run in a real browser: e2e/library-arrange.spec.ts.
import { act, cleanup, renderHook } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import { usePointerDrag, type Drag } from './drag'

const COSTLY = /^(pointer|mouse|touch|wheel)/

const fire = (type: string, target: EventTarget, x: number) =>
  target.dispatchEvent(new PointerEvent(type, { bubbles: true, isPrimary: true, pointerId: 1, pointerType: 'mouse', button: 0, clientX: x }))

function shelf() {
  document.body.innerHTML = '<main><div id="page"><p data-drag>book</p></div></main>'
  return { page: document.getElementById('page')!, book: document.querySelector('p')! }
}

afterEach(() => {
  cleanup()
  vi.restoreAllMocks()
})

it('brings no pointer or wheel listener to the page while a book is dragged', () => {
  // Each one that comes or goes makes WebKitGTK compute the style of the whole page anew.
  const { page, book } = shelf()
  const drag: Drag = { move: vi.fn(), end: vi.fn() }
  const { unmount } = renderHook(() => usePointerDrag({ current: page }, () => drag))
  const added = vi.spyOn(EventTarget.prototype, 'addEventListener')
  const removed = vi.spyOn(EventTarget.prototype, 'removeEventListener')
  const shield = document.querySelector<HTMLElement>('.drag-shield')!
  expect(shield.hidden).toBe(true)

  fire('pointerdown', book, 0)
  fire('pointermove', window, 20)
  expect(shield.hidden).toBe(false)
  fire('pointerup', window, 30)
  expect(shield.hidden).toBe(true)
  expect(drag.end).toHaveBeenCalledWith(true)
  const costly = [...added.mock.calls, ...removed.mock.calls].map(([type]) => type).filter((type) => COSTLY.test(type))
  expect(costly).toEqual([])

  act(() => unmount())
  expect(document.querySelector('.drag-shield')).toBeNull()
})

it('cancels the drag when the shelf goes away', () => {
  const { page, book } = shelf()
  const drag: Drag = { move: vi.fn(), end: vi.fn() }
  const { unmount } = renderHook(() => usePointerDrag({ current: page }, () => drag))
  fire('pointerdown', book, 0)
  fire('pointermove', window, 20)
  act(() => unmount())
  expect(drag.end).toHaveBeenCalledWith(false)
})
