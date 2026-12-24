// Feeds `lib/jobs` from the sidecar's SSE stream: one connection for the whole app.
import { useQueryClient } from '@tanstack/react-query'
import { useEffect, useRef, useState, type ReactNode } from 'react'
import type { TFunction } from 'i18next'
import { useTranslation } from 'react-i18next'
import { notify } from '../lib/desktop/desktop'
import { ACTIVE, JobsContext, movedFrom, type JobEvent, type JobRow, type JobsState, type RouteEvent } from '../lib/jobs/jobs'
import { jobMessage, needsReview } from '../lib/jobs/outcome'
import { sidecar } from '../lib/desktop/sidecar'
import { streamEvents } from '../lib/jobs/sse'

// How often a running job refreshes its volume's counts (the job stream ticks every 0.5 s).
const LIVE_REFRESH_MS = 5000

/** Title and body of the system notification for a job that just ended. */
function jobNotice(job: JobRow, t: TFunction): [string, string] {
  const kind = t(`volume.actions.${job.kind}`, { defaultValue: job.kind })
  // A run that stopped for the notebook did not fail, nor is it done: say what it waits for.
  const state = job.status === 'done' && needsReview(job) ? 'review' : job.status
  const title = t(`jobs.notify.${state}`, { defaultValue: job.status, kind })
  return [title, jobMessage(job, t)]
}

function parseJsonEvent<T>(kind: string, raw: string): T | null {
  try {
    return JSON.parse(raw) as T
  } catch (err) {
    console.warn(`malformed ${kind} SSE payload`, err)
    return null
  }
}

export function JobsProvider({ children }: { children: ReactNode }) {
  const qc = useQueryClient()
  const { t } = useTranslation()
  const [state, setState] = useState<JobsState>({ jobs: {}, routes: {}, ended: {} })
  // Read through a ref: a language switch must not reopen the stream (and forget which jobs
  // were running, so their end would not be notified).
  const tRef = useRef(t)
  useEffect(() => {
    tRef.current = t
  }, [t])

  useEffect(() => {
    const ctrl = new AbortController()
    const seen = new Map<number, string>()
    const refreshed = new Map<number, number>() // volume id → last live refresh (ms)
    const where = new Map<number, number>() // job id → the volume its last event named
    void (async () => {
      const { base, token } = await sidecar()
      await streamEvents({
        url: `${base}/api/v1/events`,
        token,
        signal: ctrl.signal,
        onEvent: (ev) => {
          if (ev.event === 'job') {
            const data = parseJsonEvent<JobEvent>('job', ev.data)
            if (!data) return
            const before = seen.get(data.job.id)
            seen.set(data.job.id, data.job.status)
            // Watched finishing in this session (the first snapshot also lists old jobs).
            const ended = before !== undefined && ACTIVE.has(before) && !ACTIVE.has(data.job.status)
            setState((s) => ({
              ...s,
              jobs: { ...s.jobs, [data.job.id]: data },
              ended: ended ? { ...s.ended, [data.job.id]: true } : s.ended,
            }))
            if (ended) {
              void notify(...jobNotice(data.job, tRef.current))
            }
            const vid = data.job.volume_id
            const left = movedFrom(where, data.job)
            if (left !== undefined) {
              // A series queue went on to the next volume: the one it left is finished as far
              // as this job goes, and its live refreshes stopped with the move (ADR-0021).
              void qc.invalidateQueries({ queryKey: ['volume', left] })
              void qc.invalidateQueries({ queryKey: ['volumes'] })
            }
            if (!ACTIVE.has(data.job.status)) {
              // A finished job changed its volume: refresh everything shown about it.
              void qc.invalidateQueries({ queryKey: ['volume', vid] })
              void qc.invalidateQueries({ queryKey: ['volumes'] })
              // The log's last line is written with the final row; fetch it now that the
              // observer's polling has stopped.
              void qc.invalidateQueries({ queryKey: ['job-log', data.job.id] })
              void qc.invalidateQueries({ queryKey: ['job-calls', data.job.id] })
            } else if (Date.now() - (refreshed.get(vid) ?? 0) >= LIVE_REFRESH_MS) {
              // While it runs, the stepper's %, the "n/total translated" line, the contents
              // list and the shelf chip read the volume summary: refresh it now and then, or
              // they stand still for a half-hour run while the job card counts up.
              refreshed.set(vid, Date.now())
              void qc.invalidateQueries({ queryKey: ['volume', vid, 'summary'] })
              void qc.invalidateQueries({ queryKey: ['volumes'] })
            }
          } else if (ev.event === 'route') {
            const data = parseJsonEvent<RouteEvent>('route', ev.data)
            if (!data) return
            setState((s) => ({ ...s, routes: { ...s.routes, [data.volume_id]: data } }))
          }
        },
      })
    })().catch((err: unknown) => {
      console.warn('no job stream', err)
    })
    return () => ctrl.abort()
  }, [qc])

  return <JobsContext.Provider value={state}>{children}</JobsContext.Provider>
}
