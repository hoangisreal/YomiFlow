// How the bookshelf holds up with 200 books and full-size covers (opt-in: PERF=1 pnpm e2e
// library-perf). Prints numbers to compare before and after a change; the limits are generous.
import { expect, test, type CDPSession, type Page } from '@playwright/test'

test.skip(!process.env.PERF, 'set PERF=1 to measure the bookshelf')
test.use({ viewport: { width: 1200, height: 800 }, deviceScaleFactor: 1 })

/** Gaps between animation frames while `work` runs. */
async function frames(page: Page, work: () => Promise<void>) {
  await page.evaluate(() => {
    const w = window as unknown as { gaps: number[]; stop: boolean }
    w.gaps = []
    w.stop = false
    let last = performance.now()
    const tick = (now: number) => {
      w.gaps.push(now - last)
      last = now
      if (!w.stop) requestAnimationFrame(tick)
    }
    requestAnimationFrame(tick)
  })
  await work()
  const gaps = await page.evaluate(() => {
    const w = window as unknown as { gaps: number[]; stop: boolean }
    w.stop = true
    return w.gaps.slice(1)
  })
  const sorted = [...gaps].sort((a, b) => a - b)
  return {
    frames: gaps.length,
    p95: Math.round(sorted[Math.floor(sorted.length * 0.95)] ?? 0),
    worst: Math.round(sorted.at(-1) ?? 0),
    over50: gaps.filter((g) => g > 50).length,
  }
}

async function cpu(cdp: CDPSession) {
  const { metrics } = await cdp.send('Performance.getMetrics')
  const of = (name: string) => metrics.find((m) => m.name === name)?.value ?? 0
  return [of('TaskDuration'), of('ScriptDuration'), of('LayoutDuration') + of('RecalcStyleDuration')]
}

test('200 books: first covers and scrolling', async ({ page }) => {
  const cdp = await page.context().newCDPSession(page)
  await cdp.send('Performance.enable')
  const start = Date.now()
  await page.goto('/')
  await expect(page.getByRole('link', { name: /Invented Series/ }).first()).toBeVisible({ timeout: 30_000 })
  const shelvesMs = Date.now() - start
  // Every cover on screen has its picture.
  await page.waitForFunction(
    () => {
      const seen = [...document.querySelectorAll('[data-cover]')].filter((el) => {
        const r = el.getBoundingClientRect()
        return r.bottom > 0 && r.top < innerHeight
      })
      return seen.length > 0 && seen.every((el) => (el.querySelector('img')?.naturalWidth ?? 0) > 0)
    },
    undefined,
    { timeout: 50_000 },
  )
  const coversMs = Date.now() - start
  const before = await cpu(cdp)
  await page.mouse.move(600, 500)
  const scroll = await frames(page, async () => {
    for (let i = 0; i < 80; i += 1) {
      await page.mouse.wheel(0, 120)
      await page.waitForTimeout(16)
    }
  })
  const [task, script, layout] = (await cpu(cdp)).map((s, i) => Number((s - before[i]).toFixed(2)))
  const coverPx = await page.evaluate(
    () => document.querySelector<HTMLImageElement>('[data-cover] img')?.naturalWidth,
  )
  console.log(JSON.stringify({ shelvesMs, coversMs, scroll, cpuS: { task, script, layout }, coverPx }))
  expect(coversMs).toBeLessThan(50_000)
})

test('200 books: dragging a book across the shelves', async ({ page }) => {
  await page.goto('/')
  const books = page.locator('[data-book]')
  await expect(books.first()).toBeVisible({ timeout: 30_000 })
  await expect(page.locator('[data-cover] img').first()).toBeVisible({ timeout: 30_000 })
  await page.waitForTimeout(3_000) // covers near the view settle
  const cdp = await page.context().newCDPSession(page)
  await cdp.send('Performance.enable')
  const box = (await books.nth(1).boundingBox())!
  await page.mouse.move(box.x + 40, box.y + 40)
  const before = await cpu(cdp)
  const start = await frames(page, async () => {
    await page.mouse.down()
    await page.mouse.move(box.x + 60, box.y + 50, { steps: 4 })
    await expect(page.locator('.drag-ghost')).toBeVisible()
  })
  const inside = await frames(page, async () => {
    for (let i = 0; i < 240; i += 1) {
      await page.mouse.move(300 + ((i * 23) % 800), 300 + 150 * Math.sin(i / 9))
      await page.waitForTimeout(8)
    }
  })
  // Held at the bottom edge, where the page scrolls by itself.
  const scrolling = await frames(page, async () => {
    for (let i = 0; i < 120; i += 1) {
      await page.mouse.move(400 + ((i * 17) % 500), 790)
      await page.waitForTimeout(16)
    }
  })
  const [task, script, layout] = (await cpu(cdp)).map((s, i) => Number((s - before[i]).toFixed(2)))
  await page.keyboard.press('Escape')
  await page.mouse.up()
  console.log(JSON.stringify({ start, inside, scrolling, cpuS: { task, script, layout } }))
  expect(inside.over50).toBeLessThan(5)
})
