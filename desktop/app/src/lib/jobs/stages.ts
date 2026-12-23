// "Use this provider for every step": what the step models become after a key is saved.
import type { Schemas } from '../../api/client'

type Stages = Schemas['StageModels']

const provider = (spec: string) => spec.split(':', 1)[0]

/** Every step on `connId:model`; the switch list and a fallback on that same provider go (a
 * fallback must come from another vendor), a fallback elsewhere stays. */
export function allStepsTo(stages: Stages, connId: string, model: string): Stages {
  const spec = `${connId}:${model}`
  const fallback = stages.fallback && provider(stages.fallback) !== connId ? stages.fallback : null
  return { translate: spec, prescan_map: spec, prescan_reduce: spec, fallback, translate_chain: [] }
}

/** True when every step already runs on this provider. */
export function allStepsOn(stages: Stages, connId: string): boolean {
  return [stages.translate, stages.prescan_map, stages.prescan_reduce].every((s) => provider(s) === connId)
}
