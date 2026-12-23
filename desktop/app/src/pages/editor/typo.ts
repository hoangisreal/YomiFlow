// "Aa": the reader's own typography, kept on this computer.
export interface Typo {
  size: 's' | 'm' | 'l' | 'xl'
  leading: 'tight' | 'normal' | 'loose'
  font: 'serif' | 'sans'
}

export const TYPO_KEY = 'yomiflow.reader'
const DEFAULT_TYPO: Typo = { size: 'm', leading: 'normal', font: 'serif' }

export function loadTypo(): Typo {
  try {
    return { ...DEFAULT_TYPO, ...(JSON.parse(localStorage.getItem(TYPO_KEY) ?? '{}') as Partial<Typo>) }
  } catch {
    return DEFAULT_TYPO
  }
}
