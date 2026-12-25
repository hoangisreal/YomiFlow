// Importing with a real sidecar: several books are checked in the table first, files dropped on a
// shelf go straight into its series, a chosen folder gives its books.
import { mkdtempSync, mkdirSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { expect, test, type Page } from '@playwright/test'

const API = 'http://127.0.0.1:8765/api/v1'
const headers = { Authorization: `Bearer e2e-${'t'.repeat(28)}` } // e2e_server.py; test-only
test.use({ viewport: { width: 1280, height: 1000 } })

interface Card {
  id: number
  series_name: string
  ordinal: number
  title: string
}
let keep = new Set<number>()
const cards = async (page: Page) => (await (await page.request.get(`${API}/volumes`, { headers })).json()) as Card[]

/** Every book has text of its own: the very same file is recognised on the shelf. */
let made = 0
const text = () => `Chapter 1: Tea\n\n"Cup ${(made += 1)} at ${Date.now()}," said Hana.\n\nThe kettle hummed.\n`
const txt = (name: string, body = text()) => ({ name, mimeType: 'text/plain', buffer: Buffer.from(body) })
const picker = (page: Page) => page.locator('input[type="file"][aria-label*="Book file"]')
const sheet = (page: Page) => page.getByRole('dialog', { name: 'Add book' })
const row = (page: Page, file: string) => sheet(page).getByRole('listitem', { name: file, exact: true })
const shelf = (page: Page, name: string) => page.getByRole('region', { name, exact: true })

/** Files dragged in from outside, over the middle of `target`; `drop`: let go there. */
async function dragFiles(page: Page, target: string, names: string[], drop = true) {
  await page.evaluate(
    ({ target, files, drop }) => {
      const data = new DataTransfer()
      files.forEach((f) => data.items.add(new File([f.body], f.name)))
      const el = [...document.querySelectorAll('section')].find((s) => s.getAttribute('aria-label') === target)!
      const send = (type: string) =>
        el.dispatchEvent(new DragEvent(type, { bubbles: true, cancelable: true, dataTransfer: data }))
      send('dragenter')
      send('dragover')
      if (drop) send('drop')
    },
    { target, files: names.map((name) => ({ name, body: text() })), drop },
  )
}

test.beforeEach(async ({ page }) => {
  await page.addInitScript(() => localStorage.setItem('yomiflow.lang', 'en'))
  await page.goto('/')
  await expect(page.getByRole('main').getByRole('link').first()).toBeVisible()
  keep = new Set((await cards(page)).map((c) => c.id))
})
test.afterEach(async ({ page }) => {
  for (const c of await cards(page)) if (!keep.has(c.id)) await page.request.delete(`${API}/volumes/${c.id}`, { headers })
})

test('several books are checked and corrected before they are imported', async ({ page }) => {
  const again = text()
  await picker(page).setInputFiles([txt('Paper Boats vol 1.txt', again), txt('Paper Boats vol 2.txt'), txt('stray.txt')])
  await expect(row(page, 'Paper Boats vol 1.txt').getByRole('combobox')).toHaveValue('Paper Boats')
  await expect(row(page, 'Paper Boats vol 2.txt').getByLabel('Volume number')).toHaveValue('2')
  await expect(row(page, 'stray.txt')).toContainText('The volume number is not clear')

  // Two books in one place: nothing is imported until that is settled.
  await row(page, 'stray.txt').getByRole('combobox').fill('Paper Boats')
  await row(page, 'stray.txt').getByLabel('Volume number').fill('2')
  await expect(row(page, 'stray.txt')).toContainText('Two books in this list')
  await expect(sheet(page).getByRole('button', { name: 'Import 3 books' })).toBeDisabled()
  await row(page, 'stray.txt').getByLabel('Volume number').fill('4')
  await row(page, 'stray.txt').getByLabel('Book title').fill('A stray boat')
  await sheet(page).getByRole('button', { name: 'Import 3 books' }).click()
  await expect(sheet(page)).toBeHidden()
  await expect(shelf(page, 'Paper Boats').getByRole('link')).toHaveCount(3)
  await expect(shelf(page, 'Paper Boats')).toContainText('A stray boat')

  // The same file again is recognised and left out; a number in use is refused before the import.
  await picker(page).setInputFiles([txt('other name.txt', again), txt('paper boats vol 4.txt')])
  await expect(row(page, 'other name.txt')).toContainText('This very file is on the shelf already: “Paper Boats” volume 1')
  await expect(row(page, 'other name.txt').getByRole('checkbox')).not.toBeChecked()
  await expect(row(page, 'paper boats vol 4.txt')).toContainText('already has volume 4')
  // Closing the table keeps the books; the card in the sidebar brings them back.
  await sheet(page).getByRole('button', { name: 'Close' }).click()
  await page.getByRole('button', { name: 'Add book: 2 books to check' }).click()
  await sheet(page).getByRole('button', { name: 'Discard 2 books' }).click()
  await expect(sheet(page)).toBeHidden()
  await expect(page.getByRole('button', { name: /books to check/ })).toBeHidden()
})

test('files dropped on a shelf go into its series; one in doubt is asked about', async ({ page }) => {
  await picker(page).setInputFiles([txt('Tin Stars vol 1.txt'), txt('Tin Stars vol 2.txt')])
  await sheet(page).getByRole('button', { name: 'Import 2 books' }).click()
  await expect(shelf(page, 'Tin Stars')).toBeVisible()

  await dragFiles(page, 'Tin Stars', ['x.txt'], false)
  await expect(page.getByText('Drop to import into “Tin Stars”')).toBeVisible()
  await page.reload() // a drag that never ends
  await expect(shelf(page, 'Tin Stars')).toBeVisible()

  await dragFiles(page, 'Tin Stars', ['whatever v03.txt'])
  await expect(shelf(page, 'Tin Stars').getByRole('link')).toHaveCount(3)
  await expect(sheet(page)).toBeHidden()

  await dragFiles(page, 'Tin Stars', ['whatever v02.txt', 'whatever v04.txt'])
  await expect(shelf(page, 'Tin Stars').getByRole('link')).toHaveCount(4) // the clear one went in
  await expect(row(page, 'whatever v02.txt')).toContainText('“Tin Stars” already has volume 2')
  await row(page, 'whatever v02.txt').getByLabel('Volume number').fill('6')
  await sheet(page).getByRole('button', { name: 'Import 1 book' }).click()
  await expect(shelf(page, 'Tin Stars').getByRole('link')).toHaveCount(5)
  expect((await cards(page)).filter((c) => c.series_name === 'Tin Stars').map((c) => c.ordinal).sort()).toEqual([1, 2, 3, 4, 6])
})

test('a chosen folder gives its books, and a broken one does not stop the rest', async ({ page }) => {
  const root = mkdtempSync(join(tmpdir(), 'yomiflow-folder-'))
  mkdirSync(join(root, 'Glass Kites', 'more'), { recursive: true })
  writeFileSync(join(root, 'Glass Kites', 'Glass Kites vol 10.txt'), text())
  writeFileSync(join(root, 'Glass Kites', 'Glass Kites vol 2.txt'), text())
  writeFileSync(join(root, 'Glass Kites', 'cover.jpg'), 'no book')
  writeFileSync(join(root, 'Glass Kites', 'more', 'broken.epub'), 'PK\x03\x04 not a zip')
  await page.locator('input[type="file"][aria-label="Choose folder…"]').setInputFiles(join(root, 'Glass Kites'))
  await expect(sheet(page).getByRole('listitem')).toHaveCount(3)
  await expect(row(page, 'broken.epub').getByRole('alert')).toBeVisible()
  await sheet(page).getByRole('button', { name: 'Import 2 books' }).click()
  await expect(shelf(page, 'Glass Kites').getByRole('link')).toHaveCount(2)
  // What failed stays on the list, with its reason.
  await expect(sheet(page).getByRole('listitem')).toHaveCount(1)
  await row(page, 'broken.epub').getByRole('button', { name: /Take/ }).click()
  await expect(sheet(page)).toBeHidden()
})
