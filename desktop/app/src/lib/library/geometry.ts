// Where a pointer is among boxes that flow in rows and wrap (books on a shelf, shelves on the page).

export interface Box {
  left: number
  top: number
  right: number
  bottom: number
}

export const contains = (b: Box, x: number, y: number): boolean =>
  x >= b.left && x <= b.right && y >= b.top && y <= b.bottom

/** The gap (0…boxes.length) nearest the pointer. `rows`: one box per line, so only y counts. */
export function gapAt(boxes: readonly Box[], x: number, y: number, rows = false): number {
  if (rows) return boxes.filter((b) => (b.top + b.bottom) / 2 < y).length
  // Lines of the flow: a box that starts below the middle of the line's first one begins a new line.
  const lines: { from: number; to: number; top: number; bottom: number }[] = []
  boxes.forEach((b, i) => {
    const line = lines.at(-1)
    if (line && b.top < (boxes[line.from].top + boxes[line.from].bottom) / 2) {
      line.to = i + 1
      line.bottom = Math.max(line.bottom, b.bottom)
    } else {
      lines.push({ from: i, to: i + 1, top: b.top, bottom: b.bottom })
    }
  })
  if (lines.length === 0) return 0
  const away = (l: { top: number; bottom: number }) => Math.max(l.top - y, y - l.bottom, 0)
  const line = lines.reduce((best, l) => (away(l) < away(best) ? l : best))
  let at = line.from
  while (at < line.to && (boxes[at].left + boxes[at].right) / 2 < x) at += 1
  return at
}

/** How fast to scroll (px per frame) while the pointer is held near an edge of the view. */
export function edgeSpeed(y: number, top: number, bottom: number, zone = 90, max = 18): number {
  const into = y < top + zone ? y - (top + zone) : y > bottom - zone ? y - (bottom - zone) : 0
  return Math.round(Math.max(-1, Math.min(1, into / zone)) * max)
}
