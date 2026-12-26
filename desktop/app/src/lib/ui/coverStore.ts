// Covers already scaled down, kept by the WebView (IndexedDB) from one start of the app to the
// next: a book's own is several megapixels to read and decode. Only a cache: without a store, or
// with a broken one, every cover is made anew.
const MAX = 2000 // covers of some 10 KB; past that it starts afresh
const VERSION = 2 // goes up when covers are scaled another way: those kept so far are dropped
const PATIENCE_MS = 1000 // a store that does not answer must not hold the covers back
const KIND = 'image/webp' // a WebView without it makes PNG, ten times the size: not worth keeping

interface Kept {
  type: string
  bytes: ArrayBuffer
}

let opened: Promise<IDBDatabase | null> | null = null

function store(): Promise<IDBDatabase | null> {
  opened ??= new Promise((done) => {
    setTimeout(() => done(null), PATIENCE_MS)
    try {
      const ask = indexedDB.open('covers', VERSION)
      ask.onupgradeneeded = () => {
        if (ask.result.objectStoreNames.contains('scaled')) ask.result.deleteObjectStore('scaled')
        ask.result.createObjectStore('scaled')
      }
      ask.onsuccess = () => done(ask.result)
      ask.onerror = () => done(null)
    } catch {
      done(null) // no IndexedDB here
    }
  })
  return opened
}

/** The key holds what the picture depends on: the book file, not its volume id, which another data
 * folder uses for another book. */
export const coverId = (bookHash: string, width: number) => `${bookHash}/${width}`

export async function keptCover(id: string): Promise<Blob | null> {
  const db = await store()
  if (!db) return null
  return new Promise((done) => {
    const late = setTimeout(() => {
      opened = Promise.resolve(null) // stuck: do without it until the next start
      done(null)
    }, PATIENCE_MS)
    const answer = (cover: Blob | null) => {
      clearTimeout(late)
      done(cover)
    }
    try {
      const ask = db.transaction('scaled').objectStore('scaled').get(id) as IDBRequest<Kept | undefined>
      ask.onsuccess = () => answer(ask.result ? new Blob([ask.result.bytes], { type: ask.result.type }) : null)
      ask.onerror = () => answer(null)
    } catch {
      answer(null)
    }
  })
}

export async function keepCover(id: string, cover: Blob): Promise<void> {
  if (cover.type !== KIND) return
  try {
    const [db, bytes] = await Promise.all([store(), cover.arrayBuffer()])
    if (!db) return
    const kept = db.transaction('scaled', 'readwrite').objectStore('scaled')
    const count = kept.count()
    count.onsuccess = () => {
      if (count.result >= MAX) kept.clear()
      kept.put({ type: cover.type, bytes } satisfies Kept, id)
    }
  } catch {
    // Not kept, then: the next start makes it anew.
  }
}
