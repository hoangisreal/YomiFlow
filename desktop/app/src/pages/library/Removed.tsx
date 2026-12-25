import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import { api, unwrap } from '../../api/client'
import { Button, ErrorBox } from '../../components/ui'

/** "Đã gỡ": removed volumes (nothing was deleted), each with a Restore button. Hidden when empty. */
export function Removed() {
  const { t } = useTranslation()
  const qc = useQueryClient()
  const [open, setOpen] = useState(false)
  const removed = useQuery({
    queryKey: ['volumes', 'removed'],
    queryFn: async () => unwrap(await (await api()).GET('/api/v1/volumes/removed')),
  })
  const restore = useMutation({
    mutationFn: async (vid: number) =>
      unwrap(await (await api()).POST('/api/v1/volumes/{vid}/restore', { params: { path: { vid } } })),
    onSuccess: () => void qc.invalidateQueries({ queryKey: ['volumes'] }),
  })
  const rows = removed.data ?? []
  if (rows.length === 0) return null
  return (
    <section className="mt-12 border-t border-line pt-4">
      <button
        type="button"
        aria-expanded={open}
        onClick={() => setOpen(!open)}
        className="flex min-h-11 items-center gap-2 text-sm font-medium text-ink-muted hover:text-ink"
      >
        {t('library.removed', { count: rows.length })} {open ? '−' : '+'}
      </button>
      {open && (
        <ul className="mt-2 divide-y divide-line text-sm">
          {rows.map((v) => (
            <li key={v.id} className="flex flex-wrap items-center justify-between gap-3 py-2">
              <span>
                <span className="font-medium">{v.series_name}</span> · T{v.ordinal} · {v.title}
              </span>
              <Button size="sm" variant="ghost" disabled={restore.isPending} onClick={() => restore.mutate(v.id)}>
                {t('library.restore')}
              </Button>
            </li>
          ))}
        </ul>
      )}
      {restore.isError && <ErrorBox error={restore.error} />}
    </section>
  )
}
