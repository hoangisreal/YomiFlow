import { describe, expect, it } from 'vitest'
import { shareState } from './share'

const on = { running: true, urls: ['http://192.168.1.20:8789/opds'], port: 8789, user: 'yomiflow', pin: 'abcd2345' }

describe('OPDS sharing card', () => {
  it('is off until the sidecar says it runs with a PIN', () => {
    expect(shareState(undefined)).toEqual({ kind: 'off' })
    expect(shareState({ ...on, running: false, urls: [], pin: null })).toEqual({ kind: 'off' })
    expect(shareState({ ...on, pin: null })).toEqual({ kind: 'off' })
  })

  it('shows the addresses, user and PIN while on', () => {
    expect(shareState(on)).toEqual({ kind: 'on', urls: on.urls, user: 'yomiflow', pin: 'abcd2345' })
  })

  it('says no address was found instead of showing one that cannot work', () => {
    expect(shareState({ ...on, urls: [] })).toEqual({ kind: 'noAddress', user: 'yomiflow', pin: 'abcd2345' })
  })
})
