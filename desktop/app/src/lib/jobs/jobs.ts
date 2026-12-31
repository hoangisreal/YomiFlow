// One live view of every job, fed by the sidecar's SSE stream (`components/JobsProvider`); other
// screens read it here and their queries are refreshed when a job of their volume changes.
import { useMutation, useMutationState } from '@tanstack/react-query'
import { createContext, useContext, useEffect, useState, useSyncExternalStore } from 'react'
import { api, unwrap, type Schemas } from '../../api/client'

export type JobRow = Schemas['JobRow']

export interface JobEvent {
  job: JobRow
  volume_cost_usd: number
  /** The same cost as a full summary: calls and tokens for the run monitor. */
  volume_cost: Schemas['CostSummary']
}

export interface RouteEvent {
  volume_id: number
  reason: string
  model: string
  route: string[]
  at: string
}

export interface JobsState {
  jobs: Record<number, JobEvent>
  routes: Record<number, RouteEvent>
  /** Jobs seen ending since the app opened (the stream's first snapshot lists older ones). */
  ended: Record<number, true>
}

/** The state outside React: the stream ticks twice a second, and only what shows the job that
 * changed renders again, not every book on the shelf. */
export interface JobsStore {
  get: () => JobsState
  update: (change: (s: JobsState) => JobsState) => void
  subscribe: (listener: () => void) => () => void
}

export function jobsStore(initial: Partial<JobsState> = {}): JobsStore {
  let state: JobsState = { jobs: {}, routes: {}, ended: {}, ...initial }
  const listeners = new Set<() => void>()
  return {
    get: () => state,
    update: (change) => {
      state = change(state)
      listeners.forEach((l) => l())
    },
    subscribe: (listener) => {
      listeners.add(listener)
      return () => listeners.delete(listener)
    },
  }
}

export const JobsContext = createContext<JobsStore>(jobsStore())

export const ACTIVE = new Set(['queued', 'running'])

/** One value read from the live jobs; renders again only when that value changes, so `select`
 * returns a primitive or an object of the state itself, never a new one. */
export function useJobsValue<T>(select: (s: JobsState) => T): T {
  const store = useContext(JobsContext)
  return useSyncExternalStore(store.subscribe, () => select(store.get()))
}

export function useJobs(): JobsState {
  return useJobsValue((s) => s)
}

/** The live job of a volume (queued/running), if any. */
export function useVolumeJob(volumeId: number): JobEvent | undefined {
  return useJobsValue(({ jobs }) =>
    Object.values(jobs).find((e) => e.job.volume_id === volumeId && ACTIVE.has(e.job.status)),
  )
}

/** One job, live or just ended. */
export function useJob(id: number | undefined): JobRow | undefined {
  return useJobsValue(({ jobs }) => Object.values(jobs).find((e) => e.job.id === id)?.job)
}

/** Ids of the volumes with a live job, sorted and joined by commas (a string compares by value). */
export function useBusyVolumes(): string {
  return useJobsValue(({ jobs }) =>
    Object.values(jobs)
      .filter((e) => ACTIVE.has(e.job.status))
      .map((e) => e.job.volume_id)
      .sort((a, b) => a - b)
      .join(),
  )
}

/** Stop a job. It ends only once the scene at work is saved, a minute or more with a slow model:
 * `stopping` is true meanwhile on every screen that shows the job, whichever one asked. */
export function useStopJob(jobId: number) {
  const mutationKey = ['stop-job', jobId]
  const stop = useMutation({
    mutationKey,
    gcTime: Infinity, // still "stopping" after a look at another page
    mutationFn: async () =>
      unwrap(await (await api()).POST('/api/v1/jobs/{job_id}/stop', { params: { path: { job_id: jobId } } })),
  })
  const last = useMutationState({ filters: { mutationKey }, select: (m) => m.state }).at(-1)
  return { stop: () => stop.mutate(), stopping: last?.status === 'pending' || last?.status === 'success', error: last?.error ?? null }
}

// Which visit of a page reported a job's success: the next visit does not repeat it.
const reportedBy = new Map<number, symbol>()

/** True for a job that ended in this session, on the first page visit that reports it. */
export function useJustEnded(jobId: number | undefined): boolean {
  const { ended } = useJobs()
  const [visit] = useState(() => Symbol('visit'))
  const fresh = jobId !== undefined && Boolean(ended[jobId]) && (reportedBy.get(jobId) ?? visit) === visit
  useEffect(() => {
    if (fresh) reportedBy.set(jobId, visit)
  }, [fresh, jobId, visit])
  return fresh
}

/** The volume a job was on at its previous event, when it has moved on since (a series queue
 * goes volume by volume, ADR-0021); records where the job is now. */
export function movedFrom(where: Map<number, number>, job: JobRow): number | undefined {
  const before = where.get(job.id)
  where.set(job.id, job.volume_id)
  return before !== undefined && before !== job.volume_id ? before : undefined
}
