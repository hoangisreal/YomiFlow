// The shelf before it has books: still loading, or none yet.
import { useTranslation } from 'react-i18next'
import { PlusIcon } from '../../components/icons'
import { Button } from '../../components/ui'

export function ShelvesSkeleton() {
  return (
    <div className="flex flex-wrap gap-x-14 gap-y-8" aria-hidden>
      {[0, 1].map((s) => (
        <div key={s}>
          <div className="shimmer mb-4 ml-2 h-6 w-40 rounded" />
          <div className="flex gap-7 border-b-[3px] border-shelf px-2 pb-3.5">
            {[0, 1, 2].map((b) => (
              <div key={b} className="shimmer cover-radius aspect-[2/3] w-[104px] md:w-[120px]" />
            ))}
          </div>
        </div>
      ))}
    </div>
  )
}

export function EmptyLibrary({ onAdd }: { onAdd: () => void }) {
  const { t } = useTranslation()
  return (
    <div className="flex flex-col items-center gap-5 py-16 text-center">
      <svg viewBox="0 0 160 110" className="w-40 text-shelf" aria-hidden>
        <rect x="34" y="22" width="22" height="78" rx="2" fill="#3E4A63" transform="rotate(-6 45 100)" />
        <rect x="62" y="16" width="20" height="84" rx="2" fill="#2F5550" />
        <rect x="86" y="26" width="24" height="74" rx="2" fill="#A35A5A" transform="rotate(8 98 100)" />
        <rect x="14" y="100" width="132" height="4" rx="2" fill="currentColor" />
      </svg>
      <div>
        <p className="text-heading">{t('library.emptyTitle')}</p>
        <p className="mt-2 max-w-sm text-ink-muted">{t('library.empty')}</p>
      </div>
      <Button onClick={onAdd}>
        <PlusIcon />
        {t('library.import')}
      </Button>
    </div>
  )
}
