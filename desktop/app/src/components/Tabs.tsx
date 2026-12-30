import type { KeyboardEvent, ReactNode } from 'react'

/** The pills above a page's parts; one part is shown at a time, in a `TabPanel` of the same `id`. */
export function Tabs<T extends string>({
  id,
  label,
  tabs,
  value,
  onChange,
}: {
  id: string
  label: string
  tabs: { id: T; label: ReactNode }[]
  value: T
  /** `false` when the tab did not change (something unsaved was kept). */
  onChange: (tab: T) => void | Promise<boolean>
}) {
  const onKey = async (e: KeyboardEvent<HTMLButtonElement>, idx: number) => {
    const next = {
      ArrowRight: (idx + 1) % tabs.length,
      ArrowLeft: (idx - 1 + tabs.length) % tabs.length,
      Home: 0,
      End: tabs.length - 1,
    }[e.key]
    if (next === undefined) return
    e.preventDefault()
    const target = tabs[next].id
    if ((await onChange(target)) !== false) document.getElementById(`${id}-tab-${target}`)?.focus()
  }
  return (
    <div role="tablist" aria-label={label} className="flex flex-wrap gap-1.5 border-b border-line pb-3">
      {tabs.map((tab, idx) => {
        const active = tab.id === value
        return (
          <button
            key={tab.id}
            id={`${id}-tab-${tab.id}`}
            type="button"
            role="tab"
            aria-selected={active}
            aria-controls={`${id}-panel-${tab.id}`}
            tabIndex={active ? 0 : -1}
            onClick={() => void onChange(tab.id)}
            onKeyDown={(e) => void onKey(e, idx)}
            className={`group inline-flex h-9 items-center gap-1.5 rounded-full px-4 text-[13px] font-medium whitespace-nowrap transition-colors duration-150 ${
              active ? 'bg-moss text-on-moss' : 'bg-paper-sunk/60 text-ink-muted hover:bg-paper-sunk hover:text-ink'
            }`}
          >
            {tab.label}
          </button>
        )
      })}
    </div>
  )
}

export function TabPanel({ id, tab, children }: { id: string; tab: string; children: ReactNode }) {
  return (
    <div role="tabpanel" id={`${id}-panel-${tab}`} aria-labelledby={`${id}-tab-${tab}`} className="space-y-5">
      {children}
    </div>
  )
}
