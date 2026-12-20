// One live view of every job, fed by the sidecar's SSE stream (`components/JobsProvider`); other
// screens read it here and their queries are refreshed when a job of their volume changes.
import { createContext, useContext } from 'react'
import type { Schemas } from '../api/client'

export type JobRow = Schemas['JobRow']

export interface JobEvent {
  job: JobRow
  volume_cost_usd: number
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
}

export const JobsContext = createContext<JobsState>({ jobs: {}, routes: {} })

export const ACTIVE = new Set(['queued', 'running'])

export function useJobs(): JobsState {
  return useContext(JobsContext)
}

/** The live job of a volume (queued/running), if any. */
export function useVolumeJob(volumeId: number): JobEvent | undefined {
  const { jobs } = useJobs()
  return Object.values(jobs).find((e) => e.job.volume_id === volumeId && ACTIVE.has(e.job.status))
}

/** The volume a job was on at its previous event, when it has moved on since (a series queue
 * goes volume by volume, ADR-0021); records where the job is now. */
export function movedFrom(where: Map<number, number>, job: JobRow): number | undefined {
  const before = where.get(job.id)
  where.set(job.id, job.volume_id)
  return before !== undefined && before !== job.volume_id ? before : undefined
}
