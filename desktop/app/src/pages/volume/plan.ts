// The pipeline steps, and the cost and time words the volume page quotes.
import type { TFunction } from 'i18next'
import type { Schemas } from '../../api/client'
import { duration, usd } from '../../lib/text/format'

export const STEP_KEYS = ['prescan', 'translate', 'pronoun-fix', 'refine', 'qa'] as const
// Automatic mode also writes the file (pipeline.AUTO_STEPS).
export const AUTO_KEYS = [...STEP_KEYS, 'export'] as const
export const AUTO_KINDS = new Set(['auto', 'series-auto'])
// The steps of a trial chapter (pipeline.SAMPLE_STEPS); kinds whose message counts steps.
export const SAMPLE_KEYS: readonly (typeof STEP_KEYS)[number][] = ['prescan', 'translate', 'qa']
export const STAGED = new Set(['pipeline', 'sample', 'auto', 'series-queue', 'series-auto'])

export type Summary = Schemas['VolumeSummary']
export type Plan = Schemas['PipelinePlan']

export function money(v: number | null | undefined, lang: string): string {
  return v === null || v === undefined ? '—' : usd(v, lang)
}

/** The cost as a range, the time, the cap: what the start button and its question quote. */
export function planWords(p: Plan | undefined, t: TFunction, lang: string) {
  const priced = p && p.low_usd !== null && p.high_usd !== null
  // A local model or a free one costs nothing: say so rather than "0 US$–0 US$".
  const nothing = p?.local ? t('flow.local') : priced && p.high_usd === 0 ? t('flow.free') : null
  const range = nothing ?? (priced ? `${money(p.low_usd, lang)}–${money(p.high_usd, lang)}` : t('flow.unpriced'))
  const time = p ? `${duration(p.low_minutes * 60, t)}–${duration(p.high_minutes * 60, t)}` : ''
  const cap = p?.cap_usd ? money(p.cap_usd, lang) : null
  const trialPriced = p && p.sample_low_usd != null && p.sample_high_usd != null
  const trial = nothing ?? (trialPriced ? `${money(p.sample_low_usd, lang)}–${money(p.sample_high_usd, lang)}` : t('flow.unpriced'))
  return { range, time, cap, trial }
}
