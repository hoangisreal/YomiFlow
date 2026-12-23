// The dialog behind `useConfirm` (lib/confirm): one per app, asked in the page, never natively.
import { useCallback, useEffect, useId, useRef, useState, type ReactNode } from 'react'
import { useTranslation } from 'react-i18next'
import { ConfirmContext, parseBudget, type Ask, type BudgetAsk, type CapAsk, type OnNavigate } from '../lib/ui/confirm'
import { BOX, Button } from './ui'

export function ConfirmProvider({ children, onNavigate }: { children: ReactNode; onNavigate?: OnNavigate }) {
  const { t } = useTranslation()
  const dialog = useRef<HTMLDialogElement>(null)
  const cancel = useRef<HTMLButtonElement>(null)
  const settle = useRef<((ok: boolean) => void) | null>(null)
  const leaving = useRef(false)
  const [message, setMessage] = useState('')
  const [budget, setBudget] = useState<BudgetAsk | null>(null)
  const [cap, setCap] = useState<CapAsk | null>(null)
  const [capTyped, setCapTyped] = useState('')
  const [typed, setTyped] = useState('')
  const [problem, setProblem] = useState('')
  const [saving, setSaving] = useState(false)
  const everyVolume = useId()

  const close = useCallback((ok: boolean) => {
    const done = settle.current
    settle.current = null
    dialog.current?.close()
    done?.(ok)
  }, [])

  const ask = useCallback<Ask>((text, opts) => {
    settle.current?.(false) // a second question replaces an unanswered one
    leaving.current = opts?.leaving ?? false
    setMessage(text)
    setBudget(opts?.budget ?? null)
    setTyped(opts?.budget ? String(opts.budget.usd) : '')
    setCap(opts?.cap ?? null)
    setCapTyped('')
    setProblem('')
    dialog.current?.showModal()
    // Start on "Cancel": a held Enter from the button that asked must not answer "yes".
    cancel.current?.focus()
    return new Promise<boolean>((resolve) => {
      settle.current = resolve
    })
  }, [])

  // "Yes" saves a changed cap first; a refused one keeps the question open with the reason.
  const yes = async () => {
    const mine = settle.current // a save in flight must not answer a later question
    if (cap) {
      const raw = capTyped.trim()
      const usd = raw === '' ? null : parseBudget(raw)
      if (raw !== '' && usd === null) return setProblem(t('budget.invalid'))
      cap.onValue(usd)
    }
    if (budget) {
      if (typed.trim() === String(budget.usd)) return close(true) // unchanged: whatever config says
      const usd = parseBudget(typed)
      if (usd === null) return setProblem(t('budget.invalid'))
      if (usd !== budget.usd) {
        setSaving(true)
        try {
          await budget.save(usd)
        } catch (err) {
          return setProblem(err instanceof Error ? err.message : String(err))
        } finally {
          setSaving(false)
        }
      }
    }
    if (settle.current === mine) close(true)
  }

  // The modal blocks clicks but not Back/Forward (Alt+Left, mouse buttons) nor the router's own
  // pushState (which fires neither event): a question asked on one volume must not be answered
  // "yes" from another page. "Leave without saving?" is the exception: Back itself asks it, in the
  // same popstate, and closing it there answered "no" before anyone could read it.
  useEffect(() => {
    const leave = () => {
      if (!leaving.current) close(false)
    }
    window.addEventListener('popstate', leave)
    window.addEventListener('hashchange', leave)
    const unsubscribe = onNavigate?.(leave)
    return () => {
      window.removeEventListener('popstate', leave)
      window.removeEventListener('hashchange', leave)
      unsubscribe?.()
    }
  }, [close, onNavigate])

  return (
    <ConfirmContext.Provider value={ask}>
      {children}
      <dialog
        ref={dialog}
        aria-label={t('common.confirm')}
        onCancel={(e) => {
          e.preventDefault() // Esc = "no", through the same path as the button
          close(false)
        }}
        className="m-auto w-[min(440px,calc(100vw-2rem))] animate-pop rounded-2xl border border-line bg-paper-raised p-6 text-ink shadow-xl"
      >
        <p className="text-sm leading-6 whitespace-pre-line">{message}</p>
        {budget && (
          <label className="mt-4 block text-sm">
            <span className="font-medium">{t('budget.field')}</span>
            <span className="mt-1 flex items-center gap-2">
              <input
                inputMode="decimal"
                aria-label={t('budget.field')}
                aria-describedby={everyVolume}
                value={typed}
                onChange={(e) => setTyped(e.target.value)}
                className={`${BOX} w-32`}
              />
              <span className="text-ink-muted">USD</span>
            </span>
            {/* The cap is one setting (services.set_budget), not this volume's alone. */}
            <span id={everyVolume} className="mt-1 block text-xs text-ink-muted">{t('budget.everyVolume')}</span>
            {problem && <span role="alert" className="mt-1 block text-rust">{problem}</span>}
          </label>
        )}
        {cap && (
          <label className="mt-4 block text-sm">
            <span className="font-medium">{cap.label}</span>
            <span className="mt-1 flex items-center gap-2">
              <input
                inputMode="decimal"
                aria-label={cap.label}
                value={capTyped}
                onChange={(e) => setCapTyped(e.target.value)}
                className={`${BOX} w-32`}
              />
              <span className="text-ink-muted">USD</span>
            </span>
            {cap.hint && <span className="mt-1 block text-xs text-ink-muted">{cap.hint}</span>}
            {problem && <span role="alert" className="mt-1 block text-rust">{problem}</span>}
          </label>
        )}
        <div className="mt-6 flex justify-end gap-2">
          <Button ref={cancel} variant="ghost" onClick={() => close(false)}>
            {t('common.cancel')}
          </Button>
          <Button pending={saving} disabled={saving} onClick={() => void yes()}>
            {t('common.confirm')}
          </Button>
        </div>
      </dialog>
    </ConfirmContext.Provider>
  )
}
