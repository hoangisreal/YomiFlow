import { type RefObject, useEffect, useState } from 'react'

// Far enough ahead that a row is ready before a turn of the wheel brings it in.
const MARGIN = '800px'
const watchers = new WeakMap<Element, IntersectionObserver>() // one per scrolling box
const changed = new WeakMap<Element, (entry: IntersectionObserverEntry) => void>()

function watcherOf(root: Element): IntersectionObserver {
  let watcher = watchers.get(root)
  if (!watcher) {
    // The margin only counts for the box that scrolls, so that box has to be the root.
    watcher = new IntersectionObserver((entries) => entries.forEach((e) => changed.get(e.target)?.(e)), {
      root,
      rootMargin: MARGIN,
    })
    watchers.set(root, watcher)
  }
  return watcher
}

/** Whether the element is in view or close to it, following the scrolling both ways; `height` is
 * what it had when it last left, so that its stand-in can keep the page from moving. */
export function useNearView(ref: RefObject<Element | null>, enabled: boolean): { near: boolean; height?: number } {
  const watch = enabled && typeof IntersectionObserver !== 'undefined'
  const [near, setNear] = useState(false)
  const [height, setHeight] = useState<number>()
  useEffect(() => {
    const el = ref.current
    if (!watch || !el) return
    const root = el.closest('main')
    if (!root) return setNear(true)
    let was = false
    changed.set(el, (entry) => {
      if (was && !entry.isIntersecting) setHeight(entry.boundingClientRect.height)
      was = entry.isIntersecting
      setNear(was)
    })
    const watcher = watcherOf(root)
    watcher.observe(el)
    return () => watcher.unobserve(el)
  }, [ref, watch])
  return { near: !watch || near, height }
}
