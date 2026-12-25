import { afterEach, expect, it, vi } from 'vitest'
import { booksOf, filesOf, isBook } from './dropped'

const file = (name: string) => new File(['x'], name)
const leaf = (name: string) =>
  ({ isDirectory: false, name, fullPath: `/${name}`, file: (ok: (f: File) => void) => ok(file(name)) }) as unknown as FileSystemEntry
/** A folder that hands out its entries two at a time, as browsers do in parts. */
const folder = (name: string, ...inside: FileSystemEntry[]) =>
  ({
    isDirectory: true,
    name,
    fullPath: `/${name}`,
    createReader: () => {
      const left = [...inside]
      return { readEntries: (ok: (e: FileSystemEntry[]) => void) => ok(left.splice(0, 2)) }
    },
  }) as unknown as FileSystemEntry
const broken = () =>
  ({
    isDirectory: true, name: 'locked', fullPath: '/locked',
    createReader: () => ({ readEntries: (_: unknown, no: (e: Error) => void) => no(new Error('denied')) }),
  }) as unknown as FileSystemEntry
const drop = (entries: FileSystemEntry[], files: File[] = []) =>
  ({ items: entries.map((e) => ({ kind: 'file', webkitGetAsEntry: () => e })), files }) as unknown as DataTransfer
const names = async (data: DataTransfer) => (await filesOf(data)).files.map((f) => f.name)

afterEach(() => vi.restoreAllMocks())

it('takes plain files as they are, whatever they are called', async () => {
  expect(await names(drop([leaf('a.pdf')], [file('a.pdf')]))).toEqual(['a.pdf'])
})

it('finds the books of a folder in order, at any depth', async () => {
  const data = drop([
    folder('Series', leaf('v10.epub'), leaf('v2.epub'), leaf('cover.jpg'), leaf('.v1.epub'), folder('More', leaf('v1.TXT'))),
    leaf('odd.pdf'),
  ])
  expect(await names(data)).toEqual(['v1.TXT', 'v2.epub', 'v10.epub', 'odd.pdf'])
})

it('goes on past a folder it cannot open', async () => {
  const warn = vi.spyOn(console, 'warn').mockImplementation(() => undefined)
  expect(await names(drop([broken(), folder('Ok', leaf('a.epub'))]))).toEqual(['a.epub'])
  expect(warn).toHaveBeenCalledOnce()
})

it('stops at a limit and says so', async () => {
  const many = Array.from({ length: 301 }, (_, i) => `${i}.epub`)
  const found = await filesOf(drop([folder('All', ...many.map(leaf))]))
  expect([found.files.length, found.cut]).toEqual([300, true])
  expect(booksOf(many.map(file))).toMatchObject({ cut: true })
  expect(booksOf([file('b.jpg'), file('b.epub')])).toMatchObject({ files: [{ name: 'b.epub' }], cut: false })
})

it('knows a book by its ending', () => {
  expect([isBook('A.EPUB'), isBook('a.pdf'), isBook('._a.epub')]).toEqual([true, false, false])
})
