import { Link } from '@tanstack/react-router'
import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import { NotConnected } from '../../components/NotConnected'
import { RunModeSwitch, type ModeOption } from '../../components/RunModeSwitch'
import { Button, ErrorBox } from '../../components/ui'
import { autoQuestions, costQuestions } from '../../lib/jobs/costQuestion'
import { written } from '../../lib/jobs/finished'
import { usePlan, useStartJob, type RunMode } from '../../lib/jobs/volume'
import { LastRun } from './LastRun'
import { MoreActions, NextStepPanel } from './NextStepPanel'
import { StepActions } from './StepActions'
import { planWords, type Summary } from './plan'

/** Before the run: one button, the cost as a range, the cap, and one question before anything is paid. */
export function Start({
  s,
  plan,
  mode,
  onModeChange,
}: {
  s: Summary
  plan: ReturnType<typeof usePlan>
  mode: RunMode
  onModeChange: (mode: RunMode) => void
}) {
  const { t, i18n } = useTranslation()
  const vid = s.volume.id
  const start = useStartJob(vid)
  const [review, setReview] = useState(false)
  const p = plan.data
  const { range, time, cap, trial } = planWords(p, t, i18n.language)
  const started = written(s) > 0
  const auto = mode === 'auto'
  const label = auto ? t('flow.startAuto') : started ? t('flow.continue') : t('flow.start')
  // A trial reads ahead (paid, when the notebook is new) and translates one chapter: its own price.
  const tryChapter = () => start.mutate({ kind: 'sample', review_characters: review, ask: t('flow.tryAsk', { range: trial }) })
  const modeOptions: ModeOption<RunMode>[] = [
    { value: 'pipeline', label: t('flow.modes.pipeline'), hint: t('flow.modeHints.pipeline') },
    { value: 'auto', label: t('flow.modes.auto'), hint: t('flow.modeHints.auto') },
  ]
  const modeSwitch = (
    <RunModeSwitch label={t('flow.modeLabel')} value={mode} onChange={onModeChange} options={modeOptions} />
  )

  if (p && !p.ready) {
    // Not connected: no cost question for a run that cannot start. A trial can when only the
    // review model is missing: it stops before editing. Automatic mode needs the review model,
    // so it offers no trial.
    return (
      <section className="space-y-3">
        {modeSwitch}
        <NotConnected rows={p.not_ready} main />
        {!auto && p.sample_ready && !started && (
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
      {modeSwitch}
      <NextStepPanel
        title={label}
        lines={
          <>
            {p && <p>{t('flow.estimate', { range, time, model: p.model })} · {t('volume.stopAnytime')}</p>}
            <p className="max-w-prose">{t(auto ? 'flow.howAuto' : p?.needs_prescan === false ? 'flow.howKnown' : 'flow.how')}</p>
          </>
        }
        action={
          <>
            {/* A trial: read ahead (names, address), then only the first real chapter; the full
                run later keeps it. Beside the main button, not under "More actions" (test report
                2026-12-15), and only once the plan has its price. Automatic mode has no trial. */}
            {!auto && !started && (
              <Button variant="ghost" disabled={start.isPending || !p} onClick={tryChapter}>
                {t('flow.try')}
              </Button>
            )}
            {/* Picking a model by price or hearsay is the usual way; this lets the reader judge
                the first chapter by two models blind (ADR-0020). Nothing is paid until its own
                cost question on that page. */}
            {!auto && !started && (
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
                auto
                  ? start.mutate({
                      kind: 'auto',
                      ask: p
                        ? autoQuestions(p, range, time, cap, t)
                        : t('flow.askAuto', { range, time, cap: cap ?? t('flow.noCap') }),
                      budget: p?.cap_usd,
                    })
                  : start.mutate({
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
          auto ? undefined : (
            <MoreActions>
              <StepActions s={s} disabled={false} />
            </MoreActions>
          )
        }
      />
      {!auto && (
        <label className="flex max-w-prose cursor-pointer items-start gap-3 px-1 text-sm">
          <input type="checkbox" className="mt-1 size-4 accent-moss" checked={review} onChange={(e) => setReview(e.target.checked)} />
          <span>
            <span className="font-medium">{t('flow.review')}</span>
            <span className="block text-ink-muted">{t('flow.reviewHint')}</span>
          </span>
        </label>
      )}
      {plan.isError && <ErrorBox error={plan.error} />}
      {start.data?.already_running && <p className="text-sm text-amber">{t('jobs.already')}</p>}
      {start.isError && <ErrorBox error={start.error} />}
      <LastRun s={s} onTrial={auto || start.isPending || !p ? undefined : tryChapter} />
    </section>
  )
}
