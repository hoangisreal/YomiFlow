import { useTranslation } from 'react-i18next'
import type { Typo } from './typo'

export function TypoPanel({ typo, onChange }: { typo: Typo; onChange: (t: Typo) => void }) {
  const { t } = useTranslation()
  const opt = (key: keyof Typo, values: Typo[keyof Typo][]) => (
    <div className="flex items-center gap-2">
      <span className="w-20 text-ink-muted">{t(`reader.typo.${key}`)}</span>
      {values.map((v) => (
        <button
          key={v}
          type="button"
          aria-pressed={typo[key] === v}
          onClick={() => onChange({ ...typo, [key]: v })}
          className={`h-8 rounded-full border px-3 whitespace-nowrap transition-colors duration-150 ${typo[key] === v ? 'border-moss bg-moss text-on-moss' : 'border-line hover:bg-paper-sunk'}`}
        >
          {t(`reader.typo.${String(v)}`)}
        </button>
      ))}
    </div>
  )
  return (
    <div className="absolute right-0 z-20 mt-2 w-max animate-pop space-y-2 rounded-(--radius-card) border border-line bg-paper-raised p-4 text-sm shadow-lg">
      {opt('size', ['s', 'm', 'l', 'xl'])}
      {opt('leading', ['tight', 'normal', 'loose'])}
      {opt('font', ['serif', 'sans'])}
    </div>
  )
}
