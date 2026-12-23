import { describe, expect, it } from 'vitest'
import { logoFor } from './providerLogos'

const ALL = ['deepseek', 'openai', 'xai', 'mistral', 'moonshot', 'zai', 'minimax', 'stepfun', 'groq', 'cerebras', 'together',
  'openrouter', 'siliconflow', 'fireworks', 'nvidia', 'nebius', 'deepinfra', 'baseten', 'tencent', 'opencode-go', 'ollama',
  'lmstudio', 'codex-cli', 'chatgpt']

describe('provider icons', () => {
  it('has a logo for every mapped provider, safe under the CSP', () => {
    for (const id of ALL) {
      const svg = logoFor(id)
      expect(svg, id).toMatch(/^<svg[^>]*fill="currentColor"/)
      // The app's CSP has no 'unsafe-inline' for styles, and these are injected as markup.
      expect(svg, id).not.toMatch(/style=|<script|on\w+=|href=/i)
    }
  })

  it('shows no Anthropic or Google logo (their brand rules ask for permission first)', () => {
    for (const id of ['anthropic', 'gemini', 'agy', 'my-custom-provider']) expect(logoFor(id)).toBeUndefined()
  })
})
