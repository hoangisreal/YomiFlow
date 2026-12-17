// README images (opt-in): README_SHOTS=<dir> pnpm e2e readme-shots
// Needs the demo library, so start the run with README_SHOTS set: playwright.config.ts then
// launches desktop/scripts/readme_demo_server.py instead of the e2e sidecar. Writes the banner
// (light and dark) and the screenshots that README.md and README.en.md show; copy them to
// docs/images/ and shrink them (see docs/images/README.md).
import { expect, test, type Page } from '@playwright/test'

const DIR = process.env.README_SHOTS ?? ''
const BOOK = "The Lantern Keeper's Apprentice 1"
test.skip(!DIR, 'set README_SHOTS=<dir> to capture the README images')
test.use({ viewport: { width: 1280, height: 800 }, locale: 'vi-VN', deviceScaleFactor: 1 })

/** Same wait as screenshots.spec.ts: title shown, loaders gone, finite animations done. */
async function settle(page: Page) {
  await expect(page.locator('main h1').first()).toBeVisible()
  await expect(page.getByText('Đang tải…')).toHaveCount(0)
  await page.waitForTimeout(500) // fonts and late query results
  await page.waitForFunction(() =>
    document
      .getAnimations()
      .every((a) => a.playState !== 'running' || a.effect?.getTiming().iterations === Infinity),
  )
}

async function shot(page: Page, name: string) {
  await settle(page)
  await page.screenshot({ path: `${DIR}/${name}.png` })
}

async function pages(page: Page, suffix: string) {
  page.on('dialog', (d) => void d.dismiss())
  await page.goto('/')
  const book = page.getByRole('link', { name: new RegExp(BOOK) })
  await expect(book).toBeVisible()
  await shot(page, `screen-library${suffix}`)
  await book.click()
  await expect(page.getByRole('heading', { name: BOOK })).toBeVisible()
  await shot(page, `screen-volume${suffix}`)
  if (suffix) return
  await page.getByRole('link', { name: 'Xem sổ tay nhân vật' }).click()
  await shot(page, 'screen-notebook')
  await page.goBack()
  await page.getByRole('link', { name: 'Mở toàn bộ bản dịch để đọc và chỉnh' }).click()
  await settle(page)
  await page.getByRole('button', { name: 'Song song', exact: true }).first().click()
  await shot(page, 'screen-parallel')
  await page.goto(page.url().replace(/#\/v\/(\d+).*/, '#/v/$1/inbox'))
  await shot(page, 'screen-inbox')
  await page.goto('/#/settings')
  await shot(page, 'screen-settings')
}

test('README screenshots, light', async ({ page }) => {
  await page.addInitScript(() => localStorage.setItem('yomiflow.theme', 'light'))
  await pages(page, '')
})

test('README screenshots, dark', async ({ page }) => {
  await page.addInitScript(() => localStorage.setItem('yomiflow.theme', 'dark'))
  await pages(page, '-dark')
})

// The banner at the top of the README, drawn with the app's own fonts and colours.
const THEMES = {
  light: { paper: '#f5f0e6', raised: '#fffdf8', line: '#e2d8c6', ink: '#22201c', muted: '#5b544a', moss: '#2e5e4e', soft: '#dbe7e1' },
  dark: { paper: '#16140f', raised: '#1f1c16', line: '#3a3429', ink: '#efe8da', muted: '#b5ac9c', moss: '#7fb8a4', soft: '#223a32' },
}

function banner(c: (typeof THEMES)['light']): string {
  const font = (family: string, file: string, range: string) =>
    `@font-face{font-family:'${family}';font-weight:200 900;src:url('/src/assets/fonts/${file}') format('woff2');unicode-range:${range}}`
  const vi = 'U+0102-0103,U+0110-0111,U+0128-0129,U+0168-0169,U+01A0-01A1,U+01AF-01B0,U+0300-0301,U+0303-0304,U+0308-0309,U+0323,U+0329,U+1EA0-1EF9,U+20AB'
  const latin = 'U+0000-00FF,U+0131,U+0152-0153,U+02BB-02BC,U+02C6,U+02DA,U+02DC,U+2000-206F,U+2074,U+20AC,U+2122,U+2191,U+2193,U+2212,U+2215,U+FEFF,U+FFFD'
  const faces = [
    font('Literata', 'literata-vietnamese-wght-normal.woff2', vi),
    font('Literata', 'literata-latin-wght-normal.woff2', latin),
    ...[400, 500, 600].flatMap((w) => [
      `@font-face{font-family:'Be Vietnam Pro';font-weight:${w};src:url('/src/assets/fonts/be-vietnam-pro-vietnamese-${w}-normal.woff2') format('woff2');unicode-range:${vi}}`,
      `@font-face{font-family:'Be Vietnam Pro';font-weight:${w};src:url('/src/assets/fonts/be-vietnam-pro-latin-${w}-normal.woff2') format('woff2');unicode-range:${latin}}`,
    ]),
  ].join('\n')
  return `<!doctype html><html><head><meta charset="utf-8"><style>
${faces}
*{box-sizing:border-box;margin:0}
body{width:1200px;height:400px;background:${c.paper};color:${c.ink};font-family:'Be Vietnam Pro',sans-serif;display:flex;align-items:center;padding:0 64px;gap:48px;overflow:hidden}
.left{flex:1}
.mark{display:flex;align-items:center;gap:14px;margin-bottom:18px}
.dot{width:14px;height:44px;border-radius:3px;background:${c.moss}}
h1{font-family:'Literata',serif;font-weight:600;font-size:76px;letter-spacing:-1px;line-height:1}
.tag{font-size:25px;color:${c.muted};line-height:1.45;margin-bottom:26px}
.tag b{color:${c.ink};font-weight:600}
.chips{display:flex;gap:10px;flex-wrap:wrap}
.chip{font-size:16px;font-weight:500;padding:7px 14px;border-radius:999px;border:1px solid ${c.line};background:${c.raised}}
.right{position:relative;width:460px;height:300px}
.page{position:absolute;width:380px;padding:22px 24px;border-radius:10px;background:${c.raised};border:1px solid ${c.line};box-shadow:0 10px 30px rgba(0,0,0,.12);font-family:'Literata',serif;font-size:19px;line-height:1.55}
.en{top:0;left:0;color:${c.muted}}
.vi{top:118px;left:80px}
.lab{font-family:'Be Vietnam Pro',sans-serif;font-size:12px;font-weight:600;letter-spacing:1.5px;color:${c.muted};margin-bottom:6px}
.vi .lab{color:${c.moss}}
em{font-style:normal;background:${c.soft};color:${c.moss};border-radius:4px;padding:0 3px;font-weight:600}
.pair{position:absolute;right:0;bottom:-6px;font-size:14px;font-weight:600;color:${c.moss}}
</style></head><body>
<div class="left">
  <div class="mark"><div class="dot"></div><h1>YomiFlow</h1></div>
  <p class="tag">Light novel tiếng Anh → <b>EPUB tiếng Việt</b>,<br>xưng hô nhất quán từ tập đầu đến tập cuối.</p>
  <div class="chips"><span class="chip">Giữ nguyên vỏ sách</span><span class="chip">Sổ tay nhân vật</span><span class="chip">Chạy trên máy bạn</span></div>
</div>
<div class="right">
  <div class="page en"><div class="lab">ENGLISH</div>“Haruto, you are staring at it as if it owes you money,” Sena said.</div>
  <div class="page vi"><div class="lab">TIẾNG VIỆT</div>“Haruto, <em>cậu</em> nhìn nó như thể nó nợ <em>cậu</em> tiền vậy,” Sena nói.</div>
  <div class="pair">Sena → Haruto: tớ / cậu</div>
</div>
</body></html>`
}

test.describe('README banner', () => {
  test.use({ viewport: { width: 1200, height: 400 }, deviceScaleFactor: 2 })
  test('light and dark', async ({ page }) => {
    await page.goto('/') // same origin, so the font URLs resolve on the dev server
    for (const [name, colours] of Object.entries(THEMES)) {
      await page.setContent(banner(colours))
      await page.evaluate(() => document.fonts.ready)
      await page.screenshot({ path: `${DIR}/banner-${name}.png` })
    }
  })
})
