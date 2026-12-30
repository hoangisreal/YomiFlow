// A small action menu at a point: under a "⋯" button or at the pointer (right click).
import { useEffect, useLayoutEffect, useRef, type KeyboardEvent } from 'react'
import { createPortal } from 'react-dom'

export interface MenuItem {
  label: string
  onPick: () => void
  danger?: boolean
  disabled?: boolean
}
export interface MenuAt {
  x: number
  y: number
  label: string
  items: MenuItem[]
  from: HTMLElement | null // gets the focus back
}

const EDGE = 8

export function Menu({ at, onClose }: { at: MenuAt; onClose: () => void }) {
  const box = useRef<HTMLDivElement>(null)

  // Placed through the element, not a style attribute (CSP), before it is painted.
  useLayoutEffect(() => {
    const el = box.current
    if (!el) return
    const { width, height } = el.getBoundingClientRect()
    const x = Math.max(EDGE, Math.min(at.x, window.innerWidth - width - EDGE))
    const y = Math.max(EDGE, Math.min(at.y, window.innerHeight - height - EDGE))
    el.style.transform = `translate(${Math.round(x)}px, ${Math.round(y)}px)`
    el.querySelector<HTMLElement>('[role=menuitem]:not(:disabled)')?.focus({ preventScroll: true })
  }, [at])

  useEffect(() => {
    const outside = (e: Event) => {
      if (!(e.target instanceof Node && box.current?.contains(e.target))) onClose()
    }
    // A click on a page still gliding opens the menu first; the scroll event of that frame comes
    // after it. Only a scroll that moved the button away leaves the menu hanging.
    const place = () => {
      const rect = at.from?.getBoundingClientRect()
      return `${rect?.x} ${rect?.y}`
    }
    const opened = place()
    const scrolled = (e: Event) => {
      if (!at.from || place() !== opened) outside(e)
    }
    window.addEventListener('pointerdown', outside, true)
    window.addEventListener('scroll', scrolled, true)
    window.addEventListener('resize', onClose)
    window.addEventListener('blur', onClose)
    return () => {
      window.removeEventListener('pointerdown', outside, true)
      window.removeEventListener('scroll', scrolled, true)
      window.removeEventListener('resize', onClose)
      window.removeEventListener('blur', onClose)
    }
  }, [at, onClose])

  const leave = () => {
    onClose()
    at.from?.focus({ preventScroll: true })
  }
  const onKeyDown = (e: KeyboardEvent) => {
    if (e.key === 'Escape' || e.key === 'Tab') {
      e.preventDefault()
      e.stopPropagation()
      return leave()
    }
    const rows = [...(box.current?.querySelectorAll<HTMLElement>('[role=menuitem]:not(:disabled)') ?? [])]
    const now = rows.indexOf(document.activeElement as HTMLElement)
    const next = { ArrowDown: now + 1, ArrowUp: now - 1, Home: 0, End: rows.length - 1 }[e.key]
    if (next === undefined || rows.length === 0) return
    e.preventDefault()
    rows[(next + rows.length) % rows.length]?.focus()
  }

  return createPortal(
    <div ref={box} className="fixed top-0 left-0 z-50">
      <div
        role="menu"
        aria-label={at.label}
        tabIndex={-1}
        onKeyDown={onKeyDown}
        onContextMenu={(e) => e.preventDefault()}
        className="min-w-48 animate-fade-fast rounded-xl border border-line bg-paper-raised p-1 text-sm shadow-lg"
      >
        {at.items.map((item) => (
          <button
            key={item.label}
            type="button"
            role="menuitem"
            disabled={item.disabled}
            onClick={() => {
              leave()
              item.onPick()
            }}
            className={`block w-full rounded-lg px-3 py-2 text-left disabled:opacity-45 ${item.danger ? 'text-rust hover:bg-rust-soft focus-visible:bg-rust-soft' : 'text-ink hover:bg-paper-sunk focus-visible:bg-paper-sunk'}`}
          >
            {item.label}
          </button>
        ))}
      </div>
    </div>,
    document.body,
  )
}
