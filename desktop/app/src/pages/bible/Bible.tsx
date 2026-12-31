// Series notebook, one part at a time: people, who calls whom what, terms, style, and what comes
// from files. Approving it is the step the translation queue waits for.
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useSearch } from '@tanstack/react-router'
import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import { api, unwrap, type Schemas } from '../../api/client'
import { CheckIcon, XIcon } from '../../components/icons'
import { ReferencePanel } from '../../components/ReferencePanel'
import { TabPanel, Tabs } from '../../components/Tabs'
import { Button, ErrorBox, Loading, Page, StatusChip } from '../../components/ui'
import { VolumeCrumb } from '../../components/VolumeCrumb'
import { useVolumeJob } from '../../lib/jobs/jobs'
import { stepPrice, usePlan, useStartJob, useVid } from '../../lib/jobs/volume'
import { useEditing } from './editing'
import { Pairs } from './Pairs'
import { People } from './People'
import { AskAi, type Asking } from './AskAi'
import { ShareNotebook } from './ShareNotebook'
import { Style } from './Style'
import { Terms } from './Terms'
import { Termsets } from './Termsets'
import { useNotebook, type Notebook } from './useNotebook'

const TABS = ['people', 'pairs', 'terms', 'style', 'ask', 'files'] as const
type Tab = (typeof TABS)[number]

export function Bible() {
  const vid = useVid()
  const bible = useQuery({
    queryKey: ['volume', vid, 'bible'],
    // Only the pair tuple's typing differs in what the client returns: string[] for [a, b].
    queryFn: async () =>
      unwrap(await (await api()).GET('/api/v1/volumes/{vid}/bible', { params: { path: { vid } } })) as Schemas['BibleView'],
  })
  const review = useQuery({
    queryKey: ['volume', vid, 'address'],
    queryFn: async () =>
      unwrap(await (await api()).GET('/api/v1/volumes/{vid}/bible/address', { params: { path: { vid } } })),
  })
  // Both: which part opens first depends on the pairs that wait for review.
  if (bible.isPending || review.isPending) return <Page><Loading /></Page>
  // Only with nothing to show: a reload that fails must not take the page, and what is typed in it.
  if (!bible.data) {
    return (
      <Page>
        <ErrorBox error={bible.error} onRetry={() => void bible.refetch()} />
      </Page>
    )
  }
  return <Parts key={vid} vid={vid} view={bible.data} rows={review.data?.rows ?? []} revision={review.data?.revision} pairsError={review.error} loadError={bible.error} />
}

function Parts({
  vid,
  view,
  rows,
  revision,
  pairsError,
  loadError,
}: {
  vid: number
  view: Schemas['BibleView']
  rows: Schemas['AddressRow'][]
  revision: string | undefined // of the notebook the rows were read from
  pairsError: Error | null
  loadError: Error | null // the last reload failed: what is shown may be out of date
}) {
  const { t, i18n } = useTranslation()
  const qc = useQueryClient()
  const book = useNotebook(vid, view, revision)
  const editing = useEditing()
  const pair = useSearch({ strict: false }).pair
  const [tab, setTab] = useState<Tab>(() => (pair || rows.some((r) => r.needs_review) ? 'pairs' : 'people'))
  const [asking, setAsking] = useState<Asking>({ request: '', of: '', picked: {} }) // here: another tab must not lose it
  // How many of this volume's lines use each entry (and miss a confirmed term), nested names.
  const usage = useQuery({
    queryKey: ['volume', vid, 'usage'],
    queryFn: async () =>
      unwrap(await (await api()).GET('/api/v1/volumes/{vid}/bible/usage', { params: { path: { vid } } })),
  })
  const approve = useMutation({
    mutationFn: async () =>
      unwrap(await (await api()).POST('/api/v1/volumes/{vid}/bible/approve', { params: { path: { vid } } })),
    onSuccess: () => void qc.invalidateQueries({ queryKey: ['volume', vid] }),
  })
  const start = useStartJob(vid)
  const running = useVolumeJob(vid)
  const dismiss = useMutation({
    mutationFn: async (ids: string[]) =>
      unwrap(
        await (await api()).POST('/api/v1/volumes/{vid}/bible/pending/dismiss', {
          params: { path: { vid } },
          body: { characters: ids },
        }),
      ),
    // The pairs too: both show one revision of the notebook.
    onSuccess: () => {
      for (const part of ['bible', 'address']) void qc.invalidateQueries({ queryKey: ['volume', vid, part] })
    },
  })
  const prescanPrice = stepPrice(usePlan(vid).data, 'prescan', i18n.language)
  const people = view.bible.characters ?? []
  // Kept by the server until their scenes are redone, so leaving the page or closing the app
  // does not lose them. The job that redoes them is already the answer while it runs.
  const changed = running?.job.kind === 'bible-retranslate' ? [] : view.pending_characters
  const counts: Partial<Record<Tab, number>> = {
    people: people.length,
    pairs: rows.length,
    terms: (view.bible.glossary ?? []).length,
  }
  const hits = new Map((usage.data?.entries ?? []).filter((e) => e.kind === 'character').map((e) => [e.key, e.hits]))

  return (
    <Page className="space-y-6">
      <VolumeCrumb
        vid={vid}
        title={t('bible.title')}
        actions={
          view.approved ? (
            <StatusChip tone="done">
              <CheckIcon className="size-3.5" />
              {t('bible.approved')}
            </StatusChip>
          ) : (
            <Button
              onClick={() => approve.mutate()}
              disabled={approve.isPending || people.length === 0 || editing.dirty}
              title={editing.dirty ? t('bible.approveAfterSaving') : undefined}
              pending={approve.isPending}
            >
              {t('bible.approve')}
            </Button>
          )
        }
      />
      {loadError && <ErrorBox error={loadError} onRetry={() => void qc.invalidateQueries({ queryKey: ['volume', vid] })} />}
      {approve.isError && <ErrorBox error={approve.error} />}
      {people.length === 0 && (
        <div className="flex flex-wrap items-center gap-3 rounded-(--radius-card) bg-amber-soft px-5 py-4 text-sm text-amber">
          <span className="min-w-0 flex-1">{t('bible.noCharacters')}</span>
          <Button
            variant="ghost"
            disabled={start.isPending}
            onClick={() =>
              start.mutate({
                kind: 'prescan',
                ask: prescanPrice ? t('volume.paidAbout', { cost: prescanPrice }) : undefined,
              })
            }
          >
            {t('volume.actions.prescan')}
            {prescanPrice && <span className="font-normal text-ink-muted">{prescanPrice}</span>}
          </Button>
        </div>
      )}
      {changed.length > 0 && (
        <div className="flex flex-wrap items-center gap-3 rounded-(--radius-card) bg-amber-soft px-5 py-4 text-sm text-amber">
          <span className="min-w-0 flex-1">{t('bible.changed', { count: changed.length })}</span>
          <Button
            disabled={start.isPending}
            onClick={() => start.mutate({ kind: 'bible-retranslate', characters: changed })}
          >
            {t('bible.retranslate')}
          </Button>
          <Button variant="ghost" disabled={dismiss.isPending} onClick={() => dismiss.mutate(changed)}>
            {t('bible.keepOld')}
          </Button>
          {start.data?.already_running && <span>{t('jobs.already')}</span>}
        </div>
      )}
      {start.isError && <ErrorBox error={start.error} />}
      {dismiss.isError && <ErrorBox error={dismiss.error} />}

      <Tabs
        id="bible"
        label={t('bible.tabsLabel')}
        value={tab}
        onChange={async (next) => {
          if (next !== tab && !(await editing.go(null))) return false
          setTab(next)
          return true
        }}
        tabs={TABS.map((id) => ({
          id,
          label: counts[id] === undefined ? t(`bible.tabs.${id}`) : `${t(`bible.tabs.${id}`)} (${counts[id]})`,
        }))}
      />
      {tab === 'people' && (
        <TabPanel id="bible" tab="people">
          <People book={book} editing={editing} hits={(id) => hits.get(id)} />
        </TabPanel>
      )}
      {tab === 'pairs' && (
        <TabPanel id="bible" tab="pairs">
          {pairsError && <ErrorBox error={pairsError} />}
          {revision !== undefined && <Pairs book={book} editing={editing} rows={rows} />}
        </TabPanel>
      )}
      {tab === 'terms' && (
        <TabPanel id="bible" tab="terms">
          <Terms book={book} editing={editing} usage={usage.data} />
        </TabPanel>
      )}
      {tab === 'style' && (
        <TabPanel id="bible" tab="style">
          <Style book={book} editing={editing} />
        </TabPanel>
      )}
      {tab === 'ask' && (
        <TabPanel id="bible" tab="ask">
          <AskAi book={book} asking={asking} onAsking={setAsking} />
        </TabPanel>
      )}
      {tab === 'files' && (
        <TabPanel id="bible" tab="files">
          <ShareNotebook book={book} />
          <Termsets vid={vid} />
          <ReferencePanel vid={vid} />
        </TabPanel>
      )}
      <UndoBar key={book.undo?.revision} book={book} />
    </Page>
  )
}

/** Stays in sight wherever the list is scrolled to: what was deleted may be far down. */
function UndoBar({ book }: { book: Notebook }) {
  const { t } = useTranslation()
  const last = book.undo
  const back = useMutation({ mutationFn: book.takeBack })
  if (!last) return null
  return (
    <div
      role="status"
      className="sticky bottom-4 z-10 flex flex-wrap items-center gap-3 rounded-(--radius-card) border border-line bg-paper-raised px-5 py-3 text-sm shadow-lg max-[899px]:bottom-20"
    >
      <span className="min-w-0 flex-1">{last.text}</span>
      <Button size="sm" autoFocus disabled={back.isPending} pending={back.isPending} onClick={() => back.mutate(last)}>
        {t('bible.undo')}
      </Button>
      <Button size="icon" variant="quiet" aria-label={t('bible.dismissUndo')} onClick={book.dropUndo}>
        <XIcon className="size-4" />
      </Button>
      {back.isError && <ErrorBox error={back.error} />}
    </div>
  )
}
