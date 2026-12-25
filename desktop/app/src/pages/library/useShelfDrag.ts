// Dragging books and shelves. Every box is measured once, when the drag starts; from then on only
// the copy under the pointer moves, and the page renders when the target changes.
import type { RefObject } from 'react'
import { useTranslation } from 'react-i18next'
import { addTo, dropAt, type Numbers } from '../../lib/library/arrange'
import { IDLE, showDrag, type Target } from '../../lib/library/dragView'
import { contains, gapAt, type Box } from '../../lib/library/geometry'
import { movedTo, type ShelfOf, type Volume } from '../../lib/library/shelves'
import { ghostOf, usePointerDrag, type Drag } from '../../lib/ui/drag'

interface Placed {
  id: number
  box: Box
}

export function useShelfDrag(
  root: RefObject<HTMLElement | null>,
  {
    shelves,
    selected,
    canOrder,
    rows,
    onBooks,
    onShelves,
  }: {
    shelves: ShelfOf[] // every series, whatever is filtered out
    selected: ReadonlySet<number>
    canOrder: boolean // the page shows whole shelves, so a spot between two books means something
    rows: boolean // list layout: one book per line
    onBooks: (target: Target, ids: ReadonlySet<number>, numbers: Numbers) => void
    onShelves: (seriesIds: number[]) => void
  },
): void {
  const { t } = useTranslation()

  usePointerDrag(root, (from, x, y) => {
    const page = root.current
    const book = from.closest<HTMLElement>('[data-book]')
    const shelf = from.closest<HTMLElement>('[data-shelf]')
    if (!page) return null
    const view = page.closest('main')
    const scrolled = () => view?.scrollTop ?? 0
    // In page coordinates, so scrolling does not make them stale.
    const boxOf = (el: Element): Box => {
      const r = el.getBoundingClientRect()
      return { left: r.left, right: r.right, top: r.top + scrolled(), bottom: r.bottom + scrolled() }
    }
    const measure = (within: ParentNode, name: 'book' | 'shelf', but: (id: number) => boolean): Placed[] =>
      [...within.querySelectorAll<HTMLElement>(`[data-${name}]`)]
        .map((el) => ({ el, id: Number(el.dataset[name]) }))
        .filter(({ id }) => !but(id))
        .map(({ el, id }) => ({ id, box: boxOf(el) }))

    if (book) return dragBooks(Number(book.dataset.book), book)
    if (shelf && canOrder) return dragShelf(Number(shelf.dataset.shelf), from)
    return null

    function dragBooks(id: number, el: HTMLElement): Drag | null {
      const all = shelves.flatMap((s) => s.volumes)
      const picked = selected.has(id) ? selected : new Set([id])
      const dragged = all.filter((v) => picked.has(v.id))
      if (dragged.length === 0 || !page) return null
      const ids = new Set(dragged.map((v) => v.id))
      const own = new Map(shelves.map((s) => [s.id, s.volumes]))
      const inSeries = dragged.some((v) => (own.get(v.series_id)?.length ?? 0) > 1)
      const places = [...page.querySelectorAll<HTMLElement>('[data-shelf]')].map((node) => ({
        series: Number(node.dataset.shelf),
        box: boxOf(node),
        books: measure(node, 'book', (b) => ids.has(b)),
        open: node.querySelector('[data-book]') !== null,
      }))
      const alone = page.querySelector<HTMLElement>('[data-loose]')
      const aloneBox = alone && boxOf(alone)
      const lone = alone ? measure(alone, 'book', (b) => ids.has(b)) : []

      const targetAt = (px: number, py: number): Target | null => {
        const over = places.find((p) => contains(p.box, px, py))
        if (over) {
          const spot = canOrder && over.open
          return { kind: 'shelf', series: over.series, index: spot ? gapAt(over.books.map((b) => b.box), px, py, rows) : null }
        }
        const partner = lone.find((b) => contains(b.box, px, py))
        if (partner) return { kind: 'pair', book: partner.id }
        if (inSeries && aloneBox && contains(aloneBox, px, py)) return { kind: 'alone' }
        return null
      }
      const numbersAt = (target: Target | null): Numbers => {
        if (target?.kind !== 'shelf') return new Map()
        const there = own.get(target.series) ?? []
        return target.index === null ? addTo(there, dragged) : dropAt(there, dragged, target.index)
      }

      const ghost = ghostOf(el.querySelector('[data-cover]') ?? el, dragged.length, x, y)
      let target: Target | null = null
      let numbers: Numbers = new Map()
      let shown = ''
      const look = () => {
        const gap = target?.kind === 'shelf' && target.index !== null && numbers.size > 0 ? target.index : null
        const beside = target?.kind === 'shelf' ? places.find((p) => target?.kind === 'shelf' && p.series === target.series) : null
        showDrag({
          ...IDLE,
          dragged: ids,
          target,
          numbers,
          before: gap === null ? null : (beside?.books[gap]?.id ?? null),
          after: gap === null ? null : (beside?.books[gap - 1]?.id ?? null),
        })
        ghost.label(words(target, dragged, numbers))
      }
      look()
      return {
        move: (px, py) => {
          ghost.move(px, py)
          const next = targetAt(px, py + scrolled())
          const key = JSON.stringify(next)
          if (key === shown) return
          shown = key
          target = next
          numbers = numbersAt(next)
          look()
        },
        end: (dropped) => {
          const changes = target !== null && (target.kind !== 'shelf' || numbers.size > 0)
          ghost.end(dropped && changes)
          showDrag(IDLE)
          if (dropped && changes && target) onBooks(target, ids, numbers)
        },
      }
    }

    function words(target: Target | null, dragged: Volume[], numbers: Numbers): string {
      if (target?.kind === 'pair') return t('shelf.dropPair')
      if (target?.kind === 'alone') return t('shelf.detach')
      const got = dragged.map((v) => numbers.get(v.id)).filter((n) => n !== undefined)
      if (got.length === 0) return ''
      const [low, high] = [Math.min(...got), Math.max(...got)]
      return t('cover.volume', { n: low === high ? low : `${low}–${high}` })
    }

    function dragShelf(id: number, handle: Element): Drag | null {
      if (!page) return null
      const others = measure(page, 'shelf', (s) => s === id)
      const was = [...page.querySelectorAll<HTMLElement>('[data-shelf]')].map((s) => Number(s.dataset.shelf))
      if (others.length === 0) return null
      const ghost = ghostOf(handle.closest('[data-drag]') ?? handle, 1, x, y)
      let at = -1
      const next = () => movedTo(was, id, at)
      const same = () => at < 0 || next().every((s, i) => s === was[i])
      return {
        move: (px, py) => {
          ghost.move(px, py)
          const gap = gapAt(others.map((o) => o.box), px, py + scrolled())
          if (gap === at) return
          at = gap
          const still = same()
          showDrag({
            ...IDLE,
            shelf: id,
            shelfBefore: still ? null : (others[at]?.id ?? null),
            shelfAfter: still || others[at] ? null : (others[at - 1]?.id ?? null),
          })
        },
        end: (dropped) => {
          ghost.end(dropped && !same())
          showDrag(IDLE)
          if (dropped && !same()) onShelves(next())
        },
      }
    }
  })
}
