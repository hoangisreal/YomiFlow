// The secret store card: which store to suggest and when a new master password can be used.
export type StoreChoice = 'keyring' | 'vault' | 'session'
export const STORE_CHOICES: StoreChoice[] = ['keyring', 'vault', 'session']
export const MIN_NEW_PASSWORD = 8 // services.MIN_NEW_PASSWORD_LEN

/** The OS keyring when it works here (nothing to remember), else the password vault. */
export function recommendedStore(probeOk: boolean | null | undefined): StoreChoice {
  return probeOk === false ? 'vault' : 'keyring'
}

/** What the reader must do about the store before a key can be saved; null: nothing, the first key
 *  goes to the OS keyring without asking (ADR-0010). A chosen keyring that stopped working counts. */
export function storeNeeds(s: { open: boolean; locked: boolean; probe_ok: boolean | null }): 'choose' | 'unlock' | null {
  if (s.locked) return 'unlock'
  return !s.open && s.probe_ok === false ? 'choose' : null
}

/** Why a new master password cannot be used yet, or '' when it can. */
export function newPasswordProblem(password: string, again: string): 'short' | 'mismatch' | '' {
  if (password.length < MIN_NEW_PASSWORD) return 'short'
  return password === again ? '' : 'mismatch'
}
