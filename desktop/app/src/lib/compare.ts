// Blind model comparison (ADR-0020): small pure helpers for the Compare page.

/** Placeholder tags (<t1>…</t1>) mark the book's formatting, not words to judge. */
export function stripTags(text: string): string {
  return text.replace(/<\/?t\d+\/?>/g, '')
}

/** A "provider:model" with both parts. */
export function complete(spec: string): boolean {
  const at = spec.indexOf(':')
  return at > 0 && spec.slice(at + 1).trim() !== ''
}

/** Two complete specs that name different models (the server refuses the same one twice). */
export function pairReady(a: string, b: string): boolean {
  return complete(a) && complete(b) && a.trim() !== b.trim()
}

export type CompareStep = 'prescan' | 1 | 2

/** Which step a running comparison is on, from its "2/3 Lượt 1: …" progress message. The two
 *  translations run in a random order, so the step never says which side (A or B) it is. */
export function compareStep(message: string): CompareStep | null {
  const m = /^(\d)\/3 /.exec(message)
  if (!m) return null
  return (['prescan', 1, 2] as const)[Number(m[1]) - 1] ?? null
}
