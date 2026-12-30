import { useEffect, useMemo, useState } from 'react'

import apiClient from '../../../api/client'
import { useOwnerScopedStateEvents } from '../../../hooks/useOwnerScopedStateEvents'

type StoreMessages = Record<string, unknown[]>
type StoreSubscriptions = Record<string, { aiInstanceId?: string; lastUpdatedAt?: number }>

interface OwnerScopedHistoryState {
  sessionKey: string
  messages: unknown[]
}

interface UseDebugPanelSessionDataArgs {
  activeSessionKey: string
  chatMessages: unknown[]
  chatMessagesBySession: StoreMessages
  chatSubscriptionOrder: string[]
  chatSubscriptions: StoreSubscriptions
  isCanvasPinned: boolean
  sessionId: string | null
  targetAiId: string
}

const EMPTY_OWNER_SCOPED_MESSAGES: unknown[] = []
const EMPTY_OWNER_SCOPED_HISTORY: OwnerScopedHistoryState = {
  sessionKey: '',
  messages: EMPTY_OWNER_SCOPED_MESSAGES,
}

function isEmptyOwnerScopedHistory(state: OwnerScopedHistoryState): boolean {
  return state.sessionKey === '' && state.messages.length === 0
}

function resetOwnerScopedHistory(prev: OwnerScopedHistoryState): OwnerScopedHistoryState {
  return isEmptyOwnerScopedHistory(prev) ? prev : EMPTY_OWNER_SCOPED_HISTORY
}

function clearOwnerScopedHistoryForSession(
  prev: OwnerScopedHistoryState,
  sessionKey: string
): OwnerScopedHistoryState {
  return prev.sessionKey === sessionKey && prev.messages.length === 0
    ? prev
    : { sessionKey, messages: EMPTY_OWNER_SCOPED_MESSAGES }
}

function normalizeText(value: unknown): string {
  return typeof value === 'string' ? value.trim() : ''
}

function useResolvedScopedSessionKey({
  activeSessionKey,
  chatSubscriptionOrder,
  chatSubscriptions,
  isCanvasPinned,
  sessionId,
  targetAiId,
}: Pick<
  UseDebugPanelSessionDataArgs,
  'activeSessionKey' | 'chatSubscriptionOrder' | 'chatSubscriptions' | 'isCanvasPinned' | 'sessionId' | 'targetAiId'
>) {
  const [ownerScopedSessionId, setOwnerScopedSessionId] = useState('')

  const scopedSessionKey = useMemo(() => {
    if (!isCanvasPinned) return activeSessionKey || sessionId || ''
    if (ownerScopedSessionId) return ownerScopedSessionId

    const orderedSessionKey = chatSubscriptionOrder.find((key) => (
      normalizeText(chatSubscriptions[key]?.aiInstanceId) === targetAiId
    ))
    if (orderedSessionKey) return orderedSessionKey

    const fallbackEntry = Object.entries(chatSubscriptions)
      .filter(([, sub]) => normalizeText(sub?.aiInstanceId) === targetAiId)
      .sort((left, right) => (right[1]?.lastUpdatedAt || 0) - (left[1]?.lastUpdatedAt || 0))[0]

    return fallbackEntry?.[0] || activeSessionKey || sessionId || ''
  }, [
    activeSessionKey,
    chatSubscriptionOrder,
    chatSubscriptions,
    isCanvasPinned,
    ownerScopedSessionId,
    sessionId,
    targetAiId,
  ])

  useEffect(() => {
    setOwnerScopedSessionId('')
  }, [isCanvasPinned, targetAiId])

  useOwnerScopedStateEvents({
    ownerId: isCanvasPinned ? targetAiId : null,
    enabled: isCanvasPinned,
    trackConnected: false,
    onEvent: ({ event, data }) => {
      if (event !== 'session_updated' && event !== 'state_update') return
      const payload = (data && typeof data === 'object' && !Array.isArray(data))
        ? data as Record<string, unknown>
        : null
      const nextSessionId = normalizeText(payload?.session_id)
      if (!nextSessionId) return
      setOwnerScopedSessionId((prev) => (prev === nextSessionId ? prev : nextSessionId))
    },
  })

  return scopedSessionKey
}

function useOwnerScopedHistory(
  chatMessagesBySession: StoreMessages,
  isCanvasPinned: boolean,
  scopedSessionKey: string
) {
  const [ownerScopedHistory, setOwnerScopedHistory] = useState<OwnerScopedHistoryState>(
    EMPTY_OWNER_SCOPED_HISTORY
  )

  useEffect(() => {
    if (!isCanvasPinned) {
      setOwnerScopedHistory(resetOwnerScopedHistory)
      return
    }

    const sessionKey = normalizeText(scopedSessionKey)
    if (!sessionKey) {
      setOwnerScopedHistory(resetOwnerScopedHistory)
      return
    }

    if ((chatMessagesBySession[sessionKey] || EMPTY_OWNER_SCOPED_MESSAGES).length > 0) {
      setOwnerScopedHistory((prev) => clearOwnerScopedHistoryForSession(prev, sessionKey))
      return
    }

    const isPersistedSessionId = !sessionKey.includes(':') && sessionKey !== 'default' && !sessionKey.startsWith('draft-')
    if (!isPersistedSessionId || ownerScopedHistory.sessionKey === sessionKey) {
      setOwnerScopedHistory((prev) => clearOwnerScopedHistoryForSession(prev, sessionKey))
      return
    }

    let cancelled = false
    apiClient.getSessionHistory(sessionKey)
      .then((history) => {
        if (cancelled) return
        setOwnerScopedHistory({
          sessionKey,
          messages: Array.isArray(history) ? history : EMPTY_OWNER_SCOPED_MESSAGES,
        })
      })
      .catch(() => {
        if (cancelled) return
        setOwnerScopedHistory({ sessionKey, messages: EMPTY_OWNER_SCOPED_MESSAGES })
      })

    return () => {
      cancelled = true
    }
  }, [chatMessagesBySession, isCanvasPinned, ownerScopedHistory.sessionKey, scopedSessionKey])

  return ownerScopedHistory
}

export function useDebugPanelSessionData({
  activeSessionKey,
  chatMessages,
  chatMessagesBySession,
  chatSubscriptionOrder,
  chatSubscriptions,
  isCanvasPinned,
  sessionId,
  targetAiId,
}: UseDebugPanelSessionDataArgs): { messages: unknown[]; scopedSessionKey: string } {
  const scopedSessionKey = useResolvedScopedSessionKey({
    activeSessionKey,
    chatSubscriptionOrder,
    chatSubscriptions,
    isCanvasPinned,
    sessionId,
    targetAiId,
  })
  const ownerScopedHistory = useOwnerScopedHistory(chatMessagesBySession, isCanvasPinned, scopedSessionKey)

  const messages = useMemo(() => {
    if (!scopedSessionKey) return chatMessages

    const scopedMessages = chatMessagesBySession[scopedSessionKey] || EMPTY_OWNER_SCOPED_MESSAGES
    if (scopedMessages.length > 0) return scopedMessages

    if (
      isCanvasPinned &&
      ownerScopedHistory.sessionKey === scopedSessionKey &&
      ownerScopedHistory.messages.length > 0
    ) {
      return ownerScopedHistory.messages
    }

    return scopedMessages
  }, [
    chatMessages,
    chatMessagesBySession,
    isCanvasPinned,
    ownerScopedHistory.messages,
    ownerScopedHistory.sessionKey,
    scopedSessionKey,
  ])

  return { messages, scopedSessionKey }
}
