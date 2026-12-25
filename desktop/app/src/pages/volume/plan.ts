// The pipeline steps, and the cost and time words the volume page quotes.
import type { TFunction } from 'i18next'
import type { Schemas } from '../../api/client'
import { priceRange } from '../../lib/jobs/costQuestion'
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
  // A local model costs nothing: say so rather than "0 US$–0 US$".
  const range = p?.local ? t('flow.local') : priceRange(p?.low_usd, p?.high_usd, p?.quota ?? [], t, lang)
  const time = p ? `${duration(p.low_minutes * 60, t)}–${duration(p.high_minutes * 60, t)}` : ''
  const cap = p?.cap_usd == null ? null : money(p.cap_usd, lang) // 0 is a cap: nothing paid runs
  const trial = p?.local
    ? t('flow.local')
    : priceRange(p?.sample_low_usd, p?.sample_high_usd, p?.sample_quota ?? [], t, lang)
  return { range, time, cap, trial }
}
