// Secondary user flows: bookshelf search/filters, TXT import + remove/restore, Settings tabs
// (appearance theme/language persistence, budget validation/save, data folders) and missing routes.
import { expect, test } from '@playwright/test'

test.beforeEach(async ({ page }) => {
  await page.addInitScript(() => localStorage.setItem('yomiflow.lang', 'en'))
  page.on('dialog', (d) => {
    void d.dismiss()
    throw new Error(`native ${d.type()} dialog: ${d.message()}`)
  })
})

test('import a TXT book, search/filter the bookshelf, then remove and restore it', async ({ page }, testInfo) => {
  await page.goto('/')
  await expect(page.getByRole('main').getByRole('link', { name: /Little Fixture Novel/ })).toBeVisible()

  // Pick a synthetic UTF-8 TXT file via the hidden library file input: opens the import sheet.
  // Unique per retry so a CI retry against the same sidecar DB never collides with already_imported.
  const suffix = testInfo.retry ? ` ${testInfo.retry + 1}` : ''
  const title = `Pocket Lantern Chronicle${suffix}`
  const fileInput = page.locator('input[type="file"][aria-label*="Book file"]')
  await fileInput.setInputFiles({
    name: `pocket-lantern${testInfo.retry ? `-${testInfo.retry}` : ''}.txt`,
    mimeType: 'text/plain',
    buffer: Buffer.from(
      `Chapter 1: Morning Tea${suffix}\n\n"Good morning," said Hana by the sunlit window.\n\nThe kettle hummed softly.\n`,
      'utf-8',
    ),
  })

  const sheet = page.getByRole('dialog', { name: 'Add book' })
  await expect(sheet).toBeVisible()
  await sheet.getByRole('combobox', { name: 'Series', exact: true }).fill(title)
  await sheet.getByLabel('Volume number').fill('1')
  await sheet.getByRole('button', { name: 'Import 1 book' }).click()
  await expect(sheet).toBeHidden()

  const newBook = page.getByRole('main').getByRole('link', { name: new RegExp(title) })
  await expect(newBook).toBeVisible()

  // Search filters by title/series, handles misses and recovers via "Clear search".
  const search = page.getByRole('searchbox', { name: 'Search by title or series' })
  await search.fill('lantern')
  await expect(newBook).toBeVisible()
  await expect(page.getByRole('main').getByRole('link', { name: /Little Fixture Novel/ })).toHaveCount(0)
  await search.fill('no-such-novel-xyz')
  await expect(page.getByText('No book matches "no-such-novel-xyz"')).toBeVisible()
  await page.getByRole('button', { name: 'Clear search' }).click()
  await expect(search).toHaveValue('')
  await expect(page.getByRole('main').getByRole('link', { name: /Little Fixture Novel/ })).toBeVisible()

  // Filter chips toggle aria-pressed and recover via "Show all".
  const activeChip = page.getByRole('button', { name: /^Translating/ })
  await activeChip.click()
  await expect(activeChip).toHaveAttribute('aria-pressed', 'true')
  await expect(page.getByText('No books in this filter.')).toBeVisible()
  await page.getByRole('button', { name: 'Show all' }).click()
  await expect(page.getByRole('button', { name: /^All/ })).toHaveAttribute('aria-pressed', 'true')

  // Remove the imported volume (soft delete) and restore it from the Removed drawer.
  await newBook.click()
  await expect(page.getByRole('heading', { name: /pocket-lantern|Pocket Lantern/i })).toBeVisible()
  await page.getByRole('button', { name: 'Remove from library' }).click()
  await page.getByRole('dialog').getByRole('button', { name: 'Confirm' }).click()
  await expect(page).toHaveURL(/#\/$/)
  await expect(newBook).toHaveCount(0)

  const removedToggle = page.getByRole('button', { name: /^Removed \(\d+\)/ })
  await expect(removedToggle).toBeVisible()
  await removedToggle.click()
  await expect(removedToggle).toHaveAttribute('aria-expanded', 'true')
  await page.getByRole('button', { name: 'Restore' }).first().click()
  await expect(newBook).toBeVisible()
})

test('settings tabs, theme, language, budget and data folders work end to end', async ({ page }) => {
  await page.goto('/#/settings')
  const connectionsTab = page.getByRole('tab', { name: 'Connections & Models' })
  await expect(connectionsTab).toHaveAttribute('aria-selected', 'true')

  // Native builds expose the same persisted switch that the translation worker reads.
  const advanced = page.getByText('The model of each step, and more', { exact: true })
  await advanced.click()
  const core = page.getByRole('checkbox', { name: /Use Core v2 for translation/ })
  await expect(core).toBeVisible()
  if (await core.isEnabled()) {
    await core.click()
    await expect(core).toBeChecked()
    await expect(core).toBeEnabled()
    await page.reload()
    await advanced.click()
    await expect(core).toBeChecked()
    await core.click()
    await expect(core).not.toBeChecked()
    await expect(core).toBeEnabled()
  } else {
    await expect(page.getByText(/Core v2 Rust module is missing/)).toBeVisible()
  }
  await advanced.click()

  // Keyboard tab navigation (ArrowRight → Appearance, End → Data & Updates, Home → Connections).
  await connectionsTab.focus()
  await page.keyboard.press('ArrowRight')
  const appearanceTab = page.getByRole('tab', { name: 'Appearance' })
  await expect(appearanceTab).toHaveAttribute('aria-selected', 'true')
  await page.keyboard.press('End')
  await expect(page.getByRole('tab', { name: 'Data & Updates' })).toHaveAttribute('aria-selected', 'true')
  await page.keyboard.press('Home')
  await expect(connectionsTab).toHaveAttribute('aria-selected', 'true')

  // Theme switches <html class="dark"> and persists across reload; restore to Paper afterward.
  await appearanceTab.click()
  await page.getByRole('button', { name: 'Night ink' }).click()
  await expect(page.locator('html')).toHaveClass(/\bdark\b/)
  await page.reload()
  await expect(page.locator('html')).toHaveClass(/\bdark\b/)
  await page.getByRole('tab', { name: 'Appearance' }).click()
  await page.getByRole('button', { name: 'Paper' }).click()
  await expect(page.locator('html')).not.toHaveClass(/\bdark\b/)

  // Language switch updates <html lang> and headings immediately.
  await page.getByRole('button', { name: 'Tiếng Việt' }).click()
  await expect(page.locator('html')).toHaveAttribute('lang', 'vi')
  await expect(page.getByRole('heading', { name: 'Cài đặt' })).toBeVisible()
  await page.getByRole('button', { name: 'English' }).click()
  await expect(page.locator('html')).toHaveAttribute('lang', 'en')
  await expect(page.getByRole('heading', { name: 'Settings' })).toBeVisible()

  // Budget card validates bad numbers and persists valid caps (retry-safe against current value).
  await page.getByRole('tab', { name: 'Budget & Sharing' }).click()
  const budgetField = page.getByLabel('Spending cap per volume (USD)')
  const saveBudget = page.getByRole('button', { name: 'Save budget' })
  await expect(budgetField).toBeVisible()
  const nextBudget = (await budgetField.inputValue()) === '12.5' ? '15.5' : '12.5'
  await budgetField.fill('0')
  await expect(page.getByText('Enter an amount above 0, for example 2 or 0.5.')).toBeVisible()
  await expect(saveBudget).toBeDisabled()
  await budgetField.fill(nextBudget)
  await expect(saveBudget).toBeEnabled()
  await saveBudget.click()
  await expect(saveBudget).toBeDisabled() // matches server value once saved
  await page.reload()
  await page.getByRole('tab', { name: 'Budget & Sharing' }).click()
  await expect(page.getByLabel('Spending cap per volume (USD)')).toHaveValue(nextBudget)

  // Turning the cap off persists, hides its amount and is undone by turning it back on.
  const capToggle = page.getByRole('checkbox', { name: 'Enable spending cap' })
  await expect(capToggle).toBeChecked()
  await capToggle.uncheck()
  await expect(capToggle).not.toBeChecked()
  await expect(page.getByLabel('Spending cap per volume (USD)')).toHaveCount(0)
  await expect(page.getByText('The spending cap is off; runs will not stop at a budget limit.')).toBeVisible()
  await expect(capToggle).toBeEnabled()
  await page.reload()
  await page.getByRole('tab', { name: 'Budget & Sharing' }).click()
  await expect(capToggle).not.toBeChecked()
  await expect(page.getByLabel('Spending cap per volume (USD)')).toHaveCount(0)
  await capToggle.check()
  await expect(capToggle).toBeEnabled()
  const restored = page.getByLabel('Spending cap per volume (USD)')
  await expect(restored).toBeVisible()
  await restored.fill(nextBudget)
  await saveBudget.click()
  await expect(saveBudget).toBeDisabled()

  // Data folders card renders both local paths from the sidecar.
  await page.getByRole('tab', { name: 'Data & Updates' }).click()
  await expect(page.getByText('Books, database, logs and exports')).toBeVisible()
  await expect(page.getByText('Configuration (config.toml) and the secret store')).toBeVisible()
  await expect(page.getByRole('button', { name: 'Open the data folder' })).toBeVisible()
})

test('unknown volume route shows a friendly error instead of crashing', async ({ page }) => {
  await page.goto('/#/v/999999')
  await expect(page.getByText(/Not found/i)).toBeVisible()
  await expect(page.getByRole('button', { name: 'Retry' })).toBeVisible()
})

test('a small cover is kept for the next start of the app', async ({ page }) => {
  // The fixture books have no cover: say the shelf's have one, and count how often it is read.
  let read = 0
  const picture = await page.evaluate(() => {
    const canvas = document.createElement('canvas')
    canvas.width = 400
    canvas.height = 600
    canvas.getContext('2d')?.fillRect(0, 0, 400, 600)
    return canvas.toDataURL('image/png').split(',')[1]!
  })
  await page.route('**/api/v1/volumes', async (route) => {
    const response = await route.fetch()
    const books = (await response.json()) as object[]
    await route.fulfill({ response, json: books.slice(0, 1).map((book) => ({ ...book, has_cover: true })) })
  })
  await page.route('**/api/v1/volumes/*/cover', async (route) => {
    read += 1
    await route.fulfill({ contentType: 'image/png', headers: { 'Access-Control-Allow-Origin': '*' }, body: Buffer.from(picture, 'base64') })
  })
  const shown = page.locator('[data-cover] img')
  await page.goto('/')
  await expect(shown).toBeVisible()
  expect(read).toBeGreaterThan(0)
  await page.waitForTimeout(300) // the store writes beside the page
  const before = read
  await page.reload()
  await expect(shown).toBeVisible()
  expect(read).toBe(before)
})
