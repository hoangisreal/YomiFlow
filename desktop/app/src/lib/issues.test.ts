import { describe, expect, it } from 'vitest'
import { issueLabel, originLabel } from './issues'

const t = (key: string, options: Record<string, unknown>) =>
  ({ 'inbox.codes.deviation': 'Deliberate', 'editor.origins.human': 'Hand edit', 'editor.origins.echo': 'Dry run' })[key] ??
  String(options.defaultValue ?? key)

describe('code labels', () => {
  it('words a QA code and keeps an unknown one', () => {
    expect(issueLabel('deviation', t)).toBe('Deliberate')
    expect(issueLabel('brand_new', t)).toBe('brand_new')
  })
  it('names the model, else the origin, and calls echo a dry run', () => {
    expect(originLabel('deepseek-flash', 'llm', t)).toBe('deepseek-flash')
    expect(originLabel(null, 'human', t)).toBe('Hand edit')
    expect(originLabel('echo', 'llm', t)).toBe('Dry run')
  })
})
