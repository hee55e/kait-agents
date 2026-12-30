/**
 * Browser connector panel model (native-browser → Settings).
 *
 * Pure functions only: the three runtime rows' on/off state (BROWSER_CONFIG.allowed_runtimes),
 * the status badges derived from GET /viewport/browser/runtimes, and the isolated-binary pick.
 *
 * allowed_runtimes semantics (slice S3, backend native_connectors.py + nativePolicyConfigContract):
 * an explicitly saved empty list blocks every runtime; only an absent value falls back to the
 * default (all three). So "turn every row off" is a real, saved state, never "all on".
 *
 * Badges never claim more than the probe: `available === null` is "확인 안 됨", and
 * "installed" is not "connected". The user_chrome row's badge comes only from the schema 2
 * `connection` block (the connector hub's answer: connected only for an authenticated control
 * connection heard from recently); without that block it is "확인 안 됨".
 *
 * Standard model (2026-09-24): the owner approves a browser profile once ([연결]); afterwards the
 * connector reconnects by itself while KAIT runs, the row switch (allowed_runtimes) turns AI use
 * on and off, and [연결 해제] removes the pairing on both sides.
 */
import type { TranslationKey } from '../../../locales'

export const BROWSER_RUNTIME_IDS = ['visible', 'isolated', 'user_chrome'] as const
export type BrowserRuntimeId = (typeof BROWSER_RUNTIME_IDS)[number]

export const USER_BROWSER_FAMILIES = ['chrome', 'edge'] as const
export type UserBrowserFamily = (typeof USER_BROWSER_FAMILIES)[number]

/** The only BROWSER_CONFIG field this panel owns; NativePolicyConfigPanel owns every other field. */
export const BROWSER_PANEL_OWNED_POLICY_FIELDS = ['allowed_runtimes'] as const

/** Mirrors BROWSER_FAMILIES[family].extensions_page in user_chrome_relay/browsers.py. */
export const USER_BROWSER_EXTENSIONS_PAGE: Record<UserBrowserFamily, string> = {
  chrome: 'chrome://extensions',
  edge: 'edge://extensions',
}

/** Display names of the families (mirrors BROWSER_FAMILIES[family].display_name in browsers.py). */
export const USER_BROWSER_DISPLAY_NAMES: Record<UserBrowserFamily, string> = {
  chrome: 'Google Chrome',
  edge: 'Microsoft Edge',
}

// ---- GET /api/v1/viewport/browser/runtimes (routers/viewport/browser_runtimes.py) ----

export interface BrowserProfileExtensionState {
  directory: string
  extension_installed: boolean
  extension_enabled: boolean | null
  install_kind: 'store' | 'unpacked' | 'other' | null
}

export interface UserBrowserAvailability {
  family: UserBrowserFamily
  display_name: string
  browser_installed: boolean
  executable: string | null
  connect_supported: boolean
  extension_state: 'installed' | 'unknown' | 'browser_missing'
  extension_enabled: boolean | null
  profiles: BrowserProfileExtensionState[]
  profiles_truncated: boolean
}

export interface BrowserConnectorExtensionInfo {
  ids: string[]
  connect_id: string
  directory: string | null
}

// ---- schema 2: the user_chrome row's connection block (approve once, reconnect by itself) ----
// Mirrors UserChromeConnectionInfo in routers/viewport/browser_runtimes.py (extra=forbid there).

export type UserChromeConnectionState =
  | 'connected'
  | 'paused_by_owner'
  | 'reload_required'
  | 'waiting_extension'
  | 'waiting_browser_closed'
  | 'no_trust'
  | 'trust_store_unavailable'
  | 'hub_unavailable'
  | 'unsupported'

export interface BrowserConnectorHostInfo {
  supported: boolean
  registered: boolean | null
  healthy: boolean | null
  version: string | null
  checked_at: string | null
}

export type BrowserAutoReconnectReason =
  | 'helper_answering'
  | 'helper_not_answering'
  | 'helper_not_registered'
  | 'helper_broken'
  | 'unsupported_platform'
  | 'not_confirmed'

export interface BrowserConnectorTrustInfo {
  trust_id: string
  browser_family: UserBrowserFamily
  browser_product: string
  profile_directory: string | null
  status: 'active' | 'revoke_pending_delivery'
  state: 'connected' | 'paused_by_owner' | 'reload_required' | 'waiting_extension' | 'waiting_browser_closed' | null
  reason: 'host_unregistered' | 'host_unhealthy' | 'profile_or_extension_not_responding' | null
  connected: boolean
  paused: boolean | null
  capabilities_ok: boolean | null
  auto_reconnect: boolean | null
  /** Why (backend ``user_chrome_status``); absent from a backend older than the reconnect helper. */
  auto_reconnect_reason?: BrowserAutoReconnectReason
  default: boolean
  sessions: number
  created_at: string | null
  last_auth_at: string | null
  extension_version: string
}

export interface BrowsersRunning {
  chrome: boolean | null
  edge: boolean | null
}

export interface UserChromeConnectionInfo {
  state: UserChromeConnectionState
  reason: string | null
  host: BrowserConnectorHostInfo
  trusts: BrowserConnectorTrustInfo[]
  browsers_running: BrowsersRunning
}

export interface BrowserRuntimeAvailabilityRow {
  runtime: BrowserRuntimeId
  policy_allowed: boolean
  policy_reason: string | null
  available: boolean | null
  reason: string | null
  executable: string | null
  executable_source: 'explicit_env' | 'chrome' | 'playwright_chromium' | 'browser_use_discovery' | null
  configured_executable: string | null
  configured_executable_valid: boolean | null
  browsers: UserBrowserAvailability[] | null
  extension: BrowserConnectorExtensionInfo | null
  /** schema 2: user_chrome only (null for the other rows); absent in a schema 1 answer. */
  connection?: UserChromeConnectionInfo | null
}

export interface BrowserIsolatedExecutableSetting {
  env_key: string
  owner_editable: boolean
  owner_value: string | null
}

export interface BrowserDownloadsInfo {
  directory: string | null
  directory_exists: boolean | null
  asset_folder: string
}

export interface BrowserRuntimeAvailabilityResponse {
  schema_version: 1 | 2
  connector_enabled: boolean
  allowed_runtimes: string[]
  runtimes: BrowserRuntimeAvailabilityRow[]
  isolated_executable_setting: BrowserIsolatedExecutableSetting
  downloads: BrowserDownloadsInfo
}

// ---- allowed_runtimes rows ----

function isRuntimeId(value: unknown): value is BrowserRuntimeId {
  return typeof value === 'string' && (BROWSER_RUNTIME_IDS as readonly string[]).includes(value)
}

/** The saved list in canonical row order; unknown entries are dropped, an empty list stays empty. */
export function canonicalAllowedRuntimes(value: unknown): BrowserRuntimeId[] {
  if (!Array.isArray(value)) return [...BROWSER_RUNTIME_IDS]
  const saved = new Set(value.filter(isRuntimeId))
  return BROWSER_RUNTIME_IDS.filter((runtime) => saved.has(runtime))
}

export function withRuntime(current: readonly BrowserRuntimeId[], runtime: BrowserRuntimeId, enabled: boolean): BrowserRuntimeId[] {
  const next = new Set(current)
  if (enabled) next.add(runtime)
  else next.delete(runtime)
  return BROWSER_RUNTIME_IDS.filter((item) => next.has(item))
}

/** Turning this row off would leave no runtime at all (S3: that blocks the browser tool). */
export function turningOffBlocksEverything(current: readonly BrowserRuntimeId[], runtime: BrowserRuntimeId): boolean {
  return current.length === 1 && current[0] === runtime
}

export function findRuntimeRow(
  response: BrowserRuntimeAvailabilityResponse | null,
  runtime: BrowserRuntimeId,
): BrowserRuntimeAvailabilityRow | null {
  return response?.runtimes.find((row) => row.runtime === runtime) ?? null
}

export interface RuntimePolicyMismatch {
  runtime: BrowserRuntimeId
  /** What the tool gate applies (policy_allowed from the probe), not what the switch shows. */
  appliedAllowed: boolean
}

/**
 * Rows whose switch (this account's saved BROWSER_CONFIG) disagrees with what the tool gate
 * applies. The backend reads the account value first and falls back to the KAIT process env
 * (native_connectors._load_config_by_key), so an account with nothing saved can be governed by
 * an operator's BROWSER_CONFIG the switches do not show. Saving here makes the account value win.
 */
export function runtimePolicyMismatches(
  saved: readonly BrowserRuntimeId[] | null,
  response: BrowserRuntimeAvailabilityResponse | null,
): RuntimePolicyMismatch[] {
  if (!saved || !response) return []
  const mismatches: RuntimePolicyMismatch[] = []
  for (const runtime of BROWSER_RUNTIME_IDS) {
    const row = findRuntimeRow(response, runtime)
    if (!row) continue
    if (row.policy_allowed !== saved.includes(runtime)) mismatches.push({ runtime, appliedAllowed: row.policy_allowed })
  }
  return mismatches
}

// ---- badges ----

export type BrowserBadgeTone = 'ok' | 'warn' | 'muted' | 'unknown'

export interface BrowserBadge {
  tone: BrowserBadgeTone
  labelKey: TranslationKey
  params?: Record<string, string>
}

const UNKNOWN_BADGE: BrowserBadge = { tone: 'unknown', labelKey: 'connectorDetails.browserPanel.status.unknown' }

/** visible: the backend leaves it to the client (visible_availability_client_side). */
export function visibleRuntimeBadge(desktopBrowserAvailable: boolean): BrowserBadge {
  return desktopBrowserAvailable
    ? { tone: 'ok', labelKey: 'connectorDetails.browserPanel.status.desktopHere' }
    : { tone: 'muted', labelKey: 'connectorDetails.browserPanel.status.desktopOnly' }
}

function fileName(path: string): string {
  const parts = path.split(/[\\/]/).filter(Boolean)
  return parts[parts.length - 1] || path
}

/** Same file on Windows: case- and separator-insensitive. */
export function samePath(left: string | null | undefined, right: string | null | undefined): boolean {
  if (!left || !right) return false
  const normalize = (value: string) => value.trim().replace(/\//g, '\\').replace(/\\+$/, '').toLowerCase()
  return normalize(left) === normalize(right)
}

/** Microsoft Edge's executable on this machine, from the user_chrome row's browser probe. */
export function edgeExecutable(response: BrowserRuntimeAvailabilityResponse | null): string | null {
  const edge = findRuntimeRow(response, 'user_chrome')?.browsers?.find((browser) => browser.family === 'edge')
  return edge?.browser_installed && edge.executable ? edge.executable : null
}

/** Display name of the binary the isolated runtime launches. */
export function isolatedBrowserName(row: BrowserRuntimeAvailabilityRow, response: BrowserRuntimeAvailabilityResponse | null): string {
  if (!row.executable) return ''
  if (row.executable_source === 'chrome') return 'Google Chrome'
  if (row.executable_source === 'playwright_chromium') return 'Playwright Chromium'
  if (samePath(row.executable, edgeExecutable(response))) return 'Microsoft Edge'
  return fileName(row.executable)
}

export function isolatedRuntimeBadge(
  row: BrowserRuntimeAvailabilityRow | null,
  response: BrowserRuntimeAvailabilityResponse | null,
): BrowserBadge {
  if (!row || row.available !== true || !row.executable) {
    // Nothing found here: Browser-Use searches (and may install one) at launch; KAIT cannot vouch for it.
    return row ? { tone: 'unknown', labelKey: 'connectorDetails.browserPanel.status.isolatedDiscovery' } : UNKNOWN_BADGE
  }
  return {
    tone: row.configured_executable_valid === false ? 'warn' : 'ok',
    labelKey: 'connectorDetails.browserPanel.status.isolatedReady',
    params: { browser: isolatedBrowserName(row, response) },
  }
}

/** One connection state (the row's best state, or one pairing's own) as a badge. */
export function connectionStateBadge(state: UserChromeConnectionState, reason: string | null | undefined): BrowserBadge {
  switch (state) {
    case 'connected':
      return { tone: 'ok', labelKey: 'connectorDetails.browserPanel.connection.states.connected' }
    case 'paused_by_owner':
      return { tone: 'warn', labelKey: 'connectorDetails.browserPanel.connection.states.paused' }
    case 'reload_required':
      return { tone: 'warn', labelKey: 'connectorDetails.browserPanel.connection.states.reloadRequired' }
    case 'waiting_extension':
      if (reason === 'host_unregistered') return { tone: 'warn', labelKey: 'connectorDetails.browserPanel.connection.states.waitingHelperMissing' }
      if (reason === 'host_unhealthy') return { tone: 'warn', labelKey: 'connectorDetails.browserPanel.connection.states.waitingHelperBroken' }
      return { tone: 'warn', labelKey: 'connectorDetails.browserPanel.connection.states.waitingExtension' }
    case 'waiting_browser_closed':
      return { tone: 'muted', labelKey: 'connectorDetails.browserPanel.connection.states.waitingBrowserClosed' }
    case 'no_trust':
      return { tone: 'muted', labelKey: 'connectorDetails.browserPanel.connection.states.noTrust' }
    case 'trust_store_unavailable':
      return { tone: 'warn', labelKey: 'connectorDetails.browserPanel.connection.states.trustStoreUnavailable' }
    case 'hub_unavailable':
      return { tone: 'warn', labelKey: 'connectorDetails.browserPanel.connection.states.hubUnavailable' }
    case 'unsupported':
      return reason === 'multi_process_backend'
        ? { tone: 'muted', labelKey: 'connectorDetails.browserPanel.connection.states.unsupportedMultiProcess' }
        : { tone: 'muted', labelKey: 'connectorDetails.browserPanel.status.userChromeLocalOnly' }
    default:
      return UNKNOWN_BADGE
  }
}

/**
 * user_chrome: only the connection block speaks (schema 2). Extension "installed" never becomes
 * "connected"; a missing block (schema 1 backend, or the hub could not be asked) is "확인 안 됨".
 */
export function userChromeRuntimeBadge(row: BrowserRuntimeAvailabilityRow | null): BrowserBadge {
  const connection = row?.connection
  if (!connection) return UNKNOWN_BADGE
  return connectionStateBadge(connection.state, connection.reason)
}

// ---- pairings (trusts) ----

/** Pairings an AI session may use; a KAIT-side revocation the browser has not heard yet is not one. */
export function activeTrusts(connection: UserChromeConnectionInfo | null | undefined): BrowserConnectorTrustInfo[] {
  return (connection?.trusts ?? []).filter((trust) => trust.status === 'active')
}

export function familyHasActiveTrust(connection: UserChromeConnectionInfo | null | undefined, family: UserBrowserFamily): boolean {
  return activeTrusts(connection).some((trust) => trust.browser_family === family)
}

export function trustBadge(trust: BrowserConnectorTrustInfo): BrowserBadge {
  if (trust.status === 'revoke_pending_delivery') {
    return { tone: 'muted', labelKey: 'connectorDetails.browserPanel.connection.states.revokePending' }
  }
  if (!trust.state) return UNKNOWN_BADGE
  return connectionStateBadge(trust.state, trust.reason)
}

/** "Microsoft Edge 153": the family's name plus the major version the extension reported. */
export function trustBrowserName(trust: BrowserConnectorTrustInfo): string {
  const name = USER_BROWSER_DISPLAY_NAMES[trust.browser_family] ?? trust.browser_family
  const major = /\/(\d+)/.exec(trust.browser_product || '')?.[1]
  return major ? `${name} ${major}` : name
}

export interface TrustHint {
  key: TranslationKey
  params?: Record<string, string>
}

/** What the owner can do about a pairing that is not simply connected (null when nothing to do). */
export function trustHint(trust: BrowserConnectorTrustInfo): TrustHint | null {
  const browser = USER_BROWSER_DISPLAY_NAMES[trust.browser_family] ?? trust.browser_family
  if (trust.status === 'revoke_pending_delivery') return { key: 'connectorDetails.browserPanel.trusts.hints.revokePending' }
  switch (trust.state) {
    case 'paused_by_owner':
      return { key: 'connectorDetails.browserPanel.trusts.hints.paused' }
    case 'reload_required':
      return {
        key: 'connectorDetails.browserPanel.trusts.hints.reloadRequired',
        params: { page: USER_BROWSER_EXTENSIONS_PAGE[trust.browser_family] ?? 'chrome://extensions' },
      }
    case 'waiting_extension':
      if (trust.reason === 'host_unregistered') return { key: 'connectorDetails.browserPanel.trusts.hints.helperMissing' }
      if (trust.reason === 'host_unhealthy') return { key: 'connectorDetails.browserPanel.trusts.hints.helperBroken' }
      return { key: 'connectorDetails.browserPanel.trusts.hints.extensionNotResponding' }
    case 'waiting_browser_closed':
      if (trust.auto_reconnect === true) return { key: 'connectorDetails.browserPanel.trusts.hints.browserClosed', params: { browser } }
      // The helper is registered and intact, but only the browser can confirm it answers.
      if (trust.auto_reconnect_reason === 'not_confirmed') {
        return { key: 'connectorDetails.browserPanel.trusts.hints.browserClosedHelper', params: { browser } }
      }
      return { key: 'connectorDetails.browserPanel.trusts.hints.browserClosedManual', params: { browser } }
    default:
      return null
  }
}

/** Automatic reconnect for one pairing, said with its reason ("on" only when the browser reported the helper answering). */
export function autoReconnectKey(trust: BrowserConnectorTrustInfo): TranslationKey {
  switch (trust.auto_reconnect_reason) {
    case 'helper_answering':
      return trust.auto_reconnect === true
        ? 'connectorDetails.browserPanel.trusts.autoReconnectOn'
        : 'connectorDetails.browserPanel.trusts.autoReconnectUnknown'
    case 'helper_not_registered':
      return 'connectorDetails.browserPanel.trusts.autoReconnectOffNotRegistered'
    case 'helper_broken':
      return 'connectorDetails.browserPanel.trusts.autoReconnectOffBroken'
    case 'helper_not_answering':
      return 'connectorDetails.browserPanel.trusts.autoReconnectOffNotAnswering'
    case 'unsupported_platform':
      return 'connectorDetails.browserPanel.trusts.autoReconnectOffUnsupported'
    case 'not_confirmed':
      return 'connectorDetails.browserPanel.trusts.autoReconnectPending'
    default:
      break
  }
  if (trust.auto_reconnect === true) return 'connectorDetails.browserPanel.trusts.autoReconnectOn'
  if (trust.auto_reconnect === false) return 'connectorDetails.browserPanel.trusts.autoReconnectOff'
  return 'connectorDetails.browserPanel.trusts.autoReconnectUnknown'
}

/** [다시 연결]: a pairing KAIT still honors whose browser is not attached right now. */
export function canResumeTrust(trust: BrowserConnectorTrustInfo): boolean {
  return trust.status === 'active' && !trust.connected
}

/** [기본으로]: only meaningful when there is more than one browser to choose from. */
export function canMakeDefaultTrust(trust: BrowserConnectorTrustInfo, connection: UserChromeConnectionInfo | null | undefined): boolean {
  return trust.status === 'active' && !trust.default && activeTrusts(connection).length > 1
}

/**
 * KAIT could not read which browsers are paired (the status call failed, the connector service did
 * not start, or the pairing records could not be read). Nothing may then be listed as "not paired":
 * the panel titles the browsers neutrally and holds [연결] until the status is known, so an owner is
 * never led to approve a browser a second time (2026-09-24 integration).
 */
export function trustsUnknown(connection: UserChromeConnectionInfo | null | undefined): boolean {
  return !connection || connection.state === 'hub_unavailable' || connection.state === 'trust_store_unavailable'
}

/** Connected now, but after a KAIT restart the browser will not find KAIT by itself. */
export function connectedWithoutReconnectHelper(connection: UserChromeConnectionInfo | null | undefined): boolean {
  return connection?.state === 'connected' && connection.host.healthy === false
}

/** Row-level note for states that are KAIT's own (not one browser's): null when there is none. */
export function connectionNoteKey(connection: UserChromeConnectionInfo | null | undefined): TranslationKey | null {
  if (!connection) return null
  if (connection.state === 'hub_unavailable') return 'connectorDetails.browserPanel.connection.notes.hubUnavailable'
  if (connection.state === 'trust_store_unavailable') return 'connectorDetails.browserPanel.connection.notes.trustStoreUnavailable'
  if (connection.state === 'unsupported' && connection.reason === 'multi_process_backend') {
    return 'connectorDetails.browserPanel.connection.notes.multiProcess'
  }
  return null
}

/** Pair / trust timestamps in the owner's locale; null for a missing or unreadable value. */
export function formatConnectorTime(value: string | null | undefined, locale: string): string | null {
  if (!value) return null
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return null
  return new Intl.DateTimeFormat(locale === 'ko' ? 'ko-KR' : 'en-US', { dateStyle: 'medium', timeStyle: 'short' }).format(date)
}

/** One browser family: 설치됨 / 확인 안 됨 / 브라우저 없음 (plus the on/off the profile reads showed). */
export function userBrowserBadge(browser: UserBrowserAvailability): BrowserBadge {
  if (browser.extension_state === 'browser_missing' || !browser.browser_installed) {
    return { tone: 'muted', labelKey: 'connectorDetails.browserPanel.userBrowsers.browserMissing' }
  }
  if (browser.extension_state === 'unknown') return { tone: 'unknown', labelKey: 'connectorDetails.browserPanel.userBrowsers.unknown' }
  if (browser.extension_enabled === false) return { tone: 'warn', labelKey: 'connectorDetails.browserPanel.userBrowsers.installedOff' }
  if (browser.extension_enabled === null) {
    return { tone: 'unknown', labelKey: 'connectorDetails.browserPanel.userBrowsers.installedEnabledUnknown' }
  }
  return { tone: 'ok', labelKey: 'connectorDetails.browserPanel.userBrowsers.installed' }
}

export function installedProfiles(browser: UserBrowserAvailability): string[] {
  return browser.profiles.filter((profile) => profile.extension_installed).map((profile) => profile.directory)
}

// ---- isolated binary pick ----

export type IsolatedExecutableChoice = 'auto' | 'edge' | 'path'

export function isolatedExecutableChoice(ownerValue: string | null | undefined, edge: string | null): IsolatedExecutableChoice {
  if (!ownerValue || !ownerValue.trim()) return 'auto'
  return samePath(ownerValue, edge) ? 'edge' : 'path'
}

// ---- [연결] (pair once) and the pairing actions: failures ----

const CONNECT_ERROR_KEYS: Record<string, TranslationKey> = {
  browser_user_chrome_pairing_timeout: 'connectorDetails.browserPanel.connectErrors.browser_user_chrome_pairing_timeout',
  browser_user_chrome_denied: 'connectorDetails.browserPanel.connectErrors.browser_user_chrome_denied',
  browser_user_chrome_not_found: 'connectorDetails.browserPanel.connectErrors.browser_user_chrome_not_found',
  browser_user_chrome_unavailable: 'connectorDetails.browserPanel.connectErrors.browser_user_chrome_unavailable',
  browser_user_chrome_unsupported_browser: 'connectorDetails.browserPanel.connectErrors.browser_user_chrome_unsupported_browser',
  browser_trust_not_found: 'connectorDetails.browserPanel.connectErrors.browser_trust_not_found',
}

// browser_user_chrome_unavailable carries recovery.reason: KAIT's own failures get their own words.
const UNAVAILABLE_REASON_KEYS: Record<string, TranslationKey> = {
  hub_unavailable: 'connectorDetails.browserPanel.connectErrors.hubUnavailable',
  trust_store_unavailable: 'connectorDetails.browserPanel.connectErrors.trustStoreUnavailable',
  multi_process_backend: 'connectorDetails.browserPanel.connection.notes.multiProcess',
}

export function connectErrorKey(errorCode: string | null | undefined, reason?: string | null): TranslationKey {
  if (errorCode === 'browser_user_chrome_unavailable' && reason && UNAVAILABLE_REASON_KEYS[reason]) {
    return UNAVAILABLE_REASON_KEYS[reason]
  }
  return (errorCode && CONNECT_ERROR_KEYS[errorCode]) || 'connectorDetails.browserPanel.connectErrors.unknown'
}

/**
 * How a [연결] ended, as Studio saw it: the hub's own terminal states (GET /pairings/{id}), plus
 * `lost` (the hub no longer knows the request: 404, e.g. KAIT restarted) and `timeout` (Studio's
 * own deadline passed without a terminal answer).
 */
export type BrowserPairingEnd = 'approved' | 'denied' | 'expired' | 'failed' | 'cancelled' | 'lost' | 'timeout'

export interface BrowserPairingMessage {
  tone: 'ok' | 'warn' | 'error'
  key: TranslationKey
  /** The install steps are the likely fix (nothing answered in time, or a different extension did). */
  suggestsInstall: boolean
}

const PAIRING_FAILURE_KEYS: Record<string, TranslationKey> = {
  pairing_interrupted: 'connectorDetails.browserPanel.pairing.failed.interrupted',
  trust_store_unavailable: 'connectorDetails.browserPanel.pairing.failed.storeUnavailable',
  pairing_burned: 'connectorDetails.browserPanel.pairing.failed.burned',
  extension_not_pinned: 'connectorDetails.browserPanel.pairing.failed.notPinned',
  key_confirmation_failed: 'connectorDetails.browserPanel.pairing.failed.keyConfirmation',
  pairing_cancelled: 'connectorDetails.browserPanel.pairing.failed.cancelled',
}

/**
 * "연결됨" is said only for `approved`: the hub reports it after the extension proved the key.
 * `userChromeAllowed` is null when the switch could not be read: then nothing is said about it.
 */
export function pairingEndMessage(
  end: BrowserPairingEnd,
  errorCode: string | null | undefined,
  userChromeAllowed: boolean | null,
): BrowserPairingMessage {
  switch (end) {
    case 'approved':
      return userChromeAllowed === false
        ? { tone: 'warn', key: 'connectorDetails.browserPanel.pairing.approvedPolicyOff', suggestsInstall: false }
        : { tone: 'ok', key: 'connectorDetails.browserPanel.pairing.approved', suggestsInstall: false }
    case 'denied':
      return { tone: 'error', key: 'connectorDetails.browserPanel.connectErrors.browser_user_chrome_denied', suggestsInstall: false }
    case 'expired':
    case 'timeout':
      return { tone: 'error', key: 'connectorDetails.browserPanel.connectErrors.browser_user_chrome_pairing_timeout', suggestsInstall: true }
    case 'cancelled':
      return { tone: 'error', key: 'connectorDetails.browserPanel.pairing.failed.cancelled', suggestsInstall: false }
    case 'lost':
      return { tone: 'error', key: 'connectorDetails.browserPanel.pairing.failed.lost', suggestsInstall: false }
    default: {
      const key = (errorCode && PAIRING_FAILURE_KEYS[errorCode]) || 'connectorDetails.browserPanel.pairing.failed.other'
      return { tone: 'error', key, suggestsInstall: errorCode === 'extension_not_pinned' }
    }
  }
}
