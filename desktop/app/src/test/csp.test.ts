import { readFileSync } from 'node:fs'
import { expect, it } from 'vitest'
import config from '../../vite.config'

it('builds no picture into the CSS: the shell shows none from a data: URL', () => {
  const shell = readFileSync('../src-tauri/tauri.conf.json', 'utf8')
  expect(shell).toMatch(/img-src 'self' blob:;/)
  expect(readFileSync('src/index.css', 'utf8')).not.toContain('url("data:')
  expect(config.build?.assetsInlineLimit).toBe(0)
})
