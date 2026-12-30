import { describe, expect, it } from 'vitest'
import { newPasswordProblem, recommendedStore, storeNeeds } from './secretStore'

describe('secret store card', () => {
  it('suggests the keyring unless its probe failed', () => {
    expect(recommendedStore(true)).toBe('keyring')
    expect(recommendedStore(null)).toBe('keyring')
    expect(recommendedStore(false)).toBe('vault')
  })

  it('asks only when no key could be saved', () => {
    expect(storeNeeds({ open: false, locked: false, probe_ok: null })).toBeNull() // never tried
    expect(storeNeeds({ open: false, locked: true, probe_ok: true })).toBe('unlock')
    // The keyring failed, chosen before or not.
    expect(storeNeeds({ open: false, locked: false, probe_ok: false })).toBe('choose')
    // Another store is in use since the keyring failed.
    expect(storeNeeds({ open: true, locked: false, probe_ok: false })).toBeNull()
  })

  it('wants eight characters typed twice for a new master password', () => {
    expect(newPasswordProblem('1234567', '1234567')).toBe('short')
    expect(newPasswordProblem('12345678', '1234567x')).toBe('mismatch')
    expect(newPasswordProblem('12345678', '12345678')).toBe('')
  })
})
