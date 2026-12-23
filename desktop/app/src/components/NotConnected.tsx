// "Not connected" in short: no AI is connected for a step the run needs, so the way forward is Settings, not a
// cost question for a run that cannot start.
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { Link } from '@tanstack/react-router'
import { useTranslation } from 'react-i18next'
import { stoppedApps, type StageReadiness } from '../lib/jobs/readiness'
import { Button, Panel } from './ui'

// Same shape as <Button> primary/md: a link styled as the page's one main action.
const MAIN_LINK =
  'inline-flex h-11 shrink-0 items-center gap-2 rounded-full bg-moss px-5 text-sm font-medium whitespace-nowrap text-on-moss transition-colors duration-150 hover:bg-moss-hover'

function Rows({ rows }: { rows: StageReadiness[] }) {
  const { t } = useTranslation()
  return (
    <ul className="mt-1 space-y-0.5 text-sm text-ink-muted">
      {rows.map((r) => (
        <li key={r.stage}>
          {t('connect.row', {
            stage: t(`connect.stage.${r.stage}`),
            model: r.model,
            status: t(`connect.status.${r.status}`, { defaultValue: r.status }),
          })}
        </li>
      ))}
    </ul>
  )
}

/** Ask the server again whether the models can run (a loopback probe, no network): readiness
 *  and every volume's plan, which carries the same rows. */
function useRecheck() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: () =>
      qc.invalidateQueries({
        predicate: (q) => q.queryKey[0] === 'connections' || (q.queryKey[0] === 'volume' && q.queryKey[2] === 'plan'),
      }),
  })
}

/** ``main``: the volume page's next step (Settings replaces Start); otherwise a library banner. */
export function NotConnected({ rows, main = false }: { rows: StageReadiness[]; main?: boolean }) {
  const { t } = useTranslation()
  const recheck = useRecheck()
  const stopped = stoppedApps(rows)
  const app = stopped.apps.join(' / ')
  // Ollama / LM Studio installed but not started: no key to add, only the program to open.
  const title = stopped.only ? t('connect.notRunningTitle', { app }) : t('connect.title')
  const again = stopped.apps.length > 0 && (
    <Button variant={stopped.only ? 'primary' : 'ghost'} onClick={() => recheck.mutate()} disabled={recheck.isPending} pending={recheck.isPending}>
      {t('connect.recheck')}
    </Button>
  )
  if (!main) {
    return (
      <div role="status" className="rounded-(--radius-card) border border-amber/40 bg-amber-soft px-4 py-3 text-sm">
        <p className="font-medium">{title}</p>
        <p className="mt-0.5 text-ink-muted">{stopped.only ? t('connect.notRunningBody', { app }) : t('connect.banner')}</p>
        {!stopped.only && <p className="mt-1 text-ink-muted">{t('connect.suggest')}</p>}
        <Rows rows={rows} />
        <div className="mt-2 flex flex-wrap items-center gap-4">
          {again}
          <Link to="/settings" className="inline-block font-medium text-moss underline underline-offset-4">
            {t('connect.open')} →
          </Link>
        </div>
      </div>
    )
  }
  return (
    <Panel className="border-amber/50">
      <div role="status" className="flex flex-wrap items-center justify-between gap-x-6 gap-y-4">
        <div className="min-w-0 flex-1 basis-64">
          <p className="text-xs text-ink-muted">{t('volume.nextStep')}</p>
          <p className="mt-0.5 text-[17px] leading-6 font-semibold">{title}</p>
          <p className="mt-1 max-w-prose text-sm text-ink-muted">{stopped.only ? t('connect.notRunningBody', { app }) : t('connect.body')}</p>
          {!stopped.only && <p className="mt-1 max-w-prose text-sm text-ink-muted">{t('connect.suggest')}</p>}
          <Rows rows={rows} />
        </div>
        <div className="flex flex-wrap items-center gap-3">
          {again}
          {stopped.only ? (
            <Link to="/settings" className="font-medium text-moss underline underline-offset-4">
              {t('connect.open')}
            </Link>
          ) : (
            <Link to="/settings" className={MAIN_LINK}>
              {t('connect.open')} →
            </Link>
          )}
        </div>
      </div>
    </Panel>
  )
}
