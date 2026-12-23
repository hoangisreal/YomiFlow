import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import { api, unwrap } from '../../api/client'
import { Button, ErrorBox, Panel } from '../../components/ui'
import { useConfirm } from '../../lib/ui/confirm'
import { FIELD } from './InlineEdit'

/** The series' style note and the genre templates that fill it (replace, or append below). */
export function StyleNotes({
  vid,
  notes,
  revision,
  stale,
}: {
  vid: number
  notes: string
  revision: string
  stale: boolean
}) {
  const { t } = useTranslation()
  const qc = useQueryClient()
  const confirm = useConfirm()
  const [pick, setPick] = useState('')
  const presets = useQuery({
    queryKey: ['style-presets'],
    queryFn: async () => unwrap(await (await api()).GET('/api/v1/style-presets')),
  })
  const chosen = presets.data?.find((p) => p.name === pick)
  const apply = useMutation({
    mutationFn: async (mode: 'replace' | 'append') => {
      if (mode === 'replace' && notes.trim() && !(await confirm(t('bible.presetReplaceAsk')))) return null
      return unwrap(
        await (await api()).POST('/api/v1/volumes/{vid}/style-presets/{name}/apply', {
          params: { path: { vid, name: pick } },
          body: { mode, revision },
        }),
      )
    },
    // The whole volume: the address review carries the same bible revision, which just changed.
    onSuccess: () => void qc.invalidateQueries({ queryKey: ['volume', vid] }),
  })
  // Until the new revision is back, a second apply would send the old one (409).
  const off = !pick || apply.isPending || stale
  return (
    <Panel title={t('bible.styleNotes')}>
      {notes.trim() ? (
        <p className="text-reading-vi whitespace-pre-wrap">{notes}</p>
      ) : (
        <p className="text-sm text-ink-muted">{t('bible.noStyleNotes')}</p>
      )}
      <div className="mt-4 flex flex-wrap items-center gap-2 border-t border-line pt-4 text-sm">
        <select aria-label={t('bible.preset')} value={pick} onChange={(e) => setPick(e.target.value)} className={FIELD}>
          <option value="">{t('bible.presetPick')}</option>
          {presets.data?.map((p) => (
            <option key={p.name} value={p.name}>
              {p.label}
              {p.builtin ? '' : ` (${t('bible.presetMine')})`}
            </option>
          ))}
        </select>
        <Button variant="ghost" disabled={off} onClick={() => apply.mutate('replace')}>
          {t('bible.presetReplace')}
        </Button>
        <Button variant="ghost" disabled={off} onClick={() => apply.mutate('append')}>
          {t('bible.presetAppend')}
        </Button>
      </div>
      {chosen && <p className="mt-2 text-xs whitespace-pre-wrap text-ink-muted">{chosen.text}</p>}
      {presets.isError && <ErrorBox error={presets.error} />}
      {apply.isError && <ErrorBox error={apply.error} />}
    </Panel>
  )
}
