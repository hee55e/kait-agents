import type { ChatStore } from '../../../../../stores/chatStore'
import {
  cancelExecution,
  cancelSessionExecutions,
} from '../../../utils/streamChat'
import { resolveEffectiveSessionId } from '../../helpers/unloadRecovery'

export interface StopChatExecutionParams {
  state: {
    sessionId: string | null
    interruptMode: string
  }
  refs: {
    abortControllersRef: { current: Map<string, AbortController> }
    sessionAliasRef: { current: Map<string, string> }
    executionIdBySessionRef: { current: Map<string, string> }
    pendingCancelBySessionRef: { current: Set<string> }
  }
  actions: {
    resolveSessionKey: (sessionKey?: string | null) => string
    resolveSubscribedSessionIdForKey: (sessionKey: string) => string | null
    flushPendingStreamBlocksForSession: (sessionKey?: string | null) => void
    convergeSessionKeyOwner: (
      fromKey: string,
      toKey: string,
      options?: { sessionId?: string | null }
    ) => void
    clearPendingReplayStartTimer: (...sessionKeys: Array<string | null | undefined>) => void
    hasActiveVoiceTurn: () => boolean
    cancelActiveVoiceTurn: () => void
    normalizeStaleRuntimeForFreshSend: (sessionKeyHint?: string | null) => void
    clearPendingMessages: (sessionKey?: string | null) => void
    finalizeAssistantTurnForSession: (
      sessionKey?: string | null,
      options?: { eventType?: string | null }
    ) => void
    clearVoiceTurnBindings: (sessionKey?: string | null) => void
    updateChatSubscriptionStatus: ChatStore['updateChatSubscriptionStatus']
    setSessionExecutionActiveCount: (count: number) => void
    markTerminalEventReceivedForSession: (
      sessionKey?: string | null,
      eventType?: string
    ) => void
  }
}

/** Owns local stream stop, session/execution cancellation fallback, and final cleanup. */
export async function executeStopChatExecution({
  state: { sessionId, interruptMode },
  refs: {
    abortControllersRef,
    sessionAliasRef,
    executionIdBySessionRef,
    pendingCancelBySessionRef,
  },
  actions: {
    resolveSessionKey,
    resolveSubscribedSessionIdForKey,
    flushPendingStreamBlocksForSession,
    convergeSessionKeyOwner,
    clearPendingReplayStartTimer,
    hasActiveVoiceTurn,
    cancelActiveVoiceTurn,
    normalizeStaleRuntimeForFreshSend,
    clearPendingMessages,
    finalizeAssistantTurnForSession,
    clearVoiceTurnBindings,
    updateChatSubscriptionStatus,
    setSessionExecutionActiveCount,
    markTerminalEventReceivedForSession,
  },
}: StopChatExecutionParams): Promise<void> {
  const sessionKey = resolveSessionKey()
  const controller = abortControllersRef.current.get(sessionKey)
  const mappedSessionId = sessionAliasRef.current.get(sessionKey)
  const subscribedSessionId = resolveSubscribedSessionIdForKey(sessionKey)
  const stopSessionId = resolveEffectiveSessionId(
    sessionId || subscribedSessionId,
    mappedSessionId,
    sessionKey
  )
  if (controller) {
    flushPendingStreamBlocksForSession(sessionKey)
  }
  const stopSessionKey = resolveSessionKey(stopSessionId || sessionKey)
  if (stopSessionKey !== sessionKey) {
    convergeSessionKeyOwner(sessionKey, stopSessionKey, { sessionId: stopSessionId })
  }
  clearPendingReplayStartTimer(sessionKey, stopSessionKey)

  const stopExecutionId =
    executionIdBySessionRef.current.get(stopSessionKey) ||
    executionIdBySessionRef.current.get(sessionKey)

  const requestRemoteStop = async (): Promise<boolean> => {
    let remoteStopConfirmed = false
    if (stopExecutionId) {
      const cancelResult = await cancelExecution(stopExecutionId)
      remoteStopConfirmed = Boolean(cancelResult?.cancelled)
    }
    if (!remoteStopConfirmed && stopSessionId) {
      pendingCancelBySessionRef.current.add(sessionKey)
      pendingCancelBySessionRef.current.add(stopSessionKey)
      const interruptResult = await cancelSessionExecutions(stopSessionId)
      remoteStopConfirmed = Boolean(interruptResult?.interrupted)
    }
    if (remoteStopConfirmed) {
      pendingCancelBySessionRef.current.delete(sessionKey)
      pendingCancelBySessionRef.current.delete(stopSessionKey)
      markTerminalEventReceivedForSession(sessionKey, 'pipeline_interrupted')
      if (stopSessionKey !== sessionKey) {
        markTerminalEventReceivedForSession(stopSessionKey, 'pipeline_interrupted')
      }
    }
    return remoteStopConfirmed
  }

  if (!controller) {
    if (hasActiveVoiceTurn()) {
      cancelActiveVoiceTurn()
    } else if (!stopExecutionId && !stopSessionId) {
      normalizeStaleRuntimeForFreshSend(sessionKey)
      return
    }

    if (interruptMode === 'cancel') {
      clearPendingMessages(sessionKey)
    }
    finalizeAssistantTurnForSession(sessionKey, { eventType: 'stop_execution' })
    clearVoiceTurnBindings(sessionKey)
    updateChatSubscriptionStatus(sessionKey, 'idle', { notify: false })
    if (stopSessionKey !== sessionKey) {
      updateChatSubscriptionStatus(stopSessionKey, 'idle', { notify: false })
      executionIdBySessionRef.current.delete(stopSessionKey)
    }
    executionIdBySessionRef.current.delete(sessionKey)
    setSessionExecutionActiveCount(0)
    if (interruptMode === 'cancel') {
      executionIdBySessionRef.current.delete(sessionKey)
      executionIdBySessionRef.current.delete(stopSessionKey)
    }
    await requestRemoteStop()
    return
  }

  controller.abort()
  abortControllersRef.current.delete(sessionKey)
  if (stopSessionKey !== sessionKey) {
    abortControllersRef.current.delete(stopSessionKey)
  }

  if (interruptMode === 'cancel') {
    clearPendingMessages(sessionKey)
  }
  finalizeAssistantTurnForSession(sessionKey, { eventType: 'stop_execution' })

  updateChatSubscriptionStatus(sessionKey, 'idle', { notify: false })
  if (stopSessionKey !== sessionKey) {
    updateChatSubscriptionStatus(stopSessionKey, 'idle', { notify: false })
    executionIdBySessionRef.current.delete(stopSessionKey)
  }
  executionIdBySessionRef.current.delete(sessionKey)
  setSessionExecutionActiveCount(0)
  if (interruptMode === 'cancel') {
    executionIdBySessionRef.current.delete(sessionKey)
    executionIdBySessionRef.current.delete(stopSessionKey)
  }
  await requestRemoteStop()
}
