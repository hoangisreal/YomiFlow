// An accessible two-way switch with a short line explaining the chosen mode (ADR-0025).
// Tailwind only: the shipped CSP drops inline styles (desktop/app/AGENTS.md).

export interface ModeOption<T extends string> {
  value: T
  label: string
  hint: string
}

/** Pill toggle (aria-pressed carries the state), the current mode's hint below it. */
export function RunModeSwitch<T extends string>({
  label,
  value,
  options,
  onChange,
  disabled = false,
  showHint = true,
}: {
  label: string
  value: T
  options: readonly ModeOption<T>[]
  onChange: (value: T) => void
  disabled?: boolean
  showHint?: boolean
}) {
  const selected = options.find((o) => o.value === value)
  return (
    <div className="space-y-1.5">
      <div role="group" aria-label={label} className="inline-flex rounded-full border border-line bg-paper p-1">
        {options.map((o) => (
          <button
            key={o.value}
            type="button"
            aria-pressed={value === o.value}
            title={o.hint}
            disabled={disabled}
            onClick={() => onChange(o.value)}
            className={`h-8 rounded-full px-3.5 text-[13px] font-medium transition-colors duration-150 disabled:cursor-not-allowed disabled:opacity-50 ${value === o.value ? 'bg-moss text-on-moss' : 'text-ink-muted hover:text-ink'}`}
          >
            {o.label}
          </button>
        ))}
      </div>
      {showHint && selected && <p className="max-w-prose text-sm text-ink-muted">{selected.hint}</p>}
    </div>
  )
}
