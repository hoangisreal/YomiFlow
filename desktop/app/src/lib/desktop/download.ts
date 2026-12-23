// Getting the exported EPUB to the user.
// Desktop shell: the sidecar copies it into the OS Downloads folder and says where. Tauri's
// WebViews treat blob downloads differently (silent save on some, nothing on others), and a
// file the user cannot find is no export.
// Plain browser (`pnpm dev`, E2E): fetch with the token (it cannot ride in a link) and hand
// the browser a blob URL.
import { isTauri } from '@tauri-apps/api/core'
import { api, errorFrom, reachCore, unwrap } from '../../api/client'
import { sidecar } from './sidecar'

/** Returns where the file was saved, or null when the browser took over the download. */
export async function saveExport(vid: number, filename: string): Promise<string | null> {
  if (isTauri()) {
    const saved = unwrap(
      await (await api()).POST('/api/v1/volumes/{vid}/export/save', { params: { path: { vid } } }),
    )
    return saved.path
  }
  await download(`/api/v1/volumes/${vid}/export/file`, filename)
  return null
}

export async function download(path: string, filename: string): Promise<void> {
  const { base, token } = await sidecar()
  const res = await reachCore(() => fetch(`${base}${path}`, { headers: { Authorization: `Bearer ${token}` } }))
  if (!res.ok) throw errorFrom(res, await res.json().catch(() => null))
  const url = URL.createObjectURL(await res.blob())
  try {
    const a = document.createElement('a')
    a.href = url
    a.download = filename
    a.click()
  } finally {
    setTimeout(() => URL.revokeObjectURL(url), 10_000)
  }
}
