// Blind model comparison (ADR-0020): small pure helpers for the Compare page.
import type { Effort } from '../jobs/stages'

/** A "provider:model" with both parts. */
export function complete(spec: string): boolean {
  const at = spec.indexOf(':')
  return at > 0 && spec.slice(at + 1).trim() !== ''
}

/** The most models one comparison takes (services.COMPARE_LABELS). */
export const MAX_MODELS = 6

/** One version to make: a model and how much it reasons. */
export interface Side {
  spec: string
  effort: Effort
}

/** A model named more than once at one effort, or null (the server refuses it). */
export function repeated(sides: readonly Side[]): string | null {
  const names = sides.map((s) => ({ spec: s.spec.trim(), effort: s.effort })).filter((s) => s.spec !== '')
  const twice = names.find((s, i) => names.findIndex((x) => x.spec === s.spec && x.effort === s.effort) !== i)
  return twice?.spec ?? null
}

/** Two to six complete sides, no two alike. */
export function listReady(sides: readonly Side[]): boolean {
  return sides.length >= 2 && sides.length <= MAX_MODELS && sides.every((s) => complete(s.spec)) && repeated(sides) === null
}

export interface ConnOption {
  id: string
  status: string
  kind: string
  suggested_models: readonly string[]
}

/** The model when its provider can be used now and it is not `but`, the one already there; else '':
 *  a comparison never starts on one without a key. */
export function usable(spec: string | undefined, conns: readonly ConnOption[], but = ''): string {
  const id = spec?.split(':', 1)[0]
  return spec && spec !== but && conns.some((c) => c.id === id && c.status === 'ready') ? spec : ''
}

/** Suggest a sensible second model when the user has not picked one yet: prefer another ready
 * non-local provider, otherwise another distinct model offered by the first model's provider. */
export function suggestSecondModel(
  first: string,
  firstProviderModels: readonly string[],
  conns: readonly ConnOption[],
): string {
  const trimmed = first.trim()
  const at = trimmed.indexOf(':')
  const providerA = at > 0 ? trimmed.slice(0, at) : ''
  const other = conns.find(
    (c) => c.id !== providerA && c.status === 'ready' && c.kind !== 'local' && c.suggested_models[0],
  )
  if (other && other.suggested_models[0]) return `${other.id}:${other.suggested_models[0]}`
  if (!providerA) return ''
  const connA = conns.find((c) => c.id === providerA)
  const pool = [...new Set([...(connA?.suggested_models ?? []), ...firstProviderModels])]
  const second = pool.find((m) => m.trim() !== '' && `${providerA}:${m.trim()}` !== trimmed)
  return second ? `${providerA}:${second.trim()}` : ''
}

export type CompareStep = 'prescan' | { turn: number; of: number }

/** Which step a running comparison is on, from its "2/3 Lượt 1: …" progress message. The
 *  translations run in a random order, so the step never says which side it is. */
export function compareStep(message: string): CompareStep | null {
  const m = /^(\d)\/(\d) /.exec(message)
  if (!m) return null
  const [step, steps] = [Number(m[1]), Number(m[2])]
  if (step < 1 || step > steps) return null
  return step === 1 ? 'prescan' : { turn: step - 1, of: steps - 1 }
}
