// The persisted progress history of one app job (GET /jobs/{id}/log). The newest page is polled
// while the job runs; older pages are fetched only when the reader asks for them. Every page is
// merged by id, so a line that falls off the newest page after another poll is not lost.
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { useCallback, useState } from 'react'
import { api, unwrap, type Schemas } from '../../api/client'

export type JobLogRow = Schemas['JobLogRow']

export interface JobLogHistory {
  entries: JobLogRow[]
  /** True once the oldest stored line is in hand; no older page can be requested. */
  complete: boolean
}

const PAGE = 200

async function page(jobId: number, beforeId?: number) {
  return unwrap(
    await (await api()).GET('/api/v1/jobs/{job_id}/log', {
      params: {
        path: { job_id: jobId },
        query: beforeId === undefined ? { limit: PAGE } : { limit: PAGE, before_id: beforeId },
      },
    }),
  )
}

/** Add a page to the history by id. A newer *page* can start past an older one's first line;
 * keeping the previous lines is what stops that boundary line from disappearing. */
export function mergeLog(
  history: JobLogHistory | undefined,
  incoming: readonly JobLogRow[],
  hasMore: boolean,
): JobLogHistory {
  const previousNewest = history?.entries.at(-1)?.id
  const incomingOldest = incoming[0]?.id
  // A poll that moved past everything cached while the observer was away: keeping the old
  // lines would leave an unknown gap between them, and loading "older" from the oldest cached
  // line could never fill it. Start again from this newest page; older pages are re-fetched.
  if (
    previousNewest !== undefined &&
    incomingOldest !== undefined &&
    incomingOldest > previousNewest &&
    hasMore
  ) {
    return { entries: [...incoming].sort((a, b) => a.id - b.id), complete: false }
  }
  const byId = new Map((history?.entries ?? []).map((entry) => [entry.id, entry]))
  for (const entry of incoming) byId.set(entry.id, entry)
  return {
    entries: [...byId.values()].sort((a, b) => a.id - b.id),
    complete: Boolean(history?.complete) || !hasMore,
  }
}

export function useJobLog(jobId: number, active: boolean) {
  const qc = useQueryClient()
  const [olderState, setOlderState] = useState<{
    jobId: number
    loading: boolean
    error: Error | null
  }>({ jobId, loading: false, error: null })
  const loadingOlder = olderState.jobId === jobId ? olderState.loading : false
  const olderError = olderState.jobId === jobId ? olderState.error : null
  const latest = useQuery({
    queryKey: ['job-log', jobId],
    queryFn: async ({ queryKey }) => {
      const fresh = await page(jobId)
      // Read the cache after the request: an older-page load may have finished meanwhile.
      const previous = qc.getQueryData<JobLogHistory>(queryKey)
      return mergeLog(previous, fresh.entries, fresh.has_more)
    },
    refetchInterval: active ? 1500 : false,
  })
  const loadOlder = useCallback(async () => {
    const history = qc.getQueryData<JobLogHistory>(['job-log', jobId])
    const oldestId = history?.entries[0]?.id
    if (oldestId === undefined || loadingOlder) return
    setOlderState({ jobId, loading: true, error: null })
    try {
      const result = await page(jobId, oldestId)
      qc.setQueryData<JobLogHistory>(['job-log', jobId], (previous) =>
        mergeLog(previous, result.entries, result.has_more),
      )
      setOlderState((prev) => (prev.jobId === jobId ? { jobId, loading: false, error: null } : prev))
    } catch (err) {
      const error = err instanceof Error ? err : new Error(String(err))
      setOlderState((prev) => (prev.jobId === jobId ? { jobId, loading: false, error } : prev))
    }
  }, [jobId, loadingOlder, qc])

  return {
    entries: latest.data?.entries ?? [],
    hasMore: latest.data !== undefined && !latest.data.complete,
    loadOlder,
    loadingOlder,
    error: latest.error ?? olderError,
    isLoading: latest.isPending,
    isError: latest.isError && latest.data === undefined,
  }
}
