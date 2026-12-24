// A QA finding's message in the app's language. The core stores it in Vietnamese, and a finding
// the reader dismissed is recognised by that text, so it is reworded here, for display only:
// `issueText` in locales/vi.ts holds the stored wordings (the core's qa/; a contract test compares
// them), the same keys in en.ts what to show.
import type { TFunction } from 'i18next'
import { vi } from '../../locales/vi'

type Values = Record<string, string>

// The tag checks' own wording (segment/placeholder.py), stored inside a "placeholder" finding.
const TAG_PROBLEMS = {
  unknown: 'unknown placeholder {{tag}}',
  duplicate: 'duplicate placeholder {{tag}}',
  kind: '{{tag}} must be written as {{want}}',
  moved: '{{tag}} moved out of its enclosing placeholder',
  crossed: '{{tag}} closes the wrong placeholder',
  unclosed: 'unclosed {{tags}}',
  missing: 'missing {{tags}}',
  empty: 'trống', // engines/lines.py check_line
  // Why a line has no translation at all (translate/run_base.py, scene.py).
  absent: 'thiếu đoạn này',
  cut: 'bản dịch bị cắt ở giới hạn token',
  // engines/lines.py lost_text
  lostSpeech: 'thiếu một lời thoại của đoạn gốc',
  lostNarration: 'thiếu câu kể nằm ngoài lời thoại của đoạn gốc',
  remark: 'có lời nhận xét của AI thay vì bản dịch',
}

/** "a {{x}} b" as a pattern that reads x back out of a message. */
function pattern(form: string): RegExp {
  const parts = form
    .split(/\{\{(\w+)\}\}/)
    .map((part, i) => (i % 2 ? `(?<${part}>.+?)` : part.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')))
  return new RegExp(`^${parts.join('')}$`, 's')
}
const patterns = (forms: Values) => Object.entries(forms).map(([key, form]) => [key, pattern(form)] as const)
const ISSUES = patterns(vi.issueText)
const TAGS = patterns(TAG_PROBLEMS)

function find(forms: ReturnType<typeof patterns>, text: string): [string, Values] | null {
  for (const [key, re] of forms) {
    const m = re.exec(text)
    if (m) return [key, { ...m.groups }]
  }
  return null
}

function tagText(problem: string, t: TFunction): string {
  const found = find(TAGS, problem)
  return found ? t(`issueTags.${found[0]}`, found[1]) : problem
}

/** The message as the reader should see it; one with no known form (a newer or older core) is
 * shown as stored. */
export function issueText(message: string, t: TFunction): string {
  const found = find(ISSUES, message)
  if (!found) return message
  const [key, values] = found
  if (values.problem) values.problem = values.problem.split('; ').map((p) => tagText(p, t)).join('; ')
  return t(`issueText.${key}`, values)
}
