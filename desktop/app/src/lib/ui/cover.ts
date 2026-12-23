// The volume's own cover image (GET /volumes/{vid}/cover) as an object URL. The request needs
// the bearer token, so a plain <img src> cannot fetch it; the CSP allows img-src blob:.
import { useQuery, useQueryClient, type QueryCache } from '@tanstack/react-query'
import { useEffect } from 'react'
import { ApiError } from '../../api/client'
import { sidecar } from '../desktop/sidecar'

// Not under ['volume', vid]: every finished job invalidates that prefix, and the cover of a book
// never changes for the same volume id (a reimport makes a new volume).
export const coverKey = (vid: number) => ['cover', vid] as const

const urls = new Map<number, string>()

async function fetchCover(vid: number): Promise<string | null> {
  const { base, token } = await sidecar()
  const res = await fetch(`${base}/api/v1/volumes/${vid}/cover`, {
    headers: { Authorization: `Bearer ${token}` },
  })
  if (res.status === 404) return null
  if (!res.ok) throw new ApiError(res.status, res.statusText)
  const url = URL.createObjectURL(await res.blob())
  const old = urls.get(vid)
  urls.set(vid, url)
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
    const [kind, vid] = event.query.queryKey as readonly unknown[]
    if (event.type !== 'removed' || kind !== 'cover' || typeof vid !== 'number') return
    const url = urls.get(vid)
    if (url) URL.revokeObjectURL(url)
    urls.delete(vid)
  })
}

/** null = the book has no usable cover (draw the generated one); undefined while loading. */
export function useCoverUrl(vid: number, enabled = true) {
  const cache = useQueryClient().getQueryCache()
  useEffect(() => {
    revokeOnRemove(cache)
  }, [cache])
  return useQuery({
    queryKey: coverKey(vid),
    queryFn: () => fetchCover(vid),
    enabled: enabled && Number.isFinite(vid),
    staleTime: Infinity,
    gcTime: 30 * 60_000,
    retry: false,
  })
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
