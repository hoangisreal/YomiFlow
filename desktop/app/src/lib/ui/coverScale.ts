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

export async function scale(image: Blob, width: number): Promise<Blob | null> {
  const bitmap = await createImageBitmap(image, { resizeWidth: width, resizeQuality: 'high' })
  const height = Math.round((bitmap.height * width) / bitmap.width)
  try {
    if (typeof document === 'undefined') {
      const canvas = new OffscreenCanvas(width, height)
      canvas.getContext('2d')?.drawImage(bitmap, 0, 0, width, height)
      return await canvas.convertToBlob({ type: KIND, quality: QUALITY })
    }
    const canvas = document.createElement('canvas')
    canvas.width = width
    canvas.height = height
    canvas.getContext('2d')?.drawImage(bitmap, 0, 0, width, height)
    return await new Promise<Blob | null>((done) => canvas.toBlob(done, KIND, QUALITY))
  } finally {
    bitmap.close()
  }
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
