// `data-hover` on the one book the pointer rests on, in place of the CSS state. `:hover` also
// starts its effects on every cover that scrolls past under a pointer nobody moves: on WebKitGTK
// that was a third of the frames of a scroll.
const REST_MS = 60

/** Marks what matches `what` inside `root`, which scrolls in `scroller`; returns the way to stop. */
export function markHover(root: HTMLElement, scroller: HTMLElement, what: string): () => void {
  let on: Element | null = null // marked
  let next: Element | null = null // under the pointer
  let rest: ReturnType<typeof setTimeout> | undefined
  const settle = () => {
    clearTimeout(rest)
    if (next === on) return
    rest = setTimeout(() => {
      on?.removeAttribute('data-hover')
      on = next
      on?.setAttribute('data-hover', '')
    }, REST_MS)
  }
  const over = (e: PointerEvent) => {
    if (e.pointerType === 'touch') return // a finger does not hover
    next = e.target instanceof Element ? e.target.closest(what) : null
    settle()
  }
  const leave = () => {
    next = null
    settle()
  }
  root.addEventListener('pointerover', over)
  root.addEventListener('pointerleave', leave)
  scroller.addEventListener('scroll', settle, { passive: true })
  return () => {
    clearTimeout(rest)
    on?.removeAttribute('data-hover')
    root.removeEventListener('pointerover', over)
    root.removeEventListener('pointerleave', leave)
    scroller.removeEventListener('scroll', settle)
  }
}
