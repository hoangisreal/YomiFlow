// Every change of the notebook page goes through here, with the revision it was made from: a job
// or another window that wrote meanwhile is refused (409), never overwritten.
import { useQueryClient } from '@tanstack/react-query'
import { useState } from 'react'
import { api, ApiError, unwrap, type Schemas } from '../../api/client'

export type Bible = Schemas['BibleView']['bible']
export type Change =
  | ({ kind: 'person' } & Partial<Schemas['PersonChange']> & { op: Schemas['PersonChange']['op'] })
  | ({ kind: 'pair' } & Partial<Schemas['PairChange']> & { op: Schemas['PairChange']['op'] })
  | ({ kind: 'term' } & Partial<Schemas['TermChange']> & { op: Schemas['TermChange']['op'] })
  | Schemas['StyleChange']

/** What was deleted or taken over last, and the notebook from before it. */
export interface Undo {
  text: string
  before: Bible
  revision: string // right after it: anything saved since makes the undo a 409
}

/** `pairs` is the revision the list of pairs was read at: it comes with a request of its own. */
export function useNotebook(vid: number, view: Schemas['BibleView'], pairs: string | undefined) {
  const qc = useQueryClient()
  const [undo, setUndo] = useState<Undo | null>(null)
  const path = { vid }

  /** Reads back what was saved. The next change needs its revision, so that much is waited for. */
  const settle = async () => {
    const first = (key: readonly unknown[]) => key[2] === 'bible' || key[2] === 'address'
    void qc.invalidateQueries({ queryKey: ['volume', vid], predicate: (q) => !first(q.queryKey) })
    await qc.invalidateQueries({ queryKey: ['volume', vid], predicate: (q) => first(q.queryKey) })
  }
  /** Also after a refusal: most often the notebook is not the one shown any more. */
  const saved = async <T,>(call: () => Promise<T>): Promise<T> => {
    try {
      return await call()
    } finally {
      await settle()
    }
  }
  /** A pair shown from an older notebook must not be saved with the revision of a newer one. */
  const pairsInStep = () => {
    if (pairs !== view.revision) throw new ApiError(409, 'the pairs shown are out of date', 'bible_changed')
  }
  const send = async (changes: Change[]) => {
    if (changes.some((c) => c.kind === 'pair')) pairsInStep()
    return unwrap(
      await (await api()).POST('/api/v1/volumes/{vid}/bible/changes', {
        params: { path },
        // Fields left out keep what the entry says; the generated type wants `key` always.
        body: { changes: changes as Schemas['ChangesBody']['changes'], revision: view.revision },
      }),
    )
  }
  /** After it the last `undoable` cannot be undone: that would take this back too. */
  const write = (call: () => Promise<unknown>) =>
    saved(async () => {
      await call()
      setUndo(null)
    })

  /** A change that can be taken back: a deletion, or many entries at once. */
  const undoable = (changes: Change[], text: string) =>
    saved(async () => {
      const before = view.bible
      const { revision } = await send(changes)
      setUndo({ text, before, revision })
    })

  return {
    vid,
    view,
    undo,
    dropUndo: () => setUndo(null),
    change: (changes: Change[]) => write(() => send(changes)),
    remove: (change: Change, text: string) => undoable([change], text),
    undoable,
    applyIdentity: (preview: Schemas['IdentityPreview'], text: string) =>
      saved(async () => {
        if (preview.revision !== view.revision) throw new ApiError(409, 'stale preview', 'bible_changed')
        const { revision } = unwrap(await (await api()).PUT('/api/v1/volumes/{vid}/bible', {
          params: { path }, body: { bible: preview.bible as Bible, revision: preview.revision },
        }))
        setUndo({ text, revision, before: view.bible })
      }),
    takeBack: (last: Undo) =>
      saved(async () => {
        unwrap(
          await (await api()).PUT('/api/v1/volumes/{vid}/bible', {
            params: { path },
            body: { bible: last.before, revision: last.revision },
          }),
        )
        setUndo(null)
      }),
    /** The words of a pair as picked, or its own again: both settle it. */
    settleWords: (key: string, pair: { self_term: string; other_term: string }) =>
      write(async () => {
        pairsInStep()
        return unwrap(
          await (await api()).PUT('/api/v1/volumes/{vid}/bible/address/words', {
            params: { path },
            body: { key, self_term: pair.self_term, other_term: pair.other_term, revision: view.revision },
          }),
        )
      }),
    /** Any other call that saves the notebook. */
    write,
  }
}

export type Notebook = ReturnType<typeof useNotebook>
