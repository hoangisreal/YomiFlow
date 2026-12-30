// The reader says what the notebook should say; a model writes it as changes, and nothing of them
// is saved before it is ticked here.
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import { api, ApiError, unwrap } from '../../api/client'
import { AREA, Button, ErrorBox, Loading, Panel } from '../../components/ui'
import { useVolumeJob } from '../../lib/jobs/jobs'
import { useStartJob } from '../../lib/jobs/volume'
import { usd } from '../../lib/text/format'
import { EntryPicker, type Entry } from './EntryPicker'
import type { Change, Notebook } from './useNotebook'

const MAX_REQUEST = 2000 // characters, as the core takes

export function AskAi({
  book,
  request,
  onRequest,
}: {
  book: Notebook
  request: string // kept by the page: another tab must not lose it
  onRequest: (text: string) => void
}) {
  const { t, i18n } = useTranslation()
  const qc = useQueryClient()
  const path = { vid: book.vid }
  // Again for every revision: the entries are what the changes would do to the notebook shown.
  const seen = useQuery({
    queryKey: ['volume', book.vid, 'proposal', book.view.revision],
    queryFn: async () => unwrap(await (await api()).GET('/api/v1/volumes/{vid}/bible/proposal', { params: { path } })),
  })
  const start = useStartJob(book.vid)
  const running = useVolumeJob(book.vid)
  const asking = running?.job.kind === 'notebook-suggest'
  // By proposal: a new answer starts with its own ticks.
  const [picks, setPicks] = useState<{ at: string; picked: Record<string, boolean> }>({ at: '', picked: {} })
  const take = useMutation({
    mutationFn: (entries: Entry[]) =>
      book.undoable(entries.flatMap((e) => e.changes as Change[]), t('bible.share.taken', { count: entries.length })),
  })
  const dismiss = useMutation({
    mutationFn: async () => unwrap(await (await api()).DELETE('/api/v1/volumes/{vid}/bible/proposal', { params: { path } })),
    onSuccess: () => {
      take.reset()
      void qc.invalidateQueries({ queryKey: ['volume', book.vid, 'proposal'] })
    },
  })
  const proposal = seen.data?.proposal
  const picked = proposal && picks.at === proposal.at ? picks.picked : {}
  const moved = take.error instanceof ApiError && take.error.code === 'bible_changed'
  const price = seen.data?.usd ? `≈ ${usd(seen.data.usd, i18n.language)}` : null
  const ask = () => {
    if (!seen.data) return
    take.reset()
    const { model, quota } = seen.data
    const first = t('bible.ask.confirm', { model, cost: price ?? t('volume.estimate.unknown') })
    start.mutate({
      kind: 'notebook-suggest',
      request,
      ask: quota
        ? t('bible.ask.confirmQuota', { model })
        : seen.data.usd == null
          ? [first, t('bible.ask.confirmUnpriced', { model })]
          : first,
    })
  }
  return (
    <Panel title={t('bible.ask.title')}>
      <div className="space-y-4 text-sm">
        <p id="ask-hint" className="text-ink-muted">{t('bible.ask.hint')}</p>
        <textarea
          className={AREA}
          rows={4}
          maxLength={MAX_REQUEST}
          aria-label={t('bible.ask.request')}
          aria-describedby="ask-hint"
          placeholder={t('bible.ask.example')}
          value={request}
          onChange={(e) => onRequest(e.target.value)}
        />
        <div className="flex flex-wrap items-center gap-3">
          <Button variant={proposal ? 'ghost' : 'primary'} disabled={!request.trim() || !seen.data || start.isPending || running !== undefined} pending={asking} onClick={ask}>
            {t('bible.ask.send')}
            {price && <span className="font-normal opacity-80">{price}</span>}
          </Button>
          {running && !asking && <span className="text-ink-muted">{t('bible.ask.busy')}</span>}
        </div>
        {start.isError && <ErrorBox error={start.error} />}
        {dismiss.isError && <ErrorBox error={dismiss.error} />}
        {take.isError && <ErrorBox error={moved ? new Error(t('bible.share.changedMeanwhile')) : take.error} />}
        {seen.isPending && <Loading />}
        {seen.isError && <ErrorBox error={seen.error} onRetry={() => void seen.refetch()} />}
        {proposal && !asking && (
          <EntryPicker
            texts="ask"
            name={t('bible.ask.answer')}
            entries={proposal.entries}
            wanted={(e) => e.state !== 'deleted'} // what goes is ticked by hand
            picked={picked}
            onPick={(more) => setPicks({ at: proposal.at, picked: { ...picked, ...more } })}
            take={take}
            onClose={() => dismiss.mutate()}
          >
            <div className="space-y-1">
              <p className="text-ink-muted">{t('bible.ask.asked', { request: proposal.request })}</p>
              {proposal.dry_run && <p>{t('bible.ask.dry')}</p>}
              {proposal.answer && <p className="whitespace-pre-line">{proposal.answer}</p>}
            </div>
          </EntryPicker>
        )}
      </div>
    </Panel>
  )
}
