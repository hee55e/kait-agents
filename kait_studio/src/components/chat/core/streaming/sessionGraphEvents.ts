import type { SSEEvent, SSEEventData, Session } from '../types'
import { buildInitializedSession, upsertUpdatedSession } from '../session/sessionList'

interface SessionInitializedContext {
  streamSessionKey: string
  resolvedSessionKey: string
  activeSessionKey: string
  currentSessionId: string | null
  hasSessionAlias: (key: string) => boolean
  setSessionAlias: (from: string, to: string) => void
  migrateSessionKey: (from: string, to: string) => void
  migrateChatSubscriptionKey: (from: string, to: string) => void
  moveStreamSessionRefs: (from: string, to: string) => void
  activateSession: (params: {
    sessionKey: string
    sessionId: string | null
    source: 'reconcile'
  }) => void
  syncSessionDataId: (sessionId: string | null) => void
  setSessions: (updater: (prev: Session[]) => Session[]) => void
}

interface SessionUpdatedContext extends SessionInitializedContext {
  currentSessionId: string | null
}

function resolveSessionId(event: SSEEvent, data?: Record<string, unknown>): string | null {
  const fromData = typeof data?.session_id === 'string' ? data.session_id : null
  if (fromData) return fromData
  const rootValue = (event as SSEEvent & { session_id?: unknown }).session_id
  return typeof rootValue === 'string' ? rootValue : null
}

function isTransientSessionKey(sessionKey: string): boolean {
  const value = String(sessionKey || '').trim()
  if (!value) return true
  return value === 'default' || value.startsWith('draft-')
}

export function handleSessionInitializedEvent(
  event: SSEEvent,
  data: Record<string, unknown> | undefined,
  context: SessionInitializedContext
): boolean {
  const nextSessionId = resolveSessionId(event, data)
  if (!nextSessionId) return false

  if (context.streamSessionKey !== nextSessionId) {
    const alreadyAliased = context.hasSessionAlias(context.streamSessionKey)
    const streamKeyIsTransient = isTransientSessionKey(context.streamSessionKey)
    const hasEstablishedSession = Boolean(context.currentSessionId)
    if (!streamKeyIsTransient && hasEstablishedSession && !alreadyAliased && context.resolvedSessionKey === context.streamSessionKey) {
      return true
    }

    if (!(alreadyAliased && context.resolvedSessionKey === nextSessionId)) {
      if (
        context.resolvedSessionKey &&
        context.resolvedSessionKey !== context.streamSessionKey &&
        context.resolvedSessionKey !== nextSessionId
      ) {
        context.setSessionAlias(context.resolvedSessionKey, nextSessionId)
        context.migrateSessionKey(context.resolvedSessionKey, nextSessionId)
        context.migrateChatSubscriptionKey(context.resolvedSessionKey, nextSessionId)
        context.moveStreamSessionRefs(context.resolvedSessionKey, nextSessionId)
      }
      context.setSessionAlias(context.streamSessionKey, nextSessionId)
      context.migrateSessionKey(context.streamSessionKey, nextSessionId)
      context.migrateChatSubscriptionKey(context.streamSessionKey, nextSessionId)
      context.moveStreamSessionRefs(context.streamSessionKey, nextSessionId)
    }
  }

  if (
    context.activeSessionKey === context.streamSessionKey ||
    context.activeSessionKey === context.resolvedSessionKey
  ) {
    if (
      !context.currentSessionId ||
      isTransientSessionKey(context.activeSessionKey) ||
      context.activeSessionKey === nextSessionId
    ) {
      context.activateSession({
        sessionKey: nextSessionId,
        sessionId: nextSessionId,
        source: 'reconcile',
      })
    }
  }

  const initialized = buildInitializedSession(event, data)
  if (initialized) {
    context.setSessions((prev) => {
      if (prev.some((session) => session.session_id === initialized.session_id)) {
        return prev
      }
      return [initialized, ...prev]
    })
  }

  return true
}

export function handleSessionUpdatedEvent(
  event: SSEEvent,
  data: Record<string, unknown> | undefined,
  context: SessionUpdatedContext
): boolean {
  const nextSessionId = resolveSessionId(event, data)
  if (!nextSessionId) return false

  if (context.streamSessionKey !== nextSessionId) {
    const alreadyAliased = context.hasSessionAlias(context.streamSessionKey)
    const streamKeyIsTransient = isTransientSessionKey(context.streamSessionKey)
    if (!streamKeyIsTransient && context.currentSessionId && !alreadyAliased && context.resolvedSessionKey === context.streamSessionKey) {
      return true
    }

    if (!(alreadyAliased && context.resolvedSessionKey === nextSessionId)) {
      if (
        context.resolvedSessionKey &&
        context.resolvedSessionKey !== context.streamSessionKey &&
        context.resolvedSessionKey !== nextSessionId
      ) {
        context.setSessionAlias(context.resolvedSessionKey, nextSessionId)
        context.migrateSessionKey(context.resolvedSessionKey, nextSessionId)
        context.migrateChatSubscriptionKey(context.resolvedSessionKey, nextSessionId)
        context.moveStreamSessionRefs(context.resolvedSessionKey, nextSessionId)
      }
      context.setSessionAlias(context.streamSessionKey, nextSessionId)
      context.migrateSessionKey(context.streamSessionKey, nextSessionId)
      context.migrateChatSubscriptionKey(context.streamSessionKey, nextSessionId)
      context.moveStreamSessionRefs(context.streamSessionKey, nextSessionId)
    }
  }

  if (
    !context.currentSessionId &&
    (context.activeSessionKey === context.streamSessionKey ||
      context.activeSessionKey === context.resolvedSessionKey)
  ) {
    context.syncSessionDataId(nextSessionId)
  }

  context.setSessions((prev) => upsertUpdatedSession(prev, event, data))
  return true
}

interface HandleSessionGraphEventParams {
  event: SSEEvent
  eventType: string | null | undefined
  data: SSEEventData | undefined
  streamSessionKey: string
  resolvedSessionKey: string
  activeSessionKey: string
  currentSessionId: string | null
  hasSessionAlias: (key: string) => boolean
  setSessionAlias: (from: string, to: string) => void
  migrateSessionKey: (from: string, to: string) => void
  migrateChatSubscriptionKey: (from: string, to: string) => void
  moveStreamSessionRefs: (from: string, to: string) => void
  activateSession: (params: {
    sessionKey: string
    sessionId: string | null
    source: 'reconcile'
  }) => void
  syncSessionDataId: (sessionId: string | null) => void
  setSessions: (updater: (prev: Session[]) => Session[]) => void
  editModeEnabled: boolean
  handleGraphSSEEvent: (
    eventType: string,
    data?: SSEEventData
  ) => void
  handleGraphExecutionEvent: (
    eventType: string,
    data?: SSEEventData
  ) => void
}

export function handleSessionGraphStreamEvent({
  event,
  eventType,
  data,
  streamSessionKey,
  resolvedSessionKey,
  activeSessionKey,
  currentSessionId,
  hasSessionAlias,
  setSessionAlias,
  migrateSessionKey,
  migrateChatSubscriptionKey,
  moveStreamSessionRefs,
  activateSession,
  syncSessionDataId,
  setSessions,
  editModeEnabled,
  handleGraphSSEEvent,
  handleGraphExecutionEvent,
}: HandleSessionGraphEventParams): boolean {
  switch (eventType) {
    case 'session_initialized':
      return handleSessionInitializedEvent(event, data as Record<string, unknown> | undefined, {
        streamSessionKey,
        resolvedSessionKey,
        activeSessionKey,
        currentSessionId,
        hasSessionAlias,
        setSessionAlias,
        migrateSessionKey,
        migrateChatSubscriptionKey,
        moveStreamSessionRefs,
        activateSession,
        syncSessionDataId,
        setSessions,
      })
    case 'session_updated':
      return handleSessionUpdatedEvent(event, data as Record<string, unknown> | undefined, {
        streamSessionKey,
        resolvedSessionKey,
        activeSessionKey,
        currentSessionId,
        hasSessionAlias,
        setSessionAlias,
        migrateSessionKey,
        migrateChatSubscriptionKey,
        moveStreamSessionRefs,
        activateSession,
        syncSessionDataId,
        setSessions,
      })
    case 'graph_node_added':
    case 'graph_node_updated':
    case 'graph_node_removed':
    case 'graph_edge_added':
    case 'graph_edge_removed':
    case 'graph_updated':
      if (editModeEnabled) {
        handleGraphSSEEvent(eventType, data)
      }
      return true
    case 'graph_node_update':
    case 'graph_edge_traversal':
      handleGraphExecutionEvent(eventType, data)
      return true
    default:
      return false
  }
}
