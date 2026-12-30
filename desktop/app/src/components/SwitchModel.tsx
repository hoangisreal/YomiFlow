// Changing the model of a translation that runs, without stopping it (ADR-0008). The run monitor
// shows it only while that works: during a step that translates, run by this app.
import { useQueryClient } from '@tanstack/react-query'
import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import { api, unwrap, type Schemas } from '../api/client'
import { ModelPicker } from '../pages/settings/StageModels'
import { askRoute } from '../lib/jobs/volume'
import { useConnections } from '../pages/settings/useConnections'
import { FormDialog } from './FormDialog'
import { Button, ErrorBox, Loading } from './ui'

type Route = Schemas['RouteView']

/** The spare models still ahead of the run: those before the active one failed for good. Not read from
 * a switch that waits: picking another model again gives back the spare it took. */
const sparesOf = (r: Route, picked: string) =>
  r.models.slice(r.models.indexOf(r.active ?? '') + 1).filter((m) => m !== picked)

export function SwitchModel({ vid, now }: { vid: number; now: Route | null }) {
  const { t } = useTranslation()
  const [open, setOpen] = useState(false)
  // A trial run sends nothing anywhere: a real model in it would cost money nobody expects.
  if (!open && (!now || now.active?.startsWith('echo:'))) return null
  return (
    <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
      <Button variant="ghost" size="sm" onClick={() => setOpen(true)}>
        {t('monitor.switch.open')}
      </Button>
      {now?.pending && (
        <p role="status" className="text-xs text-amber">
          {t('monitor.switch.pending', { model: now.pending[0] })}
        </p>
      )}
      {open && <SwitchDialog vid={vid} now={now} onClose={() => setOpen(false)} />}
    </div>
  )
}

function SwitchDialog({ vid, now, onClose }: { vid: number; now: Route | null; onClose: () => void }) {
  const { t } = useTranslation()
  const qc = useQueryClient()
  const conns = useConnections()
  const current = now?.pending?.[0] ?? now?.active ?? ''
  const [picked, setPicked] = useState(current)
  const spares = now ? sparesOf(now, picked) : []
  return (
    <FormDialog
      title={t('monitor.switch.title')}
      submitLabel={t('monitor.switch.submit')}
      canSubmit={now !== null && /^[^:]+:./.test(picked) && picked !== current}
      onClose={onClose}
      onSubmit={async () => {
        // Asked again: another window may have switched, or the run used up a spare, since then.
        const models = [picked, ...sparesOf(await askRoute(vid), picked)]
        const next = unwrap(
          await (await api()).PUT('/api/v1/volumes/{vid}/route', {
            params: { path: { vid } },
            body: { models },
          }),
        )
        qc.setQueryData(['route', vid], next)
        return true
      }}
    >
      {conns.isPending ? (
        <Loading />
      ) : conns.isError ? (
        <ErrorBox error={conns.error} onRetry={() => void conns.refetch()} />
      ) : (
        <ModelPicker name={t('monitor.switch.title')} value={picked} conns={conns.data} onChange={setPicked} />
      )}
      <p role="status" className={`text-sm ${now ? 'text-ink-muted' : 'text-amber'}`}>
        {t(now ? 'monitor.switch.hint' : 'errors.route_job_ended')}
      </p>
      {spares.length > 0 && (
        <p className="text-xs text-ink-muted">{t('monitor.switch.spares', { models: spares.join(', ') })}</p>
      )}
    </FormDialog>
  )
}
