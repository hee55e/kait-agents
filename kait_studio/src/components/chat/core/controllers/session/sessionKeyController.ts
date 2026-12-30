import type { ChatStore, ChatSubscription } from '../../../../../stores/chatStore'
import useStore from '../../../../../stores/useStore'
import { notifyChatRuntimeMutation } from '../../runtime/chatRuntimeStore'
import type { StreamStateEntry } from '../../runtime/useChatCoreSharedRuntime'
import { isSyntheticSubscriptionSessionKey } from '../../session/sessionKeyIdentity'
import { normalizeSessionIdText } from '../../session/sessionTextNormalization'
import type { SessionHistoryCacheStore } from '../../session/sessionHistoryCache'
import type { SessionHistoryOlderPageStateStore } from '../../session/sessionOlderHistoryPageState'
import type { InputInjectionBoundaryRuntimeState } from '../../streaming/inputInjectionBoundary'
import type { StreamTranscriptOwner } from '../../streaming/externalTranscriptOwner'
import { migrateStreamSessionState } from '../../streaming/streamSessionMigration'
import type { TurnOwnershipDebugPayload } from '../../streaming/streamDiagnostics'
import type { CurrentTurnAssistantOwnerResolution } from '../../streaming/currentTurnAssistantOwnerResolution'
import type { HITLRequest, StreamingPhase } from '../../types'

interface ActivateSessionParams {
  sessionKey: string
  sessionId: string | null
  source: 'user_select' | 'reconcile' | 'restore' | 'draft_reset' | 'seed_reconcile'
}

interface SessionKeyMigrationRefs {
  activeSessionKeyRef: { current: string }
  streamingPhaseBySessionRef: { current: Record<string, StreamingPhase> }
  streamBlockBufferRef: { current: { move: (fromKey: string, toKey: string) => void } | null }
  abortControllersRef: { current: Map<string, AbortController> }
  primaryChatStreamOwnersRef: { current: Map<string, Set<symbol>> }
  pendingInputInjectionDrainOwnersRef: { current: Map<string, symbol> }
  historyAbortControllerBySessionRef: { current: Map<string, AbortController> }
  olderHistoryAbortControllerBySessionRef: { current: Map<string, AbortController> }
  executionIdBySessionRef: { current: Map<string, string> }
  externalExecutionSourceBySessionRef: { current: Record<string, 'trigger' | 'delegation'> }
  externalExecutionTranscriptOwnerBySessionRef: { current: Record<string, StreamTranscriptOwner> }
  streamStateBySessionRef: { current: Record<string, StreamStateEntry> }
  streamingContentBySessionRef: { current: Record<string, string> }
  nodeTerminalBySessionRef: { current: Record<string, boolean> }
  inputInjectionBoundaryStateRef: { current: InputInjectionBoundaryRuntimeState }
  lastPendingRuntimeHydrationSignatureBySessionRef: { current: Record<string, string> }
  runtimePendingHydrationInFlightBySessionRef: { current: Set<string> }
  hitlRequestBySessionRef: { current: Record<string, HITLRequest | null> }
  hitlVisibleBySessionRef: { current: Record<string, boolean> }
  settledHitlResumeTokensBySessionRef: { current: Record<string, Set<string>> }
  streamEventFingerprintsBySessionRef: { current: Record<string, Map<string, number>> }
  tokenGridBySessionRef: { current: Record<string, unknown> }
  tokenSessionBySessionRef: { current: Record<string, unknown> }
  pendingCancelBySessionRef: { current: Set<string> }
  pendingReplayStartTimersRef: { current: Map<string, ReturnType<typeof setTimeout>> }
  historyLoadingBySessionRef: { current: Set<string> }
  sessionHistoryCacheRef: { current: SessionHistoryCacheStore }
  olderHistoryPageStateBySessionRef: { current: SessionHistoryOlderPageStateStore }
  voiceTurnSessionByIdRef: { current: Map<string, string> }
}

interface SessionKeyMigrationActions {
  logTurnOwnershipDebug: (payload: TurnOwnershipDebugPayload) => void
  resolveCurrentTurnAssistantOwner: (
    sessionKey?: string | null
  ) => CurrentTurnAssistantOwnerResolution
}

export function executeMoveStreamSessionRefs({
  fromKey,
  toKey,
  refs,
  actions: { logTurnOwnershipDebug, resolveCurrentTurnAssistantOwner },
}: {
  fromKey: string
  toKey: string
  refs: SessionKeyMigrationRefs
  actions: SessionKeyMigrationActions
}): void {
  if (!fromKey || !toKey || fromKey === toKey) return

  logTurnOwnershipDebug({
    sessionKey: fromKey,
    resolvedSessionKey: toKey,
    eventType: 'session_key_migration',
    resolution: resolveCurrentTurnAssistantOwner(fromKey),
    action: 'reuse_current_turn_owner',
    stage: 'session_key_migration_before',
  })

  migrateStreamSessionState({
    fromKey,
    toKey,
    state: {
      activeSessionKeyRef: refs.activeSessionKeyRef,
      streamingPhaseBySession: refs.streamingPhaseBySessionRef.current,
      streamBlockBuffer: refs.streamBlockBufferRef.current,
      abortControllers: refs.abortControllersRef.current,
      primaryChatStreamOwners: refs.primaryChatStreamOwnersRef.current,
      pendingInputInjectionDrainOwners: refs.pendingInputInjectionDrainOwnersRef.current,
      historyAbortControllers: refs.historyAbortControllerBySessionRef.current,
      olderHistoryAbortControllers: refs.olderHistoryAbortControllerBySessionRef.current,
      executionIds: refs.executionIdBySessionRef.current,
      externalExecutionSourceBySession: refs.externalExecutionSourceBySessionRef.current,
      externalExecutionTranscriptOwnerBySession: refs.externalExecutionTranscriptOwnerBySessionRef.current,
      streamStateBySession: refs.streamStateBySessionRef.current,
      streamingContentBySession: refs.streamingContentBySessionRef.current,
      nodeTerminalBySession: refs.nodeTerminalBySessionRef.current,
      inputInjectionBoundaryState: refs.inputInjectionBoundaryStateRef.current,
      lastPendingRuntimeHydrationSignatureBySession:
        refs.lastPendingRuntimeHydrationSignatureBySessionRef.current,
      runtimePendingHydrationInFlight: refs.runtimePendingHydrationInFlightBySessionRef.current,
      hitlRequestBySession: refs.hitlRequestBySessionRef.current,
      hitlVisibleBySession: refs.hitlVisibleBySessionRef.current,
      settledHitlResumeTokensBySession: refs.settledHitlResumeTokensBySessionRef.current,
      streamEventFingerprintsBySession: refs.streamEventFingerprintsBySessionRef.current,
      tokenGridBySession: refs.tokenGridBySessionRef.current,
      tokenSessionBySession: refs.tokenSessionBySessionRef.current,
      pendingCancelSessions: refs.pendingCancelBySessionRef.current,
      pendingReplayStartTimers: refs.pendingReplayStartTimersRef.current,
      historyLoadingSessions: refs.historyLoadingBySessionRef.current,
      sessionHistoryCache: refs.sessionHistoryCacheRef.current,
      olderHistoryPageStateBySession: refs.olderHistoryPageStateBySessionRef.current,
      voiceTurnSessionById: refs.voiceTurnSessionByIdRef.current,
    },
  })

  notifyChatRuntimeMutation({
    type: 'session_key_migration',
    sessionKey: toKey,
    previousSessionKey: fromKey,
  })

  logTurnOwnershipDebug({
    sessionKey: fromKey,
    resolvedSessionKey: toKey,
    eventType: 'session_key_migration',
    resolution: resolveCurrentTurnAssistantOwner(toKey),
    action: 'reuse_current_turn_owner',
    stage: 'session_key_migration_after',
  })
}

export function executeConvergeSessionKeyOwner({
  fromKey,
  toKey,
  options,
  state: { activeSessionKey, sessionId },
  refs: { activeSessionKeyRef, sessionAliasRef },
  actions: {
    syncSessionDataId,
    migrateSessionKey,
    migrateChatSubscriptionKey,
    moveStreamSessionRefs,
    activateSession,
  },
}: {
  fromKey: string
  toKey: string
  options?: { sessionId?: string | null }
  state: { activeSessionKey: string; sessionId: string | null }
  refs: {
    activeSessionKeyRef: { current: string }
    sessionAliasRef: { current: Map<string, string> }
  }
  actions: {
    syncSessionDataId: (nextSessionId: string | null) => void
    migrateSessionKey: ChatStore['migrateSessionKey']
    migrateChatSubscriptionKey: ChatStore['migrateChatSubscriptionKey']
    moveStreamSessionRefs: (fromKey: string, toKey: string) => void
    activateSession: (params: ActivateSessionParams) => void
  }
}): void {
  const normalizedFromKey = typeof fromKey === 'string' ? fromKey.trim() : ''
  const normalizedToKey = typeof toKey === 'string' ? toKey.trim() : ''
  const normalizedSessionId = normalizeSessionIdText(options?.sessionId)

  if (!normalizedFromKey || !normalizedToKey) {
    if (normalizedSessionId && sessionId !== normalizedSessionId) {
      syncSessionDataId(normalizedSessionId)
    }
    return
  }

  const shouldRetargetActiveSession =
    normalizedFromKey !== normalizedToKey && (
      activeSessionKeyRef.current === normalizedFromKey || activeSessionKey === normalizedFromKey
    )

  if (normalizedFromKey !== normalizedToKey) {
    sessionAliasRef.current.set(normalizedFromKey, normalizedToKey)
    migrateSessionKey(normalizedFromKey, normalizedToKey)
    migrateChatSubscriptionKey(normalizedFromKey, normalizedToKey)
    moveStreamSessionRefs(normalizedFromKey, normalizedToKey)
  }

  if (shouldRetargetActiveSession) {
    activateSession({
      sessionKey: normalizedToKey,
      sessionId: normalizedSessionId || sessionId,
      source: 'reconcile',
    })
    return
  }

  if (normalizedSessionId && sessionId !== normalizedSessionId) {
    syncSessionDataId(normalizedSessionId)
  }
}

export function executeReconcileSyntheticSessionKeyForTerminalSync({
  terminalSessionId,
  state: { activeSessionKey, sessionId },
  refs: { activeSessionKeyRef, sessionAliasRef },
  actions: {
    resolveSessionKey,
    migrateSessionKey,
    migrateChatSubscriptionKey,
    moveStreamSessionRefs,
    activateSession,
  },
}: {
  terminalSessionId: string
  state: { activeSessionKey: string; sessionId: string | null }
  refs: {
    activeSessionKeyRef: { current: string }
    sessionAliasRef: { current: Map<string, string> }
  }
  actions: {
    resolveSessionKey: (sessionKey?: string | null) => string
    migrateSessionKey: ChatStore['migrateSessionKey']
    migrateChatSubscriptionKey: ChatStore['migrateChatSubscriptionKey']
    moveStreamSessionRefs: (fromKey: string, toKey: string) => void
    activateSession: (params: ActivateSessionParams) => void
  }
}): string {
  const normalizedSessionId = normalizeSessionIdText(terminalSessionId)
  if (!normalizedSessionId) return ''

  const targetSessionKey = resolveSessionKey(normalizedSessionId)
  if (!targetSessionKey) return normalizedSessionId

  const subscriptionSnapshot = (useStore.getState().chatSubscriptions || {}) as Record<
    string,
    ChatSubscription
  >
  const matchingSyntheticKeys = Object.entries(subscriptionSnapshot)
    .filter(([sessionKey, subscription]) => {
      if (!isSyntheticSubscriptionSessionKey(sessionKey)) return false
      if (sessionKey === targetSessionKey) return false
      return normalizeSessionIdText(subscription?.sessionId) === normalizedSessionId
    })
    .map(([sessionKey]) => sessionKey)

  if (matchingSyntheticKeys.length === 0) {
    return targetSessionKey
  }

  let shouldActivateTargetSession = false
  matchingSyntheticKeys.forEach((syntheticKey) => {
    const syntheticWasActive =
      activeSessionKeyRef.current === syntheticKey || activeSessionKey === syntheticKey
    if (resolveSessionKey(syntheticKey) === targetSessionKey) {
      if (syntheticWasActive) {
        shouldActivateTargetSession = true
      }
      return
    }

    sessionAliasRef.current.set(syntheticKey, targetSessionKey)
    migrateSessionKey(syntheticKey, targetSessionKey)
    migrateChatSubscriptionKey(syntheticKey, targetSessionKey)
    moveStreamSessionRefs(syntheticKey, targetSessionKey)
    if (syntheticWasActive) {
      shouldActivateTargetSession = true
    }
  })

  if (
    shouldActivateTargetSession && (
      activeSessionKey !== targetSessionKey ||
      normalizeSessionIdText(sessionId) !== normalizedSessionId
    )
  ) {
    activateSession({
      sessionKey: targetSessionKey,
      sessionId: normalizedSessionId,
      source: 'reconcile',
    })
  }

  return targetSessionKey
}
