export type AiSessionCacheEntry = {
  sessionKey: string
  sessionId: string | null
}

export const aiSessionCache = new Map<string, AiSessionCacheEntry>()

export function generateClientSessionId(): string {
  try {
    if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
      return crypto.randomUUID()
    }
  } catch {
    // Ignore and fall back
  }
  const hex = (len: number): string =>
    Array.from({ length: len }, () => Math.floor(Math.random() * 16).toString(16)).join('')
  return `${hex(8)}-${hex(4)}-4${hex(3)}-${((Math.random() * 4) | 8).toString(16)}${hex(3)}-${hex(12)}`
}

export function normalizeSessionId(sessionKey: string, sessionId: string | null): string | null {
  if (sessionId) return sessionId
  if (!sessionKey) return null
  if (sessionKey.startsWith('draft-') || sessionKey === 'default') return null
  return sessionKey
}
