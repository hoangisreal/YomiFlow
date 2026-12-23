import { afterEach, describe, expect, it, vi } from 'vitest'
import { foldedOn, isFoldShortcut, isSearchShortcut, setAutoFold, setFolded } from './sidebar'

describe('sidebar fold', () => {
  const reading = '/v/3/editor'

  afterEach(() => {
    vi.unstubAllGlobals()
  })

  it('folds on the translation page while "fold while reading" is on', () => {
    expect(foldedOn(reading, { folded: false, auto: true, peek: false })).toBe(true)
    expect(foldedOn('/v/3', { folded: false, auto: true, peek: false })).toBe(false)
    expect(foldedOn(reading, { folded: false, auto: false, peek: false })).toBe(false)
  })

  it('stays open there once unfolded by hand, and the saved fold wins elsewhere', () => {
    expect(foldedOn(reading, { folded: false, auto: true, peek: true })).toBe(false)
    expect(foldedOn('/settings', { folded: true, auto: true, peek: false })).toBe(true)
  })

  it('persists fold and auto-fold preferences in localStorage', () => {
    setFolded(true)
    expect(localStorage.getItem('yomiflow.sidebar')).toBe('folded')
    setFolded(false)
    expect(localStorage.getItem('yomiflow.sidebar')).toBe('open')
    setAutoFold(false)
    expect(localStorage.getItem('yomiflow.sidebar.auto')).toBe('off')
    setAutoFold(true)
    expect(localStorage.getItem('yomiflow.sidebar.auto')).toBe('on')
  })

  it('recognizes Ctrl/Cmd+K and ignores Ctrl/Cmd+B inside editable inputs', () => {
    const key = (k: string, mods: Partial<KeyboardEvent> = {}) =>
      ({ key: k, ctrlKey: false, metaKey: false, altKey: false, shiftKey: false, target: null, ...mods }) as KeyboardEvent

    expect(isSearchShortcut(key('k', { ctrlKey: true }))).toBe(true)
    expect(isSearchShortcut(key('K', { metaKey: true }))).toBe(true)
    expect(isSearchShortcut(key('k', { ctrlKey: true, shiftKey: true }))).toBe(false)

    // Stub HTMLElement to simulate typing in an input vs non-editable element.
    class FakeEl {
      isContentEditable: boolean
      private insideInput: boolean
      constructor(isContentEditable: boolean, insideInput: boolean) {
        this.isContentEditable = isContentEditable
        this.insideInput = insideInput
      }
      closest(_sel: string) {
        return this.insideInput ? this : null
      }
    }
    vi.stubGlobal('HTMLElement', FakeEl)

    expect(isFoldShortcut(key('b', { ctrlKey: true, target: new FakeEl(false, false) as unknown as EventTarget }))).toBe(true)
    expect(isFoldShortcut(key('b', { ctrlKey: true, target: new FakeEl(false, true) as unknown as EventTarget }))).toBe(false)
    expect(isFoldShortcut(key('b', { metaKey: true, target: new FakeEl(true, false) as unknown as EventTarget }))).toBe(false)
    expect(isFoldShortcut(key('b', { ctrlKey: true, altKey: true }))).toBe(false)
  })
})
