import { describe, expect, it } from 'vitest'
import { newPasswordProblem, recommendedStore } from './secretStore'

describe('secret store card', () => {
  it('suggests the keyring unless its probe failed', () => {
    expect(recommendedStore(true)).toBe('keyring')
    expect(recommendedStore(null)).toBe('keyring')
    expect(recommendedStore(false)).toBe('vault')
  })

  it('wants eight characters typed twice for a new master password', () => {
    expect(newPasswordProblem('1234567', '1234567')).toBe('short')
    expect(newPasswordProblem('12345678', '1234567x')).toBe('mismatch')
    expect(newPasswordProblem('12345678', '12345678')).toBe('')
  })
})
