// E2E: the real UI against a real sidecar with the echo provider (no paid call).
// Locally a system Chromium works: PW_CHROMIUM=/usr/bin/chromium pnpm e2e
import { defineConfig } from '@playwright/test'

const API = 'http://127.0.0.1:8765'
const TOKEN = 'e2e-' + 't'.repeat(28) // desktop/scripts/e2e_server.py; test-only

// README_SHOTS (e2e/readme-shots.spec.ts) needs the demo library, PERF (e2e/library-perf.spec.ts) a
// large one, and every other spec the fixture.
const SERVER = process.env.README_SHOTS ? 'readme_demo_server' : process.env.PERF ? 'perf_library_server' : 'e2e_server'

export default defineConfig({
  testDir: 'e2e',
  timeout: 60_000,
  // All specs share one live e2e_server.py SQLite DB and config.toml.
  workers: 1,
  retries: process.env.CI ? 1 : 0,
  use: {
    baseURL: 'http://localhost:5173',
    locale: 'en-US',
    launchOptions: process.env.PW_CHROMIUM ? { executablePath: process.env.PW_CHROMIUM } : {},
    trace: 'retain-on-failure',
  },
  webServer: [
    {
      command: `uv run --project ../.. python ../scripts/${SERVER}.py --port 8765`,
      url: `${API}/api/v1/health`,
      reuseExistingServer: false,
      timeout: 120_000,
    },
    {
      command: 'pnpm exec vite --port 5173 --strictPort',
      url: 'http://localhost:5173',
      reuseExistingServer: false,
      env: { VITE_API_BASE: API, VITE_API_TOKEN: TOKEN },
    },
  ],
})
