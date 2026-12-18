import { describe, expect, it } from 'vitest'
import i18n from '../i18n'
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

describe("translator's note codes", () => {
  it('have words in both languages (the inbox never shows the raw code)', async () => {
    try {
      for (const lang of ['vi', 'en']) {
        await i18n.changeLanguage(lang)
        const tr = (key: string, options: Record<string, unknown>) => i18n.t(key, options)
        for (const code of ['translator_note_long', 'translator_note_dup']) {
          expect(issueLabel(code, tr)).not.toBe(code)
        }
        expect(i18n.t('errors.translator_note_too_long', { max: 600 })).toContain('600')
      }
    } finally {
      await i18n.changeLanguage('vi')
    }
  })
})
