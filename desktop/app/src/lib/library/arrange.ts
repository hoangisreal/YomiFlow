// Which numbers volumes get when books are dropped on a shelf (ADR-0028). The core only checks and
// stores the result; the shelf shows it before anything is saved.

export interface Book {
  id: number
  series_id: number
  ordinal: number
}

/** New numbers by volume id, for the volumes whose place changes. */
export type Numbers = Map<number, number>

const byNumber = (a: Book, b: Book) => a.ordinal - b.ordinal

/** Drop `dragged` (in their order) at `index` of a shelf counted without them.
 *
 * A free number between the neighbours is taken, so 5 | 7 gives 6. Without one, books of the
 * same series trade places among the numbers the series has, and a newcomer pushes the following
 * ones up to the next gap. */
export function dropAt(shelf: readonly Book[], dragged: readonly Book[], index: number): Numbers {
  const moving = new Set(dragged.map((b) => b.id))
  const all = [...shelf].sort(byNumber)
  const rest = all.filter((b) => !moving.has(b.id))
  const at = Math.max(0, Math.min(index, rest.length))
  const order = [...rest.slice(0, at), ...dragged, ...rest.slice(at)]
  const out: Numbers = new Map()
  const inside = all.length === order.length // every dragged book is of this series
  if (inside && order.every((b, i) => b.id === all[i].id)) return out

  const prev = rest[at - 1]?.ordinal
  const next = rest[at]?.ordinal
  const atEnds = prev === undefined || next === undefined
  if (next !== undefined && next - (prev ?? 0) - 1 >= dragged.length && !(inside && atEnds)) {
    const first = prev === undefined ? next - dragged.length : prev + 1
    dragged.forEach((b, i) => out.set(b.id, first + i))
  } else if (inside) {
    order.forEach((b, i) => {
      if (b.ordinal !== all[i].ordinal) out.set(b.id, all[i].ordinal)
    })
    return out
  } else if (next === undefined) {
    // At the end a book keeps the number it states, when that is still free there.
    const last = prev ?? 0
    const keep = dragged.every((b, i) => b.ordinal > (i ? dragged[i - 1].ordinal : last))
    dragged.forEach((b, i) => out.set(b.id, keep ? b.ordinal : last + 1 + i))
  } else {
    let number = prev ?? 0
    for (const b of dragged) out.set(b.id, (number += 1))
    for (const b of rest.slice(at)) {
      if (b.ordinal > number) break
      out.set(b.id, (number += 1))
    }
  }
  // A dragged book of this series that ends on its own number has not changed.
  const home = new Map(all.map((b) => [b.id, b.ordinal]))
  for (const [id, number] of out) if (home.get(id) === number) out.delete(id)
  return out
}

/** Add books to a shelf without a chosen spot: each keeps its number where that is free, and goes
 * after the last one otherwise. */
export function addTo(shelf: readonly Book[], added: readonly Book[]): Numbers {
  const coming = added.filter((b) => !shelf.some((s) => s.id === b.id))
  const taken = new Set(shelf.map((b) => b.ordinal))
  let last = Math.max(0, ...taken, ...coming.map((b) => b.ordinal))
  const out: Numbers = new Map()
  for (const b of [...coming].sort(byNumber)) {
    const number = taken.has(b.ordinal) ? (last += 1) : b.ordinal
    taken.add(number)
    out.set(b.id, number)
  }
  return out
}

/** The volumes as they will be, shown before the server answers. */
export function placed<T extends Book & { series_name: string; series_position?: number | null }>(
  volumes: readonly T[],
  numbers: Numbers,
  moved: ReadonlySet<number>,
  series: number,
): T[] {
  const home = volumes.find((v) => v.series_id === series)
  return volumes.map((v) => {
    const ordinal = numbers.get(v.id) ?? v.ordinal
    if (!moved.has(v.id) || !home) return ordinal === v.ordinal ? v : { ...v, ordinal }
    const { series_name, series_position } = home
    return { ...v, ordinal, series_id: series, series_name, series_position }
  })
}

/** What to ask about before saving: other volumes that get new numbers, and how many translated
 * ones go to another series (and so to another notebook). */
export function consequences<T extends Book & { translated: number }>(
  volumes: readonly T[],
  numbers: Numbers,
  moved: ReadonlySet<number>,
  series: number | null,
): { renumbered: { vol: T; to: number }[]; translated: number } {
  const renumbered = volumes
    .filter((v) => !moved.has(v.id) && (numbers.get(v.id) ?? v.ordinal) !== v.ordinal)
    .map((vol) => ({ vol, to: numbers.get(vol.id) ?? vol.ordinal }))
    .sort((a, b) => a.to - b.to)
  const translated = volumes.filter((v) => moved.has(v.id) && v.series_id !== series && v.translated > 0)
  return { renumbered, translated: translated.length }
}
