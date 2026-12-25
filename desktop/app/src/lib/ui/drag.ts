// Dragging things inside the page with pointer events. Not the browser's own drag and drop: that
// one carries files from outside (lib/ui/dropGuard), cannot follow at the display's rate in every
// WebView, and has no touch. What is dragged and where it may land is the caller's (`Begin`).
import { useEffect, useRef, type RefObject } from 'react'
import { edgeSpeed } from '../library/geometry'

export interface Drag {
  /** At most once a frame, in client coordinates; also while the page scrolls under the pointer. */
  move: (x: number, y: number) => void
  end: (dropped: boolean) => void
}
export type Begin = (from: Element, x: number, y: number) => Drag | null

const THRESHOLD = 6 // px a mouse travels before a press becomes a drag, not a click
const LINE = 40 // px a wheel that counts in lines scrolls for each
const HOLD_MS = 250 // a finger rests this long first: moving at once scrolls the page

/** Lets anything marked `data-drag` inside `root` be dragged. Esc cancels. */
export function usePointerDrag(root: RefObject<HTMLElement | null>, begin: Begin): void {
  const latest = useRef(begin)
  useEffect(() => {
    latest.current = begin
  })
  useEffect(() => {
    const el = root.current
    if (!el) return
    let press: Press | null = null
    const shield = shieldOver(el.closest('main'))
    const down = (e: PointerEvent) => {
      const from = e.target instanceof Element ? e.target : null
      if (press || !from || !e.isPrimary || e.button !== 0 || e.ctrlKey || e.metaKey || e.shiftKey) return
      if (!from.closest('[data-drag]') || from.closest('button, input, select, [role=menu]')) return
      press = track(from, e, (...at) => latest.current(...at), shield, () => (press = null))
    }
    // Covers and links would start the browser's own drag.
    const native = (e: Event) => e.preventDefault()
    // For good, not from press to release: with every pointer, wheel or touch listener that comes to
    // the window or leaves it, WebKitGTK computes the style of the whole page anew (80 ms and more
    // with 200 books).
    const move = (e: PointerEvent) => press?.move(e)
    const up = (e: PointerEvent) => press?.up(e)
    const cancel = () => press?.cancel()
    window.addEventListener('pointermove', move)
    window.addEventListener('pointerup', up)
    window.addEventListener('pointercancel', cancel)
    el.addEventListener('pointerdown', down)
    el.addEventListener('dragstart', native)
    return () => {
      window.removeEventListener('pointermove', move)
      window.removeEventListener('pointerup', up)
      window.removeEventListener('pointercancel', cancel)
      el.removeEventListener('pointerdown', down)
      el.removeEventListener('dragstart', native)
      press?.cancel()
      shield.remove()
    }
  }, [root])
}

interface Press {
  move: (e: PointerEvent) => void
  up: (e: PointerEvent) => void
  cancel: () => void
}

/** Follows one press until it ends. */
function track(from: Element, press: PointerEvent, begin: Begin, shield: HTMLElement, done: () => void): Press {
  const touch = press.pointerType === 'touch'
  const view = from.closest('main')
  let [x, y] = [press.clientX, press.clientY]
  let drag: Drag | null = null
  let frame = 0
  let moved = true
  let hold = 0

  const tick = () => {
    if (!drag) return
    frame = requestAnimationFrame(tick)
    if (view) {
      const box = view.getBoundingClientRect()
      const speed = edgeSpeed(y, box.top, box.bottom)
      const was = view.scrollTop
      if (speed) view.scrollTop = was + speed
      if (view.scrollTop !== was) moved = true
    }
    if (moved) drag.move(x, y)
    moved = false
  }
  const start = () => {
    drag = begin(from, press.clientX, press.clientY)
    if (!drag) return finish(false)
    shield.hidden = false
    frame = requestAnimationFrame(tick)
  }
  const finish = (dropped: boolean) => {
    window.clearTimeout(hold)
    cancelAnimationFrame(frame)
    window.removeEventListener('blur', cancel)
    window.removeEventListener('keydown', key, true)
    window.removeEventListener('touchmove', still)
    window.removeEventListener('contextmenu', noMenu, true)
    const ended = drag
    drag = null
    done()
    if (!ended) return
    shield.hidden = true
    // Letting go over a link must not open it.
    window.addEventListener('click', swallow, true)
    window.setTimeout(() => window.removeEventListener('click', swallow, true), 50)
    if (dropped) ended.move(x, y) // the last move may not have had its frame yet
    ended.end(dropped)
  }
  const move = (e: PointerEvent) => {
    if (e.pointerId !== press.pointerId) return
    x = e.clientX
    y = e.clientY
    moved = true
    if (drag || Math.hypot(x - press.clientX, y - press.clientY) < THRESHOLD) return
    if (touch) finish(false) // a scroll
    else start()
  }
  const up = (e: PointerEvent) => {
    if (e.pointerId !== press.pointerId) return
    x = e.clientX
    y = e.clientY
    finish(true)
  }
  const cancel = () => finish(false)
  const key = (e: KeyboardEvent) => {
    if (e.key !== 'Escape' || !drag) return
    e.preventDefault()
    e.stopPropagation()
    finish(false)
  }
  const still = (e: TouchEvent) => {
    if (drag) e.preventDefault() // the finger drags the book, not the page
  }
  const noMenu = (e: Event) => {
    if (drag) e.preventDefault() // a long press opens the context menu too
  }
  window.addEventListener('blur', cancel)
  window.addEventListener('keydown', key, true)
  window.addEventListener('contextmenu', noMenu, true)
  if (touch) {
    window.addEventListener('touchmove', still, { passive: false })
    hold = window.setTimeout(start, HOLD_MS)
  }
  return { move, up, cancel }
}

/** Lies over the page while something is dragged: one cursor, and nothing below reacts to the
 * pointer. A class on the page would do it too, but makes every element in it compute its style
 * anew, which the reader sees as a jerk when the drag starts. */
function shieldOver(view: HTMLElement | null): HTMLElement {
  const shield = document.createElement('div')
  shield.className = 'drag-shield'
  shield.hidden = true // until a drag starts; it listens to the wheel, so it stays in the page
  // It has no scrolling parent of its own.
  shield.addEventListener('wheel', (e) => view?.scrollBy(0, e.deltaMode === 1 ? e.deltaY * LINE : e.deltaY), { passive: true })
  document.body.append(shield)
  return shield
}

const clamp = (n: number, max: number) => Math.max(0, Math.min(n, max))

function swallow(e: Event): void {
  e.preventDefault()
  e.stopPropagation()
}

/** A copy of `source` that follows the pointer. Moved by `transform` on the element itself: the
 * CSP forbids style attributes in markup, not this, and it costs neither layout nor a render. */
export function ghostOf(source: Element, count: number, x: number, y: number) {
  const box = source.getBoundingClientRect()
  const ghost = document.createElement('div')
  ghost.className = 'drag-ghost'
  ghost.setAttribute('aria-hidden', 'true')
  ghost.append(source.cloneNode(true))
  if (count > 1) {
    const badge = document.createElement('span')
    badge.className = 'drag-ghost-count'
    badge.textContent = String(count)
    ghost.append(badge)
  }
  const label = document.createElement('span')
  label.className = 'drag-ghost-label'
  label.hidden = true
  ghost.append(label)
  document.body.append(ghost)
  // Held where it was taken, or by its edge when that was beside it (a line of the list).
  const [dx, dy] = [clamp(x - box.left, box.width), clamp(y - box.top, box.height)]
  const at = (px: number, py: number) => `translate3d(${px - dx}px, ${py - dy}px, 0)`
  let last = at(x, y)
  ghost.style.transform = last
  return {
    move: (px: number, py: number) => {
      last = at(px, py)
      ghost.style.transform = last
    },
    /** What letting go here does; '' for nothing. */
    label: (text: string) => {
      label.textContent = text
      label.hidden = text === ''
    },
    /** Gone at once where it was dropped; back to its place when nothing happened. */
    end: (dropped: boolean) => {
      const calm = window.matchMedia('(prefers-reduced-motion: reduce)').matches
      if (dropped || calm || !source.isConnected) return ghost.remove()
      const home = source.getBoundingClientRect()
      ghost
        .animate([{ transform: last }, { transform: `translate3d(${home.left}px, ${home.top}px, 0)` }], {
          duration: 180,
          easing: 'cubic-bezier(0.2, 0.7, 0.2, 1)',
        })
        .finished.catch(() => undefined)
        .finally(() => ghost.remove())
    },
  }
}
