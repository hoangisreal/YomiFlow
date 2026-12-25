import type { TFunction } from 'i18next'

type PlanPrice = { model: string; unpriced: string[]; spares: string[] }

/** The question, after the models elsewhere that may get refused or failed lines: they are not in
 * its price, and a book translated on this machine would leave it through them. */
export function withSpares(ask: string, spares: string[] | undefined, t: TFunction): string {
  return spares?.length ? `${t('flow.spares', { models: spares.join(', ') })}\n\n${ask}` : ask
}

/**
 * The question asked before a paid full run. A model without a known upfront price is not
 * blocked and is not asked about twice: explain calmly that spending follows the provider's
 * account limit (and updates live when the API reports usage.cost).
 */
export function costQuestions(p: PlanPrice, range: string, cap: string | null, t: TFunction): string[] {
  const ask =
    p.unpriced.length > 0
      ? t('flow.askUnpriced', { models: p.unpriced.join(', ') })
      : cap === null
        ? t('flow.askNoCap', { range })
        : t('flow.ask', { range, cap })
  return [withSpares(ask, p.spares, t)]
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
  const ask =
    p.unpriced.length > 0
      ? t('flow.askAutoUnpriced', { models: p.unpriced.join(', '), range, time })
      : cap === null
        ? t('flow.askAutoNoCap', { range, time })
        : t('flow.askAuto', { range, time, cap })
  return [withSpares(ask, p.spares, t)]
}
