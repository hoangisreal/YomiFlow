// What the Settings "Updates" card and the sidebar badge show for update checks.
// Background check runs at most once per 24h (silent if offline) and never downloads or installs.
import { useSyncExternalStore } from 'react'
import { checkUpdate, getUpdateStatus, inDesktop, type UpdateInfo } from './desktop'

/** Where every build can download a newer version by hand. */
export const RELEASES_URL = 'https://github.com/hoangisreal/YomiFlow/releases'
export const AUTO_CHECK_INTERVAL_MS = 24 * 60 * 60 * 1000

const AUTO_KEY = 'yomiflow.update.autoCheck'
const LAST_CHECK_KEY = 'yomiflow.update.lastCheck'
const AVAILABLE_KEY = 'yomiflow.update.available'
const DISMISSED_KEY = 'yomiflow.update.dismissed'

/** Keys under `update.` in i18n. */
export type UpdateNote = 'off' | 'none' | 'portable' | 'manual'
export type UpdateErrorCode =
  | 'offline'
  | 'signature'
  | 'disk_space'
  | 'permission'
  | 'not_found'
  | 'http'
  | 'busy'
  | 'unsupported'
  | 'no_update'
  | 'unknown'

const ERROR_CODES = new Set<UpdateErrorCode>([
  'offline',
  'signature',
  'disk_space',
  'permission',
  'not_found',
  'http',
  'busy',
  'unsupported',
  'no_update',
  'unknown',
])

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

/** Direct link to the release tag when a version is known, otherwise the releases index. */
export function releaseUrl(version?: string | null): string {
  const clean = version?.trim().replace(/^v/, '')
  return clean ? `${RELEASES_URL}/tag/v${encodeURIComponent(clean)}` : RELEASES_URL
}

/** Formats Tauri's release date (ISO-8601 or `time::OffsetDateTime` text) for the UI locale. */
export function formatReleaseDate(raw: string | null | undefined, locale: string): string | null {
  if (!raw) return null
  const match = /^(\d{4})-(\d{2})-(\d{2})/.exec(raw.trim())
  if (match) {
    const dt = new Date(Date.UTC(Number(match[1]), Number(match[2]) - 1, Number(match[3])))
    if (!Number.isNaN(dt.getTime())) {
      return new Intl.DateTimeFormat(locale, { dateStyle: 'medium', timeZone: 'UTC' }).format(dt)
    }
  }
  const parsed = Date.parse(raw)
  if (!Number.isNaN(parsed)) {
    return new Intl.DateTimeFormat(locale, { dateStyle: 'medium' }).format(new Date(parsed))
  }
  return raw
}

/** Formats a byte count in MiB/MB (base 1000^2 matches release asset sizes users see on GitHub). */
export function formatMegabytes(bytes: number): string {
  return `${(Math.max(0, bytes) / 1_000_000).toFixed(1)} MB`
}

/** Parses the shell's `UPDATE_ERR:<code>:<detail>` error string into a stable code + detail. */
export function parseUpdateError(err: unknown): { code: UpdateErrorCode; detail: string } {
  const raw = err instanceof Error ? err.message : String(err)
  const match = /^UPDATE_ERR:([a-z_]+):([\s\S]*)$/.exec(raw)
  if (match) {
    const code = match[1] as UpdateErrorCode
    return { code: ERROR_CODES.has(code) ? code : 'unknown', detail: match[2] }
  }
  const lower = raw.toLowerCase()
  if (lower.includes('no space') || lower.includes('disk full')) return { code: 'disk_space', detail: raw }
  if (lower.includes('signature') || lower.includes('minisign')) return { code: 'signature', detail: raw }
  if (lower.includes('permission denied')) return { code: 'permission', detail: raw }
  if (lower.includes('network') || lower.includes('offline') || lower.includes('timeout') || lower.includes('timed out')) {
    return { code: 'offline', detail: raw }
  }
  return { code: 'unknown', detail: raw }
}

/** Whether a background update check should run right now. */
export function shouldAutoCheck(autoCheck: boolean, lastCheckMs: number | null, nowMs = Date.now()): boolean {
  if (!autoCheck) return false
  if (lastCheckMs === null || !Number.isFinite(lastCheckMs)) return true
  return nowMs - lastCheckMs >= AUTO_CHECK_INTERVAL_MS
}

export interface UpdateStoreState {
  autoCheck: boolean
  lastCheckMs: number | null
  available: UpdateInfo | null
  dismissed: string | null
}

/** Version to show on the sidebar/tab badge, or null when up-to-date or dismissed. */
export function badgeVersion(s: Pick<UpdateStoreState, 'available' | 'dismissed'>): string | null {
  const v = s.available?.enabled ? s.available.version : null
  if (!v || v === s.dismissed) return null
  return v
}

function load(key: string): string | null {
  try {
    return localStorage.getItem(key)
  } catch {
    return null
  }
}

function save(key: string, value: string | null): void {
  try {
    if (value === null) localStorage.removeItem(key)
    else localStorage.setItem(key, value)
  } catch {
    /* storage may be disabled */
  }
}

function loadAvailable(): UpdateInfo | null {
  const raw = load(AVAILABLE_KEY)
  if (!raw) return null
  try {
    const parsed = JSON.parse(raw) as UpdateInfo
    if (parsed && typeof parsed.current === 'string' && typeof parsed.enabled === 'boolean') {
      return parsed
    }
  } catch {
    /* ignore corrupt cache */
  }
  return null
}

function loadLastCheck(): number | null {
  const raw = load(LAST_CHECK_KEY)
  if (!raw) return null
  const n = Number(raw)
  return Number.isFinite(n) ? n : null
}

let autoCheck = load(AUTO_KEY) !== 'off'
let lastCheckMs = loadLastCheck()
let available = loadAvailable()
let dismissed = load(DISMISSED_KEY)
let state: UpdateStoreState = { autoCheck, lastCheckMs, available, dismissed }
const listeners = new Set<() => void>()

function emit(): void {
  state = { autoCheck, lastCheckMs, available, dismissed }
  listeners.forEach((l) => l())
}

export function useUpdateState(): UpdateStoreState {
  return useSyncExternalStore(
    (cb) => {
      listeners.add(cb)
      return () => listeners.delete(cb)
    },
    () => state,
  )
}

export function setAutoCheckUpdate(value: boolean): void {
  autoCheck = value
  save(AUTO_KEY, value ? 'on' : 'off')
  emit()
}

export function dismissUpdate(version: string | null): void {
  dismissed = version
  save(DISMISSED_KEY, version)
  emit()
}

/** True when a cached offer no longer matches the installed app version. */
export function isStaleOffer(offer: UpdateInfo | null, currentVersion: string): boolean {
  if (!offer) return false
  return offer.current !== currentVersion || offer.version === currentVersion
}

/** Clears a cached offer if the running app version has changed (e.g., right after upgrading). */
export function reconcileCurrentVersion(currentVersion: string): void {
  if (isStaleOffer(available, currentVersion)) {
    available = null
    save(AVAILABLE_KEY, null)
    emit()
  }
}

export function recordUpdateCheck(info: UpdateInfo | null, nowMs = Date.now()): void {
  lastCheckMs = Math.max(lastCheckMs ?? 0, nowMs)
  save(LAST_CHECK_KEY, String(lastCheckMs))
  if (info && info.enabled && info.version) {
    available = info
    save(AVAILABLE_KEY, JSON.stringify(info))
  } else if (info) {
    available = null
    save(AVAILABLE_KEY, null)
  }
  emit()
}

let autoCheckInFlight = false
let manualCheckSeq = 0

/** Checks at most once per 24h on app start; stays silent when offline or disabled. */
export async function maybeAutoCheckUpdate(): Promise<void> {
  if (!inDesktop() || autoCheckInFlight) return
  try {
    const status = await getUpdateStatus()
    if (status) reconcileCurrentVersion(status.current)
  } catch {
    /* ignore local status failure */
  }
  if (!shouldAutoCheck(autoCheck, lastCheckMs)) return
  autoCheckInFlight = true
  const seq = manualCheckSeq
  // Record the attempt first so being offline doesn't retry on every relaunch.
  const attemptMs = Date.now()
  lastCheckMs = attemptMs
  save(LAST_CHECK_KEY, String(attemptMs))
  emit()
  try {
    const info = await checkUpdate()
    if (info && seq === manualCheckSeq) recordUpdateCheck(info, attemptMs)
  } catch {
    /* silent on offline / transient errors */
  } finally {
    autoCheckInFlight = false
  }
}

/** Called after a manual check completes so an older in-flight background check won't overwrite it. */
export function recordManualUpdateCheck(info: UpdateInfo | null): void {
  manualCheckSeq += 1
  if (info) recordUpdateCheck(info)
}
