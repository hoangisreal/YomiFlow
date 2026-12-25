// The volumes as shelves: one per series, in the chosen order.
import type { Schemas } from '../../api/client'

export type Volume = Schemas['VolumeCard']

export interface ShelfOf {
  id: number // series id
  name: string
  volumes: Volume[] // every volume of the series on the shelf, by number
}

export const SORTS = ['recent', 'manual', 'name', 'added', 'progress'] as const
export type Sort = (typeof SORTS)[number]

const share = (vols: Volume[]) =>
  vols.reduce((n, v) => n + v.translated, 0) / Math.max(1, vols.reduce((n, v) => n + v.segments, 0))

/** Every series with its volumes, ordered: opened lately, own order, name, newest import or most
 * translated first; equal ones by name. */
export function shelvesOf(volumes: readonly Volume[], sort: Sort, recent: readonly number[]): ShelfOf[] {
  const bySeries = new Map<number, ShelfOf>()
  for (const v of volumes) {
    const shelf = bySeries.get(v.series_id)
    if (shelf) shelf.volumes.push(v)
    else bySeries.set(v.series_id, { id: v.series_id, name: v.series_name, volumes: [v] })
  }
  const rank = (s: ShelfOf): number => {
    switch (sort) {
      case 'recent': {
        const at = s.volumes.map((v) => recent.indexOf(v.id)).filter((i) => i >= 0)
        return at.length ? Math.min(...at) : recent.length
      }
      case 'manual':
        return s.volumes[0].series_position ?? Number.MAX_SAFE_INTEGER
      case 'added':
        return -Math.max(...s.volumes.map((v) => Date.parse(v.created_at) || 0))
      case 'progress':
        return -share(s.volumes)
      case 'name':
        return 0
    }
  }
  return [...bySeries.values()]
    .map((shelf) => ({ shelf, rank: rank(shelf) }))
    .sort((a, b) => a.rank - b.rank || a.shelf.name.localeCompare(b.shelf.name))
    .map(({ shelf }) => ({ ...shelf, volumes: shelf.volumes.sort((a, b) => a.ordinal - b.ordinal) }))
}

/** `ids` with `id` moved to the gap `index` counted without it. */
export function movedTo(ids: readonly number[], id: number, index: number): number[] {
  const rest = ids.filter((i) => i !== id)
  return [...rest.slice(0, index), id, ...rest.slice(index)]
}

/** The books between two of them in reading order, both included (Shift+click). */
export function span(order: readonly number[], from: number, to: number): number[] {
  const [a, b] = [order.indexOf(from), order.indexOf(to)]
  if (a < 0 || b < 0) return [to]
  return order.slice(Math.min(a, b), Math.max(a, b) + 1)
}

/** A name for a book taken out of its series: its title, or one no series on the shelf has. */
export function nameAlone(vol: Volume, taken: ReadonlySet<string>): string {
  const free = (name: string) => !taken.has(name.toLowerCase())
  const title = vol.title.trim() || vol.series_name
  if (free(title)) return title
  let name = `${title} (${vol.ordinal})`
  for (let n = 2; !free(name); n += 1) name = `${title} (${vol.ordinal}.${n})`
  return name
}

/** What two books' titles start with, as a first guess at their series' name. */
export function sharedName(a: string, b: string): string {
  let n = 0
  while (n < a.length && n < b.length && a[n].toLowerCase() === b[n].toLowerCase()) n += 1
  const cut = a.slice(0, n)
  // Not inside a word, and without what introduces a number ("Volume", "Tập", "Vol.").
  const whole = n === a.length || n === b.length ? cut : cut.replace(/[\p{L}\p{N}]+$/u, '')
  const name = whole.replace(/[\s,:–—-]*(?:\b(?:volume|vol|book|part)\b\.?|tập|quyển)?[\s,:–—-]*$/iu, '').trim()
  return name.length >= 3 ? name : a.trim()
}
