import { describe, expect, it } from 'vitest'
import { allStepsOn, allStepsTo } from './stages'

const deepseek = {
  translate: 'deepseek:deepseek-flash',
  prescan_map: 'deepseek:deepseek-flash',
  prescan_reduce: 'deepseek:deepseek-pro',
  fallback: 'gemini:gemini-flash',
  translate_chain: ['deepseek:deepseek-pro'],
}

describe('use one provider for every step', () => {
  it('points every step at it and keeps a fallback elsewhere', () => {
    const next = allStepsTo(deepseek, 'openai', 'gpt-mini')
    expect(next).toEqual({
      translate: 'openai:gpt-mini',
      prescan_map: 'openai:gpt-mini',
      prescan_reduce: 'openai:gpt-mini',
      fallback: 'gemini:gemini-flash',
      translate_chain: [],
    })
    expect(allStepsOn(next, 'openai')).toBe(true)
    expect(allStepsOn(deepseek, 'openai')).toBe(false)
  })

  it('drops a fallback on the same provider', () => {
    expect(allStepsTo(deepseek, 'gemini', 'gemini-flash').fallback).toBeNull()
  })
})
