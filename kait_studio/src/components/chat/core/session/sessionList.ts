import type { Session, SSEEvent } from '../types'
import { resolveSessionDisplayMessageCount } from '../../utils/sessionMessageCount'

function normalizeAiInstanceId(value: unknown): string {
  return typeof value === 'string' ? value.trim() : ''
}

export function extractSessions(result: unknown): Session[] {
  if (Array.isArray(result)) return result as Session[]
  if (result && typeof result === 'object') {
    const sessions = (result as { sessions?: unknown }).sessions
    if (Array.isArray(sessions)) return sessions as Session[]
  }
  return []
}


export function trimFetchedSessionsPage(
  sessions: Session[],
  pageSize: number
): { page: Session[]; hasMore: boolean } {
  const normalizedPageSize = Number.isFinite(pageSize) ? Math.max(1, Math.floor(pageSize)) : sessions.length
  return {
    page: sessions.slice(0, normalizedPageSize),
    hasMore: sessions.length > normalizedPageSize,
  }
}

export function mergeSessionPages(previous: Session[], nextPage: Session[]): Session[] {
  if (nextPage.length === 0) return previous
  const seen = new Set<string>()
  const merged: Session[] = []

  previous.forEach((session) => {
    const sessionId = typeof session?.session_id === 'string' ? session.session_id.trim() : ''
    if (!sessionId || seen.has(sessionId)) return
    seen.add(sessionId)
    merged.push(session)
  })

  nextPage.forEach((session) => {
    const sessionId = typeof session?.session_id === 'string' ? session.session_id.trim() : ''
    if (!sessionId || seen.has(sessionId)) return
    seen.add(sessionId)
    merged.push(session)
  })

  return merged
}

export function filterSessionsForAI(
  sessions: Session[],
  aiInstanceId: string | null | undefined
): Session[] {
  const normalizedRequestAiInstanceId = normalizeAiInstanceId(aiInstanceId)
  if (!normalizedRequestAiInstanceId) return sessions

  const hasExplicitAiOwnership = sessions.some(
    (session) => normalizeAiInstanceId(session.ai_instance_id).length > 0
  )
  if (!hasExplicitAiOwnership) return sessions

  return sessions.filter(
    (session) => normalizeAiInstanceId(session.ai_instance_id) === normalizedRequestAiInstanceId
  )
}

export function mergeFetchedSessionsWithCurrent(
  previous: Session[],
  fetched: Session[],
  currentSessionId: string | null | undefined,
  options: { preserveCurrentSession?: boolean } = {}
): Session[] {
  if (options.preserveCurrentSession === false) return fetched
  if (!currentSessionId) return fetched
  const existsInFetched = fetched.find((session) => session.session_id === currentSessionId)
  if (existsInFetched) return fetched
  const existingInPrevious = previous.find((session) => session.session_id === currentSessionId)
  if (!existingInPrevious) return fetched
  return [existingInPrevious, ...fetched]
}

/**
 * Pinned sessions stay above the recency order the backend already produced.
 * The backend sorts pin-first; this keeps client-side merges (optimistic pin
 * toggle, SSE updates, preserved current session) aligned with that contract.
 */
export function sortSessionsPinnedFirst(sessions: Session[]): Session[] {
  if (!sessions.some((session) => Boolean(session?.is_pinned))) return sessions
  const pinned = sessions.filter((session) => Boolean(session?.is_pinned))
  const rest = sessions.filter((session) => !session?.is_pinned)
  return [...pinned, ...rest]
}

function resolveSessionIdFromStreamEvent(
  event: SSEEvent,
  data: Record<string, unknown> | undefined
): string | null {
  return (
    (typeof data?.session_id === 'string' ? data.session_id : null) ||
    (typeof (event as SSEEvent & { session_id?: unknown }).session_id === 'string'
      ? ((event as SSEEvent & { session_id?: string }).session_id as string)
      : null)
  )
}

export function buildInitializedSession(
  event: SSEEvent,
  data: Record<string, unknown> | undefined
): Session | null {
  const sessionId = resolveSessionIdFromStreamEvent(event, data)
  if (!sessionId) return null
  return {
    session_id: sessionId,
    name: (typeof data?.name === 'string' ? data.name : undefined),
    message_count: 0,
    display_message_count: 0,
    created_at: new Date().toISOString(),
  }
}

export function upsertUpdatedSession(
  previous: Session[],
  event: SSEEvent,
  data: Record<string, unknown> | undefined
): Session[] {
  const sessionId = resolveSessionIdFromStreamEvent(event, data)
  if (!sessionId) return previous

  const exists = previous.some((session) => session.session_id === sessionId)
  if (exists) {
    const next = previous.map((session) =>
      session.session_id === sessionId
        ? {
            ...session,
            name: (typeof data?.name === 'string' ? data.name : undefined) ?? session.name,
            message_count:
              (typeof data?.message_count === 'number' ? data.message_count : undefined) ??
              session.message_count,
            display_message_count:
              resolveSessionDisplayMessageCount({
                display_message_count:
                  typeof data?.display_message_count === 'number' ? data.display_message_count : undefined,
                message_count:
                  typeof data?.message_count === 'number' ? data.message_count : undefined,
              }) ?? session.display_message_count,
            is_pinned:
              (typeof data?.is_pinned === 'boolean' ? data.is_pinned : undefined) ?? session.is_pinned,
          }
        : session
    )
    return sortSessionsPinnedFirst(next)
  }

  return sortSessionsPinnedFirst([
    {
      session_id: sessionId,
      name: (typeof data?.name === 'string' ? data.name : undefined),
      message_count:
        (typeof data?.message_count === 'number' ? data.message_count : 0) || 0,
      display_message_count:
        resolveSessionDisplayMessageCount({
          display_message_count:
            typeof data?.display_message_count === 'number' ? data.display_message_count : undefined,
          message_count:
            typeof data?.message_count === 'number' ? data.message_count : 0,
        }) ?? 0,
      is_pinned: typeof data?.is_pinned === 'boolean' ? data.is_pinned : false,
      created_at: new Date().toISOString(),
    },
    ...previous,
  ])
}
