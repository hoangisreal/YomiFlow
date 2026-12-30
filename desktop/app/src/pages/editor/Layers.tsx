import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import { api, unwrap } from '../../api/client'
import { Button, ErrorBox, Loading } from '../../components/ui'
import { originLabel } from '../../lib/text/issues'

// Review Desk layers: Source (left column) / Draft = the first valid machine text / Final = what
// is stored now. Fetched on open only; every attempt can be restored (a restore locks the line).
export function Layers({ sid, vid, current }: { sid: number; vid: number; current: string }) {
  const { t, i18n } = useTranslation()
  const qc = useQueryClient()
  const [open, setOpen] = useState(false)
  const attempts = useQuery({
    enabled: open,
    queryKey: ['segment', sid, 'attempts'],
    queryFn: async () =>
      unwrap(await (await api()).GET('/api/v1/segments/{sid}/attempts', { params: { path: { sid } } })),
  })
  const restore = useMutation({
    mutationFn: async (aid: number) =>
      unwrap(
        await (await api()).POST('/api/v1/segments/{sid}/attempts/{aid}/restore', {
          params: { path: { sid, aid } },
          body: { seen: current },
        }),
      ),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ['volume', vid] })
      void qc.invalidateQueries({ queryKey: ['segment', sid, 'attempts'] })
    },
    onError: () => void qc.invalidateQueries({ queryKey: ['volume', vid] }), // written elsewhere meanwhile
  })
  const list = attempts.data ?? []
  const draft = list.length ? list[list.length - 1] : undefined // newest first: the last is the draft
  return (
    <details className="text-xs" onToggle={(e) => setOpen(e.currentTarget.open)}>
      <summary className="cursor-pointer py-1 text-ink-muted hover:text-ink">{t('editor.layers')}</summary>
      {attempts.isPending && open && <Loading />}
      {attempts.isError && <ErrorBox error={attempts.error} />}
      {attempts.data && (
        <div className="mt-2 space-y-2 rounded-[10px] border border-line bg-paper p-3">
          <dl className="grid grid-cols-[6rem_1fr] gap-x-2 gap-y-1">
            <dt className="font-medium text-ink-muted">{t('editor.draft')}</dt>
            <dd className="whitespace-pre-wrap">{draft ? draft.text : '—'}</dd>
            <dt className="font-medium text-ink-muted">{t('editor.final')}</dt>
            <dd className="whitespace-pre-wrap">{current}</dd>
          </dl>
          {list.length > 1 && (
            <ol className="space-y-1 border-t border-line pt-2">
              {list.map((a) => (
                <li key={a.id} className="flex items-start gap-2">
                  <span className="shrink-0 text-ink-muted">
                    {/* Stored in UTC: shown in the reader's own time zone and date format. */}
                    {new Date(a.created_at).toLocaleString(i18n.language, { dateStyle: 'short', timeStyle: 'short' })} ·{' '}
                    {originLabel(a.model, a.origin, t)}
                  </span>
                  <span className="flex-1 whitespace-pre-wrap">{a.text}</span>
                  {a.text !== current && (
                    <Button variant="ghost" size="sm" onClick={() => restore.mutate(a.id)} disabled={restore.isPending}>
                      {t('editor.restore')}
                    </Button>
                  )}
                </li>
              ))}
            </ol>
          )}
          {restore.isError && <ErrorBox error={restore.error} />}
        </div>
      )}
    </details>
  )
}
