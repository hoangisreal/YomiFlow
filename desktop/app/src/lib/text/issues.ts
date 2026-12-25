// Labels for the codes the sidecar sends (QA issue kinds, translation origins): a person sees
// words, never "deviation" or "override".
import type { Schemas } from '../../api/client'
import type { Translate } from './format'

type Issue = Schemas['QaIssueRow']

/** A QA issue kind in the app's language; an unknown code (a newer sidecar) is shown as is. */
export function issueLabel(code: string, t: Translate): string {
  return t(`flow.rules.codes.${code}`, { defaultValue: t(`inbox.codes.${code}`, { defaultValue: code }) })
}

/** Where a translation came from: the model's name when known, else its origin in words. A
 * dry run's echo is named as such, not as a model. */
export function originLabel(model: string | null | undefined, origin: string, t: Translate): string {
  if (model === 'echo') return t('editor.origins.echo', {})
  if (model) return model
  return t(`editor.origins.${origin}`, { defaultValue: origin })
}

// Findings about English left in a line: those can be taught "keep this as is".
export const TEACHABLE = new Set(['echo', 'english'])

/** The phrase to offer keeping: a short line (a name, a title) without its quotes; otherwise
 *  nothing, so the reader types the name. The "english" finding only lists plain English words
 *  ("the", "and"), which must never be kept. */
export function suggestKeep(issue: Issue, line: string): string {
  if (issue.code !== 'echo') return ''
  const bare = line.replace(/^[\s“”"'‘’—–-]+|[\s“”"'‘’.,!?…—–-]+$/g, '')
  return bare.split(/\s+/).length <= KEEP_SUGGEST_WORDS ? bare : ''
}
const KEEP_SUGGEST_WORDS = 6

export interface CharacterLabel {
  code: string
  name: string
  name_vi?: string | null
}

/** Expand leading ``src→dst:`` character codes in QA messages (``Pair src→dst`` in the notebook's
 * own findings) to readable names while leaving the underlying server/DB format untouched. */
export function readableIssueMessage(message: string, characters: readonly CharacterLabel[]): string {
  const m = /^()([^\s:;→]+)→([^\s:;→]+)(:\s*)/.exec(message) ?? /^(Cặp xưng hô |Pair )([^\s:;→]+)→([^\s:;→]+)(:?\s*)/.exec(message)
  if (!m) return message
  const byCode = new Map(characters.map((c) => [c.code, c.name_vi?.trim() || c.name]))
  const src = byCode.get(m[2])
  const dst = byCode.get(m[3])
  if (!src && !dst) return message
  return `${m[1]}${src ?? m[2]} → ${dst ?? m[3]}${m[4]}${message.slice(m[0].length)}`
}
