// One cover, scaled to the width it is shown at: in a worker when the WebView has what it takes
// there, on the page otherwise.
export interface ScaleAsk {
  id: number
  image: Blob
  width: number
}
export interface Scaled {
  id: number
  small: Blob | null // null: this WebView cannot
}

const KIND = 'image/webp'
const QUALITY = 0.9

/** The widths to go through from a picture `from` wide down to `to`: `to` doubled as often as it
 * fits, then half of the one before. A canvas mixes only the four nearest pixels of its source, so
 * one step of more than half skips pixels, and thin lines come out jagged. WebKitGTK also takes
 * `resizeQuality` and `imageSmoothingQuality` without doing anything about it. */
export function widths(from: number, to: number): number[] {
  const steps = [to]
  while (steps[0]! * 2 <= from) steps.unshift(steps[0]! * 2)
  return steps
}

const blank = (width: number, height: number) =>
  typeof document === 'undefined'
    ? new OffscreenCanvas(width, height)
    : Object.assign(document.createElement('canvas'), { width, height })

export async function scale(image: Blob, width: number): Promise<Blob | null> {
  const bitmap = await createImageBitmap(image)
  const height = Math.round((bitmap.height * width) / bitmap.width)
  let small = blank(0, 0)
  try {
    let from: CanvasImageSource = bitmap
    for (const w of widths(bitmap.width, width)) {
      small = blank(w, (height * w) / width)
      const canvas = small.getContext('2d') as CanvasRenderingContext2D | null
      canvas?.drawImage(from, 0, 0, small.width, small.height)
      from = small
    }
  } finally {
    bitmap.close()
  }
  if ('convertToBlob' in small) return small.convertToBlob({ type: KIND, quality: QUALITY })
  const canvas = small
  return new Promise((done) => canvas.toBlob(done, KIND, QUALITY))
}

/** Asks a worker, and does it here for good once the worker turns out to be of no use. */
export function scaler(open: () => Worker, here = scale) {
  const waiting = new Map<number, { ask: ScaleAsk; done: (small: Blob | null) => void }>()
  let worker: Worker | null | undefined // undefined: not tried yet; null: of no use
  let last = 0

  const alone = (ask: ScaleAsk) => here(ask.image, ask.width).catch(() => null)
  const giveUp = () => {
    worker?.terminate()
    worker = null
    for (const { ask, done } of waiting.values()) void alone(ask).then(done)
    waiting.clear()
  }
  const start = () => {
    try {
      worker = open()
    } catch {
      worker = null
      return
    }
    worker.addEventListener('error', giveUp)
    worker.addEventListener('message', (e: MessageEvent<Scaled>) => {
      const { id, small } = e.data
      const asked = waiting.get(id)
      if (!asked) return
      waiting.delete(id)
      // A picture the worker cannot read may still be one the page can.
      if (small) asked.done(small)
      else void alone(asked.ask).then(asked.done)
    })
  }

  return (image: Blob, width: number): Promise<Blob | null> => {
    if (worker === undefined) start()
    const ask = { id: ++last, image, width }
    if (!worker) return alone(ask)
    const to = worker
    return new Promise((done) => {
      waiting.set(ask.id, { ask, done })
      to.postMessage(ask)
    })
  }
}
