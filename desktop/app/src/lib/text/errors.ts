// Errors in the app's language. The sidecar tags user-facing errors with a stable `code` and the
// values its message names (ADR-0011); `detail` is the Vietnamese text, shown for codes this app
// does not know yet.
import i18n from '../../i18n'

type Params = Record<string, unknown>

/** `errors.<code>` with its params, or `fallback` when the code is missing or unknown. What the
 *  provider itself said (`said`, masked by the core) follows: it often names the fix. */
export function errorText(code: unknown, params: unknown, fallback: string): string {
  if (typeof code !== 'string' || !i18n.exists(`errors.${code}`)) return fallback
  const values = params && typeof params === 'object' ? (params as Params) : {}
  const text = i18n.t(`errors.${code}`, values)
  return values.said ? `${text}. ${i18n.t('errorContext.said', { said: values.said })}` : text
}

/** Which step and model a failed job stopped at, or "" when no model call failed. */
export function errorPlace(data: Params): string {
  const { at_step: step, at_model: model } = data
  if (typeof step !== 'string' || typeof model !== 'string') return ''
  return i18n.t('errorContext.at', { step: i18n.t(`flow.steps.${step}`, { defaultValue: step }), model })
}
