import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import { api, unwrap } from '../../api/client'
import { Button, ErrorBox } from '../../components/ui'
import { useConfirm } from '../../lib/ui/confirm'
import { FIELD } from './InlineEdit'

/** Shared CSV glossaries in the data folder: import only adds what this series lacks. */
export function Termsets({ vid }: { vid: number }) {
  const { t } = useTranslation()
  const qc = useQueryClient()
  const confirm = useConfirm()
  const [pick, setPick] = useState('')
  const [name, setName] = useState('')
  const sets = useQuery({
    queryKey: ['termsets'],
    queryFn: async () => unwrap(await (await api()).GET('/api/v1/termsets')),
  })
  const doImport = useMutation({
    mutationFn: async () =>
      unwrap(
        await (await api()).POST('/api/v1/volumes/{vid}/termsets/{name}/import', { params: { path: { vid, name: pick } } }),
      ),
    onSuccess: () => void qc.invalidateQueries({ queryKey: ['volume', vid] }),
  })
  // Same normalisation as the server's termset_path (removesuffix(".csv") then strip), so the
  // overwrite check compares the file the server will really write.
  const cleanName = (name.endsWith('.csv') ? name.slice(0, -4) : name).trim()
  const doExport = useMutation({
    mutationFn: async () => {
      const name = cleanName
      const exists = sets.data?.some((s) => s.name === name)
      if (exists && !(await confirm(t('bible.termsetOverwriteAsk', { name })))) return null
      return unwrap(
        await (await api()).POST('/api/v1/volumes/{vid}/termsets/{name}/export', {
          params: { path: { vid, name }, query: { overwrite: Boolean(exists) } },
        }),
      )
    },
    onSuccess: (r) => {
      if (!r) return
      setName('')
      void qc.invalidateQueries({ queryKey: ['termsets'] })
    },
  })
  return (
    <div className="mt-4 space-y-2 border-t border-line pt-4 text-sm">
      <p className="text-xs font-medium tracking-wider text-ink-muted uppercase">{t('bible.termsets')}</p>
      <div className="flex flex-wrap items-center gap-2">
        <select aria-label={t('bible.termsetPick')} value={pick} onChange={(e) => setPick(e.target.value)} className={FIELD}>
          <option value="">{t('bible.termsetPick')}</option>
          {sets.data?.map((s) => (
            <option key={s.name} value={s.name} disabled={s.entries < 0}>
              {s.name} · {s.entries < 0 ? t('bible.termsetBroken') : t('bible.termsetEntries', { count: s.entries })}
            </option>
          ))}
        </select>
        <Button variant="ghost" disabled={!pick || doImport.isPending} onClick={() => doImport.mutate()}>
          {t('bible.termsetImport')}
        </Button>
        <span className="mx-2 text-line" aria-hidden>
          |
        </span>
        <input aria-label={t('bible.termsetName')} placeholder={t('bible.termsetName')} value={name} onChange={(e) => setName(e.target.value)} className={`${FIELD} w-40`} />
        <Button variant="ghost" disabled={!name.trim() || doExport.isPending} onClick={() => doExport.mutate()}>
          {t('bible.termsetExport')}
        </Button>
      </div>
      {doImport.data && (
        <p>{t('bible.termsetImported', { added: doImport.data.added.length, skipped: doImport.data.skipped.length })}</p>
      )}
      {doExport.data && <p>{t('bible.termsetExported', { name: doExport.data.name, count: doExport.data.entries })}</p>}
      {(sets.isError || doImport.isError || doExport.isError) && (
        <ErrorBox error={sets.error ?? doImport.error ?? doExport.error} />
      )}
      <p className="text-xs text-ink-muted">{t('bible.termsetHint')}</p>
    </div>
  )
}
