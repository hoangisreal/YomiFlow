// How smooth the real Linux app is: opens it on a display nobody sees, scrolls, drags and reads with
// real input events, and prints frame times. Chromium (`e2e/library-perf.spec.ts`) says little about
// WebKitGTK. Nothing of the user's is touched: own display, own folders, an invented library.
// By hand, on a quiet machine; the numbers compare two builds on one machine, not two machines.
//
//   cargo build --locked --features tauri/custom-protocol     (in desktop/src-tauri; `pnpm build` first)
//   node desktop/scripts/perf_app.mjs [--scenario shelf,reader,startup] [--runs 5]
//     --app PATH      the binary (default: the debug build above)
//     --compare PATH  a second binary, run in turns with the first
//     --env K=V       for the app, for instance WEBKIT_SKIA_ENABLE_CPU_RENDERING=1
//     --library DIR   made by `perf_library_server.py --build DIR`, to not make it every time
//     --profile       one run each through sysprof: where the time of every step goes
//     --block         self-test: "scroll, again" is blocked for 200 ms, which has to show as its worst frame
//
// Needs gamescope, xdotool and WebKitWebDriver (part of webkit2gtk); --profile needs sysprof.
import { execFile, spawn } from 'node:child_process'
import { existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, statSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import path from 'node:path'
import { parseArgs, promisify } from 'node:util'
import { breakdown } from './perf_marks.mjs'

const ROOT = path.resolve(import.meta.dirname, '../..')
const SELF = import.meta.filename
const DEADLINE_S = 90 // one run; a stuck app must not hang the measurement
const DRIVER = 'http://127.0.0.1:4455'
const run = promisify(execFile)
const sleep = (ms) => new Promise((ok) => setTimeout(ok, ms))
const monotonic = () => Number(process.hrtime.bigint()) // the clock of sysprof's marks

// ---- one run, inside the invisible display ----

async function inside(job) {
  const seen = { session: null, ready: null }
  const driver = spawn('WebKitWebDriver', ['-p', new URL(DRIVER).port], { stdio: ['ignore', 'pipe', 'pipe'] })
  for (const stream of [driver.stdout, driver.stderr]) {
    stream.on('data', (text) => {
      if (String(text).includes('sidecar ready')) seen.ready ??= Date.now()
      if (process.env.PERF_VERBOSE) process.stderr.write(text)
    })
  }
  let session = null
  const call = async (method, where, body) => {
    const answer = await fetch(`${DRIVER}${where}`, {
      method,
      headers: { 'content-type': 'application/json' },
      body: body && JSON.stringify(body),
    })
    const { value } = await answer.json()
    if (value?.error) throw new Error(`${value.error}: ${value.message}`)
    return value
  }
  const page = (script, ...args) => call('POST', `${session}/execute/sync`, { script, args })
  const until = async (what, script, ...args) => {
    for (const end = Date.now() + 30_000; Date.now() < end; await sleep(25)) if (await page(script, ...args)) return
    throw new Error(`waited 30 s for ${what}`)
  }
  const input = (...args) => run('xdotool', args.map(String))
  const steps = []
  /** Frame times of the page while `work` runs. */
  const step = async (name, work) => {
    await page('perf.gaps.length = 0')
    const from = monotonic()
    await work()
    const to = monotonic()
    const gaps = await page('return perf.gaps.splice(0)')
    steps.push({ name, from, to, ...frames(gaps, (to - from) / 1e6) })
  }

  try {
    await waitForDriver()
    const start = Date.now()
    const { sessionId, capabilities } = await call('POST', '/session', {
      capabilities: { alwaysMatch: { 'webkitgtk:browserOptions': { binary: job.binary, args: [] } } },
    })
    session = `/session/${sessionId}`
    seen.app = capabilities['webkit:processID']
    seen.session = Date.now()
    await page(WATCH)
    const at = async (what) => {
      await until(what, 'return perf[arguments[0]] !== undefined', what)
      return (await page('return perf[arguments[0]]', what)) - start
    }
    const startup = { window: seen.session - start, shelf: await at('shelf'), covers: await at('covers') }
    if (seen.ready) startup.core = seen.ready - start
    await sleep(1_500) // the entrance of the page and the covers near the view
    const tools = { page, until, input, step, block: job.block, novel: job.novel }
    if (job.scenario !== 'startup') await SCENARIOS[job.scenario](tools)
    writeFileSync(job.result, JSON.stringify({ startup, steps }))
  } catch (err) {
    writeFileSync(job.result, JSON.stringify({ error: String(err) }))
  } finally {
    if (session) await call('DELETE', session).catch(() => undefined)
    if (seen.app) quit(seen.app)
    driver.kill()
  }
}

async function waitForDriver() {
  for (let tries = 0; ; tries += 1) {
    try {
      return await fetch(`${DRIVER}/status`)
    } catch (err) {
      if (tries === 40) throw err
      await sleep(50)
    }
  }
}

function quit(pid, signal = 'SIGTERM') {
  try {
    process.kill(pid, signal)
  } catch (err) {
    if (err.code !== 'ESRCH') throw err // gone already
  }
}

function frames(gaps, ms) {
  const sorted = gaps.toSorted((a, b) => a - b)
  return {
    fps: (gaps.length / ms) * 1000,
    p95: sorted[Math.floor(sorted.length * 0.95)] ?? ms,
    worst: sorted.at(-1) ?? ms,
    over50: gaps.filter((g) => g > 50).length,
  }
}

/** Runs in the page: the gap between any two frames, and when the shelf and its covers are there. */
const WATCH = `
  const perf = (window.perf = { gaps: [] })
  let last = performance.now()
  const shown = () => {
    const seen = [...document.querySelectorAll('[data-cover]')].filter((el) => {
      const r = el.getBoundingClientRect()
      return r.bottom > 0 && r.top < innerHeight
    })
    if (seen.length) perf.shelf ??= Date.now()
    if (seen.length && seen.every((el) => el.querySelector('img')?.naturalWidth)) perf.covers = Date.now()
  }
  const tick = (now) => {
    perf.gaps.push(now - last)
    last = now
    if (perf.covers === undefined) shown()
    requestAnimationFrame(tick)
  }
  requestAnimationFrame(tick)`

const WHEEL = { down: 5, up: 4 }
const TOP = 'return document.querySelector("main").scrollTop'

const SCENARIOS = {
  async shelf({ page, until, input, step, block }) {
    const wheel = (way) => input('click', '--repeat', 90, '--delay', 30, WHEEL[way])
    await input('mousemove', 600, 500)
    await sleep(300)
    await step('scroll, first', () => wheel('down'))
    if (!(await page(TOP))) throw new Error('the page did not scroll')
    await step('scroll back', () => wheel('up'))
    if (block) await page('setTimeout(() => { const t = performance.now(); while (performance.now() - t < 200); }, 1000)')
    await step('scroll, again', () => wheel('down'))
    // Wheel steps still on their way would move the page away under the drag.
    for (let still = 0; still < 3; still = (await page(TOP)) === 0 ? still + 1 : 0) {
      await page('document.querySelector("main").scrollTop = 0')
      await sleep(250)
    }
    const [x, y] = await page(
      'const r = document.querySelectorAll("[data-book]")[1].getBoundingClientRect(); return [r.x + 40, r.y + 60].map(Math.round)',
    )
    await input('mousemove', x, y)
    await sleep(500)
    await step('drag starts', async () => {
      await input('mousedown', 1, 'mousemove', x + 5, y + 3, 'sleep', 0.02, 'mousemove', x + 20, y + 8, 'sleep', 0.3)
    })
    await until('the dragged cover', 'return !!document.querySelector(".drag-ghost")')
    const path = Array.from({ length: 150 }, (_, i) => [
      ...['mousemove', Math.round(600 + 250 * Math.sin(i / 12)), Math.round(520 + 130 * Math.sin(i / 7))],
      ...['sleep', 0.016],
    ]).flat()
    await step('drag over shelves', () => input(...path))
    await step('drag at the edge', () => input('mousemove', 600, 792, 'sleep', 2))
    await input('key', 'Escape', 'mouseup', 1) // nothing is saved: the next run finds the same library
  },

  async reader({ page, until, input, step, novel }) {
    const open = async (chapter, line) => {
      await page('location.hash = arguments[0]', `#/v/${novel.novel}/editor?chapter=${chapter}`)
      await until('the chapter', `return document.querySelectorAll('${line}').length > 1000`)
      await page('perf.frame = undefined; requestAnimationFrame(() => requestAnimationFrame(() => (perf.frame = 1)))')
      await until('its first frame', 'return perf.frame')
    }
    const wheel = () => input('click', '--repeat', 60, '--delay', 30, WHEEL.down)
    const [first, second] = novel.chapters
    await input('mousemove', 750, 500)
    await step('open a chapter', () => open(first, '[id^=para-]'))
    await step('scroll, reading', wheel)
    await step('next chapter', () => open(second, '[id^=para-]'))
    await step('side by side', async () => {
      await page('document.querySelectorAll("[role=group] > button[aria-pressed]")[1].click()')
      await until('the rows', 'return document.querySelectorAll("[id^=seg-]").length > 1000 && !!document.querySelector("li textarea")')
    })
    await sleep(500)
    await step('scroll, side by side', wheel)
    await page(`[...document.querySelectorAll('li textarea')].find((el) => el.getBoundingClientRect().top > 200).focus()`)
    await step('type', () => input('type', '--delay', 60, 'a line somebody types'))
    if (!(await page('return document.activeElement.value.includes("somebody")'))) throw new Error('nothing was typed')
  },
}

// ---- the runs, outside ----

/** The app as a child of sysprof, which has to outlive the script the driver kills at the end. */
const wrapper = (app, capture) => `#!/bin/sh
setsid sysprof-cli -f --no-perf --no-battery --no-disk --no-network --no-memory --no-cpu --use-trace-fd \\
  '${capture}' -- '${app}' "$@" >/dev/null &
echo $! > '${capture}.pid'
wait
`

async function measure({ app, scenario, library, novel, env, profile, block }, dir) {
  const result = path.join(dir, 'result.json')
  const capture = path.join(dir, 'run.syscap')
  for (const old of [result, `${capture}.pid`]) rmSync(old, { force: true })
  let binary = app
  if (profile) {
    binary = path.join(dir, 'profiled')
    writeFileSync(binary, wrapper(app, capture), { mode: 0o755 })
  }
  const job = path.join(dir, 'job.json')
  writeFileSync(job, JSON.stringify({ binary, scenario, novel, block, result }))
  const size = ['-W', '1200', '-H', '800', '-w', '1200', '-h', '800']
  const display = ['--backend', 'headless', '--expose-wayland', '-r', '60', ...size]
  const child = spawn('gamescope', [...display, '--', process.execPath, SELF, '--inside', job], {
    stdio: ['ignore', 'ignore', process.env.PERF_VERBOSE ? 'inherit' : 'ignore'],
    detached: true, // its own group, so that all of it can be stopped
    env: {
      ...process.env,
      TAURI_WEBVIEW_AUTOMATION: 'true',
      YOMIFLOW_SIDECAR_PYTHON: path.join(ROOT, '.venv/bin/python'),
      YOMIFLOW_DATA_DIR: library,
      XDG_CONFIG_HOME: path.join(dir, 'config'),
      XDG_CACHE_HOME: path.join(dir, 'cache'),
      XDG_DATA_HOME: path.join(dir, 'data'),
      GDK_BACKEND: 'wayland', // through Xwayland the same build scrolls at a third of the frames
      ...env,
    },
  })
  const late = setTimeout(() => process.kill(-child.pid, 'SIGKILL'), DEADLINE_S * 1000)
  await new Promise((ok, no) => child.on('close', ok).on('error', no))
  clearTimeout(late)
  // Stopped at the deadline: sysprof and the app are a group of their own (see `wrapper`) and
  // would stay.
  if (!existsSync(result) && existsSync(`${capture}.pid`)) {
    const pid = Number(readFileSync(`${capture}.pid`, 'utf8'))
    quit(-pid)
    await gone(pid)
    quit(-pid, 'SIGKILL')
  }
  if (!existsSync(result)) throw new Error('the run ended without a result; PERF_VERBOSE=1 shows its output')
  const found = JSON.parse(readFileSync(result, 'utf8'))
  if (found.error) throw new Error(found.error)
  if (profile) found.capture = await finished(capture)
  return found
}

async function gone(pid) {
  for (let tries = 0; existsSync(`/proc/${pid}`) && tries < 100; tries += 1) await sleep(200)
}

/** sysprof writes the capture after the app is gone. */
async function finished(capture) {
  await gone(Number(readFileSync(`${capture}.pid`, 'utf8')))
  if (!existsSync(capture) || statSync(capture).size < 1000) throw new Error('sysprof left no capture')
  return capture
}

const median = (all) => all.toSorted((a, b) => a - b)[Math.floor(all.length / 2)]
const spread = (all, digits = 0) =>
  `${median(all).toFixed(digits)} (${Math.min(...all).toFixed(digits)}–${Math.max(...all).toFixed(digits)})`

function report(name, runs) {
  const rows = {}
  if (runs[0].steps.length) {
    for (const { name: step } of runs[0].steps) {
      const of = (key) => runs.map((r) => r.steps.find((s) => s.name === step)[key])
      rows[step] = { fps: spread(of('fps')), 'p95 ms': spread(of('p95')), 'worst ms': spread(of('worst')), '> 50 ms': spread(of('over50')) }
    }
  } else {
    for (const key of Object.keys(runs[0].startup)) rows[key] = { 'ms from the start': spread(runs.map((r) => r.startup[key])) }
  }
  console.log(`\n${name}: median (lowest–highest) of ${runs.length}`)
  console.table(rows)
}

async function main() {
  const { values: opt } = parseArgs({
    options: {
      inside: { type: 'string' },
      scenario: { type: 'string', default: 'shelf,reader,startup' },
      runs: { type: 'string', default: '5' },
      app: { type: 'string', default: path.join(ROOT, 'desktop/src-tauri/target/debug/yomiflow-desktop') },
      compare: { type: 'string' },
      env: { type: 'string', multiple: true, default: [] },
      library: { type: 'string' },
      profile: { type: 'boolean', default: false },
      block: { type: 'boolean', default: false },
    },
  })
  if (opt.inside) return inside(JSON.parse(readFileSync(opt.inside, 'utf8')))

  const dir = mkdtempSync(path.join(tmpdir(), 'yomiflow-perf-'))
  try {
    const library = opt.library ? path.resolve(opt.library) : path.join(dir, 'library')
    const ids = path.join(library, 'novel.json')
    if (!existsSync(ids)) {
      mkdirSync(library, { recursive: true })
      const script = path.join(ROOT, 'desktop/scripts/perf_library_server.py')
      const { stdout } = await run('uv', ['run', '--project', ROOT, 'python', script, '--build', library])
      writeFileSync(ids, stdout)
    }
    const apps = [opt.app, opt.compare].filter(Boolean).map((app) => path.resolve(app))
    const env = Object.fromEntries(opt.env.map((pair) => [pair.slice(0, pair.indexOf('=')), pair.slice(pair.indexOf('=') + 1)]))
    const common = { library, novel: JSON.parse(readFileSync(ids, 'utf8')), env, profile: opt.profile, block: opt.block }
    for (const scenario of opt.scenario.split(',')) {
      if (scenario !== 'startup' && !SCENARIOS[scenario]) throw new Error(`no scenario ${scenario}`)
      const runs = apps.map(() => [])
      for (let n = 0; n < (opt.profile ? 1 : Number(opt.runs)); n += 1) {
        // In turns: whatever else the machine does meanwhile hits both.
        for (const [i, app] of apps.entries()) {
          const found = await measure({ ...common, app, scenario }, dir)
          runs[i].push(found)
          if (found.capture) console.log(`\n${scenario}, ${app}\n${breakdown(readFileSync(found.capture), found.steps)}`)
        }
      }
      if (!opt.profile) apps.forEach((app, i) => report(`${scenario}, ${app}`, runs[i]))
    }
  } finally {
    rmSync(dir, { recursive: true, force: true })
  }
}

await main()
