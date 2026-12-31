import { describe, expect, it, vi } from 'vitest'
import { ApiError } from '../../api/client'
import { doubts, importQueue, type ImportAs, type ImportIo, type Incoming, type Place } from './importQueue'

const file = (name: string) => new File(['x'], name)
let ids = 0
const incoming = (over: Partial<Incoming> = {}): Incoming => ({
  id: `id${(ids += 1)}`, name: 'a.epub', kind: 'epub', title: 'Lantern Days 1', series: 'Lantern Days', known_series: false,
  volume: 1, same_book: null, has_cover: false, language_warning: false, ...over,
})

/** The file's name says what it is: "3.epub" is volume 3, "x.epub" has none. */
function setup(over: Partial<ImportIo> = {}, books: Place[] = []) {
  const commits: ImportAs[] = []
  let volume = 100
  const io: ImportIo = {
    read: async (f) => {
      const n = Number.parseInt(f.name, 10)
      return incoming({ volume: Number.isNaN(n) ? null : n, title: f.name })
    },
    commit: async (_, body) => {
      commits.push(body)
      return (volume += 1)
    },
    drop: vi.fn(async () => undefined),
    books: () => books,
    onImported: vi.fn(),
    onDoubt: vi.fn(),
    ...over,
  }
  const q = importQueue(io)
  const states = () => q.get().items.map((i) => i.state)
  const settled = () => vi.waitFor(() => expect(states().every((s) => s === 'ready' || s === 'failed')).toBe(true))
  const keys = () => q.get().items.map((i) => i.key)
  return { q, io, commits, states, settled, keys }
}

describe('importing books', () => {
  it('waits for the answer, then imports what was corrected', async () => {
    const { q, io, commits, states, settled, keys } = setup()
    q.add([file('1.epub'), file('2.epub')])
    expect(states()).toEqual(['reading', 'reading'])
    await settled()
    expect(states()).toEqual(['ready', 'ready'])
    expect(commits).toEqual([])
    q.edit(new Set(keys()), { series: ' Other ' })
    q.edit(new Set([keys()[1]]), { title: 'New title', volume: '' })
    q.start(keys(), { encoding: 'cp1252', source_lang: 'ja' })
    await vi.waitFor(() => expect(q.get().items).toEqual([]))
    expect(commits).toEqual([
      { series: 'Other', volume: 1, title: null, encoding: 'cp1252', source_lang: 'ja' },
      { series: 'Other', volume: null, title: 'New title', encoding: 'cp1252', source_lang: 'ja' },
    ])
    expect(q.get()).toMatchObject({ total: 0, done: 0, last: 102 })
    expect(io.onImported).toHaveBeenCalledTimes(2)
  })

  it('imports one at a time and counts them', async () => {
    const waits: ((v: number) => void)[] = []
    const { q, states, settled, keys } = setup({ commit: () => new Promise((ok) => waits.push(ok)) })
    q.add([file('1.epub'), file('2.epub'), file('3.epub')])
    await settled()
    q.start(keys(), {})
    expect(states()).toEqual(['importing', 'waiting', 'waiting'])
    waits[0](7)
    await vi.waitFor(() => expect(states()).toEqual(['importing', 'waiting']))
    expect(q.get()).toMatchObject({ total: 3, done: 1 })
    q.hold()
    expect(states()).toEqual(['importing', 'ready'])
    q.remove(new Set(keys())) // the running one cannot be taken back
    expect(states()).toEqual(['importing'])
    waits[1](8)
    await vi.waitFor(() => expect(q.get().items).toEqual([]))
  })

  it('keeps a refused book, with its answers, for another try', async () => {
    const commit = vi.fn<ImportIo['commit']>().mockRejectedValueOnce(new Error('taken')).mockResolvedValue(9)
    const { q, io, settled, keys } = setup({ commit })
    q.add([file('1.epub')])
    await settled()
    q.edit(new Set(keys()), { volume: '4' })
    q.start(keys(), {})
    await vi.waitFor(() => expect(q.get().items[0]).toMatchObject({ state: 'failed', error: 'taken', volume: '4' }))
    expect(io.drop).not.toHaveBeenCalled()
    q.start(keys(), {})
    await vi.waitFor(() => expect(q.get().items).toEqual([]))
    expect(commit).toHaveBeenLastCalledWith(expect.any(String), expect.objectContaining({ volume: 4 }))
  })

  it('hands a book over again when the core let it go', async () => {
    const read = vi.fn<ImportIo['read']>().mockResolvedValueOnce(incoming({ id: 'old' })).mockResolvedValue(incoming({ id: 'new' }))
    const commit = vi.fn<ImportIo['commit']>(async (id) => {
      if (id === 'old') throw new ApiError(409, 'gone', 'import_gone')
      return 5
    })
    const { q, settled, keys } = setup({ read, commit })
    q.add([file('1.epub')])
    await settled()
    q.edit(new Set(keys()), { volume: '8' })
    q.start(keys(), {})
    await vi.waitFor(() => expect(q.get()).toMatchObject({ items: [], last: 5 }))
    expect(commit).toHaveBeenLastCalledWith('new', expect.objectContaining({ volume: 8 }))
  })

  it('does not stop at a file that cannot be read', async () => {
    const read = vi.fn<ImportIo['read']>().mockRejectedValueOnce(new Error('broken')).mockImplementation(async () => incoming())
    const { q, states, settled, keys } = setup({ read })
    q.add([file('bad.epub'), file('1.epub')])
    await settled()
    expect(states()).toEqual(['failed', 'ready'])
    q.start(keys(), {}) // nothing to import in the broken one
    await vi.waitFor(() => expect(states()).toEqual(['failed']))
    q.reread(keys()[0])
    await vi.waitFor(() => expect(states()).toEqual(['ready']))
  })

  it('drops what the core keeps when a book is taken out, also while it is read', async () => {
    let answer: (i: Incoming) => void = () => undefined
    const { q, io, keys } = setup({ read: () => new Promise((ok) => (answer = ok)) })
    q.add([file('1.epub')])
    await vi.waitFor(() => expect(q.get().items[0].state).toBe('reading'))
    q.remove(new Set(keys()))
    answer(incoming({ id: 'late' }))
    await vi.waitFor(() => expect(io.drop).toHaveBeenCalledWith('late'))
    expect(q.get()).toMatchObject({ items: [], total: 0 })
  })
})

describe('files dropped on a shelf', () => {
  it('stops a direct import for a language check and accepts a manual choice', async () => {
    const { q, io, commits, settled, keys } = setup({ read: async () => incoming({ language_warning: true }) })
    q.add([file('1.epub')], 'Harbour')
    await settled()
    expect(io.onDoubt).toHaveBeenCalledOnce()
    expect(commits).toEqual([])
    q.start(keys(), { source_lang: 'ja' })
    await vi.waitFor(() => expect(commits[0]?.source_lang).toBe('ja'))
  })

  it('go straight into its series', async () => {
    const { q, io, commits } = setup({}, [{ series_name: 'Harbour', ordinal: 1 }])
    q.add([file('2.epub'), file('3.epub')], 'Harbour')
    await vi.waitFor(() => expect(commits).toHaveLength(2))
    expect(commits.map((c) => [c.series, c.volume])).toEqual([['Harbour', 2], ['Harbour', 3]])
    expect(io.onDoubt).not.toHaveBeenCalled()
  })

  it.each([
    ['a number that is taken', '1.epub'],
    ['no number', 'x.epub'],
  ])('ask first: %s', async (_, name) => {
    const { q, io, commits, settled } = setup({}, [{ series_name: 'Harbour', ordinal: 1 }])
    q.add([file(name)], 'Harbour')
    await settled()
    expect(io.onDoubt).toHaveBeenCalledOnce()
    expect([q.get().items[0].state, commits.length]).toEqual(['ready', 0])
  })

  it('ask when the book names another series on the shelf', async () => {
    const other = async () => incoming({ series: 'Quiet Bay', known_series: true, volume: 7 })
    const { q, io, commits, settled, keys } = setup({ read: other })
    q.add([file('7.epub')], 'Harbour')
    await settled()
    expect(io.onDoubt).toHaveBeenCalledOnce()
    expect(doubts(q.get().items, []).get(keys()[0])).toBe('other_series')
    expect([q.get().items[0].series, commits.length]).toEqual(['Harbour', 0])
    q.edit(new Set(keys()), { series: 'Quiet Bay' })
    expect(doubts(q.get().items, []).size).toBe(0)
  })

  it('keep their shelf when they are read again, once however often it is asked', async () => {
    const read = vi.fn<ImportIo['read']>().mockRejectedValueOnce(new Error('no')).mockResolvedValue(incoming({ volume: 2 }))
    const { q, settled, keys } = setup({ read })
    q.add([file('2.epub')], 'Harbour')
    await settled()
    q.reread(keys()[0])
    q.reread(keys()[0])
    await settled()
    expect(q.get().items[0]).toMatchObject({ state: 'ready', series: 'Harbour' })
    expect(read).toHaveBeenCalledTimes(2)
  })

  it('ask when the import is refused or the file is broken', async () => {
    const refused = setup({ commit: async () => Promise.reject(new Error('no')) })
    refused.q.add([file('2.epub')], 'Harbour')
    await vi.waitFor(() => expect(refused.io.onDoubt).toHaveBeenCalledOnce())
    const broken = setup({ read: async () => Promise.reject(new Error('no')) })
    broken.q.add([file('2.epub')], 'Harbour')
    await vi.waitFor(() => expect(broken.io.onDoubt).toHaveBeenCalledOnce())
  })
})

describe('doubts', () => {
  it('names what is unclear about each book', async () => {
    const read = async (f: { name: string }) =>
      f.name === 'same' ? incoming({ volume: 9, same_book: { volume_id: 1, series_name: 'S', ordinal: 9 } }) : incoming({ volume: Number(f.name) || null })
    const { q, settled, keys } = setup({ read })
    q.add(['1', '2', '2', '3', 'none', 'same', '6'].map(file))
    await settled()
    q.edit(new Set([keys()[6]]), { volume: '0' })
    const books = [{ series_name: 'Lantern Days', ordinal: 3 }]
    const found = doubts(q.get().items, books)
    expect(keys().map((k) => found.get(k))).toEqual([undefined, 'twice', 'twice', 'taken', 'no_number', 'same_book', 'number'])
    expect(q.get().items.map((i) => i.chosen)).toEqual([true, true, true, true, true, false, true])
    q.edit(new Set([keys()[1]]), { chosen: false }) // left out: no longer in the way
    expect(doubts(q.get().items, books).get(keys()[2])).toBeUndefined()
  })
})
