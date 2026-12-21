// Where the YomiFlow core listens and its bearer token. Inside the desktop shell the Rust side
// hands both over (`sidecar_info`); the token lives in memory only, never in storage (ADR-0011).
// In a plain browser (`pnpm dev` against `yomiflow sidecar`), VITE_API_BASE/VITE_API_TOKEN.
import i18n from '../i18n'

export interface Sidecar {
  base: string
  token: string
}

interface TauriInfo {
  port: number
  token: string
}

declare global {
  interface Window {
    __TAURI__?: {
      core: { invoke: <T>(cmd: string, args?: Record<string, unknown>) => Promise<T> }
      event?: {
        listen: <T>(event: string, handler: (ev: { payload: T }) => void) => Promise<() => void>
      }
    }
  }
}

type Invoke = <T>(cmd: string, args?: Record<string, unknown>) => Promise<T>

let cached: Promise<Sidecar> | null = null

export function sidecar(): Promise<Sidecar> {
  if (!cached) {
    cached = locate().catch((err: unknown) => {
      cached = null
      throw err
    })
  }
  return cached
}

/**
 * Asks the shell for the core. The shell starts the core in the background, so this waits
 * until it is up; if it never comes up the shell rejects with the reason and the core's last
 * stderr lines (a raw string), which every page then shows through its error box.
 */
export async function fromShell(invoke: Invoke): Promise<Sidecar> {
  try {
    const info = await invoke<TauriInfo>('sidecar_info')
    return { base: `http://127.0.0.1:${info.port}`, token: info.token }
  } catch (err) {
    const detail = err instanceof Error ? err.message : String(err)
    throw new Error(i18n.t('startup.failed', { detail }))
  }
}

async function locate(): Promise<Sidecar> {
  const tauri = window.__TAURI__
  if (tauri) return fromShell(tauri.core.invoke)
  const base = import.meta.env.VITE_API_BASE as string | undefined
  const token = import.meta.env.VITE_API_TOKEN as string | undefined
  if (!base || !token) {
    throw new Error('Chưa cấu hình lõi: chạy trong app desktop, hoặc đặt VITE_API_BASE và VITE_API_TOKEN')
  }
  return { base, token }
}
