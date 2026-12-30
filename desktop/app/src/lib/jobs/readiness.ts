// "Chưa kết nối AI": whether the models a run needs can start here (key present, store open,
// binary installed). The backend computes it without the network; see services.stage_readiness.
import { useQuery } from '@tanstack/react-query'
import { api, unwrap, type Schemas } from '../../api/client'

export type StageReadiness = Schemas['StageReadiness']

/** The steps whose model cannot run yet; a list still loading counts as nothing to fix. */
export function notReady(rows: readonly StageReadiness[] | undefined): StageReadiness[] {
  return (rows ?? []).filter((r) => r.status !== 'ready')
}

/** Local programs (Ollama, LM Studio) that are installed but not running: starting them is
 *  the whole fix, so the page offers "Check again" instead of "add a key". `only`: nothing
 *  else is missing. */
export function stoppedApps(rows: readonly StageReadiness[]): { apps: string[]; only: boolean } {
  const stopped = rows.filter((r) => r.status === 'not_running')
  return { apps: [...new Set(stopped.map((r) => r.label || r.connection))], only: stopped.length > 0 && stopped.length === rows.length }
}

const STEPS = 3 // reading ahead, merging the notebook, translating

/** The steps to list one by one. None when every step only lacks a key: nobody chose those models
 *  yet, and naming the preset ones reads as if the app needed them. */
export function stepsToName(rows: readonly StageReadiness[]): StageReadiness[] {
  const nothingYet = rows.length >= STEPS && rows.every((r) => r.status === 'missing_key')
  return nothingYet ? [] : [...rows]
}

/** Every paid step's model; under ['connections'] so saving a key on Settings refreshes it. */
export function useReadiness() {
  return useQuery({
    queryKey: ['connections', 'readiness'],
    queryFn: async () => unwrap(await (await api()).GET('/api/v1/readiness')),
  })
}
