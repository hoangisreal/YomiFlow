import { readdirSync, readFileSync } from 'node:fs'
import { expect, it } from 'vitest'
import i18n from '../i18n'

it('has a text for every key the app names: a missing one shows as the key itself', () => {
  const files = readdirSync('src', { recursive: true, encoding: 'utf8' }).filter((f) => /\.tsx?$/.test(f) && !/\.test\.|schema\.d/.test(f))
  const named = files.flatMap((f) =>
    [...readFileSync(`src/${f}`, 'utf8').matchAll(/\bt\(\s*'([\w-]+(?:\.[\w-]+)+)'/g)].map((m) => ({ f, key: m[1] })),
  )
  expect(named.length).toBeGreaterThan(500)
  for (const lng of ['vi', 'en']) {
    expect(named.filter(({ key }) => !i18n.exists(key, { lng, fallbackLng: [], count: 2 }))).toEqual([])
  }
})
