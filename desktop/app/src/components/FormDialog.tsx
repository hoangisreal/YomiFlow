// A small modal form. Rendered only while it is open; a failed save stays open with the reason.
import { useEffect, useId, useRef, useState, type FormEvent, type ReactNode } from 'react'
import { useTranslation } from 'react-i18next'
import { Button, ErrorBox } from './ui'

export function FormDialog({
  title,
  submitLabel,
  canSubmit = true,
  danger = false,
  onlyClose = false,
  onSubmit,
  onClose,
  children,
}: {
  title: string
  submitLabel: string
  canSubmit?: boolean
  danger?: boolean // the button takes something away
  onlyClose?: boolean // nothing to decide any more: one button
  onSubmit: () => Promise<boolean> // false: not done, stay open (the reader said no)
  onClose: () => void
  children: ReactNode
}) {
  const { t } = useTranslation()
  const dialog = useRef<HTMLDialogElement>(null)
  const heading = useId()
  const [pending, setPending] = useState(false)
  const [error, setError] = useState<unknown>(null)

  useEffect(() => {
    const el = dialog.current
    if (el && !el.open) el.showModal()
    return () => el?.close()
  }, [])

  const submit = async (e: FormEvent) => {
    e.preventDefault()
    if (!canSubmit || pending) return
    setPending(true)
    setError(null)
    try {
      if (await onSubmit()) onClose()
    } catch (err) {
      setError(err)
    } finally {
      setPending(false)
    }
  }

  return (
    <dialog
      ref={dialog}
      aria-labelledby={heading}
      onCancel={(e) => {
        e.preventDefault()
        if (!pending) onClose()
      }}
      // Lists inside may open past its edge.
      className="m-auto w-[min(460px,calc(100vw-2rem))] animate-pop overflow-visible rounded-2xl border border-line bg-paper-raised p-6 text-ink shadow-xl"
    >
      <form onSubmit={(e) => void submit(e)}>
        <h2 id={heading} className="text-heading">
          {title}
        </h2>
        <div className="mt-4 space-y-4">{children}</div>
        {error !== null && (
          <div className="mt-4">
            <ErrorBox error={error} />
          </div>
        )}
        <div className="mt-6 flex justify-end gap-2">
          {!onlyClose && (
            <Button variant="ghost" disabled={pending} onClick={onClose}>
              {t('common.cancel')}
            </Button>
          )}
          <Button type="submit" variant={danger ? 'danger' : 'primary'} disabled={!canSubmit || pending} pending={pending}>
            {submitLabel}
          </Button>
        </div>
      </form>
    </dialog>
  )
}
