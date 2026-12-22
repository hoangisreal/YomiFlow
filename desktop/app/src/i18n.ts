// i18next setup. The strings live in ./locales, one file per language: vi.ts (first, and the shape every
// other language must match) and en.ts.
import i18n from 'i18next'
import { initReactI18next } from 'react-i18next'
import { en } from './locales/en'
import { vi } from './locales/vi'

export const LANGS = ['vi', 'en'] as const
export type Lang = (typeof LANGS)[number]

const stored = (() => {
  try {
    return localStorage.getItem('yomiflow.lang')
  } catch {
    return null
  }
})()

void i18n.use(initReactI18next).init({
  resources: { vi: { translation: vi }, en: { translation: en } },
  lng: stored === 'en' ? 'en' : 'vi',
  fallbackLng: 'vi',
  interpolation: { escapeValue: false }, // React escapes
})

// Screen readers pick their voice (and browsers their hyphenation) from <html lang>.
function markLang(lang: string): void {
  if (typeof document !== 'undefined') document.documentElement.lang = lang
}
markLang(i18n.language)
i18n.on('languageChanged', markLang)

export function setLang(lang: Lang): void {
  void i18n.changeLanguage(lang)
  try {
    localStorage.setItem('yomiflow.lang', lang) // a UI preference, never a secret
  } catch {
    /* storage may be disabled */
  }
}

export default i18n
