// Changing the model of a translation that runs, without stopping it (ADR-0008). The run monitor
// shows it only while that works: during a step that translates, run by this app.
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import { api, unwrap, type Schemas } from '../api/client'
import { ModelPicker } from '../pages/settings/StageModels'
import { useConnections } from '../pages/settings/useConnections'
import { FormDialog } from './FormDialog'
import { Button, ErrorBox, Loading } from './ui'

type Route = Schemas['RouteView']

/** The spare models still ahead of the run: those before the active one failed for good. Not read from
 * a switch that waits: picking another model again gives back the spare it took. */
const sparesOf = (r: Route) => r.models.slice(r.models.indexOf(r.active ?? '') + 1)

export function SwitchModel({ vid }: { vid: number }) {
  const { t } = useTranslation()
  const [open, setOpen] = useState(false)
  const route = useQuery({
    queryKey: ['route', vid],
    // No event tells that a step which translates began or ended, nor that a switch waits.
    refetchInterval: 3000,
    queryFn: async () =>
      unwrap(await (await api()).GET('/api/v1/volumes/{vid}/route', { params: { path: { vid } } })),
  })
  const now = route.data
  if (!now?.running && !open) return null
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
      {open && now && <SwitchDialog vid={vid} route={now} onClose={() => setOpen(false)} />}
    </div>
  )
}

function SwitchDialog({ vid, route, onClose }: { vid: number; route: Route; onClose: () => void }) {
  const { t } = useTranslation()
  const qc = useQueryClient()
  const conns = useConnections()
  const current = route.pending?.[0] ?? route.active ?? ''
  const [picked, setPicked] = useState(current)
  const spares = sparesOf(route).filter((m) => m !== picked)
  return (
    <FormDialog
      title={t('monitor.switch.title')}
      submitLabel={t('monitor.switch.submit')}
      canSubmit={route.running && /^[^:]+:./.test(picked) && picked !== current}
      onClose={onClose}
      onSubmit={async () => {
        const next = unwrap(
          await (await api()).PUT('/api/v1/volumes/{vid}/route', {
            params: { path: { vid } },
            body: { models: [picked, ...spares] },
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
      <p role="status" className={`text-sm ${route.running ? 'text-ink-muted' : 'text-amber'}`}>
        {t(route.running ? 'monitor.switch.hint' : 'errors.route_job_ended')}
      </p>
      {spares.length > 0 && (
        <p className="text-xs text-ink-muted">{t('monitor.switch.spares', { models: spares.join(', ') })}</p>
      )}
    </FormDialog>
  )
}
