// Shared building blocks of the "Giấy & Mực" UI (ADR-0013). Tailwind only;
// tokens live in index.css. No inline styles anywhere: the shell's CSP (style-src 'self') drops
// them in the built app, so data-driven looks are predefined classes or <progress>.
import type { ComponentProps, ReactNode } from 'react'
import { useTranslation } from 'react-i18next'
import { SpinnerIcon } from './icons'

// `accent` names a screen's one main action: the same pill as primary.
type Variant = 'primary' | 'accent' | 'ghost' | 'danger' | 'quiet' | 'quietDanger'
// `icon`: a square 36px button for a lone icon (needs an aria-label).
type Size = 'md' | 'sm' | 'icon'

// Each variant and size sets every property once: adding a second colour, height or padding
// through className would be decided by stylesheet order, not by what the call site wrote.
const VARIANTS: Record<Variant, string> = {
  primary: 'bg-moss text-on-moss hover:bg-moss-hover disabled:bg-paper-sunk disabled:text-ink-muted',
  accent: 'bg-moss text-on-moss hover:bg-moss-hover disabled:bg-paper-sunk disabled:text-ink-muted',
  ghost:
    'border border-line bg-transparent text-ink hover:bg-paper-sunk disabled:border-line/70 disabled:text-ink-muted disabled:hover:bg-transparent',
  danger:
    'border border-rust/60 bg-transparent text-rust hover:bg-rust-soft disabled:opacity-45 disabled:hover:bg-transparent',
  quiet:
    'bg-transparent text-ink-muted hover:bg-paper-sunk hover:text-ink disabled:opacity-45 disabled:hover:bg-transparent',
  quietDanger:
    'bg-transparent text-rust hover:bg-rust-soft disabled:opacity-45 disabled:hover:bg-transparent',
}

const SIZES: Record<Size, string> = {
  md: 'h-11 px-5 text-sm',
  sm: 'h-9 px-3.5 text-[13px]',
  icon: 'size-9 text-[13px]',
}

export function Button({
  variant = 'primary',
  size = 'md',
  pending = false,
  className = '',
  children,
  ...props
}: ComponentProps<'button'> & { variant?: Variant; size?: Size; pending?: boolean }) {
  return (
    <button
      type="button"
      aria-busy={pending || undefined}
      {...props}
      className={`inline-flex shrink-0 items-center justify-center gap-2 rounded-full font-medium whitespace-nowrap transition-colors duration-150 disabled:cursor-not-allowed ${SIZES[size]} ${VARIANTS[variant]} ${className}`}
    >
      {pending && <SpinnerIcon />}
      {children}
    </button>
  )
}

/** A flat paper panel (§4.2; was Card). */
export function Panel({
  title,
  children,
  actions,
  className = '',
}: {
  title?: ReactNode
  children: ReactNode
  actions?: ReactNode
  className?: string
}) {
  return (
    <section className={`rounded-(--radius-card) border border-line bg-paper-raised p-5 ${className}`}>
      {(title || actions) && (
        <header className="mb-3 flex flex-wrap items-center justify-between gap-2">
          {title && <h2 className="text-subheading">{title}</h2>}
          {actions}
        </header>
      )}
      {children}
    </section>
  )
}

export const Card = Panel

export type ProgressTone = 'done' | 'running'

// A native <progress>: a width set from script would not render under the CSP. The bar takes
// its colour from currentColor (the progress-bar utility in index.css).
export function Progress({
  value,
  tone = 'done',
  thick = false,
  label,
  className = '',
}: {
  value?: number
  tone?: ProgressTone
  thick?: boolean
  label?: string
  className?: string
}) {
  return (
    <progress
      value={value}
      max={100}
      aria-label={label}
      className={`progress-bar ${thick ? 'h-1.5' : 'h-1'} ${tone === 'running' ? 'text-amber' : 'text-moss'} ${className}`}
    />
  )
}

export type ChipTone = 'done' | 'running' | 'idle' | 'error'

const CHIP_FG: Record<ChipTone, string> = {
  done: 'text-moss',
  running: 'text-amber',
  idle: 'text-ink-muted',
  error: 'text-rust',
}
const CHIP_BG: Record<ChipTone, string> = {
  done: 'bg-moss/10',
  running: 'bg-amber-soft',
  idle: 'bg-paper-sunk',
  error: 'bg-rust-soft',
}

/** Status in words (§4.3; colour is never the only signal). `plain` drops the tint (shelves). */
export function StatusChip({
  tone,
  children,
  plain = false,
  className = '',
}: {
  tone: ChipTone
  children: ReactNode
  plain?: boolean
  className?: string
}) {
  return (
    <span
      className={`inline-flex items-center gap-1 text-xs font-medium whitespace-nowrap ${CHIP_FG[tone]} ${plain ? '' : `${CHIP_BG[tone]} rounded-full px-2 py-0.5`} ${className}`}
    >
      {children}
    </span>
  )
}

type BadgeTone = 'slate' | 'green' | 'amber' | 'red' | 'indigo'
const BADGE: Record<BadgeTone, ChipTone> = {
  slate: 'idle',
  green: 'done',
  amber: 'running',
  red: 'error',
  indigo: 'done',
}

/** Older call sites say Badge; its tones map onto the chip tones. */
export function Badge({ children, tone = 'slate' }: { children: ReactNode; tone?: BadgeTone }) {
  return <StatusChip tone={BADGE[tone]}>{children}</StatusChip>
}

export function Loading({ className = '' }: { className?: string }) {
  const { t } = useTranslation()
  return (
    <p role="status" className={`flex items-center gap-2 text-sm text-ink-muted ${className}`}>
      <SpinnerIcon />
      {t('common.loading')}
    </p>
  )
}

export function ErrorBox({ error, onRetry }: { error: unknown; onRetry?: () => void }) {
  const { t } = useTranslation()
  const message = error instanceof Error ? error.message : String(error)
  return (
    <div
      role="alert"
      className="flex flex-wrap items-center gap-3 rounded-[10px] border border-rust/40 bg-rust-soft px-4 py-3 text-sm text-rust"
    >
      {/* pre-line: a failed core start carries the core's stderr lines, unreadable when joined. */}
      <span className="min-w-0 flex-1 whitespace-pre-line">{t('common.error', { message })}</span>
      {onRetry && (
        <Button variant="danger" size="sm" onClick={onRetry}>
          {t('common.retry')}
        </Button>
      )}
    </div>
  )
}

/** Shared look of text inputs (§4.10: 44px, paper-raised, moss focus). */
// Height and width are left out of the frame so each variant sets them once: two utilities for
// the same property in one class list resolve by stylesheet order, not by the order written.
const FIELD =
  'rounded-[10px] border border-line bg-paper-raised px-3 text-sm text-ink placeholder:text-ink-muted/85 focus:border-moss focus:outline-none focus-visible:outline-2 focus-visible:outline-focus disabled:opacity-60'
/** The input frame at full height, width left to the caller (w-40, flex-1…). */
export const BOX = `${FIELD} h-11`
export const INPUT = `${FIELD} h-11 w-full`
export const SELECT = `${FIELD} select-caret h-11 pr-8`
/** Multi-line frame: grows with its rows, padded like the single-line inputs. */
export const AREA = `${FIELD} w-full py-2 leading-relaxed`
/** Compact select for dense bars (36px). */
export const SELECT_SM = `${FIELD} select-caret h-9 pr-8`
/** Multi-line inputs: same frame, natural height. */
export const TEXTAREA =
  'w-full rounded-[10px] border border-line bg-paper-raised p-3 text-sm text-ink placeholder:text-ink-muted/85 focus:border-moss focus:outline-none focus-visible:outline-2 focus-visible:outline-focus'

/** A row of pill toggles (aria-pressed carries the state), e.g. language and theme. */
export function Segmented({
  label,
  value,
  onChange,
  options,
}: {
  label: string
  value: string
  onChange: (value: string) => void
  options: { value: string; label: string }[]
}) {
  return (
    <div role="group" aria-label={label} className="flex flex-wrap items-center gap-3">
      <span className="min-w-36 font-medium whitespace-nowrap">{label}</span>
      <div className="inline-flex rounded-full border border-line bg-paper p-1">
        {options.map((o) => (
          <button
            key={o.value}
            type="button"
            aria-pressed={value === o.value}
            onClick={() => onChange(o.value)}
            className={`h-9 rounded-full px-4 text-[13px] font-medium transition-colors duration-150 ${value === o.value ? 'bg-moss text-on-moss' : 'text-ink-muted hover:text-ink'}`}
          >
            {o.label}
          </button>
        ))}
      </div>
    </div>
  )
}

/** Small uppercase line above a page title ("Series · Vol. 2"). */
export function Overline({ children }: { children: ReactNode }) {
  return <p className="text-overline text-ink-muted">{children}</p>
}

/** Page wrapper: the shared max width and page margins (§2, §5). */
export function Page({ children, className = '' }: { children: ReactNode; className?: string }) {
  return (
    <div className={`mx-auto w-full max-w-[1120px] animate-rise px-5 pt-6 pb-10 lg:px-12 lg:pt-8 ${className}`}>
      {children}
    </div>
  )
}
