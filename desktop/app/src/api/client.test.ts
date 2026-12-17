import { afterEach, describe, expect, it } from 'vitest'
import i18n from '../i18n'
import { ApiError, unwrap, unwrapVoid } from './client'

describe('unwrapVoid', () => {
  it('accepts a 204 without a body', () => {
    expect(() => unwrapVoid({ response: new Response(null, { status: 204 }) })).not.toThrow()
  })

  it("throws FastAPI's detail as a readable ApiError, never the raw body", () => {
    const call = () =>
      unwrapVoid({ error: { detail: 'quy tắc không tồn tại' }, response: new Response(null, { status: 404 }) })
    expect(call).toThrow(ApiError)
    expect(call).toThrow('quy tắc không tồn tại')
  })
})

describe('coded errors', () => {
  afterEach(() => void i18n.changeLanguage('vi'))
  const body = { detail: 'tệp quá lớn (giới hạn 512 MB)', code: 'file_too_large', params: { mb: 512 } }
  const fail = (error: unknown) => () => unwrap({ error, response: new Response(null, { status: 413 }) })

  it('says the error in the app language and keeps its code', async () => {
    await i18n.changeLanguage('en')
    expect(fail(body)).toThrow('The file is too large (limit 512 MB)')
    try {
      fail(body)()
    } catch (err) {
      expect((err as ApiError).code).toBe('file_too_large')
      expect((err as ApiError).status).toBe(413)
    }
  })

  it("falls back to the sidecar's text for a code this app does not know", async () => {
    await i18n.changeLanguage('en')
    expect(fail({ detail: 'lỗi mới', code: 'from_a_newer_sidecar', params: {} })).toThrow('lỗi mới')
  })
})
