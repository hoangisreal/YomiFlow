// Volume page over the one-button pipeline (ADR-0013): the cover
// on the left; on the right the title, a five-step stepper, the one next step, cost and export,
// and the contents. The next-step panel changes with the book's state: before (one button,
// one cost question), running (honest progress, spent vs cap) and done (what it cost,
// the file, the few lines worth a look). Rarer per-step actions sit behind "More actions".
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Link, useNavigate } from '@tanstack/react-router'
import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import { api, unwrap } from '../../api/client'
import { BookCover } from '../../components/BookCover'
import { CoverageNotice } from '../../components/CoverageNotice'
import { ArrowLeftIcon } from '../../components/icons'
import { ResetDialog } from '../../components/ResetDialog'
import { ReviewReportCard } from '../../components/ReviewReportCard'
import { Button, ErrorBox, Loading, Overline, Page, Panel } from '../../components/ui'
import { useConfirm } from '../../lib/ui/confirm'
import { useCoverUrl } from '../../lib/ui/cover'
import { doneKind, written } from '../../lib/jobs/finished'
import { useVolumeJob } from '../../lib/jobs/jobs'
import { firstMode, planMode, usePlan, useVid, type RunMode } from '../../lib/jobs/volume'
import { isUnsaved, useDrafts, useLeaveGuard } from '../editor/drafts'
import { Contents } from './Contents'
import { EstimatePanel } from './EstimatePanel'
import { ExportActions } from './ExportActions'
import { Finished } from './Finished'
import { Running } from './Running'
import { Start } from './Start'
import { Stepper } from './Stepper'
import type { Summary } from './plan'

export function Volume() {
  const { t } = useTranslation()
  const vid = useVid()
  const job = useVolumeJob(vid)
  const [chosen, setMode] = useState<RunMode | null>(null)
  const summary = useQuery({
    queryKey: ['volume', vid, 'summary'],
    queryFn: async () =>
      unwrap(await (await api()).GET('/api/v1/volumes/{vid}', { params: { path: { vid } } })),
  })
  const mode = chosen ?? firstMode(summary.data?.jobs ?? [])
  // A running automatic job keeps the page on the automatic plan after a reload.
  const plan = usePlan(vid, planMode(job?.job.kind, mode))
  const bible = useQuery({
    queryKey: ['volume', vid, 'bible'],
    queryFn: async () =>
      unwrap(await (await api()).GET('/api/v1/volumes/{vid}/bible', { params: { path: { vid } } })),
  })
  // Quick fixes typed and not saved: here, as a job takes the list of findings off the page.
  const [drafts, setDraft] = useDrafts()
  useLeaveGuard([...drafts.values()].filter(isUnsaved).length)
  if (summary.isPending) return <Page><Loading /></Page>
  if (summary.isError) {
    return (
      <Page>
        <ErrorBox error={summary.error} onRetry={() => void summary.refetch()} />
      </Page>
    )
  }
  const s = summary.data
  const v = s.volume
  const finished = doneKind(s) !== null
  const characters = bible.data?.bible.characters?.length

  return (
    <Page>
      <Link
        to="/"
        className="-ml-3 inline-flex h-11 items-center gap-2 rounded-full px-3 text-sm text-ink-muted hover:bg-paper-sunk hover:text-ink"
      >
        <ArrowLeftIcon />
        {t('library.title')}
      </Link>
      {/* Grid keeps cover + overview side by side even inside a ~944px window (sidebar 220px leaves
          ~684px content width, where the older flex-wrap basis wrapped underneath the cover). */}
      <div className="mt-4 grid gap-8 max-md:justify-items-center md:grid-cols-[164px_minmax(0,1fr)] lg:grid-cols-[232px_minmax(0,1fr)] lg:gap-12">
        <CoverColumn s={s} busy={Boolean(job)} />
        <div className="flex min-w-0 animate-rise flex-col gap-5 stagger-1 max-md:w-full">
          <div>
            <Overline>
              {v.series_name} · {t('cover.volume', { n: v.ordinal })}
            </Overline>
            <h1 className="mt-1 text-title">{v.title}</h1>
            <p className="mt-2 text-sm text-ink-muted">
              {t('volume.meta', {
                source: t(`volume.sourceLang.${v.source_lang === 'ja' ? 'ja' : 'en'}`),
                chapters: s.chapters.length,
                segments: s.segments,
              })}
              {characters !== undefined && ` · ${t('volume.characters', { count: characters })}`}
            </p>
          </div>
          <CoverageNotice documents={s.uncovered} />
          {!job && <Stepper s={s} job={job} plan={plan.data} />}
          {job ? (
            <Running job={job} />
          ) : finished ? (
            <Finished s={s} drafts={drafts} setDraft={setDraft} />
          ) : (
            <Start s={s} plan={plan} mode={mode} onModeChange={setMode} />
          )}
          {!job && (
            <p className="text-sm text-ink-muted tabular-nums">
              {t('volume.progress', { done: s.translated, total: s.segments })}
            </p>
          )}
          {finished ? (
            <>
              {/* The book comes first: the card's EPUB button above leads here. */}
              <div id="export" className="scroll-mt-6">
                <Panel title={t('volume.export')}>
                  <ExportActions key={v.id} s={s} primary />
                </Panel>
              </div>
              <ReviewReportCard
                vid={v.id}
                busy={Boolean(job)}
                estimateUsd={plan.data?.step_usd?.['auto-review']}
              />
            </>
          ) : (
            <div className={`grid gap-4 ${written(s) > 0 ? 'min-[1200px]:grid-cols-2' : ''}`}>
              <EstimatePanel plan={plan} />
              {/* Nothing translated: the export would be the original book. */}
              {written(s) > 0 && (
                <Panel title={t('volume.export')}>
                  <ExportActions key={v.id} s={s} />
                </Panel>
              )}
            </div>
          )}
          <Contents s={s} busy={Boolean(job)} />
          <SubLinks vid={v.id} issues={s.open_issues} />
        </div>
      </div>
    </Page>
  )
}

/** Left column: the hero cover (it grows out of the shelf, §7), its source, and removal. */
function CoverColumn({ s, busy }: { s: Summary; busy: boolean }) {
  const { t } = useTranslation()
  const confirm = useConfirm()
  const qc = useQueryClient()
  const navigate = useNavigate()
  const v = s.volume
  const [resetting, setResetting] = useState(false)
  const cover = useCoverUrl(v.id, v.source_sha256, 'large')
  const remove = useMutation({
    mutationFn: async () =>
      unwrap(await (await api()).DELETE('/api/v1/volumes/{vid}', { params: { path: { vid: v.id } } })),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ['volumes'] })
      void navigate({ to: '/' })
    },
  })
  return (
    <div className="flex w-[164px] shrink-0 flex-col gap-3 max-md:items-center lg:w-[232px]">
      <BookCover volumeId={v.id} bookHash={v.source_sha256} seriesName={v.series_name} ordinal={v.ordinal} size="hero" className="vt-cover" />
      {cover.data && <p className="text-xs text-ink-muted">{t('cover.fromEpub')}</p>}
      <div className="flex flex-col items-start max-md:items-center">
        <Button variant="quiet" size="sm" className="-ml-3.5" disabled={busy} onClick={() => setResetting(true)}>
          {t('reset.open')}
        </Button>
        <Button
          variant="quietDanger"
          size="sm"
          className="-ml-3.5"
          disabled={busy || remove.isPending}
          onClick={() => void confirm(t('library.removeConfirm')).then((ok) => ok && remove.mutate())}
        >
          {t('library.remove')}
        </Button>
      </div>
      {remove.isError && <ErrorBox error={remove.error} />}
      {resetting && (
        <ResetDialog
          title={t('reset.titleBook', { title: v.title })}
          volumes={[v.id]}
          onClose={() => setResetting(false)}
        />
      )}
    </div>
  )
}

/** §5.2.6: the volume's other screens as quiet text tabs. */
function SubLinks({ vid, issues }: { vid: number; issues: number }) {
  const { t } = useTranslation()
  const tab = 'inline-flex h-11 items-center text-sm font-medium text-moss underline-offset-4 hover:underline'
  const params = { vid: String(vid) }
  return (
    <nav aria-label={t('volume.pages')} className="flex flex-wrap gap-x-6 border-t border-line pt-2">
      <Link className={tab} to="/v/$vid/bible" params={params}>
        {t('volume.bible')}
      </Link>
      <Link className={tab} to="/v/$vid/editor" params={params}>
        {t('volume.editor')}
      </Link>
      <Link className={tab} to="/v/$vid/inbox" params={params}>
        {t('volume.inboxCount', { count: issues })}
      </Link>
      <Link className={tab} to="/v/$vid/tools" params={params}>
        {t('tools.title')}
      </Link>
    </nav>
  )
}
