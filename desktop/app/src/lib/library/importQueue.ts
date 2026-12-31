// Books on their way into the library: each file is read (the core says what it seems to be), waits
// for the reader's answer, then is imported. One queue for the whole app, so it goes on when the
// page changes; closing the app forgets it.
import { ApiError, type Schemas } from '../../api/client'
import { limiter } from '../ui/cover'
import type { BookFile } from './dropped'

export type Incoming = Schemas['Incoming']
export type ImportAs = Schemas['ImportAs']

export type ImportState = 'reading' | 'ready' | 'waiting' | 'importing' | 'failed'

export interface ImportItem {
  key: number
  name: string
  state: ImportState
  incoming: Incoming | null // null: not read yet
  title: string
  series: string
  volume: string // as typed; empty: the next free number
  chosen: boolean
  error: string | null
  into: string | null // the series whose shelf it was dropped on
  direct: boolean // such a book is imported without asking when nothing is in doubt
}

export type Edit = Partial<Pick<ImportItem, 'title' | 'series' | 'volume' | 'chosen'>>
export type Extras = Partial<Pick<ImportAs, 'encoding' | 'source_lang'>>

export interface Queue {
  items: readonly ImportItem[]
  total: number // books of this round, imported ones too
  done: number
  last: number | null // the volume imported last
}

export interface Place {
  series_name: string
  ordinal: number
}

/** What the queue needs from outside; tests pass their own. */
export interface ImportIo {
  read: (file: BookFile) => Promise<Incoming>
  commit: (id: string, body: ImportAs) => Promise<number> // the new volume
  drop: (id: string) => Promise<void>
  books: () => readonly Place[] // what is on the shelf
  onImported: (volume: number) => void
  onDoubt: () => void // a book dropped on a shelf needs the reader after all
}

export type Doubt = 'taken' | 'twice' | 'number' | 'same_book' | 'other_series' | 'no_number'
/** Doubts that the import would refuse, or that would put two books in one place. */
export const BLOCKING: ReadonlySet<Doubt> = new Set<Doubt>(['taken', 'twice', 'number'])

const MAX_VOLUME = 9999
const place = (series: string, volume: number) => `${series.trim()}\n${volume}`
const EMPTY: Queue = { items: [], total: 0, done: 0, last: null }

/** What is unclear about each book that waits for an answer, by its key. */
export function doubts(items: readonly ImportItem[], books: readonly Place[]): Map<number, Doubt> {
  const taken = new Set(books.map((b) => place(b.series_name, b.ordinal)))
  const wanted = new Map<string, number>()
  const counts = (i: ImportItem) => i.chosen && i.series.trim() !== '' && i.volume.trim() !== ''
  for (const i of items) {
    if (counts(i)) wanted.set(place(i.series, Number(i.volume)), (wanted.get(place(i.series, Number(i.volume))) ?? 0) + 1)
  }
  const found = new Map<number, Doubt>()
  for (const i of items) {
    if (!i.incoming || i.state === 'importing') continue
    const typed = i.volume.trim()
    const at = place(i.series, Number(typed))
    if (typed && !(/^\d+$/.test(typed) && Number(typed) >= 1 && Number(typed) <= MAX_VOLUME)) found.set(i.key, 'number')
    else if (i.incoming.same_book) found.set(i.key, 'same_book')
    else if (typed && taken.has(at)) found.set(i.key, 'taken')
    else if (counts(i) && (wanted.get(at) ?? 0) > 1) found.set(i.key, 'twice')
    // Let go over the wrong shelf: it names another series that is there too.
    else if (i.into !== null && i.series === i.into && i.incoming.known_series && i.incoming.series !== i.into)
      found.set(i.key, 'other_series')
    else if (!typed) found.set(i.key, 'no_number')
  }
  return found
}

const message = (err: unknown) => (err instanceof Error ? err.message : String(err))

export function importQueue(io: ImportIo) {
  let state = EMPTY
  let nextKey = 1
  const files = new Map<number, BookFile>() // kept to read a book again after a failure
  const extras = new Map<number, Extras>()
  const listeners = new Set<() => void>()
  const reading = limiter(2)
  let importing = false

  const set = (next: Partial<Queue>) => {
    state = { ...state, ...next }
    // The round is over: the next books start a new count.
    if (state.items.length === 0) state = { ...EMPTY, last: state.last }
    listeners.forEach((l) => l())
  }
  const item = (key: number) => state.items.find((i) => i.key === key)
  const change = (key: number, patch: Partial<ImportItem>) =>
    set({ items: state.items.map((i) => (i.key === key ? { ...i, ...patch } : i)) })
  const forget = (keys: ReadonlySet<number>, next: Partial<Queue>) => {
    keys.forEach((k) => {
      files.delete(k)
      extras.delete(k)
    })
    set({ ...next, items: state.items.filter((i) => !keys.has(i.key)) })
  }
  const discard = (id: string) => void io.drop(id).catch(() => undefined) // the core sweeps what is left

  async function read(key: number) {
    const file = files.get(key)
    if (!file || !item(key)) return
    let incoming: Incoming
    try {
      incoming = await io.read(file)
    } catch (err) {
      const direct = item(key)?.direct
      change(key, { state: 'failed', error: message(err), direct: false })
      if (direct) io.onDoubt()
      return
    }
    const now = item(key)
    if (!now) return discard(incoming.id) // taken out while it was read
    change(key, {
      state: 'ready',
      incoming,
      title: incoming.title,
      series: now.into ?? incoming.series,
      volume: incoming.volume === null ? '' : String(incoming.volume),
      chosen: incoming.same_book === null,
    })
    if (!now.direct) return
    if (incoming.language_warning || doubts(state.items, io.books()).has(key)) {
      change(key, { direct: false })
      io.onDoubt()
    } else start([key], {})
  }

  async function work() {
    if (importing) return
    importing = true
    try {
      for (let next = waiting(); next; next = waiting()) await commit(next)
    } finally {
      importing = false
    }
  }
  const waiting = () => state.items.find((i) => i.state === 'waiting')

  async function commit({ key, incoming, title, series, volume }: ImportItem) {
    if (!incoming) return change(key, { state: 'failed' })
    change(key, { state: 'importing', error: null })
    const { encoding = null, source_lang = 'auto' } = extras.get(key) ?? {}
    const body: ImportAs = {
      series: series.trim(),
      volume: volume.trim() ? Number(volume) : null,
      title: title.trim() && title.trim() !== incoming.title ? title.trim() : null,
      encoding,
      source_lang,
    }
    try {
      const volumeId = await io.commit(incoming.id, body).catch(async (err: unknown) => {
        // It waited too long and the core let it go: hand it over again.
        const file = files.get(key)
        if (!file || !(err instanceof ApiError) || err.code !== 'import_gone') throw err
        const again = await io.read(file)
        change(key, { incoming: again })
        return io.commit(again.id, body)
      })
      forget(new Set([key]), { done: state.done + 1, last: volumeId })
      io.onImported(volumeId)
    } catch (err) {
      const direct = item(key)?.direct
      change(key, { state: 'failed', error: message(err), direct: false })
      if (direct) io.onDoubt()
    }
  }

  function start(keys: readonly number[], how: Extras) {
    const go = new Set(keys)
    set({
      items: state.items.map((i) => {
        if (!go.has(i.key) || !i.incoming || (i.state !== 'ready' && i.state !== 'failed')) return i
        extras.set(i.key, how)
        return { ...i, state: 'waiting' as const, error: null }
      }),
    })
    void work()
  }

  return {
    get: () => state,
    subscribe: (cb: () => void) => {
      listeners.add(cb)
      return () => void listeners.delete(cb)
    },
    /** `into`: the series whose shelf the files were dropped on. */
    add(chosen: readonly BookFile[], into: string | null = null) {
      const added = chosen.map((file): ImportItem => {
        const key = nextKey++
        files.set(key, file)
        return {
          key,
          name: file.name,
          state: 'reading',
          incoming: null,
          title: '',
          series: into ?? '',
          volume: '',
          chosen: true,
          error: null,
          into,
          direct: into !== null,
        }
      })
      set({ items: [...state.items, ...added], total: state.total + added.length })
      added.forEach(({ key }) => void reading(() => read(key)))
    },
    edit(keys: ReadonlySet<number>, patch: Edit) {
      set({ items: state.items.map((i) => (keys.has(i.key) ? { ...i, ...patch } : i)) })
    },
    start,
    /** Read a file again that could not be read. */
    reread(key: number) {
      const failed = item(key)
      if (failed?.state !== 'failed' || failed.incoming) return
      change(key, { state: 'reading', error: null })
      void reading(() => read(key))
    },
    /** Books that wait for their turn wait for an answer again. */
    hold() {
      set({ items: state.items.map((i) => (i.state === 'waiting' ? { ...i, state: 'ready' as const, direct: false } : i)) })
    },
    /** Take books out; the one being imported stays. */
    remove(keys: ReadonlySet<number>) {
      const gone = state.items.filter((i) => keys.has(i.key) && i.state !== 'importing')
      gone.forEach((i) => i.incoming && discard(i.incoming.id))
      forget(new Set(gone.map((i) => i.key)), { total: state.total - gone.length })
    },
  }
}

export type ImportQueue = ReturnType<typeof importQueue>
