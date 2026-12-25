// The bars around the shelves: filters, order and layout above; the selection and what just
// happened below.
import { useEffect, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { XIcon } from '../../components/icons'
import { Button, ErrorBox, SELECT_SM } from '../../components/ui'
import { LIBRARY_FILTERS, type LibraryFilter } from '../../lib/jobs/status'
import { SORTS, type Sort } from '../../lib/library/shelves'
import { setLibraryView, useLibraryView } from '../../lib/library/view'
import type { Arranging, Notice } from './useArrange'

const LAYOUTS = ['grid', 'list'] as const
const NOTICE_MS = 12_000

const PILL = 'inline-flex h-8 items-center gap-1.5 rounded-full border px-3.5 text-[13px] font-medium transition-colors duration-150'
const PILL_ON = 'border-moss bg-moss text-on-moss'
const PILL_OFF = 'border-line bg-paper-raised text-ink-muted hover:bg-paper-sunk hover:text-ink'

export function ViewBar({
  filter,
  counts,
  onFilter,
}: {
  filter: LibraryFilter
  counts: Record<LibraryFilter, number>
  onFilter: (filter: LibraryFilter) => void
}) {
  const { t } = useTranslation()
  const { sort, layout } = useLibraryView()
  return (
    <div className="mb-6 flex flex-wrap items-center justify-between gap-x-6 gap-y-3">
      <div role="group" aria-label={t('library.title')} className="flex flex-wrap gap-2">
        {LIBRARY_FILTERS.map((id) => {
          const active = filter === id
          return (
            <button key={id} type="button" aria-pressed={active} onClick={() => onFilter(id)} className={`${PILL} ${active ? PILL_ON : PILL_OFF}`}>
              <span>{t(`library.filters.${id}`)}</span>
              <span className={`text-xs tabular-nums ${active ? 'opacity-85' : 'text-ink-muted'}`}>{counts[id]}</span>
            </button>
          )
        })}
      </div>
      <div className="flex flex-wrap items-center gap-3">
        <label className="flex items-center gap-2 text-[13px] text-ink-muted">
          {t('shelf.sort')}
          <select value={sort} onChange={(e) => setLibraryView({ sort: e.target.value as Sort })} className={SELECT_SM}>
            {SORTS.map((s) => (
              <option key={s} value={s}>
                {t(`shelf.sorts.${s}`)}
              </option>
            ))}
          </select>
        </label>
        <div role="group" aria-label={t('shelf.layout')} className="flex gap-1">
          {LAYOUTS.map((l) => (
            <button key={l} type="button" aria-pressed={layout === l} onClick={() => setLibraryView({ layout: l })} className={`${PILL} ${layout === l ? PILL_ON : PILL_OFF}`}>
              {t(`shelf.layouts.${l}`)}
            </button>
          ))}
        </div>
      </div>
    </div>
  )
}

export function SelectionBar({
  count,
  canDetach,
  onMove,
  onDetach,
  onReset,
  onRemove,
  onClear,
}: {
  count: number
  canDetach: boolean
  onMove: () => void
  onDetach: () => void
  onReset: () => void
  onRemove: () => void
  onClear: () => void
}) {
  const { t } = useTranslation()
  return (
    <div role="toolbar" aria-label={t('shelf.selected', { count })} className={FLOAT}>
      <span className="px-2 text-sm font-medium tabular-nums">{t('shelf.selected', { count })}</span>
      <Button size="sm" onClick={onMove}>
        {t('shelf.move')}
      </Button>
      {canDetach && (
        <Button size="sm" variant="ghost" onClick={onDetach}>
          {t('shelf.detach')}
        </Button>
      )}
      <Button size="sm" variant="ghost" onClick={onReset}>
        {t('reset.open')}
      </Button>
      <Button size="sm" variant="quietDanger" onClick={onRemove}>
        {t('library.remove')}
      </Button>
      <Button size="icon" variant="quiet" aria-label={t('shelf.clear')} onClick={onClear}>
        <XIcon />
      </Button>
    </div>
  )
}

const FLOAT =
  'pointer-events-auto flex max-w-full animate-pop flex-wrap items-center gap-2 rounded-2xl border border-line bg-paper-raised px-3 py-2 shadow-lg'

/** What just changed, with Undo. It leaves by itself, but not while someone is on it. */
export function NoticeBar({ notice, onUndo, onDismiss }: { notice: Notice; onUndo: Arranging['undo']; onDismiss: () => void }) {
  const { t } = useTranslation()
  const [held, setHeld] = useState(false)
  const failed = 'error' in notice
  useEffect(() => {
    if (held || failed) return
    const timer = window.setTimeout(onDismiss, NOTICE_MS)
    return () => window.clearTimeout(timer)
  }, [notice, held, failed, onDismiss])
  return (
    <div
      role="status"
      className={FLOAT}
      onPointerEnter={() => setHeld(true)}
      onPointerLeave={() => setHeld(false)}
      onFocus={() => setHeld(true)}
      onBlur={() => setHeld(false)}
    >
      {'error' in notice ? <ErrorBox error={notice.error} /> : <span className="px-2 text-sm">{notice.text}</span>}
      {'undo' in notice && notice.undo && (
        <Button size="sm" variant="ghost" onClick={() => notice.undo && void onUndo(notice.undo)}>
          {t('shelf.undo')}
        </Button>
      )}
      <Button size="icon" variant="quiet" aria-label={t('common.close')} onClick={onDismiss}>
        <XIcon />
      </Button>
    </div>
  )
}
