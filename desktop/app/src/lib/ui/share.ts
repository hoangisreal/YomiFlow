// "Send books to your reader" (ADR-0016): what the OPDS card shows for the sidecar's answer.
import type { Schemas } from '../../api/client'

type SharingView = Schemas['SharingView']

/** Off; on with the catalog address(es) to type into the reader; or on but with no LAN address
 * found (no Wi-Fi), where the card says so instead of showing an address that cannot work. */
export type ShareState =
  | { kind: 'off' }
  | { kind: 'on'; urls: string[]; user: string; pin: string }
  | { kind: 'noAddress'; user: string; pin: string }

export function shareState(view: SharingView | undefined): ShareState {
  if (!view?.running || !view.pin) return { kind: 'off' }
  if (view.urls.length === 0) return { kind: 'noAddress', user: view.user, pin: view.pin }
  return { kind: 'on', urls: view.urls, user: view.user, pin: view.pin }
}
