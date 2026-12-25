// @vitest-environment happy-dom
import { afterEach, beforeEach, expect, it, vi } from 'vitest'

const core = vi.hoisted(() => ({ invoke: vi.fn(), isTauri: vi.fn(() => true) }))
const webview = vi.hoisted(() => ({ onDragDropEvent: vi.fn() }))
const scaleFactor = vi.hoisted(() => vi.fn(async () => 1))
vi.mock('@tauri-apps/api/core', () => core)
vi.mock('@tauri-apps/api/webview', () => ({ getCurrentWebview: () => webview }))
vi.mock('@tauri-apps/api/window', () => ({ getCurrentWindow: () => ({ scaleFactor }) }))

import { onShellDrag, readDropped, type ShellDrag } from './drops'

let send: (payload: object) => void
const off = vi.fn()

beforeEach(() => {
  core.isTauri.mockReturnValue(true)
  webview.onDragDropEvent.mockImplementation(async (handler: (e: { payload: object }) => void) => {
    send = (payload) => handler({ payload })
    return off
  })
})
afterEach(() => {
  vi.clearAllMocks()
  vi.unstubAllGlobals()
})

const at = (x: number, y: number) => ({ position: { x, y } })

it('follows files from the first move to the drop', async () => {
  const seen: ShellDrag[] = []
  const stop = onShellDrag((d) => seen.push(d))
  send({ type: 'enter', paths: ['/b/v1.epub'], ...at(1, 2) })
  send({ type: 'over', ...at(3, 4) })
  send({ type: 'leave' })
  send({ type: 'over', ...at(5, 6) }) // a late one, after they left
  send({ type: 'enter', paths: ['/b/v1.epub'], ...at(1, 2) })
  send({ type: 'drop', paths: ['/b/v1.epub'], ...at(7, 8) })
  expect(seen).toEqual([
    { type: 'over', x: 1, y: 2 },
    { type: 'over', x: 3, y: 4 },
    { type: 'leave' },
    { type: 'over', x: 1, y: 2 },
    { type: 'drop', x: 7, y: 8 },
  ])
  stop()
  await vi.waitFor(() => expect(off).toHaveBeenCalledOnce())
})

it.each([
  { screen: 1, ratio: 1.25, at: [80, 160] }, // text enlarged
  { screen: 2, ratio: 2, at: [100, 200] }, // a dense screen
  { screen: 2, ratio: 2.5, at: [80, 160] }, // both
])('finds the place on the page: screen $screen, page $ratio', async ({ screen, ratio, at: [x, y] }) => {
  scaleFactor.mockResolvedValue(screen)
  vi.stubGlobal('devicePixelRatio', ratio)
  const handler = vi.fn()
  onShellDrag(handler)
  await Promise.resolve()
  send({ type: 'enter', paths: ['/b/v1.epub'], ...at(100, 200) })
  expect(handler).toHaveBeenCalledWith({ type: 'over', x, y })
  scaleFactor.mockResolvedValue(1)
})

it('leaves links and text alone', () => {
  const handler = vi.fn()
  onShellDrag(handler)
  send({ type: 'enter', paths: ['https://example.org/a'], ...at(1, 2) })
  send({ type: 'over', ...at(3, 4) })
  send({ type: 'drop', paths: ['https://example.org/a'], ...at(3, 4) })
  send({ type: 'leave' })
  expect(handler).not.toHaveBeenCalled()
})

it('does nothing in a browser', () => {
  core.isTauri.mockReturnValue(false)
  onShellDrag(vi.fn())()
  expect(webview.onDragDropEvent).not.toHaveBeenCalled()
})

it('reads a listed file, and says why it cannot', async () => {
  core.invoke.mockResolvedValueOnce(new TextEncoder().encode('book').buffer)
  const file = await readDropped(3, 'v1.epub')
  expect(core.invoke).toHaveBeenCalledWith('dropped_file', { id: 3 })
  expect([file.name, await file.text()]).toEqual(['v1.epub', 'book'])

  const warn = vi.spyOn(console, 'warn').mockImplementation(() => undefined)
  core.invoke.mockRejectedValueOnce('file_too_large')
  await expect(readDropped(3, 'v1.epub')).rejects.toThrow('512')
  expect(warn).not.toHaveBeenCalled()
  core.invoke.mockRejectedValueOnce('No such file or directory (os error 2)')
  await expect(readDropped(3, 'v1.epub')).rejects.toThrow(/thả lại|Drop it again/)
  expect(warn).toHaveBeenCalledOnce()
})
