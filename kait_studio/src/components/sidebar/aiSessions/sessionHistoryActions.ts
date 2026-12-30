import { SyncAction, SyncTarget, eventBus } from '../../../services/eventBus'
import type { Session } from '../../chat/core/types'
import { normalizeText } from './sessionHistoryModel'

export function upsertSessionById(sessions: Session[], nextSession: Session): Session[] {
  const nextSessionId = normalizeText(nextSession.session_id)
  if (!nextSessionId) return sessions

  const existingIndex = sessions.findIndex((session) => normalizeText(session.session_id) === nextSessionId)
  if (existingIndex === -1) {
    return [nextSession, ...sessions]
  }

  return sessions.map((session, index) => (
    index === existingIndex
      ? { ...session, ...nextSession, session_id: nextSessionId }
      : session
  ))
}

export function patchSessionNameById(
  sessions: Session[],
  sessionId: string,
  nextName: string
): Session[] {
  const normalizedSessionId = normalizeText(sessionId)
  if (!normalizedSessionId) return sessions

  return sessions.map((session) => (
    normalizeText(session.session_id) === normalizedSessionId
      ? { ...session, name: nextName }
      : session
  ))
}

export function patchSessionPinById(
  sessions: Session[],
  sessionId: string,
  isPinned: boolean
): Session[] {
  const normalizedSessionId = normalizeText(sessionId)
  if (!normalizedSessionId) return sessions

  return sessions.map((session) => (
    normalizeText(session.session_id) === normalizedSessionId
      ? { ...session, is_pinned: isPinned }
      : session
  ))
}

export function removeSessionById(sessions: Session[], sessionId: string): Session[] {
  const normalizedSessionId = normalizeText(sessionId)
  if (!normalizedSessionId) return sessions
  return sessions.filter((session) => normalizeText(session.session_id) !== normalizedSessionId)
}

export function notifySessionMutation(
  action: typeof SyncAction.UPDATED | typeof SyncAction.DELETED,
  sessionId: string,
  data: Record<string, unknown> = {}
): void {
  const normalizedSessionId = normalizeText(sessionId)
  if (!normalizedSessionId) return

  eventBus.emit(SyncTarget.SESSIONS, {
    action,
    resource_id: normalizedSessionId,
    eventType: action === SyncAction.DELETED ? 'session_deleted' : 'session_updated',
    timestamp: new Date().toISOString(),
    data: {
      session_id: normalizedSessionId,
      target: SyncTarget.SESSIONS,
      action,
      ...data,
    },
  })
}
