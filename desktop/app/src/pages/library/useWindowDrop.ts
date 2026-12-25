import { useEffect, useState } from 'react'
import { IDLE, showDrag } from '../../lib/library/dragView'
import { useStable } from '../../lib/ui/stable'

/** Where dragged files are: on the shelf of a series (its id), or elsewhere on the page. */
export interface Dropping {
  shelf: number | null
}

/** The place under files dragged over the window, null while there are none. `onDrop` runs in the
 * drop event itself: the list of files is empty right after. */
export function useWindowDrop(onDrop: (data: DataTransfer, shelf: number | null) => void): Dropping | null {
  const [over, setOver] = useState<Dropping | null>(null)
  const dropped = useStable(onDrop)
  useEffect(() => {
    let depth = 0 // dragenter/leave fire for every child crossed
    let shown: number | null | undefined // undefined: nothing is dragged
    const hasFiles = (e: DragEvent) => Boolean(e.dataTransfer?.types.includes('Files'))
    const shelfOf = (e: DragEvent) => {
      const shelf = e.target instanceof Element ? e.target.closest<HTMLElement>('[data-shelf]') : null
      return shelf ? Number(shelf.dataset.shelf) : null
    }
    // dragover comes many times a second: only another place renders.
    const show = (shelf: number | null | undefined) => {
      if (shelf === shown) return
      shown = shelf
      showDrag(shelf == null ? IDLE : { ...IDLE, target: { kind: 'shelf', series: shelf, index: null } })
      setOver(shelf === undefined ? null : { shelf })
    }
    // A question on the screen comes first; the shelves behind it take nothing.
    const asked = () => document.querySelector('dialog[open]') !== null
    const enter = (e: DragEvent) => {
      if (!hasFiles(e)) return
      depth += 1
      show(asked() ? null : shelfOf(e))
    }
    const leave = (e: DragEvent) => {
      if (!hasFiles(e)) return
      depth = Math.max(0, depth - 1)
      if (depth === 0) show(undefined)
    }
    const move = (e: DragEvent) => {
      if (!hasFiles(e)) return
      e.preventDefault() // allows the drop; otherwise the WebView opens the file
      show(asked() ? null : shelfOf(e))
    }
    const drop = (e: DragEvent) => {
      if (!hasFiles(e)) return
      e.preventDefault()
      depth = 0
      const shelf = asked() ? null : shelfOf(e)
      show(undefined)
      if (e.dataTransfer) dropped(e.dataTransfer, shelf)
    }
    window.addEventListener('dragenter', enter)
    window.addEventListener('dragleave', leave)
    window.addEventListener('dragover', move)
    window.addEventListener('drop', drop)
    return () => {
      show(undefined)
      window.removeEventListener('dragenter', enter)
      window.removeEventListener('dragleave', leave)
      window.removeEventListener('dragover', move)
      window.removeEventListener('drop', drop)
    }
  }, [dropped])
  return over
}
