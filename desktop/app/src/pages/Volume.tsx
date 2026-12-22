// Volume page over the one-button pipeline (ADR-0013): the cover
// on the left; on the right the title, a five-step stepper, the one next step, cost and export,
// and the contents. The next-step panel changes with the book's state: before (one button,
// one cost question), running (honest progress, spent vs cap) and done (what it cost,
// the file, the few lines worth a look). Rarer per-step actions sit behind "More actions".
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Link, useNavigate } from '@tanstack/react-router'
import type { TFunction } from 'i18next'
import { useState, type ReactNode } from 'react'
import { useTranslation } from 'react-i18next'
import { api, unwrap, type Schemas } from '../api/client'
import { BookCover } from '../components/BookCover'
import { CoverageNotice } from '../components/CoverageNotice'
import { ExportStylePanel } from '../components/ExportStylePanel'
import { ArrowLeftIcon, CheckIcon, ChevronDownIcon } from '../components/icons'
import { KeepForm, LINK, QaRules } from '../components/IssueTools'
import { NotConnected } from '../components/NotConnected'
import { ReviewReportCard } from '../components/ReviewReportCard'
import { AREA, Button, ErrorBox, INPUT, Loading, Overline, Page, Panel, Progress, StatusChip } from '../components/ui'
import { useConfirm } from '../lib/confirm'
import { costQuestions } from '../lib/costQuestion'
import { useCoverUrl } from '../lib/cover'
import { getExportStyle, NEUTRAL_STYLE, runStyledExport, type ExportStyle } from '../lib/features'
import { checksCut, doneKind, written } from '../lib/finished'
import { saveExport } from '../lib/download'
import { inDesktop } from '../lib/desktop'
import { duration, percent, usd } from '../lib/format'
import { useJustEnded, useStopJob, useVolumeJob, type JobEvent } from '../lib/jobs'
import { finishedNotice, jobMessage, needsReview, stoppedOnErrors } from '../lib/outcome'
import { progressText, STEP_MESSAGE } from '../lib/progress'
import { dropIssue, issuePageKey, useIssuePage, type IssueFilter, type IssueItem, type IssuePage } from '../lib/issuePage'
import { readableIssueMessage, suggestKeep, TEACHABLE } from '../lib/issues'
import { plainChapterTitle, stepPrice, usePlan, useStartJob, useVid } from '../lib/volume'

const STEP_KEYS = ['prescan', 'translate', 'pronoun-fix', 'refine', 'qa'] as const
// The steps of a trial chapter (pipeline.SAMPLE_STEPS); kinds whose message counts steps.
const SAMPLE_KEYS: readonly (typeof STEP_KEYS)[number][] = ['prescan', 'translate', 'qa']
const STAGED = new Set(['pipeline', 'sample'])
const TOC_SHOWN = 12

type Summary = Schemas['VolumeSummary']
type Plan = Schemas['PipelinePlan']

export function Volume() {
  const { t } = useTranslation()
  const vid = useVid()
  const job = useVolumeJob(vid)
  const summary = useQuery({
    queryKey: ['volume', vid, 'summary'],
    queryFn: async () =>
      unwrap(await (await api()).GET('/api/v1/volumes/{vid}', { params: { path: { vid } } })),
  })
  const plan = usePlan(vid)
  const bible = useQuery({
    queryKey: ['volume', vid, 'bible'],
    queryFn: async () =>
      unwrap(await (await api()).GET('/api/v1/volumes/{vid}/bible', { params: { path: { vid } } })),
  })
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
  const finished = s.segments > 0 && written(s) >= s.segments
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
          <Stepper s={s} job={job} plan={plan.data} />
          {job ? <Running job={job} plan={plan.data} /> : finished ? <Finished s={s} /> : <Start s={s} plan={plan} />}
          <div>
            <p className="text-sm text-ink-muted tabular-nums">{t('volume.progress', { done: s.translated, total: s.segments })}</p>
            {/* A pipeline or trial shows its progress line in Running already. */}
            {job && !STAGED.has(job.job.kind) && job.job.message && <p className="text-sm text-amber">{jobMessage(job.job, t)}</p>}
          </div>
          {finished ? (
            <>
              <ReviewReportCard
                vid={v.id}
                busy={Boolean(job)}
                estimateUsd={plan.data?.step_usd?.['auto-review']}
              />
              <Panel title={t('volume.export')}>
                <ExportActions key={v.id} s={s} primary />
              </Panel>
            </>
          ) : (
            <div className="grid gap-4 md:grid-cols-2">
              <EstimatePanel plan={plan} />
              <Panel title={t('volume.export')}>
                <ExportActions key={v.id} s={s} />
              </Panel>
            </div>
          )}
          <Contents s={s} />
          <SubLinks vid={v.id} issues={s.open_issues} />
        </div>
      </div>
    </Page>
  )
}


function money(v: number | null | undefined, lang: string): string {
  return v === null || v === undefined ? '—' : usd(v, lang)
}

/** The cost as a range, the time, the cap: what the start button and its question quote. */
function planWords(p: Plan | undefined, t: TFunction, lang: string) {
  const priced = p && p.low_usd !== null && p.high_usd !== null
  // A local model or a free one costs nothing: say so rather than "0 US$–0 US$".
  const nothing = p?.local ? t('flow.local') : priced && p.high_usd === 0 ? t('flow.free') : null
  const range = nothing ?? (priced ? `${money(p.low_usd, lang)}–${money(p.high_usd, lang)}` : t('flow.unpriced'))
  const time = p ? `${duration(p.low_minutes * 60, t)}–${duration(p.high_minutes * 60, t)}` : ''
  const cap = p?.cap_usd ? money(p.cap_usd, lang) : null
  const trialPriced = p && p.sample_low_usd != null && p.sample_high_usd != null
  const trial = nothing ?? (trialPriced ? `${money(p.sample_low_usd, lang)}–${money(p.sample_high_usd, lang)}` : t('flow.unpriced'))
  return { range, time, cap, trial }
}

/** Left column: the hero cover (it grows out of the shelf, §7), its source, and removal. */
function CoverColumn({ s, busy }: { s: Summary; busy: boolean }) {
  const { t } = useTranslation()
  const confirm = useConfirm()
  const qc = useQueryClient()
  const navigate = useNavigate()
  const v = s.volume
  const cover = useCoverUrl(v.id)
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
      <BookCover volumeId={v.id} seriesName={v.series_name} ordinal={v.ordinal} size="hero" className="vt-cover" />
      {cover.data && <p className="text-xs text-ink-muted">{t('cover.fromEpub')}</p>}
      <div>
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
    </div>
  )
}

/** Which of the five steps is current (index 5 = all done) and its %, when one is known. */
function stepState(s: Summary, job: JobEvent | undefined, plan: Plan | undefined): { current: number; pct: number | null } {
  const translatePct = percent(written(s), s.segments)
  if (job && STAGED.has(job.job.kind)) {
    // "n/total Step: …" counts the job's own steps: a trial runs three of the five.
    const m = STEP_MESSAGE.exec(job.job.message)
    const keys = job.job.kind === 'sample' ? SAMPLE_KEYS : STEP_KEYS
    const current = STEP_KEYS.indexOf(keys[m ? Number(m[1]) - 1 : 0] ?? 'prescan')
    return { current, pct: STEP_KEYS[current] === 'translate' ? translatePct : null }
  }
  const idx = job ? STEP_KEYS.indexOf(job.job.kind as (typeof STEP_KEYS)[number]) : -1
  if (job && idx >= 0) return { current: idx, pct: Math.round(job.job.progress * 100) }
  if (s.segments > 0 && written(s) >= s.segments) return { current: STEP_KEYS.length, pct: null }
  if (written(s) > 0) return { current: 1, pct: translatePct }
  const read = plan?.needs_prescan === false || s.volume.status === 'prescanned'
  return read ? { current: 1, pct: 0 } : { current: 0, pct: null }
}

/** §4.7: five equal columns (a vertical list under 768px), the current step in amber. */
function Stepper({ s, job, plan }: { s: Summary; job: JobEvent | undefined; plan: Plan | undefined }) {
  const { t } = useTranslation()
  const { current, pct } = stepState(s, job, plan)
  return (
    <ol aria-label={t('volume.stepsLabel')} className="grid gap-1.5 max-md:gap-2 md:grid-cols-5">
      {STEP_KEYS.map((key, i) => {
        const label = t(`flow.steps.${key}`)
        const done = i < current
        const now = i === current
        return (
          <li
            key={key}
            aria-current={now ? 'step' : undefined}
            className="flex flex-col gap-2 max-md:flex-row max-md:items-center max-md:gap-3"
          >
            {now ? (
              pct === null ? (
                <progress
                  value={30}
                  max={100}
                  aria-hidden
                  className="progress-bar h-1.5 animate-breathe text-amber max-md:hidden"
                />
              ) : (
                <Progress value={pct} tone="running" thick className="max-md:hidden" />
              )
            ) : (
              <span aria-hidden className={`block h-1.5 rounded-full max-md:hidden ${done ? 'bg-moss' : 'bg-shelf'}`} />
            )}
            <span aria-hidden className={`size-2 shrink-0 rounded-full md:hidden ${done ? 'bg-moss' : now ? 'bg-amber' : 'bg-shelf'}`} />
            <span
              className={`flex items-center gap-1 text-xs leading-[18px] ${done ? 'text-moss' : now ? 'font-semibold text-amber' : 'text-ink-muted'}`}
            >
              {done && <CheckIcon className="size-3.5 shrink-0" />}
              {now && pct !== null ? `${label} · ${pct}%` : label}
            </span>
          </li>
        )
      })}
    </ol>
  )
}

/** §4.8 frame: what comes next on the left, its action on the right, rarer actions under it. */
function NextStepPanel({ title, lines, action, more }: { title: ReactNode; lines?: ReactNode; action?: ReactNode; more?: ReactNode }) {
  const { t } = useTranslation()
  return (
    <Panel>
      <div className="flex flex-wrap items-center justify-between gap-x-6 gap-y-4">
        <div className="min-w-0 flex-1 basis-64">
          <p className="text-xs text-ink-muted">{t('volume.nextStep')}</p>
          <p className="mt-0.5 text-[17px] leading-6 font-semibold">{title}</p>
          {lines && <div className="mt-1 space-y-0.5 text-sm text-ink-muted">{lines}</div>}
        </div>
        {action && <div className="flex flex-wrap items-center gap-2">{action}</div>}
      </div>
      {more}
    </Panel>
  )
}

/** "More actions" (§4.8): a disclosure, so it needs no focus trap and works by keyboard. */
function MoreActions({ children }: { children: ReactNode }) {
  const { t } = useTranslation()
  return (
    <details className="group mt-4 border-t border-line pt-3">
      <summary className="inline-flex h-9 cursor-pointer list-none items-center gap-1.5 rounded-full px-3.5 text-[13px] font-medium text-ink-muted hover:bg-paper-sunk hover:text-ink [&::-webkit-details-marker]:hidden">
        {t('volume.more')}
        <ChevronDownIcon className="size-4 transition-transform duration-150 group-open:rotate-180" />
      </summary>
      <div className="mt-3 flex flex-wrap items-center gap-2">{children}</div>
    </details>
  )
}

/** The per-step actions of the earlier design, for readers who want control. */
function StepActions({ s, disabled }: { s: Summary; disabled: boolean }) {
  const { t, i18n } = useTranslation()
  const start = useStartJob(s.volume.id)
  const plan = usePlan(s.volume.id).data
  return (
    <>
      {STEP_KEYS.map((kind) => {
        // A paid step says what it costs on the button and in its question.
        const price = stepPrice(plan, kind, i18n.language)
        return (
          <Button
            key={kind}
            variant="ghost"
            size="sm"
            disabled={disabled || start.isPending}
            onClick={() => start.mutate({ kind, ask: price ? t('volume.paidAbout', { cost: price }) : undefined })}
          >
            {t(`volume.actions.${kind}`)}
            {price && <span className="font-normal text-ink-muted">{price}</span>}
          </Button>
        )
      })}
      <Link
        to="/v/$vid/tools"
        params={{ vid: String(s.volume.id) }}
        className="inline-flex h-9 items-center rounded-full px-3.5 text-[13px] font-medium text-moss hover:bg-paper-sunk"
      >
        {t('tools.title')}
      </Link>
      <Link
        to="/v/$vid/compare"
        params={{ vid: String(s.volume.id) }}
        className="inline-flex h-9 items-center rounded-full px-3.5 text-[13px] font-medium text-moss hover:bg-paper-sunk"
      >
        {t('flow.compare')}
      </Link>
      {start.isError && <ErrorBox error={start.error} />}
    </>
  )
}

/** Before the run: one button, the cost as a range, the cap, and one question before anything is paid. */
function Start({ s, plan }: { s: Summary; plan: ReturnType<typeof usePlan> }) {
  const { t, i18n } = useTranslation()
  const vid = s.volume.id
  const start = useStartJob(vid)
  const [review, setReview] = useState(false)
  const p = plan.data
  const { range, time, cap, trial } = planWords(p, t, i18n.language)
  const started = written(s) > 0
  const label = started ? t('flow.continue') : t('flow.start')
  // A trial reads ahead (paid, when the notebook is new) and translates one chapter: its own price.
  const tryChapter = () => start.mutate({ kind: 'sample', review_characters: review, ask: t('flow.tryAsk', { range: trial }) })

  if (p && !p.ready) {
    // Not connected: no cost question for a run that cannot start. A trial can when only the
    // review model is missing: it stops before editing.
    return (
      <section className="space-y-3">
        <NotConnected rows={p.not_ready} main />
        {p.sample_ready && !started && (
          <Button variant="ghost" disabled={start.isPending} pending={start.isPending} onClick={tryChapter}>
            {t('flow.try')}
          </Button>
        )}
        {start.isError && <ErrorBox error={start.error} />}
        <LastRun s={s} />
      </section>
    )
  }

  return (
    <section className="space-y-3">
      <NextStepPanel
        title={label}
        lines={
          <>
            {p && <p>{t('flow.estimate', { range, time, model: p.model })} · {t('volume.stopAnytime')}</p>}
            <p className="max-w-prose">{t(p?.needs_prescan === false ? 'flow.howKnown' : 'flow.how')}</p>
          </>
        }
        action={
          <>
            {/* A trial: read ahead (names, address), then only the first real chapter; the full
                run later keeps it. Beside the main button, not under "More actions" (test report
                2026-12-15), and only once the plan has its price. */}
            {!started && (
              <Button variant="ghost" disabled={start.isPending || !p} onClick={tryChapter}>
                {t('flow.try')}
              </Button>
            )}
            {/* Picking a model by price or hearsay is the usual way; this lets the reader judge
                the first chapter by two models blind (ADR-0020). Nothing is paid until its own
                cost question on that page. */}
            {!started && (
              <Link
                to="/v/$vid/compare"
                params={{ vid: String(vid) }}
                className="inline-flex h-11 items-center rounded-full px-4 text-sm font-medium text-moss hover:bg-paper-sunk"
              >
                {t('flow.compare')}
              </Link>
            )}
            <Button
              disabled={start.isPending || !p}
              pending={start.isPending}
              onClick={() =>
                start.mutate({
                  kind: 'pipeline',
                  review_characters: review,
                  ask: p ? costQuestions(p, range, cap, t) : t('flow.ask', { range, cap: cap ?? t('flow.noCap') }),
                  budget: p?.cap_usd,
                })
              }
            >
              {label}
              {p && p.low_usd !== null && <span className="font-normal opacity-80">{range}</span>}
            </Button>
          </>
        }
        more={
          <MoreActions>
            <StepActions s={s} disabled={false} />
          </MoreActions>
        }
      />
      <label className="flex max-w-prose cursor-pointer items-start gap-3 px-1 text-sm">
        <input type="checkbox" className="mt-1 size-4 accent-moss" checked={review} onChange={(e) => setReview(e.target.checked)} />
        <span>
          <span className="font-medium">{t('flow.review')}</span>
          <span className="block text-ink-muted">{t('flow.reviewHint')}</span>
        </span>
      </label>
      {plan.isError && <ErrorBox error={plan.error} />}
      {start.data?.already_running && <p className="text-sm text-amber">{t('jobs.already')}</p>}
      {start.isError && <ErrorBox error={start.error} />}
      <LastRun s={s} onTrial={start.isPending || !p ? undefined : tryChapter} />
    </section>
  )
}

/** The last job's outcome when it did not finish the book (stopped for review, errors, failure). */
function LastRun({ s, onTrial }: { s: Summary; onTrial?: () => void }) {
  const { t } = useTranslation()
  const last = s.jobs[0]
  const waiting = last ? needsReview(last) : false
  const stopped = last ? stoppedOnErrors(last) : false
  const trial = last?.status === 'done' && last.outcome === 'sample'
  // A trial that stopped for the notebook resumes as a trial, not as the whole volume.
  const trialWaiting = waiting && last?.kind === 'sample' && onTrial
  const trialRead = trial && Number(last.outcome_data?.written ?? 0) > 0
  if (!last || (last.status === 'done' && !waiting && !stopped && !trial)) return null
  const failed = last.status === 'failed'
  return (
    <div
      role="status"
      className={`rounded-[10px] px-4 py-3 text-sm ${failed ? 'bg-rust-soft text-rust' : 'bg-amber-soft text-amber'}`}
    >
      <p className="font-semibold">{t(`jobs.status.${last.status}`, { defaultValue: last.status })}</p>
      <p>{jobMessage(last, t)}</p>
      {waiting && (
        <Link className="font-medium underline underline-offset-4" to="/v/$vid/bible" params={{ vid: String(s.volume.id) }}>
          {t('flow.openCharacters')}
        </Link>
      )}
      {trialRead && (
        <Link className="font-medium underline underline-offset-4" to="/v/$vid/editor" params={{ vid: String(s.volume.id) }}>
          {t('flow.readTrial')}
        </Link>
      )}
      {trialWaiting && (
        <p className="mt-1">
          <button type="button" className="font-medium underline underline-offset-4" onClick={onTrial}>
            {t('flow.trialAgain')}
          </button>
        </p>
      )}
    </div>
  )
}

const NOTICE_TONE = {
  failed: 'bg-rust-soft text-rust',
  attention: 'bg-amber-soft text-amber',
  done: 'bg-paper-sunk text-ink',
}

/** The last job on a finished volume: "Translated" alone would hide that a paid job failed. */
function LastJob({ s }: { s: Summary }) {
  const { t } = useTranslation()
  const last = s.jobs[0]
  const fresh = useJustEnded(last?.id)
  const tone = last ? finishedNotice(last, fresh) : null
  if (!last || !tone) return null
  return (
    <div role="status" className={`rounded-[10px] px-4 py-3 text-sm ${NOTICE_TONE[tone]}`}>
      <p className="font-semibold">
        {t(`volume.actions.${last.kind}`, { defaultValue: last.kind })}: {t(`jobs.status.${last.status}`, { defaultValue: last.status })}
      </p>
      <p>{jobMessage(last, t)}</p>
      {needsReview(last) && (
        <Link className="font-medium underline underline-offset-4" to="/v/$vid/bible" params={{ vid: String(s.volume.id) }}>
          {t('flow.openCharacters')}
        </Link>
      )}
    </div>
  )
}

/** While running: what runs now, what it has cost against the cap, and that closing the app pauses it. */
function Running({ job, plan }: { job: JobEvent; plan: Plan | undefined }) {
  const { t, i18n } = useTranslation()
  const { stop, stopping, error } = useStopJob(job.job.id)
  const m = STEP_MESSAGE.exec(job.job.message)
  const cap = plan?.cap_usd
  const kind = t(`volume.actions.${job.job.kind}`, { defaultValue: job.job.kind })
  return (
    <section aria-live="polite" className="space-y-2">
      <NextStepPanel
        title={t('flow.running', { kind })}
        lines={
          <>
            <p className="tabular-nums">
              {Math.round(job.job.progress * 100)}% · {t('flow.spent', { usd: money(job.volume_cost_usd, i18n.language) })}
              {cap ? ` · ${t('flow.capShort', { cap: money(cap, i18n.language) })}` : ''}
            </p>
            {stopping ? (
              <p className="text-amber">{t('flow.stoppingHint')}</p>
            ) : (
              m && <p className="text-amber">{progressText(job.job.message, t)}</p>
            )}
          </>
        }
        action={
          <Button variant="ghost" onClick={stop} disabled={stopping} pending={stopping}>
            {stopping ? t('jobs.stopping') : t('flow.pause')}
          </Button>
        }
      />
      <p className="max-w-prose px-1 text-sm text-ink-muted">{t('flow.background')}</p>
      {error && <ErrorBox error={error} />}
    </section>
  )
}


/** Placeholder tags (<t1>…</t1>) are markup for the book, not text to read. */
function stripTags(text: string): string {
  return text.replace(/<\/?t\d+\/?>/g, '')
}
// Rows shown per group; the rest are one click away in the inbox.
const SHOWN = 4

/** Done: what it cost, the next things to do, and the few lines worth a look, grouped by how sure. */
function Finished({ s }: { s: Summary }) {
  const { t, i18n } = useTranslation()
  const vid = s.volume.id
  const costs = useQuery({
    queryKey: ['volume', vid, 'step-costs'],
    queryFn: async () =>
      unwrap(await (await api()).GET('/api/v1/volumes/{vid}/step-costs', { params: { path: { vid } } })),
  })
  // The few rows of each group plus its counts (the server groups them: errors are certain,
  // pronoun/glossary findings depend on the notebook, the rest are guesses).
  const filters = {
    certain: { group: 'certain', limit: SHOWN },
    notebook: { group: 'notebook', limit: SHOWN },
    guess: { group: 'guess', limit: SHOWN },
  } satisfies Record<string, IssueFilter>
  const pages = {
    certain: useIssuePage(vid, filters.certain),
    notebook: useIssuePage(vid, filters.notebook),
    guess: useIssuePage(vid, filters.guess),
  }
  const issues = pages.certain
  const start = useStartJob(vid)
  // Distinct lines, not issues: one line can carry several findings (the server also skips
  // hand-locked lines, so the count is an upper bound, never an overstatement of the batch).
  const redo = (ids: number[]) => start.mutate({ kind: 'segments', segment_ids: ids, ask: t('flow.redoAsk', { count: ids.length }) })
  const breakdown = (costs.data ?? [])
    .map((c) => `${t(`flow.steps.${c.step}`, { defaultValue: c.step })} ${money(c.cost_usd, i18n.language)}`)
    .join(' · ')
  const open = (issues.data?.kinds ?? []).reduce((n, k) => n + k.issues, 0)
  // "Nothing left" is a claim: not while the list loads (a job just ended, thousands of lines may
  // come), nor when the last run stopped before its checks.
  const counting = !open && issues.isFetching
  const unchecked = !open && checksCut(s.jobs)

  return (
    <section className="space-y-6">
      <NextStepPanel
        title={doneKind(s) === 'dry' ? t('flow.doneDry') : t('flow.done')}
        lines={
          <>
            <p>
              {money(s.cost.cost_usd, i18n.language)}
              {breakdown && ` (${breakdown})`}
            </p>
            {doneKind(s) === 'dry' && <p className="text-amber">{t('flow.dryNote', { count: s.dry_run })}</p>}
          </>
        }
        action={
          <Link
            to="/v/$vid/editor"
            params={{ vid: String(vid) }}
            className="inline-flex h-11 items-center rounded-full bg-moss px-5 text-sm font-medium text-on-moss hover:bg-moss-hover"
          >
            {t('flow.openAll')}
          </Link>
        }
        more={
          <MoreActions>
            <StepActions s={s} disabled={false} />
          </MoreActions>
        }
      />
      <LastJob s={s} />
      <div className="space-y-5">
        {counting ? (
          <Loading />
        ) : issues.isError ? null : (
          <h2 className="text-heading">
            {open ? t('flow.toLook', { count: open }) : unchecked ? t('flow.unchecked') : t('flow.nothingToLook')}
          </h2>
        )}
        {unchecked && !counting && (
          <Button variant="ghost" size="sm" disabled={start.isPending} onClick={() => start.mutate({ kind: 'qa' })}>
            {t('volume.actions.qa')}
          </Button>
        )}
        {issues.isError && <ErrorBox error={issues.error} />}
        {start.isError && <ErrorBox error={start.error} />}
        {(['certain', 'notebook', 'guess'] as const).map((g) => {
          const page = pages[g].data
          return (
            page &&
            page.total > 0 && (
              <div key={g}>
                <div className="flex flex-wrap items-center justify-between gap-3">
                  <h3 className="text-xs font-medium tracking-wider text-ink-muted uppercase">
                    {t(`flow.groups.${g}`)} · {page.total}
                  </h3>
                  {page.segment_ids.length > 0 && (
                    <Button variant="ghost" size="sm" disabled={start.isPending} onClick={() => redo(page.segment_ids)}>
                      {t('flow.redo', { count: page.segment_ids.length })}
                    </Button>
                  )}
                </div>
                <ul className="mt-2">
                  {page.items.map((i) => (
                    <IssueRow key={i.issue.id} vid={vid} item={i} pageKey={issuePageKey(vid, filters[g])} />
                  ))}
                </ul>
              </div>
            )
          )
        })}
        <p className="flex flex-wrap gap-x-6 gap-y-2 text-sm">
          {open > SHOWN && (
            <Link className={LINK} to="/v/$vid/inbox" params={{ vid: String(vid) }}>
              {t('flow.allIssues', { count: open })}
            </Link>
          )}
          <Link className={LINK} to="/v/$vid/bible" params={{ vid: String(vid) }}>
            {t('flow.openCharacters')}
          </Link>
        </p>
        <QaRules vid={vid} />
      </div>
    </section>
  )
}

/** One finding: the line, why it was flagged, and — opened — its context with a quick hand edit.
 *  "Ignore" dismisses a false alarm until the line's translation changes (server fingerprint). */
function IssueRow({ vid, item, pageKey }: { vid: number; item: IssueItem; pageKey: ReturnType<typeof issuePageKey> }) {
  const { t } = useTranslation()
  const qc = useQueryClient()
  const bible = useQuery({
    queryKey: ['volume', vid, 'bible'],
    queryFn: async () => unwrap(await (await api()).GET('/api/v1/volumes/{vid}/bible', { params: { path: { vid } } })),
  })
  const characters = bible.data?.bible.characters ?? []
  const [open, setOpen] = useState(false)
  const issue = item.issue
  const row = item.line ?? undefined
  const server = row?.translation?.text ?? ''
  const [text, setText] = useState<string | null>(null)
  const refresh = () => void qc.invalidateQueries({ queryKey: ['volume', vid] })
  const ignore = useMutation({
    mutationFn: async () =>
      unwrap(await (await api()).POST('/api/v1/issues/{iid}/resolve', { params: { path: { iid: issue.id } } })),
    // Drop its row at once, then reload the three short group pages (a few KB each): the
    // counts heading them and the group's next issue come from the server.
    onSuccess: () => {
      qc.setQueryData<IssuePage>(pageKey, (p) => p && dropIssue(p, issue.id))
      void qc.invalidateQueries({ queryKey: ['volume', vid, 'issues'] })
      void qc.invalidateQueries({ queryKey: ['volume', vid, 'summary'] })
    },
  })
  const save = useMutation({
    mutationFn: async (body: string) =>
      unwrap(await (await api()).PUT('/api/v1/segments/{sid}', { params: { path: { sid: row?.segment.id ?? 0 } }, body: { text: body } })),
    onSuccess: () => {
      setText(null)
      refresh()
    },
  })
  // "Always keep as is": the suggested phrase while its form is open, null when closed.
  const [keep, setKeep] = useState<string | null>(null)
  const near = (d: number) => (d < 0 ? item.before : item.after) ?? undefined
  const shown = (r: IssueItem['line'] | string | undefined) =>
    !r ? '' : stripTags(typeof r === 'string' ? r : (r.translation?.text ?? r.segment.plain_text))
  // Placeholder tags carry italics/notes: a plain textarea would drop them, the editor keeps them.
  const tagged = row?.segment.source_text.includes('<t') ?? false
  const draft = text ?? server
  return (
    <li className="border-b border-line py-3 text-sm">
      <div className="flex items-baseline justify-between gap-4">
        <span className="min-w-0">
          {row && <span className="mb-0.5 block text-reading-vi">{shown(row)}</span>}
          <span className="text-ink-muted">{readableIssueMessage(issue.message, characters)}</span>
        </span>
        <span className="flex shrink-0 gap-3">
          <button type="button" title={t('flow.ignoreHint')} className={LINK} disabled={ignore.isPending} onClick={() => ignore.mutate()}>
            {t('flow.ignore')}
          </button>
          {TEACHABLE.has(issue.code) && row && (
            <button type="button" title={t('flow.keepHint')} className={LINK} onClick={() => setKeep(keep === null ? suggestKeep(issue, shown(row)) : null)}>
              {t('flow.keep')}
            </button>
          )}
          {row && (
            <button type="button" aria-expanded={open} className={LINK} onClick={() => setOpen(!open)}>
              {t('flow.fix')}
            </button>
          )}
        </span>
      </div>
      {keep !== null && <KeepForm vid={vid} id={issue.id} initial={keep} onDone={() => setKeep(null)} />}
      {open && row && (
        <div className="mt-3 space-y-2 rounded-[10px] bg-paper-sunk p-3">
          {near(-1) && <p className="text-ink-muted">{shown(near(-1))}</p>}
          <p>
            <span className="mr-2 text-xs tracking-wider text-ink-muted uppercase">{t('flow.source')}</span>
            <span className="text-reading-en">{row.segment.plain_text}</span>
          </p>
          {tagged ? (
            <p className="text-amber">{t('flow.tagged')}</p>
          ) : (
            <textarea
              aria-label={t('flow.saveEdit')}
              className={`text-reading-vi ${AREA}`}
              rows={Math.min(8, Math.max(2, Math.ceil(draft.length / 80)))}
              value={draft}
              onChange={(e) => setText(e.target.value)}
            />
          )}
          {near(1) && <p className="text-ink-muted">{shown(near(1))}</p>}
          <div className="flex flex-wrap items-center gap-4">
            {!tagged && (
              <Button size="sm" disabled={text === null || text === server || !text.trim() || save.isPending} onClick={() => save.mutate(draft)}>
                {t('flow.saveEdit')}
              </Button>
            )}
            <Link
              className={LINK}
              to="/v/$vid/editor"
              params={{ vid: String(vid) }}
              search={{ chapter: row.segment.chapter_id, segment: row.segment.id }}
            >
              {t('flow.openEditor')}
            </Link>
          </div>
        </div>
      )}
      {[ignore, save].map((m, n) => m.isError && <ErrorBox key={n} error={m.error} />)}
    </li>
  )
}

/** "Ước tính chi phí" (§5.2.4): the plan's range, time, model, cap and who pays. */
function EstimatePanel({ plan }: { plan: ReturnType<typeof usePlan> }) {
  const { t, i18n } = useTranslation()
  const p = plan.data
  const { range, time, cap } = planWords(p, t, i18n.language)
  return (
    <Panel title={t('volume.estimate.title')}>
      {plan.isPending && <Loading />}
      {plan.isError && <ErrorBox error={plan.error} />}
      {p && (
        <div className="space-y-1.5 text-sm">
          <p className="text-[17px] font-semibold tabular-nums">{range}</p>
          <p className="text-ink-muted">
            {time} · {p.model}
            {p.spent_usd > 0 && <> · {t('flow.spentSoFar', { usd: money(p.spent_usd, i18n.language) })}</>}
          </p>
          <p className="text-ink-muted">{cap ? t('flow.cap', { cap }) : t('flow.noCapNote')}</p>
          <p className="text-ink-muted">{t('flow.whoPays')}</p>
          {p.unpriced.length > 0 && <p className="text-amber">{t('volume.estimate.unpriced', { models: p.unpriced.join(', ') })}</p>}
        </div>
      )}
    </Panel>
  )
}

function ExportActions({ s, primary = false }: { s: Summary; primary?: boolean }) {
  const { t } = useTranslation()
  const confirm = useConfirm()
  const qc = useQueryClient()
  const vid = s.volume.id
  const exported = useQuery({
    queryKey: ['volume', vid, 'export'],
    queryFn: async () =>
      unwrap(await (await api()).GET('/api/v1/volumes/{vid}/export', { params: { path: { vid } } })),
  })
  // The Vietnamese title goes into the book's metadata (dc:title); empty keeps the original.
  const [title, setTitle] = useState('')
  // Off by default: the bilingual book is for checking or learning, the plain one for reading.
  const [bilingual, setBilingual] = useState(false)
  const savedStyle = useQuery({
    queryKey: ['export-style'],
    queryFn: getExportStyle,
  })
  const [styleDraft, setStyleDraft] = useState<ExportStyle | null>(null)
  const effectiveStyle = styleDraft ?? savedStyle.data ?? NEUTRAL_STYLE
  const doExport = useMutation({
    mutationFn: async (allowStale: boolean) =>
      runStyledExport(vid, {
        allow_stale: allowStale,
        title: title.trim() || null,
        bilingual,
        style: effectiveStyle,
      }),
    onSuccess: () => {
      save.reset() // the saved copy is of the previous export now
      void qc.invalidateQueries({ queryKey: ['volume', vid, 'export'] })
      void qc.invalidateQueries({ queryKey: ['volumes'] }) // the shelf chip says "exported"
    },
  })
  // Keyed by its volume: the router reuses this page across $vid, so an old "saved to" line
  // must not show on another volume (nor after a newer export, which resets it).
  const save = useMutation({
    // The name is for a browser download; the desktop shell saves the sidecar's own file name.
    mutationFn: (forVid: number) => saveExport(forVid, (exported.data?.report?.output ?? '').split(/[\\/]/).pop() || 'book.epub'),
  })
  const savedPath = save.variables === vid ? save.data : null
  const stale = s.stale ?? 0
  // Stale text (a failed re-translation kept the old version) is shipped only once confirmed;
  // the sidecar refuses it otherwise (409), so a count that changed meanwhile still stops here.
  const missing = s.segments - written(s)
  const exportBook = async () => {
    // An unfinished book exports with English left in it: say how much before writing it.
    if (missing > 0 && !(await confirm(t('volume.exportUnfinishedAsk', { count: missing })))) return
    if (stale && !(await confirm(t('volume.staleConfirm', { count: stale })))) return
    doExport.mutate(stale > 0)
  }
  const openFolder = useMutation({
    mutationFn: async () => {
      const r = await (await api()).POST('/api/v1/open-downloads')
      if (!r.response.ok) unwrap(r)
    },
  })
  return (
    <div className="space-y-3 text-sm">
      <label className="block max-w-md">
        <span className="font-medium">{t('volume.exportTitle')}</span>
        <input
          value={title}
          onChange={(e) => setTitle(e.target.value)}
          placeholder={s.volume.title}
          maxLength={300}
          className={`mt-1 ${INPUT}`}
        />
        <span className="mt-1 block text-xs text-ink-muted">{t('volume.exportTitleHint')}</span>
      </label>
      <label className="flex max-w-md cursor-pointer items-start gap-3">
        <input
          type="checkbox"
          className="mt-0.5 size-4 accent-moss"
          checked={bilingual}
          onChange={(e) => setBilingual(e.target.checked)}
        />
        <span>
          <span className="font-medium">{t('volume.exportBilingual')}</span>
          <span className="block text-xs text-ink-muted">{t('volume.exportBilingualHint')}</span>
          {exported.data && (
            <span className="mt-1 block font-mono text-xs text-ink-muted">
              {t('volume.exportFilePreview', { name: bilingual ? exported.data.file_name_bilingual : exported.data.file_name })}
            </span>
          )}
        </span>
      </label>
      <ExportStylePanel value={effectiveStyle} onChange={setStyleDraft} />
      <div className="flex flex-wrap items-center gap-2">
        <Button
          variant={primary ? 'primary' : 'ghost'}
          onClick={() => void exportBook()}
          disabled={doExport.isPending}
          pending={doExport.isPending}
        >
          {doExport.isPending ? t('volume.exporting') : t('volume.export')}
        </Button>
        {exported.data?.downloadable && (
          <Button variant="ghost" disabled={save.isPending} onClick={() => save.mutate(vid)}>
            {t('volume.download')}
          </Button>
        )}
      </div>
      {exported.data?.report && (
        <ExportReportView applied={exported.data.report.applied} check={exported.data.report.epubcheck ?? null} />
      )}
      {(exported.data?.report?.style?.warnings ?? []).map((w, i) => (
        <p key={i} className="text-amber">
          {w}
        </p>
      ))}
      {exported.data?.report?.bilingual && (
        <p className="text-ink-muted">{t('volume.exportedBilingual', { count: exported.data.report.bilingual_pairs ?? 0 })}</p>
      )}
      {(exported.data?.report?.untranslated ?? 0) > 0 && (
        <p className="text-amber">{t('volume.exportUntranslated', { count: exported.data?.report?.untranslated })}</p>
      )}
      {(exported.data?.report?.long_untranslated ?? 0) > 0 && (
        <p className="text-amber">
          {t('volume.exportLong', { count: exported.data?.report?.long_untranslated, vid })}
        </p>
      )}
      {(exported.data?.report?.mismatched ?? 0) > 0 && (
        <p className="text-amber">
          {t('volume.exportMismatched', { count: exported.data?.report?.mismatched, vid })}
        </p>
      )}
      {(exported.data?.report?.long_translated ?? 0) > 0 &&
        ((exported.data?.report?.long_untranslated ?? 0) > 0 || (exported.data?.report?.mismatched ?? 0) > 0) && (
          <p className="text-amber">
            {t('volume.exportLongPaid', { count: exported.data?.report?.long_translated })}
          </p>
        )}
      {(exported.data?.report?.dry_run ?? 0) > 0 && (
        <p className="text-amber">{t('volume.exportDryRun', { count: exported.data?.report?.dry_run })}</p>
      )}
      {stale > 0 && <p className="text-amber">{t('volume.stale', { count: stale })}</p>}
      {savedPath && (
        <p role="status" className="flex flex-wrap items-center gap-2 text-moss">
          {t('volume.savedTo', { path: savedPath })}
          {inDesktop() && (
            <Button size="sm" variant="ghost" disabled={openFolder.isPending} onClick={() => openFolder.mutate()}>
              {t('volume.openFolder')}
            </Button>
          )}
        </p>
      )}
      {openFolder.isError && <ErrorBox error={openFolder.error} />}
      {doExport.isError && <ErrorBox error={doExport.error} />}
      {save.isError && save.variables === vid && <ErrorBox error={save.error} />}
    </div>
  )
}

function ExportReportView({ applied, check }: { applied: number; check: string | null }) {
  const { t } = useTranslation()
  if (!check) {
    return <p className="text-ink-muted">{t('volume.exported', { applied, check: '—' })}</p>
  }
  const ok = check.trim().toUpperCase() === 'OK'
  if (ok) {
    return (
      <div className="flex flex-wrap items-center gap-2 text-ink-muted">
        <span>{t('volume.exportedShort', { applied })}</span>
        <StatusChip tone="done">
          {t('volume.epubcheckLabel')}: {t('volume.epubcheckOk')}
        </StatusChip>
      </div>
    )
  }
  return (
    <div className="space-y-1.5 text-ink-muted">
      <div className="flex flex-wrap items-center gap-2">
        <span>{t('volume.exportedShort', { applied })}</span>
        <StatusChip tone="running">
          {t('volume.epubcheckLabel')}: {t('volume.epubcheckIssues')}
        </StatusChip>
      </div>
      <details className="text-xs">
        <summary className="cursor-pointer font-medium text-ink-muted hover:text-ink">
          {t('volume.epubcheckDetails')}
        </summary>
        <pre className="mt-1.5 max-h-48 overflow-auto rounded-lg border border-line bg-paper p-2.5 font-mono text-[11px] leading-relaxed whitespace-pre-wrap break-all text-ink-muted">
          {check}
        </pre>
      </details>
    </div>
  )
}

/** "Mục lục" (§5.2.5): one 44px row per chapter with its own progress; click opens the editor. */
function Contents({ s }: { s: Summary }) {
  const { t } = useTranslation()
  const [all, setAll] = useState(false)
  // Counted by the server (summary.chapter_progress): the page loads no list of lines.
  const counts = new Map(
    s.chapter_progress.map((p) => [p.chapter_id, { total: p.segments, done: p.translated, issues: p.open_issues ?? 0 }]),
  )
  const shown = all ? s.chapters : s.chapters.slice(0, TOC_SHOWN)
  return (
    <Panel title={t('volume.chapters')}>
      <ol>
        {shown.map((c) => {
          const n = counts.get(c.id)
          const pct = n ? percent(n.done, n.total) : 0
          const state = !n ? null : pct >= 100 ? 'done' : pct > 0 ? 'partial' : 'none'
          return (
            <li key={c.id}>
              <Link
                to="/v/$vid/editor"
                params={{ vid: String(s.volume.id) }}
                search={{ chapter: c.id }}
                className="-mx-2 flex min-h-11 items-center gap-3 rounded-lg px-2 text-sm transition-colors duration-150 hover:bg-paper-sunk"
              >
                <span className="w-6 shrink-0 text-ink-muted tabular-nums">{String(c.ordinal).padStart(2, '0')}</span>
                <span className="min-w-0 flex-1 truncate">{plainChapterTitle(c.title) || `#${c.ordinal}`}</span>
                {n && n.issues > 0 && <StatusChip tone="running">{n.issues}</StatusChip>}
                {state && (
                  <>
                    <Progress value={pct} className="w-24 shrink-0 max-sm:hidden" label={`${pct}%`} />
                    <span className={`w-20 shrink-0 text-right text-xs ${state === 'done' ? 'text-moss' : 'text-ink-muted'}`}>
                      {t(`volume.chapterState.${state}`)}
                    </span>
                  </>
                )}
              </Link>
            </li>
          )
        })}
      </ol>
      {s.chapters.length > TOC_SHOWN && !all && (
        <Button variant="quiet" size="sm" className="mt-2 -ml-3.5" onClick={() => setAll(true)}>
          {t('volume.allChapters', { count: s.chapters.length })}
        </Button>
      )}
    </Panel>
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
