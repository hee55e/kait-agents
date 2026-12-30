/**
 * Browser viewport control-ownership projection.
 *
 * The removed browser status bar used to surface "which AI controls this
 * browser / authority scope". That signal now lives on the browser *tab*
 * itself (see ViewportTabBar). ChromiumBrowserRenderer projects the backend's
 * authoritative control *subscription* (open/closed, see the control-presence
 * stream) into `instance.state[BROWSER_CONTROL_STATE_KEY]` so the tab — which
 * only has access to `instance.state` and the AI roster — renders it without
 * reaching into the renderer's presence store or re-deriving the lifecycle.
 * The renderer, which owns the presence-store scope key, is the only writer.
 */

export const BROWSER_CONTROL_STATE_KEY = 'browser_control'

export type BrowserController = 'you' | 'ai'

export interface BrowserControlProjection {
  /** Who currently holds the wheel for this browser tab. */
  controller: BrowserController
  /** Operator AI id when an AI controls it; null when the user does. */
  operatorAiId: string | null
  /** True when the AI bridge is live and actively driving right now. */
  live: boolean
}

/** Minimal shape of the backend-authoritative control subscription this projection reads. */
export interface BrowserControlSubscriptionLike {
  state?: unknown
  operator_ai_id?: unknown
}

function normalizeId(value: unknown): string | null {
  const normalized = typeof value === 'string' ? value.trim() : ''
  return normalized.length > 0 ? normalized : null
}

/**
 * Derive who controls the browser tab from the backend-authoritative control
 * subscription — the single source of truth, with no client-side heuristics.
 *
 * The tab reads as "you" by default. It flips to the operator AI only while the
 * subscription is `open` (an AI genuinely holds the browser tool); on `closed`
 * (idle expiry / takeover / session end) or when there is no subscription it
 * returns to "you". Authority ownership alone never triggers it.
 */
export function deriveBrowserControlFromSubscription(
  subscription: BrowserControlSubscriptionLike | null | undefined,
): BrowserControlProjection {
  const isOpen = subscription != null && normalizeId(subscription.state) === 'open'
  const operatorAiId = isOpen ? normalizeId(subscription.operator_ai_id) : null
  const controller: BrowserController = operatorAiId ? 'ai' : 'you'
  return {
    controller,
    operatorAiId,
    live: controller === 'ai',
  }
}

/** Read + validate a control projection previously written into instance.state. */
export function readBrowserControlProjection(
  state: Record<string, unknown> | undefined | null,
): BrowserControlProjection | null {
  const raw = state?.[BROWSER_CONTROL_STATE_KEY]
  if (!raw || typeof raw !== 'object') return null
  const candidate = raw as Partial<BrowserControlProjection>
  if (candidate.controller !== 'ai' && candidate.controller !== 'you') return null
  const operatorAiId = normalizeId(candidate.operatorAiId)
  if (candidate.controller === 'ai' && !operatorAiId) return null
  return {
    controller: candidate.controller,
    operatorAiId: candidate.controller === 'ai' ? operatorAiId : null,
    live: candidate.controller === 'ai' && Boolean(candidate.live),
  }
}

const AUTHORITY_PROFILE_LABEL: Record<string, string> = {
  autonomous_terminal: 'Autonomous',
  collaborative_shell: 'Collaborative',
}
const AUTHORITY_OWNER_LABEL: Record<string, string> = {
  ai_owned: 'AI-owned',
  human_owned: 'Human-owned',
}

/**
 * Compose the compact authority-scope string shown as the tab tooltip — the
 * information the removed status bar's authority pill used to display.
 */
export function formatBrowserAuthorityScope(
  state: Record<string, unknown> | undefined | null,
  controllerName: string,
): string {
  const profile = AUTHORITY_PROFILE_LABEL[String(state?.['authority_profile'] ?? '')]
  const owner = AUTHORITY_OWNER_LABEL[String(state?.['authority_owner_kind'] ?? '')]
  const scope = normalizeId(state?.['owner_profile_id']) ?? normalizeId(state?.['semantic_owner_id'])
  const parts = [`${controllerName} is controlling this browser`]
  const detail = [profile, owner].filter(Boolean).join(' · ')
  if (detail) parts.push(detail)
  if (scope) parts.push(`owner ${scope}`)
  return parts.join(' · ')
}

/** Two-letter initials fallback for an operator without an avatar image. */
export function toControllerInitials(name: string): string {
  const tokens = name.trim().split(/\s+/).filter(Boolean)
  if (tokens.length === 0) return 'AI'
  const initials = tokens.slice(0, 2).map((token) => token[0]?.toUpperCase() || '').join('')
  return initials || 'AI'
}
