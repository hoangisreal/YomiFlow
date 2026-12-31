// Issue tools shared by the volume's done screen and the full inbox: which style checks run for
// the series, and "always keep as is" for English a line should keep (test report 2026-12-15:
// the inbox the done screen links to had neither).
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Link } from '@tanstack/react-router'
import type { IssueItem } from '../lib/text/issuePage'
import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import { api, unwrap } from '../api/client'
import { BOX, Button, ErrorBox } from './ui'

export const LINK = 'font-medium text-moss underline-offset-4 hover:underline'

/** Which style checks run for this series: a reader whose series is full of English song titles
 *  switches "leftover English" off once instead of ignoring it line by line. */
export function QaRules({ vid }: { vid: number }) {
  const { t } = useTranslation()
  const qc = useQueryClient()
  const key = ['volume', vid, 'qa-rules']
  const rules = useQuery({
    queryKey: key,
    queryFn: async () =>
      unwrap(await (await api()).GET('/api/v1/volumes/{vid}/qa-rules', { params: { path: { vid } } })),
  })
  const toggle = useMutation({
    mutationFn: async ({ code, on }: { code: string; on: boolean }) =>
      unwrap(await (await api()).PUT('/api/v1/volumes/{vid}/qa-rules/{code}', { params: { path: { vid, code } }, body: { on } })),
    onSuccess: (data) => {
      qc.setQueryData(key, data)
      void qc.invalidateQueries({ queryKey: ['volume', vid] })
    },
  })
  const off = (rules.data ?? []).filter((r) => !r.on).length
  return (
    <details className="text-sm">
      <summary className={`${LINK} cursor-pointer`}>{off ? t('flow.rules.titleOff', { count: off }) : t('flow.rules.title')}</summary>
      <p className="mt-2 text-ink-muted">{t('flow.rules.hint')}</p>
      {rules.isError && <ErrorBox error={rules.error} />}
      {toggle.isError && <ErrorBox error={toggle.error} />}
      <ul className="mt-2 grid gap-x-6 gap-y-1.5 sm:grid-cols-2">
        {(rules.data ?? []).map((r) => (
          <li key={r.code}>
            <label className="flex items-center gap-2">
              <input
                type="checkbox"
                className="size-4 accent-moss"
                checked={r.on}
                disabled={toggle.isPending}
                onChange={(e) => toggle.mutate({ code: r.code, on: e.target.checked })}
              />
              {t(`flow.rules.codes.${r.code}`, { defaultValue: r.code })}
            </label>
          </li>
        ))}
      </ul>
    </details>
  )
}

/** The "keep as is" form: teaches the notebook the phrase, so neither QA nor the AI touches it. */
export function KeepForm({ vid, id, initial, onDone }: { vid: number; id: number; initial: string; onDone: () => void }) {
  const { t } = useTranslation()
  const qc = useQueryClient()
  const [keep, setKeep] = useState(initial)
  const teach = useMutation({
    mutationFn: async (phrase: string) =>
      unwrap(await (await api()).POST('/api/v1/volumes/{vid}/keep', { params: { path: { vid } }, body: { phrase } })),
    onSuccess: () => {
      onDone()
      void qc.invalidateQueries({ queryKey: ['volume', vid] })
    },
  })
  return (
    <form
      className="mt-3 flex flex-wrap items-center gap-2 rounded-[10px] bg-paper-sunk p-3"
      onSubmit={(e) => {
        e.preventDefault()
        if (keep.trim()) teach.mutate(keep.trim())
      }}
    >
      <label className="w-full text-ink-muted" htmlFor={`keep-${id}`}>
        {t('flow.keepLabel')}
      </label>
      <input id={`keep-${id}`} className={`min-w-56 flex-1 ${BOX}`} value={keep} onChange={(e) => setKeep(e.target.value)} />
      <Button size="sm" type="submit" disabled={!keep.trim() || teach.isPending}>
        {t('flow.keepSave')}
      </Button>
      {teach.isError && <ErrorBox error={teach.error} />}
    </form>
  )
}

export function PairEvidence({ vid, item }: { vid: number; item: IssueItem }) {
  const { t } = useTranslation()
  return item.address?.map(row => (
    <span key={row.key} className="mt-2 block text-sm">
      <span className="block text-ink-muted">{t('bible.related', { related: row.related, flagged: row.flagged })}</span>
      <Link className="block text-reading-vi hover:underline" to="/v/$vid/editor" params={{ vid: String(vid) }}
        search={{ chapter: row.chapter_id, segment: row.segment_id }}>{row.example}</Link>
      <Link className={LINK} to="/v/$vid/bible" params={{ vid: String(vid) }} search={{ pair: row.key }}>
        {t('bible.inspectPair')}
      </Link>
    </span>
  ))
}
