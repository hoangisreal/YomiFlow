// The reader says what the notebook should say; a model writes it as changes, and nothing of them
// is saved before it is ticked here.
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useTranslation } from 'react-i18next'
import { api, ApiError, unwrap } from '../../api/client'
import { AREA, Button, ErrorBox, Loading, Panel } from '../../components/ui'
import { useJob, useVolumeJob } from '../../lib/jobs/jobs'
import { jobMessage } from '../../lib/jobs/outcome'
import { useStartJob } from '../../lib/jobs/volume'
import { usd } from '../../lib/text/format'
import { EntryPicker, type Entry } from './EntryPicker'
import type { Change, Notebook } from './useNotebook'

const MAX_REQUEST = 2000 // characters, as the core takes

/** What was typed and ticked. ``of``: the proposal the ticks belong to; the next one starts with its own. */
export interface Asking {
  request: string
  of: string
  picked: Record<string, boolean>
}

export function AskAi({
  book,
  asking,
  onAsking,
}: {
  book: Notebook
  asking: Asking
  onAsking: (now: Asking) => void
}) {
  const { request } = asking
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
  const waiting = running?.job.kind === 'notebook-suggest'
  const mine = useJob(start.data?.job_id)
  const take = useMutation({
    mutationFn: (entries: Entry[]) =>
      book.undoable(entries.flatMap((e) => e.changes as Change[]), t('bible.share.taken', { count: entries.length })),
  })
  const dismiss = useMutation({
    mutationFn: async (proposal_id: string) =>
      unwrap(
        await (await api()).DELETE('/api/v1/volumes/{vid}/bible/proposal/{proposal_id}', {
          params: { path: { ...path, proposal_id } },
        }),
      ),
    onSuccess: () => {
      take.reset()
      void qc.invalidateQueries({ queryKey: ['volume', book.vid, 'proposal'] })
    },
  })
  const proposal = seen.data?.proposal
  const picked = proposal && asking.of === proposal.id ? asking.picked : {}
  const moved = take.error instanceof ApiError && take.error.code === 'bible_changed'
  const price = seen.data?.usd ? `≈ ${usd(seen.data.usd, i18n.language)}` : null
  const ask = async () => {
    take.reset()
    dismiss.reset()
    // Asked now: the model may have been changed in Settings since the page loaded.
    const { data } = await seen.refetch()
    if (!data) return
    const { model, quota, usd: cost } = data
    const replaces = data.proposal?.entries.length && !data.proposal.dry_run ? `\n${t('bible.ask.replaces')}` : ''
    const priced = cost == null ? t('volume.estimate.unknown') : cost > 0 ? `≈ ${usd(cost, i18n.language)}` : t('flow.local')
    const first = t('bible.ask.confirm', { model, cost: priced }) + replaces
    start.mutate({
      kind: 'notebook-suggest',
      request,
      model, // the one the question names, should Settings change it meanwhile
      ask: quota
        ? t('bible.ask.confirmQuota', { model }) + replaces
        : cost == null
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
          onChange={(e) => onAsking({ ...asking, request: e.target.value })}
        />
        <div className="flex flex-wrap items-center gap-3">
          <Button variant={proposal ? 'ghost' : 'primary'} disabled={!request.trim() || !seen.data || start.isPending || running !== undefined} pending={waiting} onClick={() => void ask()}>
            {t('bible.ask.send')}
            {price && <span className="font-normal opacity-80">{price}</span>}
          </Button>
          {running && !waiting && <span className="text-ink-muted">{t('bible.ask.busy')}</span>}
        </div>
        {start.data?.already_running && !waiting && !mine && <p role="status">{t('bible.ask.busy')}</p>}
        {start.isError && <ErrorBox error={start.error} />}
        {mine && (mine.status === 'failed' || mine.status === 'cancelled') && (
          <p role="status" className="rounded-[10px] bg-rust-soft px-4 py-3 text-rust">
            {t(`jobs.status.${mine.status}`, { defaultValue: mine.status })}: {jobMessage(mine, t)}
          </p>
        )}
        {dismiss.isError && <ErrorBox error={dismiss.error} />}
        {take.isError && <ErrorBox error={moved ? new Error(t('bible.changedMeanwhile')) : take.error} />}
        {seen.isPending && <Loading />}
        {seen.isError && <ErrorBox error={seen.error} onRetry={() => void seen.refetch()} />}
        {proposal && !waiting && (
          <EntryPicker
            texts="ask"
            name={t('bible.ask.answer')}
            entries={proposal.entries}
            wanted={(e) => e.state !== 'deleted'} // what goes is ticked by hand
            picked={picked}
            onPick={(more) => onAsking({ ...asking, of: proposal.id, picked: { ...picked, ...more } })}
            take={take}
            onClose={() => dismiss.mutate(proposal.id)}
          >
            <div className="space-y-1">
              <p className="text-ink-muted">{t('bible.ask.asked', { request: proposal.request })}</p>
              {proposal.dry_run && <p>{t('bible.ask.dry')}</p>}
              {proposal.malformed > 0 && <p>{t('bible.ask.malformed', { count: proposal.malformed })}</p>}
              {proposal.answer && <p className="whitespace-pre-line">{proposal.answer}</p>}
            </div>
          </EntryPicker>
        )}
      </div>
    </Panel>
  )
}
