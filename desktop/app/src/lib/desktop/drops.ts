// Files dropped on the app on Linux: WebKitGTK does not tell the page about them, so the shell takes
// the drop (desktop/src-tauri/src/dropped.rs). Elsewhere the page gets them itself and nothing here fires.
import { invoke, isTauri } from '@tauri-apps/api/core'
import { getCurrentWebview } from '@tauri-apps/api/webview'
import { getCurrentWindow } from '@tauri-apps/api/window'
import i18n from '../../i18n'

export type ShellDrag = { type: 'over' | 'drop'; x: number; y: number } | { type: 'leave' }

export interface ShellFiles {
  files: { id: number; path: string }[] // `path` starts at what was dropped: "Series/v1.epub"
  cut: boolean // the folder held more than the shell looks through
}

/** Follows files dragged over the window. */
export function onShellDrag(handler: (drag: ShellDrag) => void): () => void {
  if (!isTauri()) return () => {}
  let files = false // a link dragged from a browser comes the same way, with its address as "path"
  // GTK counts in its own pixels, whatever Tauri calls the position. They are CSS pixels unless the
  // system enlarges text, which WebKitGTK does by zooming the page.
  let scale = 1
  const measure = () =>
    getCurrentWindow().scaleFactor().then(
      (s) => (scale = s),
      (err: unknown) => console.warn('cannot read the scale of the window', err),
    )
  void measure()
  const stop = getCurrentWebview().onDragDropEvent(({ payload }) => {
    if (payload.type === 'leave') {
      if (files) handler(payload)
      files = false
      return
    }
    if (payload.type !== 'over') files = payload.paths.some((p) => p.startsWith('/'))
    if (payload.type === 'enter') void measure() // the window may be on another screen by now
    const css = scale / window.devicePixelRatio
    const { x, y } = payload.position
    if (files) handler({ type: payload.type === 'drop' ? 'drop' : 'over', x: x * css, y: y * css })
  })
  stop.catch((err: unknown) => console.warn('cannot follow dropped files', err))
  return () => void stop.then((off) => off(), () => undefined)
}

/** What the last drop brought, folders walked. The answer is given once. */
export const listDropped = () => invoke<ShellFiles>('dropped_files')

/** One of the listed files. */
export async function readDropped(id: number, name: string): Promise<File> {
  try {
    return new File([await invoke<ArrayBuffer>('dropped_file', { id })], name)
  } catch (err) {
    const large = err === 'file_too_large'
    if (!large) console.warn(`cannot read ${name}`, err)
    throw new Error(large ? i18n.t('errors.file_too_large', { mb: 512 }) : i18n.t('imports.unreadable'), { cause: err })
  }
}
