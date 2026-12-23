// Provider logos, to tell entries apart at a glance. The SVGs are LobeHub icons 1.107.0 (MIT,
// THIRD_PARTY_NOTICES.md), monochrome, with their inline style/size removed: the app's CSP allows
// no inline styles, and `currentColor` lets them follow the light/dark theme. Logos are the
// vendors' trademarks, shown only to name the provider. Anthropic and Google ask for permission
// before their logos are used, so those (and custom providers) get a letter mark instead.
const FILES = import.meta.glob('../../assets/providers/*.svg', {
  query: '?raw',
  import: 'default',
  eager: true,
}) as Record<string, string>

/** Connection id → icon file (LobeHub name); ids not listed get a letter mark. */
const LOGO: Record<string, string> = {
  deepseek: 'deepseek',
  openai: 'openai',
  xai: 'xai',
  mistral: 'mistral',
  moonshot: 'moonshot',
  zai: 'zai',
  minimax: 'minimax',
  stepfun: 'stepfun',
  groq: 'groq',
  cerebras: 'cerebras',
  together: 'together',
  openrouter: 'openrouter',
  siliconflow: 'siliconcloud',
  fireworks: 'fireworks',
  nvidia: 'nvidia',
  nebius: 'nebius',
  deepinfra: 'deepinfra',
  baseten: 'baseten',
  tencent: 'tencentcloud',
  'opencode-go': 'opencode',
  ollama: 'ollama',
  lmstudio: 'lmstudio',
  'codex-cli': 'openai',
  chatgpt: 'openai',
}

export function logoFor(id: string): string | undefined {
  const name = LOGO[id]
  return name === undefined ? undefined : FILES[`../../assets/providers/${name}.svg`]
}
