import { useQuery } from '@tanstack/react-query'
import { Link } from '@tanstack/react-router'
import { useTranslation } from 'react-i18next'
import { api, unwrap } from '../../api/client'
import { LINK, QaRules } from '../../components/IssueTools'
import { Button, ErrorBox, Loading } from '../../components/ui'
import { checksCut, doneKind } from '../../lib/jobs/finished'
import { issuePageKey, useIssuePage, type IssueFilter } from '../../lib/text/issuePage'
import { useStartJob } from '../../lib/jobs/volume'
import { isUnsaved, useDrafts, useLeaveGuard } from '../editor/drafts'
import { IssueRow } from './IssueRow'
import { LastJob } from './LastRun'
import { MoreActions, NextStepPanel } from './NextStepPanel'
import { StepActions } from './StepActions'
import { money, type Summary } from './plan'

// Rows shown per group; the rest are one click away in the inbox.
const SHOWN = 4

/** Done: what it cost, the next things to do, and the few lines worth a look, grouped by how sure. */
export function Finished({ s }: { s: Summary }) {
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
  const [drafts, setDraft] = useDrafts() // quick fixes typed and not saved
  useLeaveGuard([...drafts.values()].filter(isUnsaved).length)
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
  const done = doneKind(s)

  return (
    <section className="space-y-6">
      <NextStepPanel
        title={done === 'dry' ? t('flow.doneDry') : done === 'missing' ? t('flow.doneMissing', { count: s.left_out }) : t('flow.done')}
        lines={
          <>
            <p>
              {money(s.cost.cost_usd, i18n.language)}
              {breakdown && ` (${breakdown})`}
            </p>
            {done === 'dry' && <p className="text-amber">{t('flow.dryNote', { count: s.dry_run })}</p>}
            {done === 'missing' && <p className="max-w-prose text-amber">{t('flow.missingNote', { count: s.left_out })}</p>}
          </>
        }
        action={
          <>
          {done === 'missing' && (
            <Button
              variant="ghost"
              disabled={start.isPending}
              onClick={() => start.mutate({ kind: 'translate', ask: t('flow.retryMissingAsk', { count: s.left_out }) })}
            >
              {t('flow.retryMissing', { count: s.left_out })}
            </Button>
          )}
          <Link
            to="/v/$vid/editor"
            params={{ vid: String(vid) }}
            className="inline-flex h-11 items-center rounded-full bg-moss px-5 text-sm font-medium text-on-moss hover:bg-moss-hover"
          >
            {t('flow.openAll')}
          </Link>
          <Button
            variant="ghost"
            onClick={() => document.getElementById('export')?.scrollIntoView({ behavior: 'smooth' })}
          >
            {t('flow.getBook')}
          </Button>
          </>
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
                    <IssueRow
                      key={i.issue.id}
                      vid={vid}
                      item={i}
                      pageKey={issuePageKey(vid, filters[g])}
                      edit={drafts.get(i.line?.segment.id ?? 0) ?? null}
                      setDraft={setDraft}
                    />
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
