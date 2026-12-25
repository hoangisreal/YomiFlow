// How screens reach the import queue (ImportProvider).
import { createContext, useContext, useSyncExternalStore } from 'react'
import type { Found } from './dropped'
import type { ImportQueue, Queue } from './importQueue'

export interface Imports {
  queue: ImportQueue
  /** Add files. `into`: the series whose shelf they were dropped on. */
  take: (found: Promise<Found>, into?: string | null) => void
  pickFiles: () => void
  pickFolder: (() => void) | null // null: this system's file dialog cannot choose one
  show: () => void // the table of waiting books
}

export const ImportsContext = createContext<Imports | null>(null)

export function useImports(): Imports {
  const imports = useContext(ImportsContext)
  if (!imports) throw new Error('useImports needs ImportProvider')
  return imports
}

/** `select` returns a primitive or a part of the queue: only a change of it renders. */
export function useImportQueue<T>(select: (queue: Queue) => T): T {
  const { queue } = useImports()
  return useSyncExternalStore(queue.subscribe, () => select(queue.get()))
}
