import { describe, expect, it } from 'vitest'
import type { UpdateInfo } from './desktop'
import { RELEASES_URL, updateView } from './update'

const base: UpdateInfo = {
  enabled: true,
  portable: false,
  manual: false,
  current: '0.1.0',
  version: '0.2.0',
  notes: null,
  date: null,
}

describe('updateView', () => {
  it('links to the releases page when self-update is off', () => {
    expect(updateView({ ...base, enabled: false, version: null })).toEqual({ note: 'off', link: true, install: false })
  })

  it('says nothing more and offers nothing when up to date', () => {
    expect(updateView({ ...base, version: null })).toEqual({ note: 'none', link: false, install: false })
  })

  it('offers to install only where the copy can replace itself', () => {
    expect(updateView(base)).toEqual({ note: null, link: false, install: true })
  })

  it('sends the portable zip and a .deb install to the releases page instead', () => {
    expect(updateView({ ...base, portable: true, manual: true })).toEqual({ note: 'portable', link: true, install: false })
    expect(updateView({ ...base, manual: true })).toEqual({ note: 'manual', link: true, install: false })
  })

  it('points at the public releases page', () => {
    expect(RELEASES_URL).toBe('https://github.com/hoangisreal/YomiFlow/releases')
  })
})
