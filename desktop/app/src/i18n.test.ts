import { afterEach, describe, expect, it, vi } from 'vitest'
import i18n from './i18n'

describe('i18n', () => {
  afterEach(() => void i18n.changeLanguage('vi'))

  it('uses the singular in English when count is 1', async () => {
    await i18n.changeLanguage('en')
    expect(i18n.t('tools.found', { count: 1 })).toBe('1 line will change')
    expect(i18n.t('tools.found', { count: 2 })).toBe('2 lines will change')
    expect(i18n.t('tools.replaced', { count: 1, skipped: 0 })).toBe('Replaced 1 line, skipped 0.')
    await i18n.changeLanguage('vi')
    expect(i18n.t('tools.found', { count: 1 })).toBe(i18n.t('tools.found', { count: 2 }).replace('2', '1'))
  })

  it('keeps <html lang> in step with the chosen language', async () => {
    const page = { documentElement: { lang: 'vi' } } // tests run without a DOM
    vi.stubGlobal('document', page)
    try {
      await i18n.changeLanguage('en')
      expect(page.documentElement.lang).toBe('en')
      await i18n.changeLanguage('vi')
      expect(page.documentElement.lang).toBe('vi')
    } finally {
      vi.unstubAllGlobals()
    }
  })
})
