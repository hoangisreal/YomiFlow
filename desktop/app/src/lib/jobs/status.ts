// A volume's status in words plus a tone. A running job wins over the stored
// status; then open warnings; then the stored status, with "exported" beating "translated".
import type { ChipTone } from '../../components/ui'
import type { Translate } from '../text/format'
import type { JobEvent } from './jobs'

export interface StatusInput {
  status: string
  open_issues?: number
  exported?: boolean
}

const TONE: Record<string, ChipTone> = {
  imported: 'idle',
  prescanned: 'idle',
  translating: 'running',
  translated: 'done',
}

export const LIBRARY_FILTERS = ['all', 'active', 'issues', 'done'] as const
export type LibraryFilter = (typeof LIBRARY_FILTERS)[number]

export interface FilterInput extends StatusInput {
  segments: number
  translated: number
}

/** Filter chips on the bookshelf: running or partially translated = active; open warnings =
 * issues; every segment translated = done. */
export function matchesLibraryFilter(vol: FilterInput, busy: boolean, filter: LibraryFilter): boolean {
  if (filter === 'all') return true
  const done = vol.segments > 0 && vol.translated >= vol.segments
  if (filter === 'issues') return Boolean(vol.open_issues)
  if (filter === 'done') return done && !busy
  if (filter === 'active') return busy || (!done && vol.translated > 0) || vol.status === 'prescanned' || vol.status === 'translating'
  return true
}

export function volumeStatus(
  vol: StatusInput,
  job: JobEvent | undefined,
  t: Translate,
): { tone: ChipTone; label: string } {
  if (job) {
    const kind = t(`status.kinds.${job.job.kind}`, { defaultValue: job.job.kind })
    return { tone: 'running', label: t('status.running', { kind, pct: Math.round(job.job.progress * 100) }) }
  }
  if (vol.open_issues) return { tone: 'running', label: t('status.issues', { count: vol.open_issues }) }
  if (vol.status === 'translated' && vol.exported) return { tone: 'done', label: t('status.exported', {}) }
  return { tone: TONE[vol.status] ?? 'idle', label: t(`status.${vol.status}`, { defaultValue: vol.status }) }
}
