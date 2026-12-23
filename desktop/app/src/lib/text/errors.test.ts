import { afterEach, describe, expect, it } from 'vitest'
import i18n from '../../i18n'
import { errorText } from './errors'

describe('errorText', () => {
  afterEach(() => void i18n.changeLanguage('vi'))

  it('translates known error codes with interpolated params in both languages', async () => {
    await i18n.changeLanguage('en')
    expect(errorText('file_too_large', { mb: 512 }, 'fallback')).toContain('512 MB')
    await i18n.changeLanguage('vi')
    expect(errorText('file_too_large', { mb: 512 }, 'fallback')).toContain('512 MB')
  })

  it('falls back when code is missing, non-string or unknown', async () => {
    await i18n.changeLanguage('en')
    expect(errorText(null, {}, 'raw detail')).toBe('raw detail')
    expect(errorText(123, {}, 'raw detail')).toBe('raw detail')
    expect(errorText('future_unknown_code', {}, 'raw detail')).toBe('raw detail')
    // Non-object params do not crash interpolation.
    expect(errorText('not_found', 'ignored', 'raw')).not.toBe('raw')
  })
})
