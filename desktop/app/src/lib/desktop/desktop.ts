// Desktop-shell features (Rust commands in desktop/src-tauri/src/). In a plain browser
// they are absent: notifications are skipped and updates report "not available".
import { invoke as tauriInvoke, isTauri } from '@tauri-apps/api/core'
import { listen as tauriListen } from '@tauri-apps/api/event'

export interface UpdateInfo {
  enabled: boolean // false until a release carries the signing key and an endpoint
  portable: boolean // the Windows zip: download by hand, no self-install
  manual: boolean // cannot install itself (the portable zip, a Linux .deb): download by hand
  current: string
  version: string | null // newer version on offer
  notes: string | null
  date: string | null
}

export interface UpdateProgress {
  stage: 'downloading' | 'installing'
  downloaded: number
  total: number | null
}

function invoke<T>(cmd: string, args?: Record<string, unknown>): Promise<T> | null {
  return isTauri() ? tauriInvoke<T>(cmd, args) : null
}

export function inDesktop(): boolean {
  return isTauri()
}

/** Asks `mayClose` when the user closes the window; returns the stop. The shell (`closing.rs`) asks
 * once each time it is told that something is unsaved, so that a page that hangs can be closed. */
export function beforeClose(mayClose: () => Promise<boolean>): () => void {
  if (!isTauri()) return () => {}
  let on = true
  const failed = (err: unknown) => console.warn('cannot ask before the window closes', err)
  const tell = (unsaved: boolean) => void tauriInvoke('set_unsaved', { unsaved }).catch(failed)
  const stop = tauriListen('close-asked', () => {
    if (on) tell(true)
    void mayClose().then((yes) => (yes ? tauriInvoke('close_window') : undefined)).catch(failed)
  })
  stop.then(() => on && tell(true), failed) // only once the question can be heard
  return () => {
    on = false
    tell(false)
    void stop.then((off) => off(), () => undefined)
  }
}

/** System notification; the shell shows it only while the window is in the background. */
export async function notify(title: string, body: string): Promise<void> {
  try {
    await invoke<boolean>('notify', { title, body })
  } catch (err) {
    console.warn('notification failed', err) // never let a notification break the page
  }
}

/** Local-only metadata (current version, portable/manual flags) with no network call. */
export async function getUpdateStatus(): Promise<UpdateInfo | null> {
  return (await invoke<UpdateInfo>('update_status')) ?? null
}

export async function checkUpdate(): Promise<UpdateInfo | null> {
  return (await invoke<UpdateInfo>('update_check')) ?? null
}

/** Downloads, verifies and installs, then restarts: call only after the user agreed. */
export async function installUpdate(): Promise<void> {
  await invoke<null>('update_install')
}

/** Subscribes to `update-progress` events emitted by the Rust shell during download/install. */
export async function onUpdateProgress(handler: (progress: UpdateProgress) => void): Promise<() => void> {
  if (!isTauri()) return () => {}
  return tauriListen<UpdateProgress>('update-progress', (ev) => handler(ev.payload))
}
