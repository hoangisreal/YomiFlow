// Taking a translated book back to untranslated: one chapter from its page, then the whole series
// from the shelf, with the reader's own line kept until they ask for it to go.
import { expect, test, type APIRequestContext } from '@playwright/test'

const API = 'http://127.0.0.1:8765/api/v1'
const headers = { Authorization: `Bearer e2e-${'t'.repeat(28)}` } // e2e_server.py; test-only
const HAND = 'Ấm nước khẽ reo.'
interface Line {
  segment: { id: number; chapter_id: number }
  translation: unknown
}
let ids: number[] = []

async function get<T>(request: APIRequestContext, path: string): Promise<T> {
  const res = await request.get(`${API}${path}`, { headers })
  expect(res.ok(), await res.text()).toBe(true)
  return (await res.json()) as T
}

/** Two volumes of one series, the first translated by the echo model with one line edited. */
test.beforeEach(async ({ page, request }) => {
  ids = []
  for (const volume of [1, 2]) {
    const chapter = (n: number) => `Chapter ${n}: Part ${n}\n\n"Line ${n} at ${Date.now()}," said Hana.\n\nThe kettle hummed ${n}.\n\n`
    const res = await request.post(`${API}/volumes/import`, {
      headers,
      multipart: {
        file: { name: 'b.txt', mimeType: 'text/plain', buffer: Buffer.from(chapter(1) + chapter(2)) },
        series: 'Lantern Reset',
        volume: String(volume),
        title: `Lantern Reset book ${volume}`,
      },
    })
    expect(res.ok(), await res.text()).toBe(true)
    ids.push(((await res.json()) as { volume_id: number }).volume_id)
  }
  const [vid] = ids
  const started = await request.post(`${API}/volumes/${vid}/jobs`, { headers, data: { kind: 'auto' } })
  expect(started.ok(), await started.text()).toBe(true)
  await expect
    .poll(async () => (await get<{ jobs: { status: string }[] }>(request, `/volumes/${vid}`)).jobs[0]?.status, { timeout: 30_000 })
    .toBe('done')
  const lines = await get<Line[]>(request, `/volumes/${vid}/segments`)
  const edit = await request.put(`${API}/segments/${lines[lines.length - 1].segment.id}`, { headers, data: { text: HAND } })
  expect(edit.ok(), await edit.text()).toBe(true)
  await page.addInitScript(() => localStorage.setItem('yomiflow.lang', 'en'))
})
test.afterEach(async ({ request }) => {
  for (const id of ids) await request.delete(`${API}/volumes/${id}`, { headers })
})

test('reset one chapter, then the series with its notebook and hand edits', async ({ page, request }) => {
  const [vid] = ids
  // Counted by text: what the echo model wrote is not "translated" on the page.
  const written = async () => {
    const lines = await get<Line[]>(request, `/volumes/${vid}/segments`)
    const chapters = [...new Set(lines.map((l) => l.segment.chapter_id))]
    return chapters.map((c) => lines.filter((l) => l.segment.chapter_id === c && l.translation).length)
  }
  expect(await written()).toEqual([3, 3])

  await page.goto(`/#/v/${vid}`)
  await page.getByRole('button', { name: 'Choose chapters to reset' }).click()
  await page.getByRole('checkbox', { name: /Part 1/ }).check()
  await page.getByRole('button', { name: 'Reset chapters (1)…' }).click()
  const dialog = page.getByRole('dialog', { name: 'Reset chapters to untranslated: 1' })
  await expect(dialog).toContainText(`Machine-translated lines removed: 3.`)
  await dialog.getByRole('button', { name: 'Reset', exact: true }).click()
  await expect(dialog).toBeHidden()
  await expect(page.getByRole('link', { name: /Part 1/ })).toBeVisible() // links again, not boxes
  expect(await written()).toEqual([0, 3])

  // The whole series, from its menu on the shelf.
  await page.goto('/#/')
  const shelf = page.getByRole('region', { name: 'Lantern Reset', exact: true })
  await shelf.getByRole('button', { name: /^Actions for the series/ }).click()
  await page.getByRole('menuitem', { name: 'Reset the series…' }).click()
  const all = page.getByRole('dialog', { name: 'Reset the series “Lantern Reset” to newly imported' })
  await expect(all).toContainText('volumes sharing it: 2')
  await all.getByRole('checkbox', { name: /edited by hand/ }).check()
  await all.getByRole('checkbox', { name: /Notebook/ }).check()
  await all.getByRole('button', { name: 'Reset', exact: true }).click()
  const sure = page.getByRole('dialog', { name: 'Confirm' })
  await expect(sure).toContainText('edited by hand too (1)')
  await sure.getByRole('button', { name: 'Confirm' }).click()
  const done = page.getByRole('dialog', { name: 'Reset done' })
  await expect(done).toContainText('before-reset-')
  await done.getByRole('button', { name: 'Close' }).click()
  await expect(done).toBeHidden()
  expect(await written()).toEqual([0, 0])
})
