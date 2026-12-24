// Blind model comparison (ADR-0020): small pure helpers for the Compare page.

/** A "provider:model" with both parts. */
export function complete(spec: string): boolean {
  const at = spec.indexOf(':')
  return at > 0 && spec.slice(at + 1).trim() !== ''
}

/** The most models one comparison takes (services.COMPARE_LABELS). */
export const MAX_MODELS = 6

/** A model named more than once, or null (the server refuses the same one twice). */
export function repeated(specs: readonly string[]): string | null {
  const names = specs.map((s) => s.trim()).filter((s) => s !== '')
  return names.find((s, i) => names.indexOf(s) !== i) ?? null
}

/** Two to six complete specs that all name different models. */
export function listReady(specs: readonly string[]): boolean {
  return specs.length >= 2 && specs.length <= MAX_MODELS && specs.every(complete) && repeated(specs) === null
}

export interface ConnOption {
  id: string
  status: string
  kind: string
  suggested_models: readonly string[]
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
