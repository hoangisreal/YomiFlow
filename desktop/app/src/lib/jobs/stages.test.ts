import { describe, expect, it } from 'vitest'
import { allStepsOn, allStepsTo, changeSpare, effortOf, setSpareEffort, spareEffort } from './stages'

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
      review: null,
      fallback: 'gemini:gemini-flash',
      translate_chain: [],
      effort: { spares: {} },
    })
    expect(allStepsOn(next, 'openai')).toBe(true)
    expect(allStepsOn(deepseek, 'openai')).toBe(false)
  })

  it('drops a fallback on the same provider', () => {
    expect(allStepsTo(deepseek, 'gemini', 'gemini-flash').fallback).toBeNull()
  })
})

describe('reasoning effort', () => {
  const at = { ...deepseek, effort: { review: 'high' as const, spares: { 'deepseek:deepseek-pro': 'medium' as const } } }

  it('shows the level a step runs at', () => {
    expect(effortOf(at, 'review', 'low')).toBe('high')
    expect(effortOf(at, 'refine', 'low')).toBe('low') // [run] thinking
    expect(effortOf(at, 'prescan_map', 'low')).toBe('off') // never followed it
  })

  it('keeps the levels and moves the review when one provider takes every step', () => {
    const next = allStepsTo({ ...at, review: 'gemini:judge' }, 'openai', 'gpt-mini')
    expect(next.effort).toEqual({ review: 'high', spares: {} })
    expect(next.review).toBeNull()
    expect(allStepsOn({ ...next, review: 'gemini:judge' }, 'openai')).toBe(false)
  })

  it('moves the level of a spare with its place in the list, and drops it with the model', () => {
    const other = changeSpare(at, 0, 'gemini:g')
    expect(other.translate_chain).toEqual(['gemini:g'])
    expect(other.effort?.spares).toEqual({ 'gemini:g': 'medium' })
    expect(changeSpare(at, 0, null).effort?.spares).toEqual({})
    expect(spareEffort(setSpareEffort(at, 'deepseek:deepseek-pro', null), 'deepseek:deepseek-pro')).toBeNull()
  })
})
