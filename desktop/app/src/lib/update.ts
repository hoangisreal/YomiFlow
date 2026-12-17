// What the Settings "Updates" card shows for a check result (update_check in the shell).
import type { UpdateInfo } from './desktop'

/** Where every build can download a newer version by hand. */
export const RELEASES_URL = 'https://github.com/hoangisreal/YomiFlow/releases'

/** Keys under `update.` in i18n. */
export type UpdateNote = 'off' | 'none' | 'portable' | 'manual'

/** The note to show, whether to link the releases page, and whether to offer to install:
 * only a copy that can replace itself (installer, macOS app, AppImage) installs; the portable
 * zip and a .deb install get the releases page instead. */
export function updateView(info: UpdateInfo): { note: UpdateNote | null; link: boolean; install: boolean } {
  if (!info.enabled) return { note: 'off', link: true, install: false }
  if (!info.version) return { note: 'none', link: false, install: false }
  if (info.portable) return { note: 'portable', link: true, install: false }
  if (info.manual) return { note: 'manual', link: true, install: false }
  return { note: null, link: false, install: true }
}
