// The secret store card: which store to suggest and when a new master password can be used.
export type StoreChoice = 'keyring' | 'vault' | 'session'
export const STORE_CHOICES: StoreChoice[] = ['keyring', 'vault', 'session']
export const MIN_NEW_PASSWORD = 8 // services.MIN_NEW_PASSWORD_LEN

/** The OS keyring when it works here (nothing to remember), else the password vault. */
export function recommendedStore(probeOk: boolean | null | undefined): StoreChoice {
  return probeOk === false ? 'vault' : 'keyring'
}

/** Why a new master password cannot be used yet, or '' when it can. */
export function newPasswordProblem(password: string, again: string): 'short' | 'mismatch' | '' {
  if (password.length < MIN_NEW_PASSWORD) return 'short'
  return password === again ? '' : 'mismatch'
}
