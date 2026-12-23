import type { TFunction } from 'i18next'

type PlanPrice = { model: string; unpriced: string[] }

/**
 * The question asked before a paid full run. A model without a known upfront price is not
 * blocked and is not asked about twice: explain calmly that spending follows the provider's
 * account limit (and updates live when the API reports usage.cost).
 */
export function costQuestions(p: PlanPrice, range: string, cap: string | null, t: TFunction): string[] {
  if (p.unpriced.length === 0) {
    return cap === null ? [t('flow.askNoCap', { range })] : [t('flow.ask', { range, cap })]
  }
  return [t('flow.askUnpriced', { models: p.unpriced.join(', ') })]
}

/**
 * The question for the automatic mode: same one-cost-question rule as the pipeline, worded with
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
    return cap === null
      ? [t('flow.askAutoNoCap', { range, time })]
      : [t('flow.askAuto', { range, time, cap })]
  }
  return [t('flow.askAutoUnpriced', { models: p.unpriced.join(', '), range, time })]
}
