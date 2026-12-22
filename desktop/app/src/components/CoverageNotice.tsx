// Chapter files the import could not (fully) read stay in English in the exported book: the
// command line prints this at import, the app shows it on the volume for as long as it is true.
import { useTranslation } from 'react-i18next'
import type { Schemas } from '../api/client'

const SHOWN = 5

export function CoverageNotice({ documents }: { documents: Schemas['UncoveredDocument'][] }) {
  const { t } = useTranslation()
  if (documents.length === 0) return null
  const rest = documents.length - SHOWN
  return (
    <div role="status" className="space-y-1 text-sm text-amber">
      <p>{t('volume.uncovered', { count: documents.length })}</p>
      <ul className="list-disc pl-5 text-xs">
        {documents.slice(0, SHOWN).map((d) => (
          <li key={d.doc} className="break-all">
            {d.total > 0
              ? t('volume.uncoveredPart', { doc: d.doc, percent: Math.max(1, Math.round((100 * d.missing) / d.total)) })
              : t('volume.uncoveredFile', { doc: d.doc })}
          </li>
        ))}
        {rest > 0 && <li>{t('volume.uncoveredMore', { count: rest })}</li>}
      </ul>
    </div>
  )
}
