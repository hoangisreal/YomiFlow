import { describe, expect, it } from 'vitest'
import { notReady, stepsToName, stoppedApps } from './readiness'

const row = (stage: 'translate' | 'prescan_map' | 'prescan_reduce', status: string, label = 'DeepSeek API') => ({
  stage,
  model: 'deepseek:deepseek-flash',
  connection: 'deepseek',
  label,
  status,
})

describe('readiness', () => {
  it('keeps only the steps whose model cannot run yet', () => {
    const rows = [row('translate', 'missing_key'), row('prescan_map', 'ready'), row('prescan_reduce', 'store_unavailable')]
    expect(notReady(rows).map((r) => r.stage)).toEqual(['translate', 'prescan_reduce'])
  })

  it('treats a list still loading as nothing to fix', () => {
    expect(notReady(undefined)).toEqual([])
    expect(notReady([row('translate', 'ready')])).toEqual([])
  })

  it('names each local program that only needs starting, once', () => {
    const rows = [row('translate', 'not_running', 'Ollama'), row('prescan_map', 'not_running', 'Ollama'), row('prescan_reduce', 'missing_key')]
    expect(stoppedApps(rows)).toEqual({ apps: ['Ollama'], only: false })
    expect(stoppedApps(rows.slice(0, 2))).toEqual({ apps: ['Ollama'], only: true })
    expect(stoppedApps([row('translate', 'missing_key')])).toEqual({ apps: [], only: false })
  })

  it('names no preset model before anything is connected, and the step that is left out after', () => {
    const all = [row('translate', 'missing_key'), row('prescan_map', 'missing_key'), row('prescan_reduce', 'missing_key')]
    expect(stepsToName(all)).toEqual([])
    expect(stepsToName(all.slice(0, 1))).toEqual(all.slice(0, 1))
    const locked = all.map((r) => ({ ...r, status: 'store_unavailable' }))
    expect(stepsToName(locked)).toEqual(locked)
  })
})
