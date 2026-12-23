// Hand edits to the series notebook: a copy with one value changed and marked confirmed (the
// reviewer chose it, so a Phase 1 rerun keeps it), saved whole with PUT .../bible + revision.
import i18n from '../../i18n'

type Status = 'proposed' | 'confirmed' | 'pinned'
type Notebook = {
  characters?: { id: string; name_vi?: string; status?: Status }[]
  glossary?: { source: string; target: string; status?: Status }[]
}

/** A pinned entry stays pinned; anything else becomes confirmed. */
const kept = (status: Status | undefined): Status => (status === 'pinned' ? 'pinned' : 'confirmed')

export function withNameVi<B extends Notebook>(bible: B, id: string, nameVi: string): B {
  const name_vi = nameVi.trim()
  return {
    ...bible,
    characters: (bible.characters ?? []).map((c) => (c.id === id ? { ...c, name_vi, status: kept(c.status) } : c)),
  }
}

export function withTarget<B extends Notebook>(bible: B, source: string, target: string): B {
  const text = target.trim()
  if (!text) throw new Error(i18n.t('errors.term_needs_target'))
  return {
    ...bible,
    glossary: (bible.glossary ?? []).map((g) => (g.source === source ? { ...g, target: text, status: kept(g.status) } : g)),
  }
}
