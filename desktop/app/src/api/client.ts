// Typed client for the sidecar's /api/v1, generated types from openapi.json (`pnpm gen:api`).
import createClient, { type Middleware } from 'openapi-fetch'
import { errorText } from '../lib/errors'
import { sidecar } from '../lib/sidecar'
import type { components, paths } from './schema'

export type Schemas = components['schemas']

export class ApiError extends Error {
  readonly status: number
  /** The sidecar's stable error code (ADR-0011), when it sent one. */
  readonly code: string | null

  constructor(status: number, message: string, code: string | null = null) {
    super(message)
    this.status = status
    this.code = code
  }
}

const auth: Middleware = {
  async onRequest({ request }) {
    const { token } = await sidecar()
    request.headers.set('Authorization', `Bearer ${token}`)
    return request
  },
}

let client: ReturnType<typeof createClient<paths>> | null = null

export async function api() {
  if (!client) {
    const { base } = await sidecar()
    client = createClient<paths>({ baseUrl: base })
    client.use(auth)
  }
  return client
}

/** The data of a response, or a typed error carrying FastAPI's `detail` message. */
export function unwrap<T>(r: { data?: T; error?: unknown; response: Response }): T {
  if (r.error !== undefined || r.data === undefined) {
    throw errorFrom(r.response, r.error)
  }
  return r.data
}

/** For routes that answer 204 (no body): only the error matters. Throwing the raw body
 *  instead showed "[object Object]" in the error box. */
export function unwrapVoid(r: { error?: unknown; response: Response }): void {
  if (r.error !== undefined || !r.response.ok) {
    throw errorFrom(r.response, r.error)
  }
}

/** An ApiError whose message is in the app's language when the body carries a known code. */
export function errorFrom(res: Response, body: unknown): ApiError {
  const detail = detailOf(body) ?? res.statusText
  if (body && typeof body === 'object' && 'code' in body) {
    const { code, params } = body as { code: unknown; params?: unknown }
    if (typeof code === 'string') {
      return new ApiError(res.status, errorText(code, params, detail), code)
    }
  }
  return new ApiError(res.status, detail)
}

function detailOf(err: unknown): string | null {
  if (err && typeof err === 'object' && 'detail' in err) {
    const d = (err as { detail: unknown }).detail
    if (typeof d === 'string') return d
    if (Array.isArray(d)) return d.map((x) => (x as { msg?: string }).msg ?? String(x)).join('; ')
  }
  return null
}

/** Multipart upload (openapi-fetch serialises JSON; files go through fetch directly). */
export async function upload<T>(path: string, form: FormData): Promise<T> {
  const { base, token } = await sidecar()
  const res = await fetch(`${base}${path}`, {
    method: 'POST',
    headers: { Authorization: `Bearer ${token}` },
    body: form,
  })
  const body: unknown = await res.json().catch(() => null)
  if (!res.ok) throw errorFrom(res, body)
  return body as T
}
