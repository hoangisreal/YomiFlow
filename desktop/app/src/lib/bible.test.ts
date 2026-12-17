import { describe, expect, it } from 'vitest'
import { withNameVi, withTarget } from './bible'

const bible = {
  series: 'Kho Sao',
  characters: [
    { id: 'aki', name: 'Aki', name_vi: '', status: 'proposed' as const },
    { id: 'bo', name: 'Bo', name_vi: 'Bô', status: 'confirmed' as const },
  ],
  glossary: [
    { source: 'Star Vault', target: 'Kho Sao', status: 'proposed' as const },
    { source: 'Guild', target: 'Hội', status: 'proposed' as const },
  ],
}

describe('editing the notebook by hand', () => {
  it('sets one character’s Vietnamese name and confirms it', () => {
    const next = withNameVi(bible, 'aki', '  Thu  ')
    expect(next.characters?.[0]).toMatchObject({ name_vi: 'Thu', status: 'confirmed' })
    expect(next.characters?.[1]).toBe(bible.characters[1])
    expect(bible.characters[0].name_vi).toBe('') // the cached copy is left alone
  })

  it('sets one term’s target and confirms it', () => {
    const next = withTarget(bible, 'Guild', 'Bang hội')
    expect(next.glossary?.[1]).toMatchObject({ target: 'Bang hội', status: 'confirmed' })
    expect(next.glossary?.[0]).toBe(bible.glossary[0])
  })

  it('refuses an empty term target', () => {
    expect(() => withTarget(bible, 'Guild', '  ')).toThrow()
  })
})
