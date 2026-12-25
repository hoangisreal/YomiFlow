import { afterEach, expect, it, vi } from 'vitest'

const shell = vi.hoisted(() => ({ listDropped: vi.fn(), readDropped: vi.fn() }))
vi.mock('../desktop/drops', () => shell)

import { booksOf, canPickFolder, filesOf, isBook, opened, shellFiles } from './dropped'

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

it('offers to choose a folder where the file dialog can', () => {
  const kit = (os: string, rest: string) => canPickFolder(`Mozilla/5.0 (${os}) AppleWebKit/605.1.15 (KHTML, like Gecko) ${rest}`)
  expect(kit('X11; Linux x86_64', 'Version/26.0 Safari/605.1.15')).toBe(false)
  expect(kit('X11; Linux x86_64', 'Chrome/140.0.0.0 Safari/537.36')).toBe(true)
  expect(kit('Macintosh; Intel Mac OS X 10_15_7', '')).toBe(true)
  expect(kit('Windows NT 10.0; Win64; x64', 'Chrome/140.0.0.0 Safari/537.36 Edg/140.0.0.0')).toBe(true)
})

it('knows a book by its ending', () => {
  expect([isBook('A.EPUB'), isBook('a.pdf'), isBook('._a.epub')]).toEqual([true, false, false])
})

it('takes what the shell lists, and reads a file only when asked', async () => {
  const listed = ['Series/v10.epub', 'Series/v2.epub', 'Series/cover.jpg', 'odd.pdf']
  shell.listDropped.mockResolvedValueOnce({ files: listed.map((path, id) => ({ id, path })), cut: false })
  const { files, cut } = await shellFiles()
  expect([files.map((f) => f.name), cut]).toEqual([['odd.pdf', 'v2.epub', 'v10.epub'], false])
  expect(shell.readDropped).not.toHaveBeenCalled()
  shell.readDropped.mockResolvedValueOnce(file('v2.epub'))
  expect((await opened(files[1]!)).name).toBe('v2.epub')
  expect(shell.readDropped).toHaveBeenCalledWith(1, 'v2.epub')

  shell.listDropped.mockResolvedValueOnce({ files: Array.from({ length: 301 }, (_, id) => ({ id, path: `${id}.epub` })), cut: false })
  expect(await shellFiles()).toMatchObject({ cut: true, files: { length: 300 } })
})
