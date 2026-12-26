// The model and reasoning effort of each step: what the page shows and what a change saves.
import type { Schemas } from '../../api/client'

type Stages = Schemas['StageModels']
type Levels = NonNullable<Stages['effort']>

export const EFFORTS = ['off', 'low', 'medium', 'high'] as const
export type Effort = (typeof EFFORTS)[number]
export type EffortStep = Exclude<keyof Levels, 'spares' | 'fallback'>

const provider = (spec: string) => spec.split(':', 1)[0]

/** Every step on `connId:model`; the switch list and a fallback on that same provider go (a
 * fallback must come from another vendor), a fallback elsewhere stays. The review follows the
 * notebook step again. Steps keep their effort. */
export function allStepsTo(stages: Stages, connId: string, model: string): Stages {
  const spec = `${connId}:${model}`
  const fallback = stages.fallback && provider(stages.fallback) !== connId ? stages.fallback : null
  return {
    translate: spec,
    prescan_map: spec,
    prescan_reduce: spec,
    review: null,
    fallback,
    translate_chain: [],
    effort: { ...stages.effort, spares: {} },
  }
}

/** True when every step already runs on this provider. */
export function allStepsOn(stages: Stages, connId: string): boolean {
  const { translate, prescan_map, prescan_reduce } = stages
  return [translate, prescan_map, prescan_reduce, reviewModel(stages)].every((s) => provider(s) === connId)
}

/** The model of the AI review: the one that merges the notebook unless another is set. */
export const reviewModel = (stages: Stages) => stages.review ?? stages.prescan_reduce

/** The level a step runs at, as `effort_for` in config.py says; `run` is `[run] thinking`. */
export function effortOf(stages: Stages, step: EffortStep, run: Effort): Effort {
  const unset = step === 'prescan_map' || step === 'prescan_reduce' ? 'off' : run
  return stages.effort?.[step] ?? unset
}

export const withEffort = (stages: Stages, patch: Partial<Levels>): Stages => ({
  ...stages,
  effort: { ...stages.effort, ...patch },
})

/** Null: as the translate step. */
export const spareEffort = (stages: Stages, spec: string): Effort | null => stages.effort?.spares?.[spec] ?? null

export function setSpareEffort(stages: Stages, spec: string, level: Effort | null): Stages {
  const spares = { ...stages.effort?.spares }
  if (level) spares[spec] = level
  else delete spares[spec]
  return withEffort(stages, { spares })
}

/** Put another model at place `at` of the spare list, or none; levels are saved by model, so the
 * one of this place moves along. */
export function changeSpare(stages: Stages, at: number, spec: string | null): Stages {
  const chain = stages.translate_chain ?? []
  const old = chain[at] ?? ''
  const next = chain.flatMap((c, i) => (i !== at ? [c] : spec === null ? [] : [spec]))
  const level = spareEffort(stages, old)
  let out: Stages = { ...stages, translate_chain: next }
  if (!next.includes(old)) out = setSpareEffort(out, old, null)
  if (spec !== null && level && !chain.includes(spec)) out = setSpareEffort(out, spec, level)
  return out
}
