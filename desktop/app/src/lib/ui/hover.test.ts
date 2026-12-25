// @vitest-environment happy-dom
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { markHover } from './hover'

let page: HTMLElement
let books: HTMLElement[]
let stop: () => void

beforeEach(() => {
  vi.useFakeTimers()
  document.body.innerHTML = '<main><div><p data-book><b></b></p><p data-book><b></b></p><i></i></div></main>'
  page = document.querySelector('main')!
  books = [...document.querySelectorAll<HTMLElement>('[data-book]')]
  stop = markHover(document.querySelector('div')!, page, '[data-book]')
})
afterEach(() => {
  stop()
  vi.useRealTimers()
})

const over = (el: Element, pointerType = 'mouse') =>
  el.dispatchEvent(new PointerEvent('pointerover', { bubbles: true, pointerType }))
const marked = () => books.map((b) => b.hasAttribute('data-hover'))

it('marks the one book the pointer rests on', () => {
  over(books[0].firstElementChild!)
  expect(marked()).toEqual([false, false])
  vi.advanceTimersByTime(100)
  expect(marked()).toEqual([true, false])
  over(books[1])
  vi.advanceTimersByTime(100)
  expect(marked()).toEqual([false, true])
  over(document.querySelector('i')!)
  vi.advanceTimersByTime(100)
  expect(marked()).toEqual([false, false])
})

it('leaves books alone that only scroll past', () => {
  for (const book of [...books, ...books]) {
    over(book)
    vi.advanceTimersByTime(40)
    page.dispatchEvent(new Event('scroll'))
    vi.advanceTimersByTime(40)
    expect(marked()).toEqual([false, false])
  }
  vi.advanceTimersByTime(40)
  expect(marked()).toEqual([false, true])
})

it('does nothing for a finger, and leaves no mark behind', () => {
  over(books[0], 'touch')
  vi.advanceTimersByTime(100)
  expect(marked()).toEqual([false, false])
  over(books[0])
  vi.advanceTimersByTime(100)
  stop()
  expect(marked()).toEqual([false, false])
})
