// Main flow (redesign A): shelf → volume → one button + one cost question (echo) → done screen
// → hand edit locks → export → download.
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
  const translate = page.getByRole('button', { name: 'Translate this volume', exact: true })
  // The sidecar translates with echo: the done screen says it was only a dry run.
  const done = page.getByText('Dry run finished (not translated)', { exact: true })
  await expect(translate.or(done)).toBeVisible()
  if (await translate.isVisible()) {
    // Nothing translated yet: the inbox says there is nothing to check, never "no issues left"
    // (trial report 2026-12-18).
    const fresh = page.url()
    await page.goto(`${fresh}/inbox`)
    await expect(page.getByText('Nothing to check yet: no line of this volume is translated.')).toBeVisible()
    await page.getByRole('link', { name: 'Go to the volume' }).click()
    await expect(page).toHaveURL(fresh)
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
  await expect(page.getByRole('link', { name: 'Open in editor' }).first()).toBeVisible()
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
  // Closed paragraphs are painted lazily (content-visibility), which clips whatever overflows
  // their box: the tint must sit inside it, or it loses its left edge and looks shifted.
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
  await page.getByRole('button', { name: 'Export EPUB' }).first().click()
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

test('ChatGPT signs in from its connection row and can be signed out', async ({ page }) => {
  // The sign-in itself runs in the sidecar against OpenAI: answered here, nothing leaves.
  let signedIn = false
  let state = { state: 'idle', url: '', detail: '', code: '', params: {} }
  await page.route('**/api/v1/connections', async (route) => {
    const res = await route.fetch()
    const list = (await res.json()) as { id: string; status: string }[]
    for (const c of list) if (c.id === 'chatgpt') c.status = signedIn ? 'ready' : 'signed_out'
    await route.fulfill({ response: res, json: list })
  })
  await page.route('**/api/v1/secrets', async (route) => {
    const res = await route.fetch()
    await route.fulfill({ response: res, json: { ...(await res.json()), choice: 'session', locked: false } })
  })
  await page.route('**/api/v1/chatgpt/sign-in', async (route) => {
    const method = route.request().method()
    if (method === 'POST') state = { ...state, state: 'waiting', url: 'https://auth.example/authorize?x=1' }
    if (method === 'GET' && state.state === 'waiting') {
      signedIn = true // the browser came back on the second poll
      await route.fulfill({ json: state })
      state = { ...state, state: 'done' }
      return
    }
    if (method === 'DELETE') {
      signedIn = false
      state = { state: 'idle', url: '', detail: '', code: '', params: {} }
    }
    await route.fulfill({ json: state })
  })
  await page.goto('/#/settings')
  // The group starts open where an agent CLI is installed, closed elsewhere.
  const plans = page.getByRole('button', { name: /^Subscription plans/ })
  await expect(plans).toBeVisible()
  if ((await plans.getAttribute('aria-expanded')) !== 'true') await plans.click()
  await page.getByRole('button', { name: 'Details ChatGPT Plus/Pro (Sign in with ChatGPT)' }).click()
  const signIn = page.getByRole('button', { name: 'Sign in with ChatGPT', exact: true })
  await expect(page.getByText('Experimental', { exact: true })).toBeVisible()
  await signIn.click()
  await expect(page.getByRole('button', { name: 'Sign out' })).toBeVisible()
  await expect(page.getByRole('button', { name: 'Sign in again' })).toBeVisible()
  await page.getByRole('button', { name: 'Sign out' }).click()
  await page.getByRole('dialog').getByRole('button', { name: 'Confirm' }).click()
  await expect(signIn).toBeVisible()
})

test('settings never shows a saved key again', async ({ page }) => {
  // A saved key is tried on the provider at once: answered here, nothing leaves.
  await page.route('**/api/v1/connections/deepseek/models', (route) =>
    route.fulfill({ json: { models: [], problem: 'HTTP 401: fake key refused' } }),
  )
  await page.goto('/#/settings')
  const session = page.getByRole('radio', { name: /^Keep for this session only/ })
  const open = page.getByRole('button', { name: /^(Add key|Change key) DeepSeek API$/ })
  await expect(session.or(open).first()).toBeVisible() // a retry finds the store already chosen
  await open.click()
  const key = page.getByLabel('API key DeepSeek API')
  if (await session.isVisible()) {
    // No store chosen yet: the field says where to start instead of failing on "Save key".
    await expect(key).toBeDisabled()
    await expect(page.getByText(/^Choose where keys are kept/)).toBeVisible()
    await session.check()
    await page.getByRole('button', { name: 'Use this store' }).click()
  }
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
  await page.keyboard.press('Control+K')
  await page.keyboard.press('Escape')
  await expect(search).toBeHidden()
})

test('the notebook edits a Vietnamese name and a term in place', async ({ page, request }) => {
  // Before: names and terms could only change through bible-import of a JSON file.
  const api = 'http://127.0.0.1:8765/api/v1'
  const headers = { Authorization: `Bearer e2e-${'t'.repeat(28)}` }
  const volumes = (await (await request.get(`${api}/volumes`, { headers })).json()) as { id: number }[]
  const vid = volumes[0].id
  const view = (await (await request.get(`${api}/volumes/${vid}/bible`, { headers })).json()) as {
    bible: Record<string, unknown>
    revision: string
  }
  const bible = {
    ...view.bible,
    characters: [{ id: 'mira', name: 'Mira', name_vi: '', gender: 'female' }],
    glossary: [{ source: 'Sky Lantern', target: 'Đèn trời' }],
  }
  const put = await request.put(`${api}/volumes/${vid}/bible`, { headers, data: { bible, revision: view.revision } })
  expect(put.ok()).toBeTruthy()

  await page.goto(`/#/v/${vid}/bible`)
  await expect(page.getByText('no Vietnamese name yet')).toBeVisible()
  await page.getByRole('button', { name: 'Edit the Vietnamese name of Mira' }).click()
  await page.getByRole('textbox', { name: 'Edit the Vietnamese name of Mira' }).fill('Mi Ra')
  await page.getByRole('button', { name: 'Save', exact: true }).click()
  await expect(page.getByText('Mi Ra', { exact: true })).toBeVisible()
  // A new Vietnamese name changes how translated scenes read: the retranslate banner says so.
  await expect(page.getByText('Changed. Re-translate scenes of 1 character?')).toBeVisible()

  await page.getByRole('button', { name: 'Edit the translation of “Sky Lantern”' }).click()
  const field = page.getByRole('textbox', { name: 'Edit the translation of “Sky Lantern”' })
  await field.fill('Thiên đăng')
  await field.press('Enter')
  await expect(page.getByText('Thiên đăng', { exact: true })).toBeVisible()
  await expect(page.getByText('confirmed').first()).toBeVisible()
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
  await sheet.getByLabel('Series (empty: from the book title)').fill(`Automatic Series${suffix}`)
  await sheet.getByLabel('Volume number (optional)').fill('1')
  await sheet.getByRole('button', { name: 'Add book', exact: true }).click()
  await expect(sheet).toBeHidden()
  await page.getByRole('main').getByRole('link', { name: new RegExp(title) }).click()
  await expect(page.getByRole('heading', { name: new RegExp(title) })).toBeVisible()

  // The switch starts on Pipeline; Automatic hides the trial, the notebook checkbox, the compare
  // link and More actions, and shows its own explanation.
  const modes = page.getByRole('group', { name: 'Run mode' })
  await expect(modes.getByRole('button', { name: 'Pipeline' })).toHaveAttribute('aria-pressed', 'true')
  await modes.getByRole('button', { name: 'Automatic' }).click()
  await expect(modes.getByRole('button', { name: 'Automatic' })).toHaveAttribute('aria-pressed', 'true')
  await expect(page.getByText(/Approves the notebook itself, runs AI review with a bounded redo pass/)).toBeVisible()
  await expect(page.getByRole('checkbox', { name: /Review characters before translating/ })).toHaveCount(0)
  await expect(page.getByRole('button', { name: 'Try the first chapter' })).toHaveCount(0)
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
