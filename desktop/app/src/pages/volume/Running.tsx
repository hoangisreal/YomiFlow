import { RunMonitor } from '../../components/RunMonitor'
import type { JobEvent } from '../../lib/jobs/jobs'

/** While running: the shared monitor, with a link to the all-jobs Monitor screen. */
export function Running({ job }: { job: JobEvent }) {
  return <RunMonitor job={job} linkToMonitor />
}
