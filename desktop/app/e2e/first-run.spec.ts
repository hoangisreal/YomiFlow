// The first run: nothing on the shelf and no AI connected. The sample opens without either, its
// original text can be read, and nothing is translated.
import { expect, test } from '@playwright/test'

const API = 'http://127.0.0.1:8765/api/v1'
const headers = { Authorization: `Bearer e2e-${'t'.repeat(28)}` } // e2e_server.py; test-only
const NO_KEY = { stage: 'translate', model: 'deepseek:x', connection: 'deepseek', label: 'DeepSeek', status: 'missing_key' }

for (const [lang, sample, ways] of [
  ['en', 'Look at a sample', 'When you want to translate'],
  ['vi', 'Xem sách mẫu', 'Khi bạn muốn dịch'],
] as const) {
  test(`the sample opens from an empty shelf (${lang})`, async ({ page }) => {
    await page.addInitScript((l) => localStorage.setItem('yomiflow.lang', l), lang)
    // The library of this run has a book and a (dry-run) model: the first look has neither.
    let empty = true
    await page.route(`${API}/volumes`, (r) => (empty ? r.fulfill({ json: [] }) : r.continue()))
    await page.route(`${API}/readiness`, (r) => r.fulfill({ json: [NO_KEY] }))
    const jobs = async () =>
      ((await (await page.request.get(`${API}/jobs`, { headers })).json()) as { jobs: unknown[] }).jobs.length
    const before = await jobs()

    await page.goto('/')
    await expect(page.getByRole('heading', { name: ways })).toBeVisible()
    // The keyboard alone gets there.
    await page.getByRole('button', { name: sample }).focus()
    empty = false
    await page.keyboard.press('Enter')
    await expect(page).toHaveURL(/\/v\/\d+$/)
    const vid = Number(page.url().split('/').pop())
    try {
      await page.getByRole('link', { name: /Chapter 1: The Lamp Shop/ }).click()
      await expect(page.getByText('The bell over the door did not ring. It coughed.')).toBeVisible()
      const volume = await (await page.request.get(`${API}/volumes/${vid}`, { headers })).json()
      expect(volume.translated).toBe(0)
      expect(await jobs()).toBe(before)
      // However often it is asked for, there is one sample.
      const again = await page.request.post(`${API}/imports/sample`, { headers })
      expect((await again.json()).volume_id).toBe(vid)
    } finally {
      await page.request.delete(`${API}/volumes/${vid}`, { headers })
    }
  })
}
