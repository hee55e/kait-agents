export const DEFAULT_SESSION_KEY = 'default'
export const DRAFT_SESSION_KEY_PREFIX = 'draft-'
export const SYNTHETIC_SUBSCRIPTION_SESSION_KEY_PREFIXES = ['trigger:', 'delegation:'] as const

function normalizeSessionKeyText(value: unknown): string {
  return typeof value === 'string' ? value.trim() : ''
}

function normalizeLowerSessionKeyText(value: unknown): string {
  return normalizeSessionKeyText(value).toLowerCase()
}

export function isDraftSessionKey(sessionKey: unknown): boolean {
  return normalizeLowerSessionKeyText(sessionKey).startsWith(DRAFT_SESSION_KEY_PREFIX)
}

export function isSyntheticSubscriptionSessionKey(sessionKey: unknown): boolean {
  const normalized = normalizeLowerSessionKeyText(sessionKey)
  return SYNTHETIC_SUBSCRIPTION_SESSION_KEY_PREFIXES.some((prefix) =>
    normalized.startsWith(prefix)
  )
}

export function isHydratableSessionHistoryKey(sessionKey: unknown): boolean {
  const normalized = normalizeLowerSessionKeyText(sessionKey)
  if (!normalized) return false
  if (isDraftSessionKey(normalized)) return false
  return !isSyntheticSubscriptionSessionKey(normalized)
}
