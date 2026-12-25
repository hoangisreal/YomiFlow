// Scales covers down beside the page. Where the page itself has to do it (WebKitGTK decodes a
// picture on the thread that asks), the first scroll along the shelves stutters.
import { scale, type ScaleAsk, type Scaled } from './coverScale'

self.addEventListener('message', (e: MessageEvent<ScaleAsk>) => {
  const { id, image, width } = e.data
  const answer = (small: Blob | null) => self.postMessage({ id, small } satisfies Scaled)
  scale(image, width).then(answer, () => answer(null))
})
