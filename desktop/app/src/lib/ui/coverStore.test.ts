// The real store is tried in a browser: e2e/library-and-settings.spec.ts.
import { afterEach, beforeEach, expect, it, vi } from 'vitest'

const cover = () => new Blob(['small picture'], { type: 'image/webp' })

/** Each test opens the store anew: the module does it once per start of the app. */
const start = async () => {
  vi.resetModules()
  return import('./coverStore')
}

const ask = <T>(result: T) => {
  const request = { result } as { result: T; onsuccess?: () => void }
  queueMicrotask(() => request.onsuccess?.())
  return request
}

/** As much of IndexedDB as the store uses; `kept` outlives a start, as the real one does. */
function fakeStore(kept: Map<string, unknown>) {
  const objectStore = () => ({
    get: (id: string) => ask(kept.get(id)),
    count: () => ask(kept.size),
    clear: () => kept.clear(),
    put: (value: unknown, id: string) => kept.set(id, value),
  })
  return { open: () => ask({ transaction: () => ({ objectStore }) }) }
}

beforeEach(() => void vi.useFakeTimers({ toFake: ['setTimeout'] }))
afterEach(() => {
  vi.useRealTimers()
  vi.unstubAllGlobals()
})

it('gives a cover back after a new start, by book file and width', async () => {
  const kept = new Map<string, unknown>()
  vi.stubGlobal('indexedDB', fakeStore(kept))
  const first = await start()
  await first.keepCover(first.coverId('aaa', 120), cover())
  await vi.waitFor(() => expect(kept.size).toBe(1))

  const second = await start()
  const back = await second.keptCover(second.coverId('aaa', 120))
  expect(back?.type).toBe('image/webp')
  expect(await back?.text()).toBe('small picture')
  expect(await second.keptCover(second.coverId('aaa', 240))).toBeNull()
  expect(await second.keptCover(second.coverId('bbb', 120))).toBeNull()
})

it('starts afresh when it is full', async () => {
  const kept = new Map<string, unknown>(Array.from({ length: 2000 }, (_, i) => [`old/${i}`, {}]))
  vi.stubGlobal('indexedDB', fakeStore(kept))
  const { keepCover } = await start()
  await keepCover('new/120', cover())
  await vi.waitFor(() => expect([...kept.keys()]).toEqual(['new/120']))
})

it('has no cover, and no error, without a store', async () => {
  vi.stubGlobal('indexedDB', undefined)
  const { keepCover, keptCover } = await start()
  expect(await keptCover('aaa/120')).toBeNull()
  await expect(keepCover('aaa/120', cover())).resolves.toBeUndefined()
})

it('does not wait for a store that never opens', async () => {
  vi.stubGlobal('indexedDB', { open: () => ({}) })
  const { keptCover } = await start()
  const asked = keptCover('aaa/120')
  await vi.advanceTimersByTimeAsync(1000)
  expect(await asked).toBeNull()
})

it('gives up on a store that opens but never answers', async () => {
  const objectStore = () => ({ get: () => ({}) })
  vi.stubGlobal('indexedDB', { open: () => ask({ transaction: () => ({ objectStore }) }) })
  const { keptCover } = await start()
  const asked = keptCover('aaa/120')
  await vi.advanceTimersByTimeAsync(1000)
  expect(await asked).toBeNull()
  expect(await keptCover('bbb/120')).toBeNull() // at once: no time passes here
})

it('does not keep a picture of another kind, which would be large', async () => {
  const kept = new Map<string, unknown>()
  vi.stubGlobal('indexedDB', fakeStore(kept))
  const { coverId, keepCover } = await start()
  await keepCover(coverId('aaa', 120), new Blob(['large'], { type: 'image/png' }))
  await keepCover(coverId('bbb', 120), cover())
  await vi.waitFor(() => expect([...kept.keys()]).toEqual(['bbb/120']))
})

it('drops the covers an older version of the app scaled', async () => {
  const names = new Set(['scaled'])
  const db = {
    objectStoreNames: { contains: (name: string) => names.has(name) },
    deleteObjectStore: (name: string) => names.delete(name),
    createObjectStore: (name: string) => (names.has(name) ? expect.unreachable() : names.add(name)),
    transaction: () => ({ objectStore: () => ({ get: () => ask(undefined) }) }),
  }
  const open = vi.fn((_name: string, _version: number) => {
    const request = ask(db) as ReturnType<typeof ask> & { onupgradeneeded?: () => void }
    queueMicrotask(() => request.onupgradeneeded?.())
    return request
  })
  vi.stubGlobal('indexedDB', { open })
  const { keptCover } = await start()
  expect(await keptCover('aaa/120')).toBeNull()
  expect(open.mock.calls[0]![1]).toBeGreaterThan(1)
  expect(names.has('scaled')).toBe(true)
})
