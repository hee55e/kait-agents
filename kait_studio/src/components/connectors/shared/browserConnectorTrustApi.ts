/**
 * The owner's browser pairings behind the user_chrome row (routers/viewport/browser_connector.py).
 *
 * Standard model: the owner approves a browser profile once; KAIT and the extension keep that
 * pairing and reconnect by themselves while KAIT runs. Studio only asks and shows:
 *
 * - [연결]        → POST /viewport/browser/connector/pair: opens the approval page (a code and one
 *                   [허용], no tab list) in the owner's browser and returns at once with the code.
 *                   Studio then polls GET /pairings/{id}; `approved` comes only after the extension
 *                   proved the key. No viewport session is opened afterwards (no second consent).
 * - [연결 해제]   → DELETE /trusts/{id}: effective at once in KAIT; the answer says whether the
 *                   browser confirmed it (delivered_to_browser) and how many AI sessions ended.
 * - [기본으로]    → POST /trusts/{id}/default.
 * - [다시 연결]   → POST /trusts/{id}/resume: the no-approval reconnect page, for a browser whose
 *                   reconnect helper is missing or broken. `opened` is the page launch, not a
 *                   connection; whether it reconnected is the availability read-model.
 *
 * Nothing here carries or stores a ticket, key or token: the backend never sends them to Studio.
 * The on/off of AI use stays BROWSER_CONFIG.allowed_runtimes (browserConnectorPanelStore.ts).
 */
import apiClient from '../../../api/client'
import type { BrowserPairingEnd, UserBrowserFamily } from './browserRuntimeRows'

const CONNECTOR_API = '/viewport/browser/connector'

export interface BrowserPairingStart {
  pairing_id: string
  /** The code the owner compares with the approval page (display-safe; not the ticket). */
  code: string
  browser: UserBrowserFamily
  browser_name: string
  browser_choice: string
  expires_at: string
  expires_in_s: number
}

export type BrowserPairingState = 'waiting' | 'claimed' | 'approved' | 'denied' | 'expired' | 'failed' | 'cancelled'

export interface BrowserPairingStatus {
  pairing_id: string
  state: BrowserPairingState
  trust_id: string | null
  error_code: string | null
  browser: string
}

export interface BrowserTrustRevokeResult {
  revoked: boolean
  delivered_to_browser: boolean
  sessions_ended: number
}

export interface BrowserTrustResumeResult {
  trust_id: string
  opened: boolean
  browser: UserBrowserFamily
  browser_name: string
}

const trustPath = (trustId: string) => `${CONNECTOR_API}/trusts/${encodeURIComponent(trustId)}`

export async function startBrowserPairing(family: UserBrowserFamily): Promise<BrowserPairingStart> {
  const response = await apiClient.post<BrowserPairingStart>(`${CONNECTOR_API}/pair`, { browser: family })
  return response.data
}

export async function fetchBrowserPairingStatus(pairingId: string): Promise<BrowserPairingStatus> {
  const response = await apiClient.get<BrowserPairingStatus>(`${CONNECTOR_API}/pairings/${encodeURIComponent(pairingId)}`)
  return response.data
}

export async function revokeBrowserTrust(trustId: string): Promise<BrowserTrustRevokeResult> {
  const response = await apiClient.delete<BrowserTrustRevokeResult>(trustPath(trustId))
  return response.data
}

export async function makeDefaultBrowserTrust(trustId: string): Promise<void> {
  await apiClient.post(`${trustPath(trustId)}/default`)
}

export async function resumeBrowserTrust(trustId: string): Promise<BrowserTrustResumeResult> {
  const response = await apiClient.post<BrowserTrustResumeResult>(`${trustPath(trustId)}/resume`)
  return response.data
}

// ---- failures ----

export interface ConnectorApiFailure {
  /** HTTP status; null when the request never got an answer. */
  status: number | null
  errorCode: string | null
  message: string | null
  /** recovery.reason (for example hub_unavailable, trust_store_unavailable, cloud_strict). */
  reason: string | null
}

/** The typed detail of a failed connector call ({error_code, message, recovery, side_effect_started}). */
export function readConnectorApiFailure(error: unknown): ConnectorApiFailure {
  const response = (error as { response?: { status?: unknown; data?: { detail?: unknown } } } | null)?.response
  const status = typeof response?.status === 'number' ? response.status : null
  const detail = response?.data?.detail
  if (detail && typeof detail === 'object' && !Array.isArray(detail)) {
    const record = detail as Record<string, unknown>
    const recovery = record.recovery && typeof record.recovery === 'object' ? (record.recovery as Record<string, unknown>) : null
    return {
      status,
      errorCode: typeof record.error_code === 'string' ? record.error_code : null,
      message: typeof record.message === 'string' ? record.message : null,
      reason: typeof recovery?.reason === 'string' ? recovery.reason : null,
    }
  }
  if (typeof detail === 'string') return { status, errorCode: null, message: detail, reason: null }
  return { status, errorCode: null, message: error instanceof Error ? error.message : null, reason: null }
}

// ---- waiting for the owner's [허용] ----

export const PAIRING_POLL_FIRST_MS = 1_000
export const PAIRING_POLL_INTERVAL_MS = 1_500
/**
 * Past the approval window: the hub keeps a request 30 s longer for a late [허용] and then gives the
 * handshake up to 15 s. Studio gives up on its own only after that (with margin for its own poll
 * interval), so the hub's settled answer always comes first.
 */
export const PAIRING_GRACE_MS = 60_000
const DEFAULT_APPROVAL_WINDOW_S = 180

const TERMINAL_STATES: ReadonlySet<BrowserPairingState> = new Set(['approved', 'denied', 'expired', 'failed', 'cancelled'])

export interface BrowserPairingResult {
  end: BrowserPairingEnd
  trustId: string | null
  errorCode: string | null
}

export interface WaitForBrowserPairingOptions {
  /** True once the caller no longer wants the answer (panel closed, a newer request). */
  isCancelled: () => boolean
  /** The open states while the owner decides: `waiting`, then `claimed` once [허용] was pressed. */
  onProgress?: (state: 'waiting' | 'claimed') => void
  fetchStatus?: (pairingId: string) => Promise<BrowserPairingStatus>
  sleep?: (ms: number) => Promise<void>
  now?: () => number
}

const defaultSleep = (ms: number) => new Promise<void>((resolve) => { setTimeout(resolve, ms) })

/**
 * Polls one pairing until the hub settles it. Returns null when cancelled. A network error is
 * retried until the deadline (the answer is unknown, not "failed"); a 404 means the hub no longer
 * knows the request (`lost`). Never reports `approved` on its own: only the hub's state does.
 */
export async function waitForBrowserPairing(
  start: Pick<BrowserPairingStart, 'pairing_id' | 'expires_in_s'>,
  options: WaitForBrowserPairingOptions,
): Promise<BrowserPairingResult | null> {
  const fetchStatus = options.fetchStatus ?? fetchBrowserPairingStatus
  const sleep = options.sleep ?? defaultSleep
  const now = options.now ?? Date.now
  const windowS = Number.isFinite(start.expires_in_s) && start.expires_in_s > 0 ? start.expires_in_s : DEFAULT_APPROVAL_WINDOW_S
  const deadline = now() + windowS * 1000 + PAIRING_GRACE_MS
  let delay = PAIRING_POLL_FIRST_MS
  for (;;) {
    await sleep(delay)
    delay = PAIRING_POLL_INTERVAL_MS
    if (options.isCancelled()) return null
    let status: BrowserPairingStatus | null = null
    try {
      status = await fetchStatus(start.pairing_id)
    } catch (error) {
      if (readConnectorApiFailure(error).status === 404) return { end: 'lost', trustId: null, errorCode: null }
    }
    if (options.isCancelled()) return null
    if (status && TERMINAL_STATES.has(status.state)) {
      return { end: status.state as BrowserPairingEnd, trustId: status.trust_id, errorCode: status.error_code }
    }
    if (status && (status.state === 'waiting' || status.state === 'claimed')) options.onProgress?.(status.state)
    if (now() >= deadline) return { end: 'timeout', trustId: null, errorCode: null }
  }
}
