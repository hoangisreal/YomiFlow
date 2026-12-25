import { useCallback, useLayoutEffect, useRef } from 'react'

/** A handler that keeps its identity and always runs the latest `fn`: memoised children do not
 * render again because the page did. Call it from events, never while rendering. */
export function useStable<A extends unknown[], R>(fn: (...args: A) => R): (...args: A) => R {
  const latest = useRef(fn)
  useLayoutEffect(() => {
    latest.current = fn
  })
  return useCallback((...args: A) => latest.current(...args), [])
}
