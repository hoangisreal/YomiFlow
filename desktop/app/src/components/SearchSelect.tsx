// A select you can type into: the list filters as you type (lib/search: diacritics, typos,
// initials, Telex), arrows and Enter pick, Esc closes, and a name that is not listed can still
// be used as typed. Built for long lists such as a gateway's 400+ models.
import { useEffect, useId, useMemo, useRef, useState } from 'react'
import { pieces, prepare, scoreOf, type Prepared } from '../lib/text/search'
import { BOX } from './ui'

// Enough to scroll through; a longer list only costs rendering, the search sees every option.
const SHOWN = 200

export function SearchSelect({
  value,
  options,
  onChange,
  label,
  placeholder,
  typedLabel,
  empty,
  keepTyped = false,
  className = '',
}: {
  value: string
  options: readonly string[]
  onChange: (value: string) => void
  label: string // accessible name of the field
  placeholder?: string
  typedLabel: (typed: string) => string // "Use “x”" row for a name that is not listed
  empty: string // shown when nothing matches and nothing is typed
  keepTyped?: boolean // leaving the field takes what is typed, as a plain input does
  className?: string
}) {
  const listId = useId()
  const box = useRef<HTMLInputElement>(null)
  const list = useRef<HTMLUListElement>(null)
  const [open, setOpen] = useState(false)
  const [query, setQuery] = useState<string | null>(null) // null: showing the value, not typing
  const [at, setAt] = useState(0)
  // Only an open list searches: a table may show hundreds of these.
  const prepared = useMemo(() => (open ? options.map((o): [string, Prepared] => [o, prepare(o)]) : []), [open, options])
  const typed = (query ?? '').trim()
  const found = useMemo(() => {
    if (!typed) return prepared.map(([o]) => ({ option: o, ranges: [] as [number, number][] }))
    return prepared
      .map(([o, p], i) => ({ option: o, i, ...scoreOf(p, typed) }))
      .filter((r) => r.score > 0)
      .sort((a, b) => b.score - a.score || a.i - b.i)
      .map(({ option, ranges }) => ({ option, ranges }))
  }, [prepared, typed])
  const exact = options.some((o) => o.toLowerCase() === typed.toLowerCase())
  const rows = found.slice(0, SHOWN)
  const custom = typed && !exact ? typed : null
  const count = rows.length + (custom ? 1 : 0)
  const current = Math.min(at, Math.max(count - 1, 0))

  useEffect(() => {
    if (open) list.current?.querySelector(`[data-row="${current}"]`)?.scrollIntoView({ block: 'nearest' })
  }, [open, current])

  // Opening on the current value shows it highlighted in place.
  const show = () => {
    if (open) return
    setAt(Math.max(0, options.indexOf(value)))
    setOpen(true)
  }
  const close = () => {
    setOpen(false)
    setQuery(null)
  }
  const pick = (v: string) => {
    if (v !== value) onChange(v)
    close()
  }
  const pickRow = (i: number) => {
    if (i < rows.length) pick(rows[i].option)
    else if (custom) pick(custom)
  }

  return (
    <div className={`relative ${className}`}>
      <input
        ref={box}
        role="combobox"
        aria-label={label}
        aria-expanded={open}
        aria-controls={listId}
        aria-autocomplete="list"
        aria-activedescendant={open && count > 0 ? `${listId}-${current}` : undefined}
        value={query ?? value}
        placeholder={placeholder}
        spellCheck={false}
        autoComplete="off"
        onFocus={(e) => {
          e.currentTarget.select()
          show()
        }}
        onClick={show}
        onChange={(e) => {
          setQuery(e.target.value)
          setAt(0)
          setOpen(true)
        }}
        // Leaving without a pick keeps the value; a typed name equal to an option is taken.
        onBlur={() => {
          const same = options.find((o) => o.toLowerCase() === typed.toLowerCase())
          if (same && query !== null) pick(same)
          else if (keepTyped && typed) pick(typed)
          else close()
        }}
        onKeyDown={(e) => {
          if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
            e.preventDefault()
            if (!open) return show()
            const step = e.key === 'ArrowDown' ? 1 : -1
            setAt((current + step + count) % Math.max(count, 1))
          } else if (e.key === 'PageDown' || e.key === 'PageUp') {
            e.preventDefault()
            setAt(Math.max(0, Math.min(count - 1, current + (e.key === 'PageDown' ? 10 : -10))))
          } else if (e.key === 'Enter' && open) {
            e.preventDefault()
            pickRow(current)
          } else if (e.key === 'Escape' && open) {
            e.preventDefault()
            e.stopPropagation() // closes the list, not a dialog around it
            close()
          }
        }}
        className={`w-full ${BOX}`}
      />
      {open && (
        <ul
          ref={list}
          id={listId}
          role="listbox"
          aria-label={label}
          className="absolute inset-x-0 top-full z-30 mt-1 max-h-72 animate-fade-fast overflow-y-auto rounded-xl border border-line bg-paper-raised p-1 text-sm shadow-lg"
        >
          {rows.map((r, i) => (
            <li
              key={r.option}
              id={`${listId}-${i}`}
              data-row={i}
              role="option"
              aria-selected={i === current}
              // mousedown, not click: the input's blur would close the list first.
              onMouseDown={(e) => {
                e.preventDefault()
                pick(r.option)
              }}
              onMouseMove={() => i !== current && setAt(i)}
              className={`cursor-pointer truncate rounded-lg px-3 py-1.5 ${i === current ? 'bg-paper-sunk text-ink' : 'text-ink-muted'} ${r.option === value ? 'font-medium text-ink' : ''}`}
            >
              {pieces(r.option, r.ranges).map((p, k) =>
                p.hit ? (
                  <mark key={k} className="bg-transparent font-semibold text-moss">
                    {p.text}
                  </mark>
                ) : (
                  <span key={k}>{p.text}</span>
                ),
              )}
            </li>
          ))}
          {custom && (
            <li
              id={`${listId}-${rows.length}`}
              data-row={rows.length}
              role="option"
              aria-selected={current === rows.length}
              onMouseDown={(e) => {
                e.preventDefault()
                pick(custom)
              }}
              onMouseMove={() => setAt(rows.length)}
              className={`cursor-pointer truncate rounded-lg px-3 py-1.5 italic ${current === rows.length ? 'bg-paper-sunk text-ink' : 'text-ink-muted'}`}
            >
              {typedLabel(custom)}
            </li>
          )}
          {count === 0 && <li className="px-3 py-2 text-ink-muted">{empty}</li>}
        </ul>
      )}
    </div>
  )
}
