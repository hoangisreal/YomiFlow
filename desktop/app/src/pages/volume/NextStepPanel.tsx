import type { ReactNode } from 'react'
import { useTranslation } from 'react-i18next'
import { ChevronDownIcon } from '../../components/icons'
import { Panel } from '../../components/ui'

/** §4.8 frame: what comes next on the left, its action on the right, rarer actions under it. */
export function NextStepPanel({ title, lines, action, more }: { title: ReactNode; lines?: ReactNode; action?: ReactNode; more?: ReactNode }) {
  const { t } = useTranslation()
  return (
    <Panel>
      <div className="flex flex-wrap items-center justify-between gap-x-6 gap-y-4">
        <div className="min-w-0 flex-1 basis-64">
          <p className="text-xs text-ink-muted">{t('volume.nextStep')}</p>
          <p className="mt-0.5 text-[17px] leading-6 font-semibold">{title}</p>
          {lines && <div className="mt-1 space-y-0.5 text-sm text-ink-muted">{lines}</div>}
        </div>
        {action && <div className="flex flex-wrap items-center gap-2">{action}</div>}
      </div>
      {more}
    </Panel>
  )
}

/** "More actions" (§4.8): a disclosure, so it needs no focus trap and works by keyboard. */
export function MoreActions({ children }: { children: ReactNode }) {
  const { t } = useTranslation()
  return (
    <details className="group mt-4 border-t border-line pt-3">
      <summary className="inline-flex h-9 cursor-pointer list-none items-center gap-1.5 rounded-full px-3.5 text-[13px] font-medium text-ink-muted hover:bg-paper-sunk hover:text-ink [&::-webkit-details-marker]:hidden">
        {t('volume.more')}
        <ChevronDownIcon className="size-4 transition-transform duration-150 group-open:rotate-180" />
      </summary>
      <div className="mt-3 flex flex-wrap items-center gap-2">{children}</div>
    </details>
  )
}
