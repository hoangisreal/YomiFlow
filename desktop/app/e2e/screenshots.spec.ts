// UI screenshots per OS (opt-in: SHOTS=<dir> pnpm e2e screenshots). Not a test of behaviour: it
// walks every page in Vietnamese (the default UI language) at the Tauri window size so the
// maintainer can eyeball fonts and layout on each OS without owning a Windows or a Mac.
import { expect, test, type Page } from '@playwright/test'

const DIR = process.env.SHOTS ?? ''
test.skip(!DIR, 'set SHOTS=<dir> to capture screenshots')
test.use({ viewport: { width: 1200, height: 800 }, locale: 'vi-VN' })

/** Screenshot once loaders are gone and the page has finished fading up from opacity 0
 * (ADR-0013). A fixed wait can still catch the first frame under load, so this waits for
 * every finite animation to end; shimmer and the stepper's breathing loop forever. */
async function capture(page: Page, name: string) {
  // Every page has its title in <main>; right after a reload nothing is rendered yet, and "no
  // loader, no animation" would then hold trivially.
  await expect(page.locator('main h1').first()).toBeVisible()
  await expect(page.getByText('Đang tải…')).toHaveCount(0)
  await page.waitForFunction(() =>
    document
      .getAnimations()
      .every((a) => a.playState !== 'running' || a.effect?.getTiming().iterations === Infinity),
  )
  await page.screenshot({ path: `${DIR}/${name}.png`, fullPage: true })
}

test('capture every page', async ({ page }) => {
  const shot = (name: string) => capture(page, name)
  // The SSE job stream keeps a request open, so 'networkidle' never fires: wait for the loaders.
  const settled = async () => {
    await expect(page.getByText('Đang tải…')).toHaveCount(0)
    await page.waitForTimeout(500) // fonts and late query results
  }
  page.on('dialog', (d) => void d.dismiss())

  await page.goto('/')
  await expect(page.getByRole('link', { name: /Little Fixture Novel/ })).toBeVisible()
  await shot('1-thu-vien')

  await page.getByRole('link', { name: /Little Fixture Novel/ }).click()
  const translate = page.getByRole('button', { name: 'Dịch tập này', exact: true })
  const done = page.getByText('Chạy thử xong (chưa dịch)', { exact: true })
  await expect(translate.or(done)).toBeVisible()
  await settled()
  await shot('2-truoc-khi-dich')

  // Echo provider: free, so the one cost question is part of what gets captured.
  if (await translate.isVisible()) {
    await translate.click()
    await expect(page.getByRole('dialog')).toBeVisible()
    await shot('3-hoi-phi-mot-lan')
    await page.getByRole('dialog').getByRole('button', { name: 'Xác nhận' }).click()
  }
  await expect(done).toBeVisible({ timeout: 60_000 })
  await settled()
  await shot('4-xong')

  for (const [link, name] of [
    ['Xem sổ tay nhân vật', '5-so-tay'],
    ['Mở toàn bộ bản dịch để đọc và chỉnh', '6-ban-dich'],
  ] as const) {
    await page.getByRole('link', { name: link }).click()
    await settled()
    await shot(name)
    if (name === '6-ban-dich') {
      await page.locator('[id^="para-"] > p').first().click()
      await page.getByRole('button', { name: 'Cỡ chữ và phông' }).click()
      await shot('6b-ban-dich-sua-va-aa')
      await page.getByRole('button', { name: 'Song song', exact: true }).first().click()
      await settled()
      await shot('6c-song-song')
    }
    await page.goBack()
  }
  await page.goto(page.url().replace(/#\/v\/(\d+).*/, '#/v/$1/inbox'))
  await settled()
  await shot('7-hop-thu')
  await page.goto(page.url().replace(/#\/v\/(\d+).*/, '#/v/$1/tools'))
  await settled()
  await shot('7b-sua-hang-loat')

  await page.goto('/#/settings')
  await settled()
  await shot('8-cai-dat')
})

// "Mực đêm" (night ink): the main pages again with the dark theme, to eyeball contrast.
test('capture the main pages in the dark theme', async ({ page }) => {
  const shot = (name: string) => capture(page, name)
  await page.addInitScript(() => localStorage.setItem('yomiflow.theme', 'dark'))
  page.on('dialog', (d) => void d.dismiss())
  await page.goto('/')
  const book = page.getByRole('link', { name: /Little Fixture Novel/ })
  await expect(book).toBeVisible()
  await shot('9-toi-thu-vien')
  await book.click()
  await expect(page.getByRole('heading', { name: 'Little Fixture Novel' })).toBeVisible()
  await shot('9b-toi-tap')
  await page.goto(page.url().replace(/#\/v\/(\d+).*/, '#/v/$1/editor'))
  await expect(page.getByRole('heading', { level: 1 })).toBeVisible()
  await shot('9c-toi-ban-dich')
})
