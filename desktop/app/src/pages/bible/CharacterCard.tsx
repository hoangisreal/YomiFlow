import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import type { Schemas } from '../../api/client'
import { toneIndex } from '../../lib/ui/cover'
import { FromReference, InlineEdit } from './InlineEdit'

type Character = NonNullable<Schemas['Bible']['characters']>[number]

/** §5.3: an initial in the name's tone, name, code, and a two-line description that opens. */
export function CharacterCard({
  c,
  hits,
  saving,
  onNameVi,
}: {
  c: Character
  hits: number | undefined
  saving: boolean
  onNameVi: (value: string) => Promise<unknown>
}) {
  const { t } = useTranslation()
  const [open, setOpen] = useState(false)
  return (
    <li className="flex gap-3 rounded-[10px] border border-line bg-paper p-3.5 text-sm">
      <span
        aria-hidden
        className={`tone-${toneIndex(c.name)} tone-bg flex size-9 shrink-0 items-center justify-center rounded-full font-serif font-semibold text-[#fffdf8]`}
      >
        {[...c.name.trim()][0]?.toLocaleUpperCase() ?? '?'}
      </span>
      <div className="min-w-0 flex-1">
        <p className="font-semibold">{c.name}</p>
        <InlineEdit
          value={c.name_vi ?? ''}
          empty={t('bible.noNameVi')}
          label={t('bible.editNameVi', { name: c.name })}
          disabled={saving}
          onSave={onNameVi}
        />
        <p className="text-xs text-ink-muted">
          {c.code}
          {hits !== undefined && ` · ${t('bible.lines', { count: hits })}`}
        </p>
        {c.origin === 'reference' && <FromReference evidence={c.evidence ?? []} />}
        {c.descriptor && (
          <button
            type="button"
            aria-expanded={open}
            onClick={() => setOpen(!open)}
            className={`mt-1 text-left text-ink-muted ${open ? '' : 'line-clamp-2'}`}
          >
            {c.descriptor}
          </button>
        )}
      </div>
    </li>
  )
}
