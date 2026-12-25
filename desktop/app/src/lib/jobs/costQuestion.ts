import type { TFunction } from 'i18next'
import { usd } from '../text/format'

type PlanPrice = {
  high_usd: number | null
  unpriced: string[]
  quota: string[]
  spares: string[]
  export_only?: boolean
}

/** The question, after the models elsewhere that may get refused or failed lines: they are not in
 * its price, and a book translated on this machine would leave it through them. */
export function withSpares(ask: string, spares: string[] | undefined, t: TFunction): string {
  return spares?.length ? `${t('flow.spares', { models: spares.join(', ') })}\n\n${ask}` : ask
}

/** The question, after the subscriptions that do part of the work beside models that cost money:
 * its price and its cap are about the money only. */
export function withQuota(ask: string, quota: string[] | undefined, t: TFunction): string {
  return quota?.length ? `${t('flow.quotaNote', { models: quota.join(', ') })}\n\n${ask}` : ask
}

/** A subscription does the work and nothing else costs money: there is no price to quote, and no
 * cap that would stop it. */
export function onlyQuota(p: Pick<PlanPrice, 'high_usd' | 'quota'>): boolean {
  return p.quota.length > 0 && p.high_usd === 0
}

/** "0,10–0,20 US$", or what stands in for a price: free, a subscription, unknown. */
export function priceRange(
  low: number | null | undefined,
  high: number | null | undefined,
  quota: string[],
  t: TFunction,
  lang: string,
): string {
  if (low == null || high == null) return t('flow.unpriced')
  if (high === 0) return t(quota.length > 0 ? 'flow.quota' : 'flow.free')
  return `${usd(low, lang)}–${usd(high, lang)}`
}

/**
 * The question asked before a paid full run. A model without a known upfront price is not
 * blocked and is not asked about twice: explain calmly that spending follows the provider's
 * account limit (and updates live when the API reports usage.cost).
 */
export function costQuestions(p: PlanPrice, range: string, cap: string | null, t: TFunction): string[] {
  if (onlyQuota(p)) return [withSpares(t('flow.askQuota', { models: p.quota.join(', ') }), p.spares, t)]
  const ask =
    p.unpriced.length > 0
      ? t('flow.askUnpriced', { models: p.unpriced.join(', ') })
      : cap === null
        ? t('flow.askNoCap', { range })
        : t('flow.ask', { range, cap })
  return [withSpares(withQuota(ask, p.quota, t), p.spares, t)]
}

/**
 * The question for the automatic mode: same one-cost-question rule as the pipeline, worded with
 * the automatic run's range, time and cap (the plan already prices its AI review and redo pass).
 * Only the EPUB left to write: no model, no price, no cap.
 */
export function autoQuestions(
  p: PlanPrice,
  range: string,
  time: string,
  cap: string | null,
  t: TFunction,
): string[] {
  if (p.export_only) return [t('flow.askExport')]
  if (onlyQuota(p)) return [withSpares(t('flow.askAutoQuota', { models: p.quota.join(', '), time }), p.spares, t)]
  const ask =
    p.unpriced.length > 0
      ? t('flow.askAutoUnpriced', { models: p.unpriced.join(', '), range, time })
      : cap === null
        ? t('flow.askAutoNoCap', { range, time })
        : t('flow.askAuto', { range, time, cap })
  return [withSpares(withQuota(ask, p.quota, t), p.spares, t)]
}

type TrialPrice = { sample_high_usd?: number | null; sample_quota?: string[]; translate_spares?: string[] }

/** The question before a trial: it reads ahead and translates one chapter, and never reviews. */
export function trialQuestion(p: TrialPrice | undefined, range: string, t: TFunction): string {
  const quota = p?.sample_quota ?? []
  const ask = onlyQuota({ quota, high_usd: p?.sample_high_usd ?? null })
    ? t('flow.tryAskQuota', { models: quota.join(', ') })
    : withQuota(t('flow.tryAsk', { range }), quota, t)
  return withSpares(ask, p?.translate_spares, t)
}
