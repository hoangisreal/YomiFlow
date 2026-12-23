// The "learn from an existing translation" panel (ADR-0017): small pure helpers, tested alone.
import type { Schemas } from '../../api/client'
import { usd } from './format'

type View = Schemas['ReferenceView']
type Examples = Schemas['ExamplesView']

/** Files the panel offers; the sidecar checks again (format, language, size, right volume). */
export const REFERENCE_ACCEPT = '.epub,.txt,application/epub+zip,text/plain'

/** bible/model.py MAX_STYLE_EXAMPLES: the prompt carries at most this many. */
export const MAX_EXAMPLES = 5

/** Share of English paragraphs paired with confidence, as a whole percent. */
export function alignedPercent(stats: View['stats']): number {
  return Math.round(stats.share * 100)
}

/** What one learn run would cost, or null when the model's price is unknown or free. */
export function learnPrice(view: View, lang: string): string | null {
  const v = view.learn_usd
  return v == null || v <= 0 ? null : `≈ ${usd(v, lang)}`
}

/** Candidate ids the series uses now (chosen examples carry no id: match on their text). */
export function chosenIds(view: Examples): string[] {
  const used = new Set(view.chosen.map((x) => `${x.source}\u0000${x.target}`))
  return view.candidates.filter((c) => used.has(`${c.source}\u0000${c.target}`)).map((c) => c.id)
}

/** Chosen passages that came from another volume (not present in this volume's candidates). */
export function otherChosenCount(view: Examples): number {
  const here = new Set(view.candidates.map((c) => `${c.source}\u0000${c.target}`))
  return view.chosen.filter((x) => !here.has(`${x.source}\u0000${x.target}`)).length
}

/** Tick or untick one candidate; a sixth tick is refused (returns the pick unchanged). */
export function togglePick(ids: string[], id: string): string[] {
  if (ids.includes(id)) return ids.filter((x) => x !== id)
  return ids.length >= MAX_EXAMPLES ? ids : [...ids, id]
}
