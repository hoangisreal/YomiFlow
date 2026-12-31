// Main flow (redesign A): shelf → volume → one button + one cost question (echo) → done screen
// → hand edit locks → export → download.
import { readFile } from 'node:fs/promises'
import { expect, test } from '@playwright/test'

test.beforeEach(async ({ page }) => {
  await page.addInitScript(() => localStorage.setItem('yomiflow.lang', 'en'))
  // Native dialogs are unreliable in Tauri's WebViews, so the app must never raise one.
  page.on('dialog', (d) => {
    void d.dismiss()
    throw new Error(`native ${d.type()} dialog: ${d.message()}`)
  })
})

test('translate, hand-edit and export a volume', async ({ page }) => {
  await page.goto('/')
  await page.getByRole('link', { name: /Little Fixture Novel/ }).click()
  await expect(page.getByRole('heading', { name: 'Little Fixture Novel' })).toBeVisible()

  // One button runs every step; a retry reuses the sidecar, where it may already be done.
  // Step by step: automatic mode, where the page starts, has a flow of its own below.
  const start = page.getByRole('button', { name: /^Translate automatically/ })
  const translate = page.getByRole('button', { name: 'Translate this volume', exact: true })
  // The sidecar translates with echo: the done screen says it was only a dry run.
  const done = page.getByText('Dry run finished (not translated)', { exact: true })
  await expect(start.or(done)).toBeVisible()
  if (await start.isVisible()) {
    // Nothing translated yet: the inbox says there is nothing to check, never "no issues left"
    // (trial report 2026-12-18).
    const fresh = page.url()
    await page.goto(`${fresh}/inbox`)
    await expect(page.getByText('Nothing to check yet: no line of this volume is translated.')).toBeVisible()
    await page.getByRole('link', { name: 'Go to the volume' }).click()
    await expect(page).toHaveURL(fresh)
    await page.getByRole('button', { name: 'Step by step' }).click()
    await translate.click()
    // The one cost question, in the page, with the range and the cap (echo costs nothing).
    const ask = page.getByRole('dialog')
    await expect(ask).toContainText('Translate the whole volume')
    await ask.getByRole('button', { name: 'Confirm' }).click()
    await expect(ask).toBeHidden()
  }
  // The job runs in the sidecar; SSE switches the screen to "done" when it finishes.
  await expect(done).toBeVisible({ timeout: 60_000 })

  // Echo "translations" are flagged as untranslated: "Review" opens the line's context in
  // place, and "Ignore" hides a false alarm (the count drops by one).
  const look = page.getByRole('heading', { name: /^\d+ places? worth a look$/ })
  await expect(look).toBeVisible()
  const before = Number((await look.textContent())?.split(' ')[0])
  await page.getByRole('button', { name: 'Review' }).first().click()
  await expect(page.getByText('Original', { exact: true }).first()).toBeVisible()
  await expect(page.getByRole('link', { name: 'Open on the Translation page' }).first()).toBeVisible()
  await page.getByRole('button', { name: 'Ignore' }).first().click()
  const after = before - 1
  await expect(after ? page.getByRole('heading', { name: new RegExp(`^${after} places? worth a look$`) }) : page.getByText('Nothing left to look at')).toBeVisible()

  // "Always keep" teaches the notebook a name or title (a long line is not prefilled; plain
  // English words are refused); QA reruns (tests/interfaces/web/test_api_v1_content.py checks the clearing).
  if (after) {
    await page.getByRole('button', { name: 'Always keep' }).first().click()
    const phrase = page.getByLabel(/Phrase to always keep as is/)
    await phrase.fill('')
    await expect(page.getByRole('button', { name: 'Save to notebook' })).toBeDisabled()
    await phrase.fill('Starlight Club')
    await page.getByRole('button', { name: 'Save to notebook' }).click()
    await expect(phrase).toHaveCount(0)
  }

  // Style checks can be switched off for the series (tests/interfaces/web/test_api_v1_content.py checks the
  // findings); untranslated (echoed) lines are always checked, so they have no switch.
  await page.getByText('Choose checks', { exact: true }).click()
  await expect(page.getByRole('checkbox', { name: 'Not really translated' })).toHaveCount(0)
  const rule = page.getByRole('checkbox', { name: 'English left over' })
  // The box follows the server's answer, so click and wait rather than uncheck().
  await rule.click()
  await expect(rule).not.toBeChecked()
  await expect(page.getByText('Choose checks (1 off)')).toBeVisible()
  await rule.click()
  await expect(rule).toBeChecked()
  await expect(page.getByText('Choose checks', { exact: true })).toBeVisible()

  // The inbox names each kind of problem and retranslates every line of one kind at once; the
  // job then shows on the volume page (echo again, free, so the findings come back).
  const volume = page.url()
  await page.goto(`${volume}/inbox`)
  await expect(page.getByRole('heading', { name: /^Not really translated/ })).toBeVisible()
  // The findings are stored in Vietnamese and reworded for an English reader.
  await expect(page.getByText('The AI did not really translate this: it is almost the original.').first()).toBeVisible()
  await expect(page.getByText(/^AI chưa dịch thật/)).toHaveCount(0)
  await page.getByRole('button', { name: /^Retranslate \d+ lines? of this kind$/ }).first().click()
  const ask = page.getByRole('dialog')
  await expect(ask).toContainText('flagged “Not really translated”')
  await ask.getByRole('button', { name: 'Confirm' }).click()
  await expect(page).toHaveURL(volume)
  await expect(done).toBeVisible({ timeout: 60_000 })

  await page.getByRole('link', { name: 'Open the whole translation to read and edit' }).click()
  // The reader shows the book; clicking a paragraph opens its source and edit box.
  await page.locator('[id^="para-"] > p').first().click()
  // The tint sits inside the paragraph's box, or it looks shifted beside the open one.
  const para = page.locator('[id^="para-"]').nth(2)
  const [boxLeft, tintLeft] = await para.evaluate((el) => [
    el.getBoundingClientRect().left,
    el.querySelector('p')?.getBoundingClientRect().left ?? -1,
  ])
  expect(tintLeft).toBeGreaterThanOrEqual(boxLeft - 0.5)
  // The open row's English starts where the paragraph's text does.
  const open = page.locator('[id^="para-"]').first()
  const [textLeft, sourceLeft] = await open.evaluate((el) => {
    const p = el.querySelector('p')
    const src = el.querySelector('li p')
    if (!p || !src) return [-1, -2]
    return [p.getBoundingClientRect().left + parseFloat(getComputedStyle(p).paddingLeft), src.getBoundingClientRect().left]
  })
  expect(Math.abs(textLeft - sourceLeft)).toBeLessThan(1)
  const box = page.getByRole('textbox').first()
  await expect(box).not.toHaveValue('')
  await open.getByText('Retranslate this line').click()
  const requestLine = open.getByLabel('Instructions (up to 500 characters)')
  await requestLine.fill('Keep the heading short.')
  await open.getByRole('button', { name: 'Preview', exact: true }).click()
  await page.getByRole('dialog').getByRole('button', { name: 'Confirm' }).click()
  await page.locator('[id^="para-"] > p').nth(1).click()
  await page.locator('[id^="para-"] > p').first().click()
  await open.getByText('Retranslate this line').click()
  await expect(open.getByRole('button', { name: 'Use in editor' })).toBeVisible()
  await box.fill('Bản sửa tay của tôi.')
  // Opening another paragraph must not throw the half-typed edit away.
  await page.locator('[id^="para-"] > p').nth(1).click()
  await expect(page.getByText('unsaved')).toBeVisible()
  await page.locator('[id^="para-"] > p').first().click()
  await expect(box).toHaveValue('Bản sửa tay của tôi.')
  // Back asks before dropping it, and the question waits for an answer.
  await page.goBack()
  const leave = page.getByRole('dialog')
  await expect(leave).toContainText('1 edited line is not saved')
  await page.waitForTimeout(300) // it used to close itself within some 20 ms
  await expect(leave).toBeVisible()
  await leave.getByRole('button', { name: 'Cancel' }).click()
  await expect(box).toHaveValue('Bản sửa tay của tôi.')
  await page.getByRole('button', { name: 'Save & lock' }).first().click()
  await expect(page.getByText('Hand-edited (locked)').first()).toBeVisible()
  await expect(box).toHaveValue('Bản sửa tay của tôi.')

  await page.goBack()
  await page.getByText('Illustration captions', { exact: true }).first().click()
  await page.getByRole('button', { name: 'Translate text in image' }).click()
  await expect(page.getByRole('dialog')).toContainText('agy:gemini-helium-low')
  await page.getByRole('dialog').getByRole('button', { name: 'Cancel' }).click()
  await page.getByLabel('Vietnamese caption').fill('Chú thích thử')
  const exporting = page.waitForRequest(r => r.method() === 'POST' && r.url().endsWith('/export'))
  await page.getByRole('button', { name: 'Export EPUB' }).first().click()
  expect(Object.values((await exporting).postDataJSON().captions)).toEqual(['Chú thích thử'])
  // The done screen and the (closed) advanced panel both report the export.
  await expect(page.getByText(/^Exported: \d+ segments/).first()).toBeVisible({ timeout: 30_000 })
  const download = page.waitForEvent('download')
  await page.getByRole('button', { name: 'Download export' }).click()
  expect((await download).suggestedFilename()).toMatch(/\.epub$/)

  // Batch fixes: preview then replace (a hand edit), and a rule previewed over existing text.
  await page.getByRole('link', { name: 'Batch fixes' }).first().click()
  await page.getByLabel('Find…').fill('guild hall')
  await page.getByLabel('Replace with…').fill('hội quán')
  await page.getByRole('button', { name: 'Preview' }).click()
  await expect(page.getByText('1 line will change')).toBeVisible()
  await page.getByRole('button', { name: 'Replace all' }).click()
  await page.getByRole('dialog').getByRole('button', { name: 'Confirm' }).click()
  await expect(page.getByText('Replaced 1 line, skipped 0.')).toBeVisible()

  await page.getByLabel('Text to change').fill('Rin')
  await page.getByLabel('Change to').fill('Rin-chan')
  await page.getByRole('button', { name: 'Add rule' }).click()
  await expect(page.locator('code', { hasText: 'Rin-chan' })).toBeVisible()
  await page.getByRole('button', { name: 'Apply to existing translation…' }).click()
  await expect(page.getByText(/^\d+ lines? would change$/)).toBeVisible()
})

test('a provider too new for the catalog can be added by hand', async ({ page }) => {
  await page.goto('/#/settings')
  await page.getByRole('button', { name: 'Add a provider' }).click()
  await page.getByLabel('name (a-z, 0-9, -)').fill('e2e-gw')
  await page.getByLabel('Base URL').fill('https://gw.example/v1')
  await page.getByRole('button', { name: 'Save provider' }).click()
  const row = page.getByRole('listitem').filter({ hasText: 'e2e-gw' })
  await expect(row).toBeVisible()
  // It is offered to every step at once, under the user's own group.
  await page.getByText('The model of each step, and more', { exact: true }).click()
  const picker = page.getByLabel('Translate provider')
  await expect(picker.locator('optgroup[label="Added by you"] option[value="e2e-gw"]')).toHaveCount(1)
  // One compact line per provider; its details (URL, edit, delete) open on demand.
  await row.getByRole('button', { name: /^(Add key|Change key|Details) e2e-gw$/ }).click()
  await expect(row.getByText('https://gw.example/v1')).toBeVisible()
  await row.getByRole('button', { name: 'Delete' }).click()
  await page.getByRole('dialog').getByRole('button', { name: 'Confirm' }).click()
  await expect(row).toHaveCount(0)
})

test('a provider’s models come as a list to pick from, and one can be tested', async ({ page }) => {
  // The sidecar's echo setup has no ready key: say DeepSeek has one, and answer its model list
  // and the (paid) test call here, so nothing leaves the machine.
  await page.route('**/api/v1/connections', async (route) => {
    const res = await route.fetch()
    const list = (await res.json()) as { id: string; status: string }[]
    for (const c of list) if (c.id === 'deepseek') c.status = 'ready'
    await route.fulfill({ response: res, json: list })
  })
  await page.route('**/api/v1/connections/deepseek/models', (route) =>
    route.fulfill({ json: { models: ['deepseek-flash', 'deepseek-e2e-new'], problem: '' } }),
  )
  await page.route('**/api/v1/probe', (route) =>
    route.fulfill({
      json: {
        model: 'deepseek:deepseek-e2e-new',
        ok: true,
        text: 'Xin chào.',
        problem: '',
        latency_ms: 321,
        input_tokens: 10,
        cache_hit_tokens: 0,
        output_tokens: 5,
        cost_usd: 0,
      },
    }),
  )
  await page.goto('/#/settings')
  await page.getByText('The model of each step, and more', { exact: true }).click()
  await page.getByLabel('Translate provider').selectOption('deepseek')
  const model = page.getByRole('combobox', { name: 'Translate model id' })
  // Typing filters the fetched names (a <datalist> never showed them in WebKitGTK); a slip and
  // a missing separator still find the model.
  await model.click()
  await model.fill('e2e nwe')
  const list = page.getByRole('listbox', { name: 'Translate model id' })
  // The match first (Enter takes it), then "use what I typed".
  await expect(list.getByRole('option')).toHaveCount(2)
  await expect(list.getByRole('option').first()).toHaveText('deepseek-e2e-new')
  await model.press('Enter')
  await expect(model).toHaveValue('deepseek-e2e-new')
  await page.getByRole('button', { name: 'Test', exact: true }).first().click()
  const ask = page.getByRole('dialog')
  await expect(ask).toContainText('deepseek:deepseek-e2e-new')
  await ask.getByRole('button', { name: 'Confirm' }).click()
  await expect(page.getByText('Works · answered in 321 ms')).toBeVisible()
  // A model not listed yet is used as typed; Esc leaves the field as it was.
  await model.click()
  await model.fill('brand-new-model')
  await expect(list.getByRole('option', { name: 'Use “brand-new-model” (typed id)' })).toBeVisible()
  await model.press('Enter')
  await expect(model).toHaveValue('brand-new-model')
  await model.click()
  await model.fill('flash')
  await model.press('Escape')
  await expect(model).toHaveValue('brand-new-model')
})

test('settings never shows a saved key again', async ({ page }) => {
  // A saved key is tried on the provider at once: answered here, nothing leaves.
  await page.route('**/api/v1/connections/deepseek/models', (route) =>
    route.fulfill({ json: { models: [], problem: 'HTTP 401: fake key refused' } }),
  )
  await page.goto('/#/settings')
  // The key can be typed at once: the store has a default, named under the providers.
  await page.getByRole('button', { name: /^(Add key|Change key) DeepSeek API$/ }).click()
  const key = page.getByLabel('API key DeepSeek API')
  await expect(key).toBeEnabled()
  // Not the keyring of the computer the tests run on.
  await page.getByRole('button', { name: 'Change store' }).click()
  await page.getByRole('radio', { name: /^Keep for this session only/ }).check()
  await page.getByRole('button', { name: 'Use this store' }).click()
  await expect(page.getByText('Keys are kept in: this session only.')).toBeVisible()
  await expect(key).toBeEnabled()
  await key.fill('sk-test-e2e-fake-key-1234')
  await key.locator('..').getByRole('button', { name: 'Save key' }).click()
  await expect(key).toHaveValue('')
  await expect(page.getByText(/Key set …1234/)).toBeVisible() // only the last 4 come back
  await expect(page.getByText('sk-test-e2e-fake-key-1234')).toHaveCount(0)
  await expect(page.getByRole('status').filter({ hasText: 'fake key refused' })).toBeVisible()
  // Removing a saved key asks first, then the provider shows no key again.
  await key.locator('..').getByRole('button', { name: 'Remove key' }).click()
  await page.getByRole('dialog').getByRole('button', { name: 'Confirm' }).click()
  await expect(page.getByRole('listitem').filter({ hasText: 'DeepSeek API' }).getByText('No key')).toBeVisible()
})

test('the sidebar folds to a rail for reading and remembers it', async ({ page }) => {
  await page.setViewportSize({ width: 1200, height: 800 })
  await page.goto('/')
  const aside = page.locator('aside')
  const width = async () => (await aside.boundingBox())?.width ?? 0
  await expect.poll(width).toBeGreaterThan(200)
  await page.getByRole('button', { name: 'Collapse sidebar' }).click()
  await expect.poll(width).toBeLessThan(80) // after the slide
  // Icons keep their names (tooltips and screen readers), and the choice survives a restart.
  await expect(page.getByRole('link', { name: 'Settings' })).toBeVisible()
  await page.reload()
  await expect.poll(width).toBeLessThan(80)
  // Ctrl+B unfolds it, except while typing in a field.
  await page.keyboard.press('Control+B')
  await expect.poll(width).toBeGreaterThan(200)
  await expect(page.getByRole('button', { name: 'Collapse sidebar' })).toHaveAttribute('aria-expanded', 'true')

  // Inside a volume the sidebar lists its pages; the volume then shows under "Recent".
  const sidebar = page.getByRole('complementary')
  await expect(sidebar.getByRole('region', { name: 'Recent' })).toHaveCount(0)
  await page.getByRole('main').getByRole('link', { name: /Little Fixture Novel/ }).click()
  const pages = sidebar.getByRole('region', { name: 'Little Fixture Novel' })
  await pages.getByRole('link', { name: 'Notebook' }).click()
  await expect(page).toHaveURL(/#\/v\/\d+\/bible$/)
  await expect(pages.getByRole('link', { name: 'Notebook' })).toHaveClass(/font-medium/)
  await pages.getByRole('link', { name: /^Issue inbox/ }).click()
  await expect(page).toHaveURL(/#\/v\/\d+\/inbox$/)
  await sidebar.getByRole('link', { name: 'Bookshelf' }).click()
  await sidebar.getByRole('region', { name: 'Recent' }).getByRole('link', { name: /Little Fixture Novel/ }).click()
  await expect(page).toHaveURL(/#\/v\/\d+$/)

  // Reading the translation folds it; opened there by hand it stays open for that visit, and
  // the next visit folds again.
  await pages.getByRole('link', { name: 'Translation' }).click()
  await expect.poll(width).toBeLessThan(80)
  await page.getByRole('button', { name: 'Expand sidebar' }).click()
  await expect.poll(width).toBeGreaterThan(200)
  await pages.getByRole('link', { name: 'Overview' }).click()
  await expect.poll(width).toBeGreaterThan(200)
  await pages.getByRole('link', { name: 'Translation' }).click()
  await expect.poll(width).toBeLessThan(80)
})

test('below 900px the open volume keeps its pages in the top bar', async ({ page }) => {
  await page.setViewportSize({ width: 800, height: 700 })
  await page.goto('/')
  await page.getByRole('main').getByRole('link', { name: /Little Fixture Novel/ }).click()
  const pages = page.getByRole('complementary').getByRole('region', { name: 'Little Fixture Novel' })
  await pages.getByRole('link', { name: 'Notebook' }).click()
  await expect(page).toHaveURL(/#\/v\/\d+\/bible$/)
  await expect(page.getByRole('button', { name: 'Collapse sidebar' })).toBeHidden()
})

test('quick search stays shut while a cost question is open', async ({ page }) => {
  await page.goto('/#/settings')
  await page.getByText('The model of each step, and more', { exact: true }).click()
  await page.getByRole('button', { name: 'Test the translate model' }).click()
  const ask = page.getByRole('dialog', { name: 'Confirm' })
  await expect(ask).toBeVisible()
  // Search could move to another page under the question, whose "Confirm" would still run.
  await page.keyboard.press('Control+K')
  await expect(page.getByRole('dialog', { name: 'Quick search' })).toBeHidden()
  await ask.getByRole('button', { name: 'Cancel' }).click()
  await expect(ask).toBeHidden()
})

test('quick search jumps to a volume and to one of its chapters', async ({ page }) => {
  await page.goto('/')
  // The shortcut listens once the app has started: wait for the shelf first.
  await expect(page.getByRole('main').getByRole('link', { name: /Little Fixture Novel/ })).toBeVisible()
  const search = page.getByRole('dialog', { name: 'Quick search' })
  await page.keyboard.press('Control+K')
  await expect(search).toBeVisible()
  // Every word counts, in any order, without diacritics.
  await search.getByRole('combobox').fill('fixture little')
  await expect(search.getByRole('option').first()).toContainText('Little Fixture Novel')
  await page.keyboard.press('Enter')
  await expect(search).toBeHidden()
  await expect(page).toHaveURL(/#\/v\/\d+$/)
  // Inside a volume its chapters are listed too; arrows pick, Enter opens.
  await page.getByRole('button', { name: 'Quick search' }).click()
  await search.getByRole('combobox').fill('chapter')
  await expect(search.getByRole('option', { name: /Chapter Two/ })).toBeVisible()
  await search.getByRole('combobox').fill('chapter two')
  await page.keyboard.press('Enter')
  await expect(page).toHaveURL(/#\/v\/\d+\/editor\?chapter=\d+/)
  await expect(page.locator('[id^="para-"]').last()).toContainText('said Rin')
  await page.getByRole('button', { name: 'Find in book' }).click()
  const find = page.getByRole('searchbox', { name: 'Search source and translation' })
  await find.fill('river')
  await find.press('Enter')
  await page.getByRole('dialog').getByRole('link', { name: /river/ }).first().click()
  await expect(page).toHaveURL(/segment=\d+/)
  await expect(page.locator('[id^="para-"] [aria-expanded="true"]').first()).toContainText('river')
  await expect.poll(() => page.evaluate(() => Object.keys(localStorage).some(k => k.startsWith('yomiflow.reader.')))).toBe(true)
  await page.goto(page.url().split('?')[0])
  await page.reload()
  await expect(page.locator('[id^="para-"]').filter({ hasText: 'river' })).toHaveCount(1)
  await page.keyboard.press('Control+K')
  await page.keyboard.press('Escape')
  await expect(search).toBeHidden()
})

test('a notebook written by hand: add, edit, delete and undo', async ({ page, request }) => {
  const api = 'http://127.0.0.1:8765/api/v1'
  const headers = { Authorization: `Bearer e2e-${'t'.repeat(28)}` }
  const volumes = (await (await request.get(`${api}/volumes`, { headers })).json()) as { id: number }[]
  const vid = volumes[0].id
  const view = (await (await request.get(`${api}/volumes/${vid}/bible`, { headers })).json()) as {
    bible: Record<string, unknown>
    revision: string
  }
  // Empty, whatever an earlier test or try left in it.
  const bible = { ...view.bible, characters: [], edges: [], glossary: [], pov: [], style_notes: '' }
  const put = await request.put(`${api}/volumes/${vid}/bible`, { headers, data: { bible, revision: view.revision } })
  expect(put.ok()).toBeTruthy()

  const button = (name: string) => page.getByRole('button', { name, exact: true })
  const field = (name: string) => page.getByLabel(name, { exact: true })
  const tab = (name: string) => page.getByRole('tab', { name })
  const save = button('Save')
  await page.goto(`/#/v/${vid}/bible`)

  for (const [name, gender] of [['Mira', 'Female'], ['Kael', 'Male']]) {
    await button('Add a character').click()
    await expect(save).toBeDisabled() // no name yet
    await field('Name in the book').fill(name)
    await field('Gender').selectOption(gender)
    await save.click()
    await expect(button(`Edit ${name}`)).toBeVisible()
  }
  await page.getByText('Merge or split characters', { exact: true }).click()
  await field('Choose a character').selectOption({ label: 'Mira' })
  await field('Character or alias').selectOption({ label: 'Kael' })
  await button('Preview impact').click()
  await expect(button('Edit Mira')).toBeVisible()
  await button('Apply to series').click()
  await page.getByRole('dialog').getByRole('button', { name: 'Confirm' }).click()
  await expect(button('Edit Mira')).toBeHidden()
  await button('Undo').click()
  await expect(button('Edit Mira')).toBeVisible()
  await tab('Forms of address (0)').click()
  await button('Add a pair').click()
  await field('Speaker').selectOption('Mira')
  await field('Listener').selectOption('Kael')
  await field('Calls themselves').fill('em')
  await field('Calls the other').fill('anh')
  await save.click()
  const pair = (speaker: string) => page.getByRole('region', { name: `${speaker} speaking to` }).getByRole('listitem')
  await expect(pair('Mira')).toContainText('em / anh')
  await tab('Terms (0)').click()
  await button('Add a term').click()
  await field('Word in the book').fill('Sky Lantern')
  await field('Translation').fill('Đèn trời')
  await field('Translation').press('Enter')
  await expect(button('Edit Sky Lantern')).toBeVisible()
  await expect(page.getByText('Đèn trời', { exact: true })).toBeVisible()
  await tab('Style').click()
  await button('Add example').click()
  await field('Source passage').fill('Night fell.')
  await field('Sample translation').fill('Đêm buông.')
  await save.click()
  await expect(page.getByText('Đêm buông.', { exact: true })).toBeVisible()
  await button('Remove example').click()
  await expect(page.getByText('Đêm buông.', { exact: true })).toBeHidden()
  await button('Edit Style note').click()
  await field('What the AI should know about the voice').fill('Short sentences.')
  await save.click()
  await expect(button('Edit Style note')).toBeVisible() // saved: the form is gone
  await expect(page.getByText('Short sentences.', { exact: true })).toBeVisible()

  // Everything is on disk, not only on the screen.
  await page.reload()
  await tab('Terms (1)').click()
  await button('Edit Sky Lantern').click()
  await field('Translation').fill('Thiên đăng')
  // Leaving the entry asks first, and "no" keeps what was typed.
  await tab('Characters (2)').click()
  const ask = page.getByRole('dialog', { name: 'Confirm' })
  await ask.getByRole('button', { name: 'Cancel' }).click()
  await expect(field('Translation')).toHaveValue('Thiên đăng')
  await save.click()
  await expect(page.getByText('Thiên đăng', { exact: true })).toBeVisible()
  await expect(button('Edit Sky Lantern')).toBeFocused()

  await tab('Characters (2)').click()
  await button('Edit Mira').click()
  await field('Name in the translation').fill('Mi Ra')
  await save.click()
  await expect(page.getByText('→ Mi Ra')).toBeVisible()
  // A new name changes how translated scenes read: the page offers to redo them.
  await expect(page.getByText(/^Changed\. Re-translate scenes of \d characters?\?$/)).toBeVisible()

  // Deleting a person takes their pair along, after saying so; undo brings both back.
  await button('Edit Mira').click()
  await button('Delete').click()
  await expect(ask).toContainText('Their forms of address go too (1)')
  await ask.getByRole('button', { name: 'Confirm' }).click()
  await expect(tab('Characters (1)')).toBeVisible()
  await expect(tab('Forms of address (0)')).toBeVisible()
  await expect(button('Undo')).toBeInViewport()
  await button('Undo').click()
  await expect(page.getByText('→ Mi Ra')).toBeVisible()
  await expect(button('Undo')).toBeHidden()
  await page.reload()
  await tab('Forms of address (1)').click()
  await expect(pair('Mi Ra')).toContainText('em / anh')
})

test('a notebook given away as a file and taken over entry by entry', async ({ page, request }) => {
  const api = 'http://127.0.0.1:8765/api/v1'
  const headers = { Authorization: `Bearer e2e-${'t'.repeat(28)}` }
  const volumes = (await (await request.get(`${api}/volumes`, { headers })).json()) as { id: number }[]
  const url = `${api}/volumes/${volumes[0].id}/bible`
  const fill = async (more: Record<string, unknown>) => {
    const view = (await (await request.get(url, { headers })).json()) as { bible: Record<string, unknown>; revision: string }
    const bible = { ...view.bible, characters: [], edges: [], glossary: [], pov: [], style_notes: '', ...more }
    expect((await request.put(url, { headers, data: { bible, revision: view.revision } })).ok()).toBeTruthy()
  }
  const lantern = (target: string) => ({ source: 'Sky Lantern', target, evidence: ['A quote of the book'] })
  await fill({
    characters: [{ id: 'mira', name: 'Mira', name_vi: 'Mi Ra' }, { id: 'kael', name: 'Kael' }],
    edges: [{ src: 'mira', dst: 'kael', self_term: 'em', other_term: 'anh' }],
    glossary: [lantern('Đèn trời')],
  })
  const button = (name: string) => page.getByRole('button', { name, exact: true })
  const tab = (name: string) => page.getByRole('tab', { name })
  await page.goto(`/#/v/${volumes[0].id}/bible`)
  await tab('Files').click()
  const saving = page.waitForEvent('download')
  await button('Save as a file').click()
  const path = await (await saving).path()
  expect(await readFile(path, 'utf-8')).not.toContain('quote of the book')

  // The other library: another word for the lantern, and only one of the two people.
  await fill({ characters: [{ id: 'k', name: 'Kael' }], glossary: [lantern('Thiên đăng')] })
  await page.reload()
  await tab('Files').click()
  const chooser = page.waitForEvent('filechooser')
  await button('Open a shared file…').click()
  await (await chooser).setFiles(path)
  const box = (name: RegExp) => page.getByRole('checkbox', { name })
  await expect(box(/^Mira → Kael/)).toBeChecked()
  await expect(box(/^Sky Lantern/)).not.toBeChecked()
  await box(/^Mira in the/).uncheck()
  await expect(box(/^Mira → Kael/)).toBeDisabled()
  await box(/^Mira in the/).check()
  await button('Take over 2 entries').click()
  await expect(page.getByText('2 entries were taken over.')).toBeVisible()
  await expect(button('Undo')).toBeInViewport()
  // Only what differs is left of the file. Undone and taken again, the rest is on disk.
  await expect(page.getByRole('checkbox')).toHaveCount(1)
  await button('Undo').click()
  await expect(page.getByRole('checkbox')).toHaveCount(3)
  await button('Take over 2 entries').click()
  await expect(page.getByRole('checkbox')).toHaveCount(1)
  await page.reload()
  await tab('Forms of address (1)').click()
  await expect(page.getByRole('region', { name: 'Mi Ra speaking to' }).getByRole('listitem')).toContainText('em / anh')
  await tab('Terms (1)').click()
  await expect(page.getByText('Thiên đăng', { exact: true })).toBeVisible()
})

test('the AI is asked to change the notebook, and only a tick saves it', async ({ page, request }) => {
  const api = 'http://127.0.0.1:8765/api/v1'
  const headers = { Authorization: `Bearer e2e-${'t'.repeat(28)}` }
  const volumes = (await (await request.get(`${api}/volumes`, { headers })).json()) as { id: number }[]
  const terms = async () => {
    const view = await (await request.get(`${api}/volumes/${volumes[0].id}/bible`, { headers })).json()
    return (view as { bible: { glossary: { source: string }[] } }).bible.glossary.map((g) => g.source)
  }
  expect(await terms()).not.toContain('Dry Run')
  await page.goto(`/#/v/${volumes[0].id}/bible`)
  await page.getByRole('tab', { name: 'Ask the AI' }).click()
  await page.getByLabel('Your request').fill('Add the dry run as a term.')
  await page.getByRole('button', { name: /^Get proposals/ }).click()
  // The stand-in's price is unknown, so it is asked twice.
  const ask = page.getByRole('dialog', { name: 'Confirm' })
  await expect(ask).toContainText('(price unknown)')
  await ask.getByRole('button', { name: 'Confirm' }).click()
  await expect(ask).toContainText('Send anyway?')
  await ask.getByRole('button', { name: 'Confirm' }).click()
  // The echo model's sample; asked for, it is shown and not saved.
  await expect(page.getByRole('checkbox', { name: /^Dry Run/ })).toBeChecked()
  expect(await terms()).not.toContain('Dry Run')
  await page.getByRole('button', { name: 'Save 1 entry' }).click()
  await expect(page.getByRole('button', { name: 'Undo', exact: true })).toBeInViewport()
  expect(await terms()).toContain('Dry Run')
  await page.getByRole('button', { name: 'Discard the proposals' }).click()
  await expect(page.getByRole('button', { name: 'Discard the proposals' })).toBeHidden()
  await page.getByRole('button', { name: 'Undo', exact: true }).click()
  await expect.poll(terms).not.toContain('Dry Run')
})

test('automatic mode translates a volume in one click and leaves a review report', async ({ page }, testInfo) => {
  await page.goto('/')
  await expect(page.getByRole('main').getByRole('link', { name: /Little Fixture Novel/ })).toBeVisible()
  // A fresh book of its own, independent of what the earlier tests did to the fixture volume.
  // The timestamp also keeps a retry from colliding with the volume the first attempt added.
  const suffix = ` ${Date.now()}-${testInfo.retry}`
  const title = `Automatic Fixture${suffix}`
  const fileInput = page.locator('input[type="file"][aria-label*="Book file"]')
  await fileInput.setInputFiles({
    name: `${title}.txt`,
    mimeType: 'text/plain',
    buffer: Buffer.from(
      `Chapter 1: Morning${suffix}\n\n"Good morning," said Hana by the sunlit window.\n\nThe kettle hummed softly.\n`,
      'utf-8',
    ),
  })
  const sheet = page.getByRole('dialog', { name: 'Add book' })
  await expect(sheet).toBeVisible()
  await sheet.getByRole('combobox', { name: 'Series', exact: true }).fill(`Automatic Series${suffix}`)
  await sheet.getByLabel('Volume number').fill('1')
  await sheet.getByRole('button', { name: 'Import 1 book' }).click()
  await expect(sheet).toBeHidden()
  await page.getByRole('main').getByRole('link', { name: new RegExp(title) }).click()
  await expect(page.getByRole('heading', { name: new RegExp(title) })).toBeVisible()

  // The switch starts on Automatic, which hides the notebook checkbox and More actions and shows
  // its own explanation; the trial and the comparison stay.
  const modes = page.getByRole('group', { name: 'Run mode' })
  await expect(modes.getByRole('button', { name: 'Automatic' })).toHaveAttribute('aria-pressed', 'true')
  await expect(page.getByText(/^One click, and the AI does everything up to the EPUB/)).toBeVisible()
  await expect(page.getByRole('checkbox', { name: /Review characters before translating/ })).toHaveCount(0)
  await expect(page.getByRole('button', { name: 'Try the first chapter' })).toBeVisible()
  await expect(page.getByText('More actions', { exact: true })).toHaveCount(0)

  const run = page.getByRole('button', { name: /^Translate automatically/ })
  await expect(run).toBeEnabled()
  await run.click()
  const ask = page.getByRole('dialog')
  await expect(ask).toContainText('Translate the whole volume automatically')
  await expect(ask).toContainText('AI review')
  // The echo review model has no known price: say so once, then one Confirm starts the run.
  await expect(ask).toContainText('No upfront price')
  await ask.getByRole('button', { name: 'Confirm' }).click()
  await expect(ask).toBeHidden()

  // Echo translates nothing real but still runs the review and redo pass: the done screen and
  // the review card both appear, and the report says how many lines the cycle retranslated.
  await expect(page.getByText(/Dry run finished \(not translated\)|^Translated$/).first()).toBeVisible({
    timeout: 60_000,
  })
  await expect(page.getByRole('link', { name: 'Open the whole translation to read and edit' })).toBeVisible()
  await expect(page.getByRole('heading', { name: 'Autonomous AI Review' })).toBeVisible()
  await expect(page.getByText(/The automatic cycle retranslated \d+ lines?/)).toBeVisible()

  // The Monitor screen lists the finished run and opens its persisted progress log.
  await page.getByRole('link', { name: /^Monitor(?: \(\d+\))?$/ }).click()
  await expect(page.getByRole('heading', { name: 'Monitor' })).toBeVisible()
  await page.getByRole('button', { name: new RegExp(title) }).click()
  const log = page.getByRole('list', { name: 'Progress log' }).last()
  await expect(log.getByRole('listitem').first()).toBeVisible()
})
