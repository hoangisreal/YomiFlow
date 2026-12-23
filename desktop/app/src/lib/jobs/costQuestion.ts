import type { TFunction } from 'i18next'

type PlanPrice = { model: string; unpriced: string[] }

/**
 * The questions asked before a paid full run, in order. A model without a known price counts
 * as 0 USD, so the cap cannot stop it: say so instead of promising a stop, and ask once more
 * (release audit 2026-12-15). Subscriptions are never in `unpriced` (quota, not money).
 */
export function costQuestions(p: PlanPrice, range: string, cap: string | null, t: TFunction): string[] {
  if (p.unpriced.length === 0) return [t('flow.ask', { range, cap: cap ?? t('flow.noCap') })]
  const models = p.unpriced.join(', ')
  return [t('flow.askUnpriced', { models }), t('flow.askUnpricedAgain', { models })]
}

/**
 * The questions for the automatic mode: same one-cost-question rule as the pipeline, worded with
 * the automatic run's range, time and cap (the plan already prices its AI review and redo pass).
 */
export function autoQuestions(
  p: PlanPrice,
  range: string,
  time: string,
  cap: string | null,
  t: TFunction,
): string[] {
  if (p.unpriced.length === 0) {
    return [t('flow.askAuto', { range, time, cap: cap ?? t('flow.noCap') })]
  }
  const models = p.unpriced.join(', ')
  return [t('flow.askAutoUnpriced', { models, range, time }), t('flow.askUnpricedAgain', { models })]
}
