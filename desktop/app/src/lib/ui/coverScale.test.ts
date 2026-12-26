import { expect, it, vi } from 'vitest'
import { scaler, widths, type ScaleAsk } from './coverScale'

const image = new Blob(['picture'])
const small = new Blob(['small'])

/** A worker that answers with `answer`; undefined: it never does. */
function fake(answer?: Blob | null) {
  const heard: Record<string, (e: unknown) => void> = {}
  const worker = {
    addEventListener: (kind: string, cb: (e: unknown) => void) => void (heard[kind] = cb),
    postMessage: (ask: ScaleAsk) => {
      if (answer !== undefined) queueMicrotask(() => heard.message({ data: { id: ask.id, small: answer } }))
    },
    terminate: vi.fn(),
  }
  return { worker: worker as unknown as Worker, fail: () => heard.error({}), terminate: worker.terminate }
}

it('asks one worker, opened with the first cover', async () => {
  const open = vi.fn(() => fake(small).worker)
  const here = vi.fn(async () => null)
  const ask = scaler(open, here)
  expect(open).not.toHaveBeenCalled()
  expect(await Promise.all([ask(image, 120), ask(image, 240)])).toEqual([small, small])
  expect(open).toHaveBeenCalledTimes(1)
  expect(here).not.toHaveBeenCalled()
})

it('scales on the page what the worker cannot read', async () => {
  const here = vi.fn(async () => small)
  expect(await scaler(() => fake(null).worker, here)(image, 120)).toBe(small)
  expect(here).toHaveBeenCalledWith(image, 120)
})

it('leaves no cover waiting when the worker fails', async () => {
  const broken = fake()
  const here = vi.fn(async () => small)
  const ask = scaler(() => broken.worker, here)
  const waiting = [ask(image, 120), ask(image, 120)]
  broken.fail()
  expect(await Promise.all(waiting)).toEqual([small, small])
  expect(broken.terminate).toHaveBeenCalled()
  expect(await ask(image, 120)).toBe(small)
})

it('does without workers, and says so when nothing can scale the picture', async () => {
  const none = () => {
    throw new Error('no workers')
  }
  expect(await scaler(none, async () => small)(image, 120)).toBe(small)
  expect(await scaler(none, async () => Promise.reject(new Error('broken')))(image, 120)).toBeNull()
})

it('never shrinks a cover by more than half in one step, which left jagged lines', () => {
  expect(widths(1500, 120)).toEqual([960, 480, 240, 120])
  expect(widths(240, 120)).toEqual([240, 120])
  expect(widths(200, 120)).toEqual([120])
  expect(widths(80, 120)).toEqual([120]) // a small one is drawn larger, as before
})
