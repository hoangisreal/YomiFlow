// The volume's own cover image (GET /volumes/{vid}/cover) as an object URL. The request needs
// the bearer token, so a plain <img src> cannot fetch it; the CSP allows img-src blob:.
// Books carry covers of several megapixels: each is scaled down once, off the main thread, to the
// size it is shown at, or a shelf of them makes scrolling stutter.
import { useQuery, useQueryClient, type QueryCache } from '@tanstack/react-query'
import { useEffect, useState, type RefObject } from 'react'
import { ApiError } from '../../api/client'
import { sidecar } from '../desktop/sidecar'
import { scaler } from './coverScale'
import { coverId, keepCover, keptCover } from './coverStore'

// Not under ['volume', vid]: every finished job invalidates that prefix, and the cover of a book
// never changes for the same volume id (a reimport makes a new volume).
export const coverKey = (vid: number, scale: CoverScale) => ['cover', vid, scale] as const

/** `small` for shelves and thumbnails, `large` for the volume page. */
export type CoverScale = 'small' | 'large'

const CSS_WIDTH: Record<CoverScale, number> = { small: 120, large: 232 }

const urls = new Map<string, string>()
const urlKey = (vid: number, scale: CoverScale) => `${vid}/${scale}`

/** At most `max` tasks at a time, the rest in order: a long shelf must not read and decode
 * every book at once. */
export function limiter(max: number) {
  let running = 0
  const waiting: (() => void)[] = []
  return async <T>(task: () => Promise<T>): Promise<T> => {
    if (running >= max) await new Promise<void>((go) => waiting.push(go))
    else running += 1
    try {
      return await task()
    } finally {
      const next = waiting.shift()
      if (next) next() // takes over this place
      else running -= 1
    }
  }
}

export const inTurn = limiter(4)

const scaled = scaler(() => new Worker(new URL('./coverWorker.ts', import.meta.url), { type: 'module' }))

const pixels = (cssWidth: number) => Math.ceil(cssWidth * Math.max(1, window.devicePixelRatio))

/** A cover of the API as it is, and scaled down to `width` (null: nothing here can). */
async function readCover(path: string, width: number): Promise<{ image: Blob; small: Blob | null } | null> {
  const { base, token } = await sidecar()
  const res = await fetch(`${base}${path}`, { headers: { Authorization: `Bearer ${token}` } })
  if (res.status === 404) return null
  if (!res.ok) throw new ApiError(res.status, res.statusText)
  const image = await res.blob()
  return { image, small: await scaled(image, width) }
}

/** An object URL of a cover of the API at `cssWidth`, or null when there is none. The caller
 * revokes it. */
export async function loadCover(path: string, cssWidth: number): Promise<string | null> {
  const cover = await readCover(path, pixels(cssWidth))
  return cover && URL.createObjectURL(cover.small ?? cover.image)
}

async function fetchCover(vid: number, bookHash: string, scale: CoverScale): Promise<string | null> {
  const width = pixels(CSS_WIDTH[scale])
  const id = coverId(bookHash, width)
  let picture = await keptCover(id)
  if (!picture) {
    const cover = await readCover(`/api/v1/volumes/${vid}/cover`, width)
    if (!cover) return null
    if (cover.small) void keepCover(id, cover.small)
    picture = cover.small ?? cover.image
  }
  const url = URL.createObjectURL(picture)
  const old = urls.get(urlKey(vid, scale))
  urls.set(urlKey(vid, scale), url)
  if (old) setTimeout(() => URL.revokeObjectURL(old), 1_000) // let the old <img> swap first
  return url
}

// The blob behind an object URL lives until revoked: free it when its query is garbage-collected
// (gcTime after the last cover of that book left the screen), not only when it is refetched.
const watched = new WeakSet<QueryCache>()

function revokeOnRemove(cache: QueryCache): void {
  if (watched.has(cache)) return
  watched.add(cache)
  cache.subscribe((event) => {
    const [kind, vid, scale] = event.query.queryKey as readonly unknown[]
    if (event.type !== 'removed' || kind !== 'cover') return
    const key = urlKey(vid as number, scale as CoverScale)
    const url = urls.get(key)
    if (url) URL.revokeObjectURL(url)
    urls.delete(key)
  })
}

/** null = the book has no usable cover (draw the generated one); undefined while loading. */
export function useCoverUrl(vid: number, bookHash: string, scale: CoverScale, enabled = true) {
  const qc = useQueryClient()
  const cache = qc.getQueryCache()
  useEffect(() => {
    revokeOnRemove(cache)
  }, [cache])
  return useQuery({
    queryKey: coverKey(vid, scale),
    queryFn: () => inTurn(() => fetchCover(vid, bookHash, scale)),
    // The cover that grows out of the shelf keeps its picture until the sharper one is there.
    placeholderData: () => (scale === 'large' ? qc.getQueryData<string | null>(coverKey(vid, 'small')) : undefined),
    enabled: enabled && Number.isFinite(vid),
    staleTime: Infinity,
    gcTime: 30 * 60_000,
    retry: false,
  })
}

const near = new WeakMap<Element, () => void>()
let watcher: IntersectionObserver | null = null

/** True once the element has come within a screen or so of view. */
export function useNear(ref: RefObject<Element | null>): boolean {
  const [seen, setSeen] = useState(typeof IntersectionObserver === 'undefined')
  useEffect(() => {
    const el = ref.current
    if (seen || !el) return
    watcher ??= new IntersectionObserver(
      (entries) => entries.forEach((e) => e.isIntersecting && near.get(e.target)?.()),
      { rootMargin: '800px' },
    )
    near.set(el, () => setSeen(true))
    watcher.observe(el)
    return () => watcher?.unobserve(el)
  }, [ref, seen])
  return seen
}

/** 8 colour pairs (background / lighter circle) for generated covers, by series. */
export const COVER_TONES: readonly (readonly [string, string])[] = [
  ['#3E4A63', '#56627C'],
  ['#4B3F5E', '#665879'],
  ['#2F5550', '#46706A'],
  ['#A35A5A', '#BC7B78'],
  ['#964F55', '#B06E72'],
  ['#5C6A40', '#77865A'],
  ['#7A5C33', '#94774E'],
  ['#4A5A6A', '#62778A'],
]

/** Stable tone index for a name, so every volume of a series shares one colour. */
export function toneIndex(name: string): number {
  let h = 5381
  for (const ch of name) h = ((h << 5) + h + ch.codePointAt(0)!) | 0
  return Math.abs(h) % COVER_TONES.length
}

/** Break a title into at most `max` lines of about `width` characters (SVG has no wrapping). */
export function wrapTitle(text: string, width = 13, max = 4): string[] {
  const lines: string[] = []
  let line = ''
  for (const word of text.trim().split(/\s+/).filter(Boolean)) {
    const next = line ? `${line} ${word}` : word
    if (next.length <= width || !line) {
      line = next.length > width * 1.6 ? `${next.slice(0, width - 1)}…` : next
    } else {
      lines.push(line)
      line = word
    }
  }
  if (line) lines.push(line)
  if (lines.length > max) {
    const kept = lines.slice(0, max)
    kept[max - 1] = `${kept[max - 1].replace(/…$/, '').slice(0, width - 1)}…`
    return kept
  }
  return lines
}
