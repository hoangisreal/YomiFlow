import { afterEach, describe, expect, it } from 'vitest'
import i18n from '../../i18n'
import { errorPlace, errorText } from './errors'

describe('errorText', () => {
  afterEach(() => void i18n.changeLanguage('vi'))

  it('translates known error codes with interpolated params in both languages', async () => {
    await i18n.changeLanguage('en')
    expect(errorText('file_too_large', { mb: 512 }, 'fallback')).toContain('512 MB')
    await i18n.changeLanguage('vi')
    expect(errorText('file_too_large', { mb: 512 }, 'fallback')).toContain('512 MB')
  })

  it('adds what the provider said, and only then', async () => {
    await i18n.changeLanguage('en')
    const params = { name: 'openrouter', status: 403, said: 'Key limit exceeded' }
    expect(errorText('llm_http_403', params, 'raw')).toMatch(/HTTP 403.*The provider said: “Key limit exceeded”$/)
    expect(errorText('llm_http_403', { ...params, said: '' }, 'raw')).not.toContain('The provider said')
  })

  it('names the step and the model a job stopped at', async () => {
    await i18n.changeLanguage('en')
    expect(errorPlace({ at_step: 'translate', at_model: 'deepseek:v4' })).toBe('(step: Translate, model: deepseek:v4)')
    expect(errorPlace({ at_step: 'later-step', at_model: 'm' })).toContain('later-step')
    expect(errorPlace({ detail: 'x' })).toBe('')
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
