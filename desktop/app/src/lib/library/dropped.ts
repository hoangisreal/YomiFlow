// Files dropped on the window, with those inside dropped folders.
import { listDropped, readDropped } from '../desktop/drops'

export const ACCEPT = '.epub,.txt,.mobi,.azw3,.docx,.fb2,.odt,.rtf'
const KINDS = ACCEPT.split(',')
// A folder dropped by mistake (a whole disk) must not be walked to its end.
const MAX_BOOKS = 300
const MAX_ENTRIES = 20_000

export const isBook = (name: string) =>
  !name.startsWith('.') && KINDS.some((kind) => name.toLowerCase().endsWith(kind))

/** WebKitGTK (the app on Linux) asks for files even when the page wants a folder: its file dialog
 * is never told. Dropping a folder does not go through that dialog. */
export const canPickFolder = (agent = navigator.userAgent) =>
  !(agent.includes('Linux') && agent.includes('AppleWebKit') && !agent.includes('Chrom'))

/** A file the shell holds: its contents are read when its turn comes, not all at once. */
export interface ShellFile {
  name: string
  open: () => Promise<File>
}
export type BookFile = File | ShellFile

export const opened = async (file: BookFile) => (file instanceof File ? file : file.open())

export interface Found {
  files: BookFile[]
  cut: boolean // there were more than the app takes at once
}

/** The books among the files of a chosen folder. */
export function booksOf(files: readonly File[]): Found {
  const books = files.filter((f) => isBook(f.name)).sort(byPath)
  return { files: books.slice(0, MAX_BOOKS), cut: books.length > MAX_BOOKS }
}

/** Every dropped file, and the books inside dropped folders. Call it in the drop handler itself:
 * the browser empties the list right after. */
export function filesOf(data: DataTransfer): Promise<Found> {
  const entries = Array.from(data.items ?? [])
    .filter((i) => i.kind === 'file')
    .map((i) => i.webkitGetAsEntry?.() ?? null)
  const plain = Array.from(data.files)
  if (!entries.some((e) => e?.isDirectory)) return Promise.resolve({ files: plain, cut: false })
  return walk(entries.filter((e) => e !== null))
}

/** The same for a drop that the shell took. */
export async function shellFiles(): Promise<Found> {
  const { files, cut } = await listDropped()
  const books = files
    .map(({ id, path }) => ({ id, path, name: path.slice(path.lastIndexOf('/') + 1) }))
    .filter(({ path, name }) => !path.includes('/') || isBook(name))
    .sort((a, b) => byName(a.path, b.path))
    .map(({ id, name }) => ({ name, open: () => readDropped(id, name) }))
  return { files: books.slice(0, MAX_BOOKS), cut: cut || books.length > MAX_BOOKS }
}

async function walk(roots: FileSystemEntry[]): Promise<Found> {
  const files: File[] = []
  const queue = [...roots]
  const chosen = new Set(roots)
  let seen = 0
  for (let entry = queue.shift(); entry; entry = queue.shift()) {
    seen += 1
    if (files.length >= MAX_BOOKS || seen > MAX_ENTRIES) return { files, cut: true }
    try {
      if (entry.isDirectory) queue.unshift(...(await children(entry as FileSystemDirectoryEntry)))
      // A file the reader dropped itself is tried whatever its name; the core says what is wrong.
      else if (chosen.has(entry) || isBook(entry.name)) files.push(await fileOf(entry as FileSystemFileEntry))
    } catch (err) {
      console.warn(`cannot read ${entry.fullPath}`, err) // a locked folder does not stop the rest
    }
  }
  return { files, cut: false }
}

const fileOf = (entry: FileSystemFileEntry) => new Promise<File>((ok, no) => entry.file(ok, no))

async function children(dir: FileSystemDirectoryEntry): Promise<FileSystemEntry[]> {
  const reader = dir.createReader()
  const all: FileSystemEntry[] = []
  // One call answers with a part of the folder (100 in Chromium); an empty one is the end.
  for (;;) {
    const part = await new Promise<FileSystemEntry[]>((ok, no) => reader.readEntries(ok, no))
    if (!part.length) break
    all.push(...part)
  }
  return all.filter((e) => !e.name.startsWith('.')).sort((a, b) => byName(a.name, b.name))
}

const byName = (a: string, b: string) => a.localeCompare(b, undefined, { numeric: true })
const byPath = (a: File, b: File) => byName(a.webkitRelativePath || a.name, b.webkitRelativePath || b.name)
