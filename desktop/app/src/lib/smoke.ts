// CI smoke test of the packaged app (desktop/scripts/smoke.py): the page proves it
// reaches the sidecar through CSP + CORS with the token, that a wrong token gets 401, and
// reports back through the shell's `smoke_done` command.

interface Info {
  port: number
  token: string
  smoke: string | null
}

export async function runSmokeIfAsked(): Promise<void> {
  const tauri = window.__TAURI__
  if (!tauri) return
  // A failed core start is shown by the pages; a smoke run has already been failed by the shell.
  const info = await tauri.core.invoke<Info>('sidecar_info').catch(() => null)
  if (!info?.smoke) return
  const base = `http://127.0.0.1:${info.port}`
  try {
    const ok = await fetch(`${base}/api/v1/health`, { headers: { Authorization: `Bearer ${info.token}` } })
    const bad = await fetch(`${base}/api/v1/health`, { headers: { Authorization: 'Bearer wrong' } })
    if (ok.status !== 200 || bad.status !== 401) throw new Error(`health ${ok.status}, wrong token ${bad.status}`)
    const { version } = (await ok.json()) as { version: string }
    await tauri.core.invoke('smoke_done', { ok: true, detail: `version=${version}` })
  } catch (err) {
    await tauri.core.invoke('smoke_done', { ok: false, detail: String(err) })
  }
}
