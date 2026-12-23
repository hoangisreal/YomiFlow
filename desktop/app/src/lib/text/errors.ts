// Errors in the app's language. The sidecar tags user-facing errors with a stable `code` and the
// values its message names (ADR-0011); `detail` is the Vietnamese text, shown for codes this app
// does not know yet.
import i18n from '../../i18n'

type Params = Record<string, unknown>

/** `errors.<code>` with its params, or `fallback` when the code is missing or unknown. */
export function errorText(code: unknown, params: unknown, fallback: string): string {
  if (typeof code !== 'string' || !i18n.exists(`errors.${code}`)) return fallback
  const values = params && typeof params === 'object' ? (params as Params) : {}
  return i18n.t(`errors.${code}`, values)
}
