// Arranging the bookshelf with a real pointer and a real sidecar: drop between volumes, on another
// series and on a lone book, reorder shelves, undo; and the same through the menus.
import { expect, test, type APIRequestContext, type Locator, type Page } from '@playwright/test'

const API = 'http://127.0.0.1:8765/api/v1'
const headers = { Authorization: `Bearer e2e-${'t'.repeat(28)}` } // e2e_server.py; test-only
const BOOKS: [series: string, volume: number][] = [
  ['Aurora Lamps', 1],
  ['Aurora Lamps', 2],
  ['Aurora Lamps', 3],
  ['Aurora Lamps', 5],
  ['Boat Songs', 1],
  ['Boat Songs', 2],
  ['Quiet Harbour', 1],
  ['Silver Fern', 1],
]
// Every shelf in view: where to scroll while dragging is the last test's.
test.use({ viewport: { width: 1280, height: 1100 } })
let ids: number[] = []

const title = (series: string, volume: number) => `${series} book ${volume}`

async function addBooks(request: APIRequestContext) {
  ids = []
  for (const [series, volume] of BOOKS) {
    const text = `Chapter 1: ${series}\n\n"Volume ${volume} at ${Date.now()}," said Hana.\n\nThe kettle hummed.\n`
    const res = await request.post(`${API}/volumes/import`, {
      headers,
      multipart: {
        file: { name: 'b.txt', mimeType: 'text/plain', buffer: Buffer.from(text) },
        series,
        volume: String(volume),
        title: title(series, volume),
      },
    })
    expect(res.ok(), await res.text()).toBe(true)
    ids.push(((await res.json()) as { volume_id: number }).volume_id)
  }
}

test.beforeEach(async ({ page, request }) => {
  await addBooks(request)
  await page.addInitScript(() => localStorage.setItem('yomiflow.lang', 'en'))
  await page.goto('/')
  await expect(shelf(page, 'Aurora Lamps')).toBeVisible()
})
test.afterEach(async ({ request }) => {
  for (const id of ids) await request.delete(`${API}/volumes/${id}`, { headers })
})

const shelf = (page: Page, name: string) => page.getByRole('region', { name, exact: true })
const book = (page: Page, series: string, volume: number) =>
  page.locator('[data-book]', { hasText: title(series, volume) })
/** "number: title" of every book on a shelf, in order. */
const places = (on: Locator) =>
  on.getByRole('link').evaluateAll((links) =>
    links.map((a) => {
      // After the number a sighted reader sees before the title; the spoken one follows it.
      const [, name, n] = /^(?:Vol\. \d+ · )?(.*?), Vol\. (\d+)/.exec((a.textContent ?? '').replace(/^.*VOL\. \d+/, '')) ?? []
      return `${n}: ${name}`
    }),
  )
const expectShelf = (page: Page, name: string, want: [number, string, number][]) =>
  expect.poll(() => places(shelf(page, name))).toEqual(want.map(([n, s, v]) => `${n}: ${title(s, v)}`))

/** Presses on `from` and moves to a point of `to` (0…1 of its box), without letting go. */
async function dragTo(page: Page, from: Locator, to: Locator, fx = 0.5, fy = 0.3) {
  await from.scrollIntoViewIfNeeded()
  const a = (await from.boundingBox())!
  await page.mouse.move(a.x + a.width / 2, a.y + Math.min(60, a.height / 2))
  await page.mouse.down()
  await page.mouse.move(a.x + a.width / 2 + 10, a.y + Math.min(60, a.height / 2) + 10, { steps: 3 })
  await expect(page.locator('.drag-ghost')).toBeVisible()
  const b = (await to.boundingBox())!
  await page.mouse.move(b.x + b.width * fx, b.y + b.height * fy, { steps: 12 })
}
const AURORA: [number, string, number][] = [
  [1, 'Aurora Lamps', 1],
  [2, 'Aurora Lamps', 2],
  [3, 'Aurora Lamps', 3],
  [5, 'Aurora Lamps', 5],
]

test('drop a book into the gap of another series, then undo', async ({ page }) => {
  await dragTo(page, book(page, 'Quiet Harbour', 1), book(page, 'Aurora Lamps', 5), 0.1)
  await expect(page.locator('.drag-ghost-label')).toHaveText('Vol. 4')
  await page.mouse.up()
  // Nothing else changes, so nothing is asked.
  await expectShelf(page, 'Aurora Lamps', [...AURORA.slice(0, 3), [4, 'Quiet Harbour', 1], AURORA[3]])
  await expect(page).toHaveURL(/#\/$|\/$/) // letting go over a cover opened nothing
  await page.getByRole('button', { name: 'Undo' }).click()
  await expectShelf(page, 'Aurora Lamps', AURORA)
  await expect(shelf(page, 'Standalone volumes').getByRole('link', { name: /Quiet Harbour/ })).toBeVisible()
})

test('trading places asks first and shows the new numbers', async ({ page }) => {
  await dragTo(page, book(page, 'Aurora Lamps', 1), book(page, 'Aurora Lamps', 2), 0.9)
  await expect(page.locator('.drag-ghost-label')).toHaveText('Vol. 2')
  await expect(book(page, 'Aurora Lamps', 2).getByText('Vol. 1', { exact: true })).toBeVisible()
  await page.mouse.up()
  const ask = page.getByRole('dialog', { name: 'Confirm' })
  await expect(ask).toContainText('Volume 2 → 1: Aurora Lamps book 2')
  await ask.getByRole('button', { name: 'Cancel' }).click()
  await expectShelf(page, 'Aurora Lamps', AURORA)

  await dragTo(page, book(page, 'Aurora Lamps', 1), book(page, 'Aurora Lamps', 2), 0.9)
  await page.mouse.up()
  await ask.getByRole('button', { name: 'Confirm' }).click()
  await expectShelf(page, 'Aurora Lamps', [
    [1, 'Aurora Lamps', 2],
    [2, 'Aurora Lamps', 1],
    [3, 'Aurora Lamps', 3],
    [5, 'Aurora Lamps', 5],
  ])
  await page.reload()
  await expect.poll(async () => (await places(shelf(page, 'Aurora Lamps')))[1]).toBe('2: Aurora Lamps book 1')
})

test('Escape cancels, and a book leaves its series on the lone shelf', async ({ page }) => {
  const lone = shelf(page, 'Standalone volumes')
  await dragTo(page, book(page, 'Boat Songs', 2), book(page, 'Aurora Lamps', 2))
  await page.keyboard.press('Escape')
  await expect(page.locator('.drag-ghost')).toHaveCount(0)
  await page.mouse.up()
  await expectShelf(page, 'Aurora Lamps', AURORA)

  await dragTo(page, book(page, 'Aurora Lamps', 5), lone, 0.95, 0.03)
  await expect(page.locator('.drag-ghost-label')).toHaveText('Take out of the series')
  await page.mouse.up()
  await expectShelf(page, 'Aurora Lamps', AURORA.slice(0, 3))
  await expect(lone.getByRole('link', { name: /Aurora Lamps book 5/ })).toBeVisible()
})

test('a lone book on another one makes a series', async ({ page }) => {
  await dragTo(page, book(page, 'Quiet Harbour', 1), book(page, 'Silver Fern', 1))
  await expect(page.locator('.drag-ghost-label')).toHaveText('Make a series')
  await page.mouse.up()
  const form = page.getByRole('dialog', { name: 'Make a series of these books' })
  await form.getByLabel('Series name').fill('Harbour Ferns')
  await form.getByRole('button', { name: 'Save' }).click()
  await expectShelf(page, 'Harbour Ferns', [
    [1, 'Silver Fern', 1],
    [2, 'Quiet Harbour', 1],
  ])
  await page.getByRole('button', { name: 'Undo' }).click()
  await expect(shelf(page, 'Harbour Ferns')).toHaveCount(0)
})

test('shelves keep the order they are dragged into', async ({ page }) => {
  await page.getByLabel('Sort by').selectOption('name')
  const names = () => page.locator('[data-shelf]').evaluateAll((s) => s.map((e) => e.getAttribute('aria-label')))
  await expect.poll(names).toEqual(['Aurora Lamps', 'Boat Songs'])
  await dragTo(page, shelf(page, 'Boat Songs').getByRole('heading'), shelf(page, 'Aurora Lamps'), 0.02, 0.5)
  await page.mouse.up()
  await expect.poll(names).toEqual(['Boat Songs', 'Aurora Lamps'])
  await page.reload()
  await expect(page.getByLabel('Sort by')).toHaveValue('manual')
  await expect.poll(names).toEqual(['Boat Songs', 'Aurora Lamps'])
})

test('the menus do the same without dragging', async ({ page }) => {
  // Edit one book by keyboard.
  await book(page, 'Aurora Lamps', 5).getByRole('button', { name: /^Actions for/ }).press('Enter')
  await page.keyboard.press('Enter') // the first row: edit details
  const form = page.getByRole('dialog', { name: 'Edit details' })
  await form.getByLabel('Volume number').fill('3')
  await expect(form.getByRole('alert')).toContainText('Volume 3 is “Aurora Lamps book 3”')
  await form.getByLabel('Volume number').fill('4')
  await form.getByRole('button', { name: 'Save' }).click()
  await expect(form).toHaveCount(0)
  await expectShelf(page, 'Aurora Lamps', [...AURORA.slice(0, 3), [4, 'Aurora Lamps', 5]])

  // Select two and move them together; the series they leave keeps none.
  await book(page, 'Boat Songs', 1).getByRole('link').click({ modifiers: ['Control'] })
  await book(page, 'Boat Songs', 2).getByRole('link').click({ modifiers: ['Shift'] })
  const bar = page.getByRole('toolbar', { name: '2 selected' })
  await bar.getByRole('button', { name: 'Move to another series' }).click()
  const move = page.getByRole('dialog', { name: 'Move 2 volumes to another series' })
  await move.getByRole('combobox', { name: 'Series' }).fill('aurora')
  await page.keyboard.press('Enter')
  await expect(move).toContainText('Volume 1 → 5: Boat Songs book 1')
  await move.getByRole('button', { name: 'Move', exact: true }).click()
  await expect(shelf(page, 'Boat Songs')).toHaveCount(0)
  await expect(bar).toHaveCount(0)
  await expect.poll(async () => (await places(shelf(page, 'Aurora Lamps'))).slice(4)).toEqual([
    '5: Boat Songs book 1',
    '6: Boat Songs book 2',
  ])

  // Rename the series; the list layout shows the same books.
  await shelf(page, 'Aurora Lamps').getByRole('button', { name: /^Actions for the series/ }).click()
  await page.getByRole('menuitem', { name: 'Rename series' }).click()
  await page.getByRole('textbox', { name: 'Series name' }).fill('Aurora')
  await page.getByRole('button', { name: 'Save' }).click()
  await expect(shelf(page, 'Aurora')).toBeVisible()
  await page.getByRole('button', { name: 'List', exact: true }).click()
  await expect(shelf(page, 'Aurora').getByRole('listitem')).toHaveCount(6)
})

test('the page scrolls while a book is held at its edge', async ({ page }) => {
  await page.setViewportSize({ width: 1000, height: 420 })
  const main = page.getByRole('main')
  const top = () => main.evaluate((m) => m.scrollTop)
  const from = book(page, 'Aurora Lamps', 1)
  await from.scrollIntoViewIfNeeded()
  const start = await top()
  await dragTo(page, from, from)
  await page.mouse.move(500, 415, { steps: 4 })
  await expect.poll(top).toBeGreaterThan(start + 100)
  await page.keyboard.press('Escape')
  await page.mouse.up()
  await expectShelf(page, 'Aurora Lamps', AURORA)
})

test('a refused change says why and leaves the shelf as it is', async ({ page, request }) => {
  await request.delete(`${API}/volumes/${ids[6]}`, { headers }) // removed in another window
  await dragTo(page, book(page, 'Quiet Harbour', 1), book(page, 'Aurora Lamps', 5), 0.1)
  await page.mouse.up()
  await expect(page.getByRole('main').getByRole('alert')).toBeVisible()
  await expectShelf(page, 'Aurora Lamps', AURORA)
  await expect(book(page, 'Quiet Harbour', 1)).toHaveCount(0) // and the shelf is up to date again
})

test('merge a series into another one', async ({ page }) => {
  await shelf(page, 'Boat Songs').getByRole('heading').click({ button: 'right' })
  await page.getByRole('menuitem', { name: 'Merge into another series' }).click()
  const form = page.getByRole('dialog', { name: 'Merge “Boat Songs” into another series' })
  await form.getByRole('combobox', { name: 'Series' }).fill('No such series')
  await page.keyboard.press('Enter')
  await expect(form.getByRole('button', { name: 'Merge' })).toBeDisabled()
  await form.getByRole('combobox', { name: 'Series' }).fill('Aurora')
  await page.keyboard.press('Enter')
  await form.getByRole('button', { name: 'Merge' }).click()
  await expectShelf(page, 'Aurora Lamps', [...AURORA, [6, 'Boat Songs', 1], [7, 'Boat Songs', 2]])
  await page.getByRole('button', { name: 'Undo' }).click()
  await expectShelf(page, 'Boat Songs', [[1, 'Boat Songs', 1], [2, 'Boat Songs', 2]])
})
