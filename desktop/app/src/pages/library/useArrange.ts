// Everything that changes the shelf (ADR-0028): asked first when more than the dragged books
// change, shown at once, saved, and offered back with "Undo".
import { useQueryClient } from '@tanstack/react-query'
import { useCallback, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { api, unwrap, unwrapVoid, type Schemas } from '../../api/client'
import { addTo, consequences, placed, type Numbers } from '../../lib/library/arrange'
import { nameAlone, type Volume } from '../../lib/library/shelves'
import { setLibraryView } from '../../lib/library/view'
import { useConfirm } from '../../lib/ui/confirm'

type Undo = () => Promise<unknown>
export type Notice = { text: string; undo?: Undo } | { error: unknown }
export interface SeriesRef {
  id: number | null // null: a new series of this name
  name: string
}

const KEY = ['volumes']
const LISTED = 8 // renumbered volumes a question names

const arrange = async (volumes: Schemas['Place'][], newSeries?: string) =>
  unwrap(await (await api()).POST('/api/v1/volumes/arrange', { body: { volumes, new_series: newSeries } }))
const back = (before: Schemas['Place'][]) => () => arrange(before)
const rename = async (id: number, name: string) =>
  unwrap(await (await api()).PATCH('/api/v1/series/{series_id}', { params: { path: { series_id: id } }, body: { name } }))

export function useArrange(volumes: Volume[]) {
  const { t } = useTranslation()
  const qc = useQueryClient()
  const confirm = useConfirm()
  const [notice, setNotice] = useState<Notice | null>(null)

  const dismiss = useCallback(() => setNotice(null), [])

  /** Runs one change; throws when it is refused, with the shelf as it was. */
  const run = async (text: string, work: () => Promise<Undo | void>, preview?: (now: Volume[]) => Volume[]) => {
    setNotice(null)
    await qc.cancelQueries({ queryKey: KEY })
    const was = qc.getQueryData<Volume[]>(KEY)
    if (preview && was) qc.setQueryData(KEY, preview(was))
    try {
      const undo = (await work()) ?? undefined
      setNotice({ text, undo })
    } catch (err) {
      if (preview && was) qc.setQueryData(KEY, was)
      throw err
    } finally {
      void qc.invalidateQueries({ queryKey: KEY })
      void qc.invalidateQueries({ queryKey: ['volume'] }) // their pages show series and number
    }
  }
  /** For changes made on the shelf itself: a refusal is told there. */
  const told = (change: Promise<unknown>) => change.catch((error: unknown) => setNotice({ error }))

  const agreed = async (numbers: Numbers, moved: ReadonlySet<number>, series: number | null, name: string) => {
    const { renumbered, translated } = consequences(volumes, numbers, moved, series)
    const asks: string[] = []
    if (renumbered.length > 0) {
      const lines = renumbered
        .slice(0, LISTED)
        .map(({ vol, to }) => t('shelf.askLine', { from: vol.ordinal, to, title: vol.title }))
      if (renumbered.length > LISTED) lines.push(t('shelf.askMore', { count: renumbered.length - LISTED }))
      asks.push([t('shelf.askNumbers', { series: name }), ...lines].join('\n'))
    }
    if (translated > 0) asks.push(t('shelf.askTranslated', { count: translated }))
    return asks.length === 0 || confirm(asks.join('\n\n'))
  }

  /** Put `moved` into a series under `numbers` (which may also renumber others there). False:
   * the reader said no. */
  const place = async (numbers: Numbers, moved: ReadonlySet<number>, to: SeriesRef): Promise<boolean> => {
    if (numbers.size === 0) return true
    if (!(await agreed(numbers, moved, to.id, to.name))) return false
    const body = volumes
      .filter((v) => numbers.has(v.id))
      .map((v) => ({
        volume_id: v.id,
        series_id: moved.has(v.id) ? to.id : v.series_id,
        ordinal: numbers.get(v.id) ?? v.ordinal,
      }))
    const leaves = volumes.some((v) => moved.has(v.id) && v.series_id !== to.id)
    const text = leaves
      ? t('shelf.moved', { count: moved.size, series: to.name })
      : t('shelf.renumbered', { count: numbers.size })
    const { id } = to
    await run(
      text,
      async () => back((await arrange(body, id === null ? to.name : undefined)).before),
      id === null ? undefined : (now) => placed(now, numbers, moved, id),
    )
    return true
  }

  const byId = (ids: ReadonlySet<number>) => volumes.filter((v) => ids.has(v.id))

  return {
    notice,
    dismiss,
    undo: (undo: Undo) => told(run(t('shelf.undone'), async () => void (await undo()))),
    told,
    place,

    /** Into a series, each volume under its own number where that is free. */
    moveTo: (ids: ReadonlySet<number>, to: SeriesRef) =>
      place(addTo(volumes.filter((v) => v.series_id === to.id), byId(ids)), ids, to),

    /** Each volume out of its series, as a book of its own. */
    detach: async (ids: ReadonlySet<number>): Promise<boolean> => {
      const out = byId(ids)
      if (!(await agreed(new Map(), ids, null, ''))) return false
      const taken = new Set(volumes.map((v) => v.series_name.toLowerCase()))
      await run(t('shelf.detached', { count: out.length }), async () => {
        const before: Schemas['Place'][] = []
        for (const v of out) {
          const name = nameAlone(v, taken)
          taken.add(name.toLowerCase())
          before.push(...(await arrange([{ volume_id: v.id, series_id: null, ordinal: v.ordinal }], name)).before)
        }
        return back(before)
      })
      return true
    },

    /** Lone books become one series: the target's, so that its notebook stays, under `name`. */
    create: async (ids: ReadonlySet<number>, target: Volume, name: string): Promise<boolean> => {
      const numbers = addTo([target], byId(ids))
      if (!(await agreed(numbers, ids, target.series_id, name))) return false
      await run(t('shelf.created', { series: name }), async () => {
        const renamed = name !== target.series_name
        if (renamed) await rename(target.series_id, name)
        try {
          const places = [...numbers].map(([id, ordinal]) => ({ volume_id: id, series_id: target.series_id, ordinal }))
          const { before } = await arrange(places)
          return async () => {
            await arrange(before)
            if (renamed) await rename(target.series_id, target.series_name)
          }
        } catch (err) {
          if (renamed) await rename(target.series_id, target.series_name)
          throw err
        }
      })
      return true
    },

    edit: async (vol: Volume, title: string, ordinal: number, to: SeriesRef): Promise<boolean> => {
      const numbers: Numbers = new Map([[vol.id, ordinal]])
      if (!(await agreed(numbers, new Set([vol.id]), to.id, to.name))) return false
      await run(t('shelf.saved'), async () => {
        const body = [{ volume_id: vol.id, series_id: to.id, ordinal, title }]
        return back((await arrange(body, to.id === null ? to.name : undefined)).before)
      })
      return true
    },

    rename: async (id: number, was: string, name: string): Promise<boolean> => {
      if (name !== was) {
        await run(t('shelf.renamed', { series: name }), async () => {
          await rename(id, name)
          return () => rename(id, was)
        })
      }
      return true
    },

    merge: async (id: number, into: SeriesRef): Promise<boolean> => {
      const moved = new Set(volumes.filter((v) => v.series_id === id).map((v) => v.id))
      if (into.id === null || !(await agreed(new Map(), moved, into.id, into.name))) return false
      const target = into.id
      await run(t('shelf.moved', { count: moved.size, series: into.name }), async () => {
        const params = { path: { series_id: id } }
        const done = unwrap(await (await api()).POST('/api/v1/series/{series_id}/merge', { params, body: { into: target } }))
        return back(done.before)
      })
      return true
    },

    /** The shelves in this order, from now on. */
    order: async (seriesIds: number[]): Promise<void> => {
      const at = new Map(seriesIds.map((id, i) => [id, i + 1]))
      setLibraryView({ sort: 'manual' })
      await run(
        t('shelf.ordered'),
        async () => unwrapVoid(await (await api()).PUT('/api/v1/series/order', { body: { series_ids: seriesIds } })),
        (now) => now.map((v) => ({ ...v, series_position: at.get(v.series_id) ?? null })),
      )
    },

    remove: async (ids: ReadonlySet<number>): Promise<boolean> => {
      const ask = ids.size === 1 ? t('library.removeConfirm') : t('shelf.removeConfirm', { count: ids.size })
      if (!(await confirm(ask))) return false
      const path = (vid: number) => ({ params: { path: { vid } } })
      await run(t('shelf.removed', { count: ids.size }), async () => {
        const client = await api()
        for (const vid of ids) unwrap(await client.DELETE('/api/v1/volumes/{vid}', path(vid)))
        return async () => {
          for (const vid of ids) unwrap(await client.POST('/api/v1/volumes/{vid}/restore', path(vid)))
        }
      })
      return true
    },
  }
}
export type Arranging = ReturnType<typeof useArrange>
