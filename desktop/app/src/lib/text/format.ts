// Display helpers shared by every screen (numbers in the user's locale).

/** The slice of i18next's `t` these helpers need (tests pass a plain function). */
export type Translate = (key: string, options: Record<string, unknown>) => string

export function usd(value: number, locale = 'vi-VN'): string {
  // A price too small for three decimals still is not nothing: "<0,001 US$", never "0,000 US$".
  if (value > 0 && value < 0.001) return `<${usd(0.001, locale)}`
  const digits = value > 0 && value < 0.1 ? 3 : 2
  return new Intl.NumberFormat(locale, {
    style: 'currency',
    currency: 'USD',
    minimumFractionDigits: digits,
    maximumFractionDigits: digits,
  }).format(value)
}

export function percent(done: number, total: number): number {
  if (total <= 0) return 0
  return Math.max(0, Math.min(100, Math.round((done / total) * 100)))
}

/** Seconds a job still needs at its average pace so far; null until there is enough to go on
 * (under 5% done the guess swings too much to be worth showing). */
export function remaining(startedAt: string, progress: number, now = Date.now()): number | null {
  const started = Date.parse(startedAt)
  if (!Number.isFinite(started) || progress < 0.05 || progress >= 1) return null
  const elapsed = (now - started) / 1000
  if (elapsed <= 0) return null
  return (elapsed / progress) * (1 - progress)
}

/** Seconds → "1 giờ 5 phút" / "3 phút" / "40 giây" (rounded, for ETAs). */
export function duration(seconds: number, t: Translate): string {
  const s = Math.max(0, Math.round(seconds))
  if (s < 60) return t('time.seconds', { count: s })
  const m = Math.round(s / 60)
  if (m < 60) return t('time.minutes', { count: m })
  return t('time.hours', { h: Math.floor(m / 60), m: m % 60 })
}
