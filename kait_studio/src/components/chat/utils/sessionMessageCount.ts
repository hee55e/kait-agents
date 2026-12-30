export interface SessionMessageCountLike {
  display_message_count?: number
  message_count?: number
}

function normalizeCount(value: unknown): number | null {
  if (typeof value !== 'number' || !Number.isFinite(value)) return null
  return Math.max(0, Math.trunc(value))
}

export function resolveSessionDisplayMessageCount(session: SessionMessageCountLike | null | undefined): number | null {
  if (!session || typeof session !== 'object') return null
  const display = normalizeCount(session.display_message_count)
  if (display !== null) return display
  return normalizeCount(session.message_count)
}
