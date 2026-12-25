import { describe, expect, it } from 'vitest'
import i18n from '../../i18n'
import { issueLabel, originLabel, readableIssueMessage } from './issues'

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
  it('expands leading character codes in pronoun QA messages without altering unknown ones', () => {
    const chars = [
      { code: 'wn', name: 'Wakamatsuya no Oyaji', name_vi: '' },
      { code: 'bo', name: 'Boku', name_vi: 'Tôi' },
    ]
    expect(readableIssueMessage('wn→bo: dùng “chị” nhưng bảng xưng hô là tớ/cậu', chars)).toBe(
      'Wakamatsuya no Oyaji → Tôi: dùng “chị” nhưng bảng xưng hô là tớ/cậu',
    )
    expect(readableIssueMessage('Pair wn→bo is translated differently', chars)).toBe(
      'Pair Wakamatsuya no Oyaji → Tôi is translated differently',
    )
    expect(readableIssueMessage('xx→yy: giữ nguyên', chars)).toBe('xx→yy: giữ nguyên')
    expect(readableIssueMessage('Dấu ngoặc kép lệch cặp: 1 mở, 0 đóng', chars)).toBe(
      'Dấu ngoặc kép lệch cặp: 1 mở, 0 đóng',
    )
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
