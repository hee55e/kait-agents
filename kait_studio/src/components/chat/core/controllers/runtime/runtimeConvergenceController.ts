import type { ChatStore, ChatSubscription } from '../../../../../stores/chatStore'
import useStore from '../../../../../stores/useStore'
import { getExecutionStatus, getSessionRuntimeStatus } from '../../../utils/streamChat'
import type { RuntimeResidue } from '../../../utils/streaming/persistence'
import { isCancelledRequestError } from '../../helpers/constants'
import { toCoreChatMessages } from '../../helpers/checkpointStoreBridge'
import { selectStoreSessionMessages } from '../../helpers/chatStoreSessionSelectors'
import {
  deriveSubscriptionStatusFromExecutionSnapshot,
  isTerminalExecutionSubscriptionStatus,
} from '../../session/sessionExecutionStatusProjection'
import {
  extractPendingInputCountFromExecutionStatus,
  extractPendingInputCountFromRuntimeStatus,
  extractPendingInputInjectionsFromExecutionStatus,
  extractPendingInputInjectionsFromRuntimeStatus,
  extractPendingInputRevisionFromExecutionStatus,
  extractPendingInputRevisionFromRuntimeStatus,
} from '../../session/sessionPendingInputProjection'
import {
  extractActiveExecutionIdsFromRuntimeStatus,
  extractActiveExecutionIdsFromSessionSummary,
  extractRuntimeActiveCountFromRuntimeStatus,
  extractRuntimeActiveCountFromSessionSummary,
  extractRuntimeExecutionSourceFromSessionSummary,
  extractRuntimeStatusExecutionSource,
} from '../../session/sessionRuntimeExecutionProjection'
import { resolveSessionSummaryAiInstanceId } from '../../session/sessionSelectionOwnership'
import { findExistingSubscriptionForSessionSummary } from '../../session/sessionSubscriptionLookup'
import { normalizeViewportText } from '../../session/sessionTextNormalization'
import {
  extractHitlResidueFromExecutionStatus,
  extractHitlResidueFromRuntimeStatus,
  extractPendingHitlRequestFromExecutionStatus,
  extractPendingHitlRequestFromRuntimeStatus,
  extractPendingHitlRequestFromSessionSummary,
} from '../../session/sessionHitlRuntimeProjection'
import {
  mergeHitlRequest,
  toHitlRequestFromActionabilityPayload,
} from '../../session/sessionHitlRequestPolicy'
import {
  extractTerminalSyncSessionId,
  FINAL_TRIGGER_DELIVERY_STATUSES,
  TERMINAL_TRIGGER_EXECUTION_STATUSES,
} from '../../sessionSyncPolicy'
import { isLatestAssistantProseMissing } from '../../session/sessionRuntimeDiagnostics'
import {
  isExternalExecutionSource,
  type ExternalExecutionTarget,
} from '../../streaming/externalExecution'
import {
  resolveEffectiveStreamTranscriptOwner,
  type ScopedExternalTranscriptOwnerOverride,
} from '../../streaming/externalTranscriptOwner'
import { clearStreamTransportActivity } from '../../streaming/streamTransportLiveness'
import type {
  ChatMessage,
  HITLRequest,
  Session,
  SessionListLoadOptions,
  StreamingPhase,
} from '../../types'

type CurrentAI = {
  ai_instance_id?: unknown
  name?: unknown
  profile_image_url?: unknown
} | null | undefined

type AIInstance = {
  ai_instance_id?: string
  name?: unknown
  profile_image_url?: unknown
}

type ChatSubscriptionEntry = ChatSubscription

export interface SelectedSessionRuntimeState {
  sessionId: string
  activeCount: number
  activeExecutionIds: string[]
  executionSource: 'chat' | 'trigger' | 'delegation' | null
  pendingInputCount: number
  pendingInputRevision: number
  pendingInputInjections: Array<Record<string, unknown>>
  hitlActionability: Record<string, unknown> | null
  hitlResidue: Record<string, unknown> | null
  aiInstanceId?: string
  aiName?: string
  profileImageUrl?: string
}

export interface ReconcileSelectedSessionRuntimeStateParams {
  runtimeState: SelectedSessionRuntimeState
  options: {
    previousActiveCount?: number
    sourceLabel: string
  }
  state: {
    sessionId: string | null
    currentAI: CurrentAI
    aiInstances: ReadonlyArray<AIInstance>
    scopedExternalTranscriptOwnerOverride: ScopedExternalTranscriptOwnerOverride
  }
  refs: {
    activeSessionKeyRef: { current: string }
    lastRuntimeActiveCountBySessionRef: { current: Record<string, number> }
    lastPendingRuntimeHydrationSignatureBySessionRef: { current: Record<string, string> }
    hitlRequestBySessionRef: { current: Record<string, HITLRequest | null> }
    hitlVisibleBySessionRef: { current: Record<string, boolean> }
    abortControllersRef: { current: Map<string, AbortController> }
    executionIdBySessionRef: { current: Map<string, string> }
    streamingPhaseBySessionRef: { current: Record<string, StreamingPhase> }
    runtimeSubscriptionBootstrapBySessionRef: { current: Set<string> }
    startExternalExecutionStreamRef: {
      current: ((target: ExternalExecutionTarget) => Promise<void>) | null
    }
    streamTransportActivityBySessionRef: { current: Record<string, number> }
    settledHitlResumeTokensBySessionRef: { current: Record<string, Set<string>> }
    pendingCancelBySessionRef: { current: Set<string> }
  }
  actions: {
    resolveSessionKey: (sessionKey?: string | null) => string
    setSessionExecutionActiveCount: (count: number) => void
    applyRuntimePendingInputInjections: (
      sessionKeyHint: string,
      rawPendingInputInjections: unknown
    ) => boolean
    isHitlResumeTokenSettled: (sessionKey: string, resumeToken: unknown) => boolean
    setHitlForSession: (
      sessionKey: string,
      request: HITLRequest | null,
      visible: boolean
    ) => void
    setHitlResidueForSession: (sessionKey: string, residue: RuntimeResidue | null) => void
    hydratePendingInputInjectionsFromRuntimeStatus: (
      sessionKeyHint: string,
      runtimeState: {
        sessionId: string
        activeExecutionIds: string[]
        pendingInputCount: number
        pendingInputRevision: number
      }
    ) => Promise<void>
    subscribeChatSession: ChatStore['subscribeChatSession']
    hasVisibleStreamingAssistantForSession: (sessionKeyHint: string) => boolean
    setChatLoading: (loading: boolean, sessionKey?: string | null) => void
    setStreamingPhaseForSession: (sessionKey: string, phase: StreamingPhase) => void
    hydrateSessionMessagesIfNeeded: (
      targetSessionId: string,
      options: {
        targetSessionKey?: string | null
        sourceLabel: string
        activeExecutionId?: string | null
      }
    ) => Promise<ChatMessage[] | null>
    updateChatSubscriptionStatus: ChatStore['updateChatSubscriptionStatus']
    finalizeStreamProgressForSession: (sessionKey?: string | null) => void
    hasTerminalEventReceivedForSession: (sessionKey?: string | null) => boolean
    hasDeliveringStreamAttachment: (sessionKey: string) => boolean
    recoverSessionHistoryIfMoreComplete: (
      sessionKey: string,
      options?: {
        allowStreamingLocalAssistant?: boolean
        allowRuntimeFinalityConvergence?: boolean
        deferEqualIncompleteTerminalProjection?: boolean
      }
    ) => Promise<boolean>
  }
}

/**
 * Reconciles one authoritative runtime snapshot into the selected session surface.
 * Transport attachment remains late-bound so runtime convergence never imports a
 * transport controller or creates an ownership cycle.
 */
export async function executeSelectedSessionRuntimeReconciliation({
  runtimeState,
  options,
  state: {
    sessionId,
    currentAI,
    aiInstances,
    scopedExternalTranscriptOwnerOverride,
  },
  refs: {
    activeSessionKeyRef,
    lastRuntimeActiveCountBySessionRef,
    lastPendingRuntimeHydrationSignatureBySessionRef,
    hitlRequestBySessionRef,
    hitlVisibleBySessionRef,
    abortControllersRef,
    executionIdBySessionRef,
    streamingPhaseBySessionRef,
    runtimeSubscriptionBootstrapBySessionRef,
    startExternalExecutionStreamRef,
    streamTransportActivityBySessionRef,
    settledHitlResumeTokensBySessionRef,
    pendingCancelBySessionRef,
  },
  actions: {
    resolveSessionKey,
    setSessionExecutionActiveCount,
    applyRuntimePendingInputInjections,
    isHitlResumeTokenSettled,
    setHitlForSession,
    setHitlResidueForSession,
    hydratePendingInputInjectionsFromRuntimeStatus,
    subscribeChatSession,
    hasVisibleStreamingAssistantForSession,
    setChatLoading,
    setStreamingPhaseForSession,
    hydrateSessionMessagesIfNeeded,
    updateChatSubscriptionStatus,
    finalizeStreamProgressForSession,
    hasTerminalEventReceivedForSession,
    hasDeliveringStreamAttachment,
    recoverSessionHistoryIfMoreComplete,
  },
}: ReconcileSelectedSessionRuntimeStateParams): Promise<boolean> {
  const targetSessionKey = resolveSessionKey(runtimeState.sessionId)
  const currentSessionKey = resolveSessionKey(sessionId || activeSessionKeyRef.current || '')
  if (!targetSessionKey || !currentSessionKey) return false
  if (targetSessionKey !== currentSessionKey) return false

  const previousActiveCount =
    typeof options.previousActiveCount === 'number'
      ? options.previousActiveCount
      : (lastRuntimeActiveCountBySessionRef.current[targetSessionKey] || 0)
  const latestExecutionId =
    runtimeState.activeExecutionIds[runtimeState.activeExecutionIds.length - 1] || ''
  if (runtimeState.pendingInputInjections.length > 0 || runtimeState.pendingInputCount === 0) {
    lastPendingRuntimeHydrationSignatureBySessionRef.current[targetSessionKey] = [
      runtimeState.sessionId,
      latestExecutionId,
      String(runtimeState.pendingInputRevision),
    ].join('|')
  }
  lastRuntimeActiveCountBySessionRef.current[targetSessionKey] = runtimeState.activeCount
  setSessionExecutionActiveCount(runtimeState.activeCount)
  applyRuntimePendingInputInjections(targetSessionKey, runtimeState.pendingInputInjections)

  // Runtime polling projections are intentionally partial. Merge projections
  // for the same capability instead of discarding fields supplied by live SSE.
  const currentHitlRequest = hitlRequestBySessionRef.current[targetSessionKey]
  const projectedRuntimeHitlActionability = toHitlRequestFromActionabilityPayload(
    runtimeState.hitlActionability
  )
  const projectedRuntimeResumeToken =
    typeof projectedRuntimeHitlActionability?.resume_token === 'string'
      ? projectedRuntimeHitlActionability.resume_token.trim()
      : ''
  const isSettledRuntimeHitlReplay = Boolean(
    projectedRuntimeResumeToken &&
    isHitlResumeTokenSettled(targetSessionKey, projectedRuntimeResumeToken)
  )
  const currentHitlResumeToken =
    typeof currentHitlRequest?.resume_token === 'string'
      ? currentHitlRequest.resume_token.trim()
      : ''
  const mergedHitlActionability = isSettledRuntimeHitlReplay
    ? (
        currentHitlResumeToken && currentHitlResumeToken !== projectedRuntimeResumeToken
          ? currentHitlRequest
          : null
      )
    : mergeHitlRequest(currentHitlRequest, projectedRuntimeHitlActionability)
  const nextHitlActionability = mergedHitlActionability
    ? { ...mergedHitlActionability, receivedAt: new Date().toISOString() }
    : null
  setHitlForSession(
    targetSessionKey,
    nextHitlActionability,
    Boolean(nextHitlActionability) && Boolean(hitlVisibleBySessionRef.current[targetSessionKey])
  )
  setHitlResidueForSession(
    targetSessionKey,
    nextHitlActionability ? null : (runtimeState.hitlResidue as RuntimeResidue | null)
  )
  if (runtimeState.pendingInputCount > 0 && runtimeState.pendingInputInjections.length === 0) {
    void hydratePendingInputInjectionsFromRuntimeStatus(targetSessionKey, {
      sessionId: runtimeState.sessionId,
      activeExecutionIds: runtimeState.activeExecutionIds,
      pendingInputCount: runtimeState.pendingInputCount,
      pendingInputRevision: runtimeState.pendingInputRevision,
    })
  }

  const latestEventsUrl = latestExecutionId
    ? `/api/execution/events/${encodeURIComponent(latestExecutionId)}`
    : null
  const latestStatusUrl = latestExecutionId
    ? `/api/execution/status/${encodeURIComponent(latestExecutionId)}`
    : null
  const currentAiInstanceId = typeof currentAI?.ai_instance_id === 'string'
    ? currentAI.ai_instance_id.trim()
    : ''
  const subscriptionSnapshot = (useStore.getState().chatSubscriptions || {}) as Record<
    string,
    ChatSubscriptionEntry
  >
  const existingSubscription = subscriptionSnapshot[targetSessionKey]
  const existingSubscriptionStatus =
    typeof existingSubscription?.status === 'string'
      ? existingSubscription.status.trim().toLowerCase()
      : ''
  const existingRuntimeSource = typeof existingSubscription?.source === 'string'
    ? existingSubscription.source.trim().toLowerCase()
    : ''
  const hitlExecutionId =
    (
      typeof nextHitlActionability?.execution_id === 'string'
        ? nextHitlActionability.execution_id.trim()
        : ''
    ) || latestExecutionId
  const projectedExecutionId = nextHitlActionability ? hitlExecutionId : latestExecutionId
  // External transcript routing belongs to one execution, not the session.
  // Reusing a predecessor's delegation source drops every successor chat token.
  const nextRuntimeSource = projectedExecutionId && existingSubscription?.executionId === projectedExecutionId
    && isExternalExecutionSource(existingRuntimeSource)
    ? existingRuntimeSource
    : (runtimeState.executionSource || 'chat')
  const runtimeAiInstanceId = normalizeViewportText(runtimeState.aiInstanceId)
  const existingAiInstanceId = normalizeViewportText(existingSubscription?.aiInstanceId)
  const resolvedRuntimeAiInstanceId = runtimeAiInstanceId || existingAiInstanceId || currentAiInstanceId
  const runtimeOwnerMeta = resolvedRuntimeAiInstanceId
    ? aiInstances.find((ai) => ai?.ai_instance_id === resolvedRuntimeAiInstanceId)
    : null
  const canReuseExistingRuntimeOwner = Boolean(
    existingAiInstanceId && existingAiInstanceId === resolvedRuntimeAiInstanceId
  )
  const canReuseCurrentAIProfile = Boolean(
    currentAiInstanceId && currentAiInstanceId === resolvedRuntimeAiInstanceId
  )
  const resolvedRuntimeAiName =
    normalizeViewportText(runtimeState.aiName) ||
    (canReuseExistingRuntimeOwner ? normalizeViewportText(existingSubscription?.aiName) : '') ||
    (canReuseCurrentAIProfile ? normalizeViewportText(currentAI?.name) : '') ||
    normalizeViewportText(runtimeOwnerMeta?.name)
  const resolvedRuntimeProfileImageUrl =
    normalizeViewportText(runtimeState.profileImageUrl) ||
    (canReuseExistingRuntimeOwner ? normalizeViewportText(existingSubscription?.profileImageUrl) : '') ||
    (canReuseCurrentAIProfile ? normalizeViewportText(currentAI?.profile_image_url) : '') ||
    normalizeViewportText(runtimeOwnerMeta?.profile_image_url) ||
    null

  // Only 'chat' is a backend declaration (sessions.ts declares it for
  // delegation/trigger). 'activity' is a derived default, so preserving it here
  // would pin the transcript off forever after a migration. Let the resolver
  // recompute that case exactly as before.
  //
  // Declared once, above both transcript-owning branches. The actionable-HITL
  // branch below reads the same declaration; scoping it inside the first branch
  // made that read a ReferenceError at runtime.
  const declaredChatOwner =
    existingSubscription?.transcriptOwner === 'chat' ? ('chat' as const) : null

  // Actionable HITL owns the visible runtime state even when a lagging active
  // counter still reports the execution as running.
  if (
    runtimeState.activeCount > 0 &&
    latestExecutionId &&
    resolvedRuntimeAiInstanceId &&
    !nextHitlActionability
  ) {
    const shouldRenderExternalAsChatTranscript =
      resolveEffectiveStreamTranscriptOwner({
        refOwner: undefined,
        declaredOwner: declaredChatOwner,
        source: nextRuntimeSource,
        resolvedSessionKey: targetSessionKey,
        streamSessionKey: targetSessionKey,
        override: scopedExternalTranscriptOwnerOverride,
      }) === 'chat'
    const nextTranscriptOwner = shouldRenderExternalAsChatTranscript ? 'chat' as const : undefined
    const shouldSyncSubscriptionMeta =
      existingSubscription?.sessionId !== runtimeState.sessionId ||
      existingSubscription?.aiInstanceId !== resolvedRuntimeAiInstanceId ||
      existingSubscription?.executionId !== latestExecutionId ||
      existingSubscription?.eventsUrl !== latestEventsUrl ||
      existingSubscription?.statusUrl !== latestStatusUrl ||
      existingSubscription?.transcriptOwner !== nextTranscriptOwner ||
      existingRuntimeSource !== nextRuntimeSource ||
      existingSubscriptionStatus !== 'streaming' ||
      Boolean(existingSubscription?.notify)
    if (shouldSyncSubscriptionMeta) {
      subscribeChatSession({
        sessionKey: targetSessionKey,
        sessionId: runtimeState.sessionId,
        aiInstanceId: resolvedRuntimeAiInstanceId,
        aiName: resolvedRuntimeAiName || undefined,
        profileImageUrl: resolvedRuntimeProfileImageUrl,
        source: nextRuntimeSource,
        executionId: latestExecutionId,
        eventsUrl: latestEventsUrl,
        statusUrl: latestStatusUrl,
        transcriptOwner: nextTranscriptOwner,
        status: 'streaming',
        notify: false,
      })
    }
    if (!isExternalExecutionSource(nextRuntimeSource) || shouldRenderExternalAsChatTranscript) {
      const hasVisibleStreamingAssistant = hasVisibleStreamingAssistantForSession(targetSessionKey)
      const hasLocallyAttachedStream =
        abortControllersRef.current.has(targetSessionKey) ||
        executionIdBySessionRef.current.has(targetSessionKey)
      if (!hasVisibleStreamingAssistant || !hasLocallyAttachedStream) {
        setChatLoading(true, targetSessionKey)
        const currentPhase = streamingPhaseBySessionRef.current[targetSessionKey]
        if (!currentPhase || currentPhase.phase === 'idle') {
          setStreamingPhaseForSession(targetSessionKey, {
            phase: 'connecting',
            toolName: null,
            processorName: null,
            step: null,
            startTime: Date.now(),
          })
        }
      }
    }
    const locallyAttachedExecutionId = executionIdBySessionRef.current.get(targetSessionKey) || ''
    const shouldBootstrapExecutionStream =
      locallyAttachedExecutionId !== latestExecutionId &&
      (
        !abortControllersRef.current.has(targetSessionKey) ||
        Boolean(locallyAttachedExecutionId)
      ) &&
      !runtimeSubscriptionBootstrapBySessionRef.current.has(targetSessionKey)
    if (shouldBootstrapExecutionStream) {
      void hydrateSessionMessagesIfNeeded(runtimeState.sessionId, {
        targetSessionKey,
        sourceLabel: options.sourceLabel,
        activeExecutionId: latestExecutionId,
      })
      void startExternalExecutionStreamRef.current?.({
        source: nextRuntimeSource,
        sessionKey: targetSessionKey,
        sessionId: runtimeState.sessionId,
        aiInstanceId: resolvedRuntimeAiInstanceId,
        aiName: resolvedRuntimeAiName || undefined,
        profileImageUrl: resolvedRuntimeProfileImageUrl,
        executionId: latestExecutionId,
        executionStatus: 'streaming',
        eventsUrl: latestEventsUrl,
        transcriptOwner: nextTranscriptOwner,
      })
    }
    return true
  }

  if (nextHitlActionability) {
    if (resolvedRuntimeAiInstanceId && hitlExecutionId) {
      const hitlEventsUrl = `/api/execution/events/${encodeURIComponent(hitlExecutionId)}`
      const hitlStatusUrl = `/api/execution/status/${encodeURIComponent(hitlExecutionId)}`
      const nextTranscriptOwner =
        resolveEffectiveStreamTranscriptOwner({
          refOwner: undefined,
          declaredOwner: declaredChatOwner,
          source: nextRuntimeSource,
          resolvedSessionKey: targetSessionKey,
          streamSessionKey: targetSessionKey,
          override: scopedExternalTranscriptOwnerOverride,
        }) === 'chat'
          ? 'chat' as const
          : undefined
      const shouldSyncHitlSubscriptionMeta =
        existingSubscription?.sessionId !== runtimeState.sessionId ||
        existingSubscription?.aiInstanceId !== resolvedRuntimeAiInstanceId ||
        existingSubscription?.executionId !== hitlExecutionId ||
        existingSubscription?.eventsUrl !== hitlEventsUrl ||
        existingSubscription?.statusUrl !== hitlStatusUrl ||
        existingSubscription?.transcriptOwner !== nextTranscriptOwner ||
        existingRuntimeSource !== nextRuntimeSource ||
        existingSubscriptionStatus !== 'hitl' ||
        Boolean(existingSubscription?.notify)
      if (shouldSyncHitlSubscriptionMeta) {
        subscribeChatSession({
          sessionKey: targetSessionKey,
          sessionId: runtimeState.sessionId,
          aiInstanceId: resolvedRuntimeAiInstanceId,
          aiName: resolvedRuntimeAiName || undefined,
          profileImageUrl: resolvedRuntimeProfileImageUrl,
          source: nextRuntimeSource,
          executionId: hitlExecutionId,
          eventsUrl: hitlEventsUrl,
          statusUrl: hitlStatusUrl,
          transcriptOwner: nextTranscriptOwner,
          status: 'hitl',
          notify: false,
        })
      }
      const shouldBootstrapHitlExecutionStream =
        !abortControllersRef.current.has(targetSessionKey) &&
        executionIdBySessionRef.current.get(targetSessionKey) !== hitlExecutionId &&
        !runtimeSubscriptionBootstrapBySessionRef.current.has(targetSessionKey)
      if (shouldBootstrapHitlExecutionStream) {
        void hydrateSessionMessagesIfNeeded(runtimeState.sessionId, {
          targetSessionKey,
          sourceLabel: options.sourceLabel,
          activeExecutionId: hitlExecutionId,
        })
        void startExternalExecutionStreamRef.current?.({
          source: nextRuntimeSource,
          sessionKey: targetSessionKey,
          sessionId: runtimeState.sessionId,
          aiInstanceId: resolvedRuntimeAiInstanceId,
          aiName: resolvedRuntimeAiName || undefined,
          profileImageUrl: resolvedRuntimeProfileImageUrl,
          executionId: hitlExecutionId,
          executionStatus: 'hitl',
          eventsUrl: hitlEventsUrl,
          transcriptOwner: nextTranscriptOwner,
        })
      }
    } else if (existingSubscriptionStatus !== 'hitl') {
      updateChatSubscriptionStatus(targetSessionKey, 'hitl', { notify: false })
    }
    finalizeStreamProgressForSession(targetSessionKey)
    return true
  }

  const hasTerminalEventReceived = hasTerminalEventReceivedForSession(targetSessionKey)
  const shouldReconcileTerminalState = runtimeState.activeCount === 0 && hasTerminalEventReceived
  if (!shouldReconcileTerminalState) {
    if (runtimeState.activeCount === 0) {
      const hasLocallyAttachedStream = hasDeliveringStreamAttachment(targetSessionKey)
      const shouldAttemptMissingTerminalRecovery =
        !hasLocallyAttachedStream && existingSubscriptionStatus === 'streaming'

      if (previousActiveCount > 0 || shouldAttemptMissingTerminalRecovery) {
        void (async () => {
          const recoveredAuthoritativeHistory =
            await recoverSessionHistoryIfMoreComplete(targetSessionKey, {
              allowStreamingLocalAssistant: true,
              allowRuntimeFinalityConvergence: true,
            })

          const stillHasStreamingAssistant = hasVisibleStreamingAssistantForSession(targetSessionKey)
          const stillHasAttachedStream = hasDeliveringStreamAttachment(targetSessionKey)
          if (!recoveredAuthoritativeHistory && (stillHasStreamingAssistant || stillHasAttachedStream)) {
            return
          }

          finalizeStreamProgressForSession(targetSessionKey)
          updateChatSubscriptionStatus(targetSessionKey, 'completed', { notify: false })
        })()
      }
    }
    return true
  }

  const danglingController = abortControllersRef.current.get(targetSessionKey)
  if (danglingController) {
    try {
      danglingController.abort()
    } catch {
      // Ignore abort errors while reconciling runtime completion.
    }
    abortControllersRef.current.delete(targetSessionKey)
  }
  clearStreamTransportActivity(streamTransportActivityBySessionRef.current, targetSessionKey)
  delete settledHitlResumeTokensBySessionRef.current[targetSessionKey]
  executionIdBySessionRef.current.delete(targetSessionKey)
  pendingCancelBySessionRef.current.delete(targetSessionKey)
  finalizeStreamProgressForSession(targetSessionKey)
  updateChatSubscriptionStatus(targetSessionKey, 'completed', { notify: false })
  return true
}

export interface SyncRuntimeSubscriptionsFromSessionSummariesParams {
  sessionSummaries: Session[]
  options?: {
    aiInstanceId?: string | null
    preserveExistingStreamingSubscriptions?: boolean
  }
  state: {
    currentAI: CurrentAI
    aiInstances: ReadonlyArray<AIInstance>
  }
  actions: {
    subscribeChatSession: ChatStore['subscribeChatSession']
    updateChatSubscriptionStatus: ChatStore['updateChatSubscriptionStatus']
  }
}

/** Materializes session-summary runtime facts into the subscription store. */
export function executeRuntimeSubscriptionSummarySync({
  sessionSummaries,
  options,
  state: { currentAI, aiInstances },
  actions: { subscribeChatSession, updateChatSubscriptionStatus },
}: SyncRuntimeSubscriptionsFromSessionSummariesParams): void {
  const requestedAiInstanceId = typeof options?.aiInstanceId === 'string'
    ? options.aiInstanceId.trim()
    : (typeof currentAI?.ai_instance_id === 'string' ? currentAI.ai_instance_id.trim() : '')

  const seenSessionIds = new Set<string>()
  const explicitTerminalStatusBySessionId = new Map<string, 'completed' | 'error'>()

  sessionSummaries.forEach((sessionSummary) => {
    const sessionId = typeof sessionSummary?.session_id === 'string'
      ? sessionSummary.session_id.trim()
      : ''
    if (!sessionId) return
    seenSessionIds.add(sessionId)

    const activeExecutionIds = extractActiveExecutionIdsFromSessionSummary(sessionSummary)
    const activeCount = extractRuntimeActiveCountFromSessionSummary(sessionSummary, activeExecutionIds)
    const latestExecutionId = activeExecutionIds[activeExecutionIds.length - 1] || ''
    const executionSource = extractRuntimeExecutionSourceFromSessionSummary(
      sessionSummary,
      latestExecutionId
    )
    const pendingHitlRequest = extractPendingHitlRequestFromSessionSummary(sessionSummary)
    const executionStatus = typeof sessionSummary.execution_status === 'string'
      ? sessionSummary.execution_status.trim().toLowerCase()
      : ''
    const deliveryStatus = typeof sessionSummary.delivery_status === 'string'
      ? sessionSummary.delivery_status.trim().toLowerCase()
      : ''
    const sessionName = typeof sessionSummary.name === 'string' ? sessionSummary.name.trim() : ''
    const messageCount =
      typeof sessionSummary.message_count === 'number' && Number.isFinite(sessionSummary.message_count)
        ? sessionSummary.message_count
        : undefined
    const subscriptionSnapshot = (useStore.getState().chatSubscriptions || {}) as Record<
      string,
      ChatSubscriptionEntry
    >
    const existingSubscription = findExistingSubscriptionForSessionSummary(
      subscriptionSnapshot,
      sessionId,
      latestExecutionId
    )
    const existingStatus = typeof existingSubscription?.status === 'string'
      ? existingSubscription.status.trim().toLowerCase()
      : ''
    const explicitAiInstanceId = resolveSessionSummaryAiInstanceId(sessionSummary)
    const existingAiInstanceId = normalizeViewportText(existingSubscription?.aiInstanceId)
    const resolvedAiInstanceId = explicitAiInstanceId || existingAiInstanceId
    const isRequestedAISummary = Boolean(
      explicitAiInstanceId && requestedAiInstanceId && explicitAiInstanceId === requestedAiInstanceId
    )
    if (explicitAiInstanceId && requestedAiInstanceId && !isRequestedAISummary) return

    const aiMeta = resolvedAiInstanceId
      ? aiInstances.find((ai) => ai?.ai_instance_id === resolvedAiInstanceId)
      : null
    const canReuseExistingAIProfile = Boolean(
      existingAiInstanceId && existingAiInstanceId === resolvedAiInstanceId
    )
    const resolvedAiName =
      normalizeViewportText((sessionSummary as Record<string, unknown>).ai_name) ||
      (canReuseExistingAIProfile ? normalizeViewportText(existingSubscription?.aiName) : '') ||
      normalizeViewportText(aiMeta?.name)
    const profileImageUrl =
      normalizeViewportText((sessionSummary as Record<string, unknown>).profile_image_url) ||
      (canReuseExistingAIProfile ? normalizeViewportText(existingSubscription?.profileImageUrl) : '') ||
      normalizeViewportText(aiMeta?.profile_image_url) ||
      null
    const shouldMaterializePendingSubscription =
      executionStatus === 'queued' || deliveryStatus === 'pending'
    const hasExplicitTerminalDeliveryStatus = FINAL_TRIGGER_DELIVERY_STATUSES.has(
      deliveryStatus as 'pending' | 'persisted' | 'failed'
    )
    const hasExplicitTerminalExecutionStatus = TERMINAL_TRIGGER_EXECUTION_STATUSES.has(
      executionStatus as 'completed' | 'error' | 'hitl'
    )
    const explicitTerminalStatus =
      executionStatus === 'error' || deliveryStatus === 'failed'
        ? 'error'
        : (hasExplicitTerminalDeliveryStatus || hasExplicitTerminalExecutionStatus)
          ? 'completed'
          : null
    if (explicitTerminalStatus) {
      explicitTerminalStatusBySessionId.set(sessionId, explicitTerminalStatus)
    }

    const shouldMaterializeActiveSubscription =
      activeCount > 0 ||
      Boolean(pendingHitlRequest) ||
      executionStatus === 'hitl' ||
      shouldMaterializePendingSubscription

    if (shouldMaterializeActiveSubscription) {
      if (!resolvedAiInstanceId) return
      subscribeChatSession({
        sessionKey: sessionId,
        sessionId,
        sessionName: sessionName || null,
        aiInstanceId: resolvedAiInstanceId,
        aiName: resolvedAiName || undefined,
        profileImageUrl,
        source: executionSource || 'chat',
        executionId: latestExecutionId || undefined,
        eventsUrl: latestExecutionId
          ? `/api/execution/events/${encodeURIComponent(latestExecutionId)}`
          : null,
        statusUrl: latestExecutionId
          ? `/api/execution/status/${encodeURIComponent(latestExecutionId)}`
          : null,
        status: pendingHitlRequest || executionStatus === 'hitl' ? 'hitl' : 'streaming',
        executionStatus: pendingHitlRequest || executionStatus === 'hitl'
          ? 'hitl'
          : (executionStatus === 'queued' ? 'queued' : 'streaming'),
        deliveryStatus: deliveryStatus
          ? deliveryStatus as 'pending' | 'persisted' | 'failed'
          : undefined,
        messageCount,
        notify: false,
      })
      return
    }

    if (
      options?.preserveExistingStreamingSubscriptions &&
      (existingStatus === 'streaming' || existingStatus === 'hitl')
    ) {
      return
    }
    if (existingSubscription && resolvedAiInstanceId) {
      const currentExistingAiInstanceId = normalizeViewportText(existingSubscription.aiInstanceId)
      const existingAiName = normalizeViewportText(existingSubscription.aiName)
      const existingProfileImageUrl = normalizeViewportText(existingSubscription.profileImageUrl)
      const existingSessionName = normalizeViewportText(existingSubscription.sessionName)
      const shouldSyncExistingSubscriptionOwner =
        currentExistingAiInstanceId !== resolvedAiInstanceId ||
        (Boolean(resolvedAiName) && existingAiName !== resolvedAiName) ||
        (Boolean(profileImageUrl) && existingProfileImageUrl !== profileImageUrl) ||
        (Boolean(sessionName) && existingSessionName !== sessionName)

      if (shouldSyncExistingSubscriptionOwner) {
        subscribeChatSession({
          sessionKey: sessionId,
          sessionId,
          sessionName: sessionName || existingSubscription.sessionName || null,
          aiInstanceId: resolvedAiInstanceId,
          aiName: resolvedAiName || undefined,
          profileImageUrl,
          source: typeof existingSubscription.source === 'string'
            ? existingSubscription.source
            : undefined,
          executionId: typeof existingSubscription.executionId === 'string'
            ? existingSubscription.executionId
            : undefined,
          eventsUrl: typeof existingSubscription.eventsUrl === 'string'
            ? existingSubscription.eventsUrl
            : null,
          statusUrl: typeof existingSubscription.statusUrl === 'string'
            ? existingSubscription.statusUrl
            : null,
          status: typeof existingSubscription.status === 'string'
            ? existingSubscription.status
            : undefined,
          executionStatus: executionStatus
            ? executionStatus as 'queued' | 'streaming' | 'hitl' | 'completed' | 'error'
            : undefined,
          deliveryStatus: deliveryStatus
            ? deliveryStatus as 'pending' | 'persisted' | 'failed'
            : undefined,
          messageCount,
          notify: Boolean(existingSubscription.notify),
        })
      }
    }
  })

  if (!options?.preserveExistingStreamingSubscriptions) {
    const currentSubscriptions = (useStore.getState().chatSubscriptions || {}) as Record<
      string,
      ChatSubscriptionEntry
    >
    Object.entries(currentSubscriptions).forEach(([sessionKey, subscription]) => {
      const normalizedSessionId = typeof subscription?.sessionId === 'string'
        ? subscription.sessionId.trim()
        : ''
      if (!normalizedSessionId || !seenSessionIds.has(normalizedSessionId)) return

      const explicitTerminalStatus = explicitTerminalStatusBySessionId.get(normalizedSessionId)
      if (!explicitTerminalStatus) return

      const normalizedStatus = typeof subscription?.status === 'string'
        ? subscription.status.trim().toLowerCase()
        : ''
      if (normalizedStatus !== 'streaming' && normalizedStatus !== 'hitl') return
      updateChatSubscriptionStatus(sessionKey, explicitTerminalStatus, { notify: false })
    })
  }
}


const RUNTIME_CONVERGENCE_POLL_MS = 1500
const TERMINAL_SESSION_SYNC_RETRY_DELAY_MS = 200
const TERMINAL_SESSION_SYNC_MAX_ATTEMPTS = 20

type EffectCleanup = (() => void) | void

export interface RunTerminalSessionSyncEffectParams {
  state: {
    enableSessionSelector: boolean
    isScopedRuntime: boolean
    sessionSyncVersion: number
    lastSessionSyncEventData: unknown
    currentAiInstanceId?: string | null
  }
  refs: {
    handledTerminalSessionSyncVersionBySessionRef: { current: Record<string, number> }
    pendingTerminalSessionSyncVersionBySessionRef: { current: Record<string, number> }
    terminalSessionSyncRetryAttemptsBySessionRef: { current: Record<string, number> }
    terminalSessionSyncRetryTimersBySessionRef: {
      current: Record<string, ReturnType<typeof setTimeout>>
    }
    historyLoadingBySessionRef: { current: Set<string> }
    coreMessageCacheRef: { current: WeakMap<object, ChatMessage> }
  }
  actions: {
    reconcileSyntheticSessionKeyForTerminalSync: (terminalSessionId: string) => string
    hasActiveSessionRuntimeStreamGate: (sessionKey?: string | null) => boolean
    recoverSessionHistoryIfMoreComplete: (
      sessionKey: string,
      options?: {
        allowStreamingLocalAssistant?: boolean
        allowRuntimeFinalityConvergence?: boolean
        deferEqualIncompleteTerminalProjection?: boolean
      }
    ) => Promise<boolean>
  }
}

/** Owns terminal persisted-history convergence and its bounded retry scheduler. */
export function runTerminalSessionSyncEffect({
  state: {
    enableSessionSelector,
    isScopedRuntime,
    sessionSyncVersion,
    lastSessionSyncEventData,
    currentAiInstanceId,
  },
  refs: {
    handledTerminalSessionSyncVersionBySessionRef,
    pendingTerminalSessionSyncVersionBySessionRef,
    terminalSessionSyncRetryAttemptsBySessionRef,
    terminalSessionSyncRetryTimersBySessionRef,
    historyLoadingBySessionRef,
    coreMessageCacheRef,
  },
  actions: {
    reconcileSyntheticSessionKeyForTerminalSync,
    hasActiveSessionRuntimeStreamGate,
    recoverSessionHistoryIfMoreComplete,
  },
}: RunTerminalSessionSyncEffectParams): void {
  if (!enableSessionSelector || isScopedRuntime || sessionSyncVersion <= 0) return

  const terminalSessionId = extractTerminalSyncSessionId(
    lastSessionSyncEventData,
    currentAiInstanceId
  )
  if (!terminalSessionId) return

  const targetSessionKey = reconcileSyntheticSessionKeyForTerminalSync(terminalSessionId)
  if (!targetSessionKey) return
  if (handledTerminalSessionSyncVersionBySessionRef.current[targetSessionKey] === sessionSyncVersion) {
    return
  }

  const previousPendingVersion =
    pendingTerminalSessionSyncVersionBySessionRef.current[targetSessionKey] || 0
  const previousHandledVersion =
    handledTerminalSessionSyncVersionBySessionRef.current[targetSessionKey] || 0
  if (sessionSyncVersion > Math.max(previousPendingVersion, previousHandledVersion)) {
    terminalSessionSyncRetryAttemptsBySessionRef.current[targetSessionKey] = 0
  }
  pendingTerminalSessionSyncVersionBySessionRef.current[targetSessionKey] = Math.max(
    previousPendingVersion,
    sessionSyncVersion
  )

  const clearTerminalSessionSyncRetryTimer = (): void => {
    const timer = terminalSessionSyncRetryTimersBySessionRef.current[targetSessionKey]
    if (!timer) return
    clearTimeout(timer)
    delete terminalSessionSyncRetryTimersBySessionRef.current[targetSessionKey]
  }

  const scheduleTerminalSessionSyncRetry = (attempt: () => void): void => {
    if (terminalSessionSyncRetryTimersBySessionRef.current[targetSessionKey]) return
    terminalSessionSyncRetryTimersBySessionRef.current[targetSessionKey] = setTimeout(() => {
      delete terminalSessionSyncRetryTimersBySessionRef.current[targetSessionKey]
      attempt()
    }, TERMINAL_SESSION_SYNC_RETRY_DELAY_MS)
  }

  const readLocalMessages = (): ChatMessage[] => toCoreChatMessages(
    selectStoreSessionMessages(useStore.getState(), targetSessionKey),
    coreMessageCacheRef.current
  )

  const hasIncompleteLocalTerminalProjection = (): boolean => readLocalMessages().some(
    (message) => {
      if (message.role !== 'assistant') return false
      if (message.isStreaming === true) return true
      const projection = message.metadata?.current_turn_projection
      return projection?.state === 'finalizing' && projection.committed !== true
    }
  )

  const attemptTerminalSessionHistorySync = (): void => {
    const pendingVersion =
      pendingTerminalSessionSyncVersionBySessionRef.current[targetSessionKey] || 0
    const handledVersion =
      handledTerminalSessionSyncVersionBySessionRef.current[targetSessionKey] || 0
    if (!pendingVersion || handledVersion >= pendingVersion) {
      delete pendingTerminalSessionSyncVersionBySessionRef.current[targetSessionKey]
      clearTerminalSessionSyncRetryTimer()
      return
    }

    if (
      hasActiveSessionRuntimeStreamGate(targetSessionKey) ||
      historyLoadingBySessionRef.current.has(targetSessionKey)
    ) {
      scheduleTerminalSessionSyncRetry(attemptTerminalSessionHistorySync)
      return
    }

    const syncVersionToHandle = pendingVersion
    handledTerminalSessionSyncVersionBySessionRef.current[targetSessionKey] = syncVersionToHandle
    delete pendingTerminalSessionSyncVersionBySessionRef.current[targetSessionKey]
    clearTerminalSessionSyncRetryTimer()
    historyLoadingBySessionRef.current.add(targetSessionKey)

    void (async () => {
      let converged = false
      let retryableFailure = false
      try {
        const failedAttempts =
          terminalSessionSyncRetryAttemptsBySessionRef.current[targetSessionKey] || 0
        converged = await recoverSessionHistoryIfMoreComplete(targetSessionKey, {
          allowStreamingLocalAssistant: true,
          deferEqualIncompleteTerminalProjection:
            failedAttempts < TERMINAL_SESSION_SYNC_MAX_ATTEMPTS - 1,
        })
        const latestMessages = readLocalMessages()
        const latestAssistantProseMissing = isLatestAssistantProseMissing(latestMessages)
        if (converged && latestAssistantProseMissing) converged = false
        retryableFailure = !converged && (
          hasIncompleteLocalTerminalProjection() || latestAssistantProseMissing
        )
      } catch (error) {
        retryableFailure = true
        if (!isCancelledRequestError(error)) {
          console.error('[ChatCore] Failed to sync terminal session history:', error)
        }
      } finally {
        historyLoadingBySessionRef.current.delete(targetSessionKey)

        if (converged) {
          delete terminalSessionSyncRetryAttemptsBySessionRef.current[targetSessionKey]
        } else if (retryableFailure) {
          const nextAttempt =
            (terminalSessionSyncRetryAttemptsBySessionRef.current[targetSessionKey] || 0) + 1
          terminalSessionSyncRetryAttemptsBySessionRef.current[targetSessionKey] = nextAttempt
          if (nextAttempt < TERMINAL_SESSION_SYNC_MAX_ATTEMPTS) {
            if (
              handledTerminalSessionSyncVersionBySessionRef.current[targetSessionKey] ===
              syncVersionToHandle
            ) {
              delete handledTerminalSessionSyncVersionBySessionRef.current[targetSessionKey]
            }
            pendingTerminalSessionSyncVersionBySessionRef.current[targetSessionKey] = Math.max(
              pendingTerminalSessionSyncVersionBySessionRef.current[targetSessionKey] || 0,
              syncVersionToHandle
            )
          }
        }

        if (
          (pendingTerminalSessionSyncVersionBySessionRef.current[targetSessionKey] || 0) >
          (handledTerminalSessionSyncVersionBySessionRef.current[targetSessionKey] || 0)
        ) {
          scheduleTerminalSessionSyncRetry(attemptTerminalSessionHistorySync)
        }
      }
    })()
  }

  attemptTerminalSessionHistorySync()
}

export interface SetupSelectedSessionRuntimeBootstrapParams {
  state: {
    enableSessionSelector: boolean
    sessionId: string | null
    isScopedRuntime: boolean
    currentAI: CurrentAI
  }
  refs: {
    abortControllersRef: { current: Map<string, AbortController> }
    executionIdBySessionRef: { current: Map<string, string> }
    runtimeSubscriptionBootstrapBySessionRef: { current: Set<string> }
  }
  actions: {
    setSessionExecutionActiveCount: (count: number) => void
    resolveSessionKey: (sessionKey?: string | null) => string
    hydrateSessionMessagesIfNeeded: (
      targetSessionId: string,
      options: {
        targetSessionKey?: string | null
        sourceLabel: string
        activeExecutionId?: string | null
      }
    ) => Promise<ChatMessage[] | null>
    hasActiveSessionRuntimeStreamGate: (sessionKey?: string | null) => boolean
    shouldPreserveSessionLiveProjection: (sessionKey?: string | null) => boolean
    reconcileSelectedSessionRuntimeState: (
      runtimeState: SelectedSessionRuntimeState,
      options: { previousActiveCount?: number; sourceLabel: string }
    ) => Promise<boolean>
  }
}

/** Starts selected-session history hydration and runtime reattachment. */
export function setupSelectedSessionRuntimeBootstrap({
  state: { enableSessionSelector, sessionId, isScopedRuntime, currentAI },
  refs: {
    abortControllersRef,
    executionIdBySessionRef,
    runtimeSubscriptionBootstrapBySessionRef,
  },
  actions: {
    setSessionExecutionActiveCount,
    resolveSessionKey,
    hydrateSessionMessagesIfNeeded,
    hasActiveSessionRuntimeStreamGate,
    shouldPreserveSessionLiveProjection,
    reconcileSelectedSessionRuntimeState,
  },
}: SetupSelectedSessionRuntimeBootstrapParams): EffectCleanup {
  if (!enableSessionSelector) return
  const normalizedSessionId = typeof sessionId === 'string' ? sessionId.trim() : ''
  if (!normalizedSessionId) {
    setSessionExecutionActiveCount(0)
    return
  }

  let disposed = false
  const bootstrapRuntimeState = async (): Promise<void> => {
    const targetSessionKey = resolveSessionKey(normalizedSessionId)
    if (!targetSessionKey) return

    let historyHydrationPromise: Promise<ChatMessage[] | null> | null = null
    const ensureDurableHistoryHydrated = (
      activeExecutionId?: string,
    ): Promise<ChatMessage[] | null> => {
      historyHydrationPromise ??= hydrateSessionMessagesIfNeeded(normalizedSessionId, {
        targetSessionKey,
        sourceLabel: isScopedRuntime
          ? 'scoped selected session history'
          : 'externally selected session history',
        activeExecutionId,
      })
      return historyHydrationPromise
    }
    if (
      !hasActiveSessionRuntimeStreamGate(targetSessionKey) &&
      !shouldPreserveSessionLiveProjection(targetSessionKey)
    ) {
      void ensureDurableHistoryHydrated()
    }

    let status: Awaited<ReturnType<typeof getSessionRuntimeStatus>>
    try {
      status = await getSessionRuntimeStatus(normalizedSessionId)
    } catch (error) {
      if (historyHydrationPromise) await historyHydrationPromise
      if (!disposed && !isCancelledRequestError(error)) {
        console.error('[ChatCore] Failed to discover selected session runtime state:', error)
      }
      return
    }
    if (disposed) return

    const activeExecutionIds = extractActiveExecutionIdsFromRuntimeStatus(status)
    const nextCount = extractRuntimeActiveCountFromRuntimeStatus(status, activeExecutionIds)
    const latestExecutionId = activeExecutionIds[activeExecutionIds.length - 1] || ''
    const executionSource = extractRuntimeStatusExecutionSource(status, latestExecutionId)
    const pendingInputInjections = extractPendingInputInjectionsFromRuntimeStatus(status)
    const pendingHitlRequest = extractPendingHitlRequestFromRuntimeStatus(status)
    const hitlResidue = extractHitlResidueFromRuntimeStatus(status)
    const pendingInputCount = extractPendingInputCountFromRuntimeStatus(
      status,
      pendingInputInjections.length
    )
    const pendingInputRevision = extractPendingInputRevisionFromRuntimeStatus(status)
    const runtimeState: SelectedSessionRuntimeState = {
      sessionId: normalizedSessionId,
      activeCount: nextCount,
      activeExecutionIds,
      executionSource,
      pendingInputCount,
      pendingInputRevision,
      pendingInputInjections,
      hitlActionability: pendingHitlRequest,
      hitlResidue,
    }

    if (nextCount <= 0 || !latestExecutionId) {
      setSessionExecutionActiveCount(nextCount)
      await ensureDurableHistoryHydrated()
      if (disposed) return
      await reconcileSelectedSessionRuntimeState(runtimeState, {
        sourceLabel: 'session bootstrap hitl recovery',
      })
      return
    }

    const currentAiInstanceId = typeof currentAI?.ai_instance_id === 'string'
      ? currentAI.ai_instance_id.trim()
      : ''
    if (!currentAiInstanceId) return
    if (
      abortControllersRef.current.has(targetSessionKey) ||
      executionIdBySessionRef.current.get(targetSessionKey) === latestExecutionId ||
      runtimeSubscriptionBootstrapBySessionRef.current.has(targetSessionKey)
    ) {
      return
    }

    runtimeSubscriptionBootstrapBySessionRef.current.add(targetSessionKey)
    try {
      await ensureDurableHistoryHydrated(latestExecutionId)
      if (disposed) return
      await reconcileSelectedSessionRuntimeState(runtimeState, {
        sourceLabel: 'session bootstrap runtime resubscribe',
      })
    } finally {
      runtimeSubscriptionBootstrapBySessionRef.current.delete(targetSessionKey)
    }
  }

  void bootstrapRuntimeState()
  return () => {
    disposed = true
  }
}

export interface SetupRuntimeResumeRefreshParams {
  enableSessionSelector: boolean
  loadSessions: (options?: SessionListLoadOptions) => Promise<void>
}

/** Registers browser resume signals that refresh materialized runtime summaries. */
export function setupRuntimeResumeRefresh({
  enableSessionSelector,
  loadSessions,
}: SetupRuntimeResumeRefreshParams): EffectCleanup {
  if (!enableSessionSelector) return
  if (typeof window === 'undefined' || typeof document === 'undefined') return

  let resumeRefreshInFlight = false
  const refreshRuntimeProjection = (): void => {
    if (resumeRefreshInFlight) return
    resumeRefreshInFlight = true
    void (async () => {
      try {
        await loadSessions({ background: true })
      } catch (error) {
        if (!isCancelledRequestError(error)) {
          console.error('[ChatCore] Failed to refresh runtime subscriptions after resume:', error)
        }
      } finally {
        resumeRefreshInFlight = false
      }
    })()
  }

  const onVisibilityChange = (): void => {
    if (document.hidden) return
    refreshRuntimeProjection()
  }
  const onPageShow = (): void => refreshRuntimeProjection()
  const onFocus = (): void => refreshRuntimeProjection()
  const onOnline = (): void => refreshRuntimeProjection()

  window.addEventListener('pageshow', onPageShow)
  window.addEventListener('focus', onFocus)
  window.addEventListener('online', onOnline)
  document.addEventListener('visibilitychange', onVisibilityChange)

  return () => {
    window.removeEventListener('pageshow', onPageShow)
    window.removeEventListener('focus', onFocus)
    window.removeEventListener('online', onOnline)
    document.removeEventListener('visibilitychange', onVisibilityChange)
  }
}

export interface SetupSelectedSessionRuntimePollParams {
  state: {
    enableSessionSelector: boolean
    sessionId: string | null
    chatSubscriptionsRecord: Record<string, ChatSubscription>
    sessionExecutionActiveCount: number
    chatLoading: boolean
  }
  refs: {
    executionIdBySessionRef: { current: Map<string, string> }
  }
  actions: {
    resolveSessionKey: (sessionKey?: string | null) => string
    hasDeliveringStreamTransport: (sessionKey: string) => boolean
    reconcileSelectedSessionRuntimeState: (
      runtimeState: SelectedSessionRuntimeState,
      options: { previousActiveCount?: number; sourceLabel: string }
    ) => Promise<boolean>
  }
}

/** Installs recovery-only selected-session runtime polling. */
export function setupSelectedSessionRuntimePoll({
  state: {
    enableSessionSelector,
    sessionId,
    chatSubscriptionsRecord,
    sessionExecutionActiveCount,
    chatLoading,
  },
  refs: { executionIdBySessionRef },
  actions: {
    resolveSessionKey,
    hasDeliveringStreamTransport,
    reconcileSelectedSessionRuntimeState,
  },
}: SetupSelectedSessionRuntimePollParams): EffectCleanup {
  if (!enableSessionSelector) return
  const normalizedSessionId = typeof sessionId === 'string' ? sessionId.trim() : ''
  if (!normalizedSessionId) return

  const targetSessionKey = resolveSessionKey(normalizedSessionId)
  if (!targetSessionKey) return
  const subscription = chatSubscriptionsRecord[targetSessionKey]
  const subscriptionStatus = typeof subscription?.status === 'string'
    ? subscription.status.trim().toLowerCase()
    : ''
  const shouldPollSelectedRuntime =
    sessionExecutionActiveCount > 0 ||
    chatLoading ||
    executionIdBySessionRef.current.has(targetSessionKey) ||
    subscriptionStatus === 'streaming' ||
    subscriptionStatus === 'hitl'
  if (!shouldPollSelectedRuntime) return

  let disposed = false
  let timerId: ReturnType<typeof setTimeout> | null = null
  let inFlight = false

  const scheduleNext = (): void => {
    if (disposed) return
    timerId = setTimeout(() => {
      void runPoll()
    }, RUNTIME_CONVERGENCE_POLL_MS)
  }

  const runPoll = async (): Promise<void> => {
    if (disposed || inFlight) return
    if (hasDeliveringStreamTransport(targetSessionKey)) {
      scheduleNext()
      return
    }
    inFlight = true
    try {
      const status = await getSessionRuntimeStatus(normalizedSessionId)
      if (disposed || !status) return
      const activeExecutionIds = extractActiveExecutionIdsFromRuntimeStatus(status)
      const nextCount = extractRuntimeActiveCountFromRuntimeStatus(status, activeExecutionIds)
      const latestExecutionId = activeExecutionIds[activeExecutionIds.length - 1] || ''
      const pendingInputInjections = extractPendingInputInjectionsFromRuntimeStatus(status)
      const pendingHitlRequest = extractPendingHitlRequestFromRuntimeStatus(status)
      await reconcileSelectedSessionRuntimeState(
        {
          sessionId: normalizedSessionId,
          activeCount: nextCount,
          activeExecutionIds,
          executionSource: extractRuntimeStatusExecutionSource(status, latestExecutionId),
          pendingInputCount: extractPendingInputCountFromRuntimeStatus(
            status,
            pendingInputInjections.length
          ),
          pendingInputRevision: extractPendingInputRevisionFromRuntimeStatus(status),
          pendingInputInjections,
          hitlActionability: pendingHitlRequest,
          hitlResidue: extractHitlResidueFromRuntimeStatus(status),
        },
        { sourceLabel: 'selected session runtime poll' }
      )
    } finally {
      inFlight = false
      scheduleNext()
    }
  }

  void runPoll()
  return () => {
    disposed = true
    if (timerId) clearTimeout(timerId)
  }
}

export interface SetupActiveSubscriptionStatusPollParams {
  state: {
    chatSubscriptionsRecord: Record<string, ChatSubscription>
    sessionId: string | null
  }
  refs: {
    abortControllersRef: { current: Map<string, AbortController> }
    hitlRequestBySessionRef: { current: Record<string, HITLRequest | null> }
    activeSessionKeyRef: { current: string }
  }
  actions: {
    applyRuntimePendingInputInjections: (
      sessionKeyHint: string,
      rawPendingInputInjections: unknown
    ) => boolean
    registerHitlRequest: (
      incoming: Partial<HITLRequest> | null,
      sessionKey?: string | null,
      options?: { reveal?: boolean }
    ) => void
    setHitlForSession: (
      sessionKey: string,
      request: HITLRequest | null,
      visible: boolean
    ) => void
    updateChatSubscriptionStatus: ChatStore['updateChatSubscriptionStatus']
    resolveSessionKey: (sessionKey?: string | null) => string
    reconcileSelectedSessionRuntimeState: (
      runtimeState: SelectedSessionRuntimeState,
      options: { previousActiveCount?: number; sourceLabel: string }
    ) => Promise<boolean>
  }
}

/** Installs recovery-only execution-status polling for active subscriptions. */
export function setupActiveSubscriptionStatusPoll({
  state: { chatSubscriptionsRecord, sessionId },
  refs: {
    abortControllersRef,
    hitlRequestBySessionRef,
    activeSessionKeyRef,
  },
  actions: {
    applyRuntimePendingInputInjections,
    registerHitlRequest,
    setHitlForSession,
    updateChatSubscriptionStatus,
    resolveSessionKey,
    reconcileSelectedSessionRuntimeState,
  },
}: SetupActiveSubscriptionStatusPollParams): EffectCleanup {
  const activeSubscriptionEntries = Object.entries(chatSubscriptionsRecord).filter(
    ([, subscription]) => {
      const status = typeof subscription?.status === 'string'
        ? subscription.status.trim().toLowerCase()
        : ''
      const executionId = typeof subscription?.executionId === 'string'
        ? subscription.executionId.trim()
        : ''
      return Boolean(executionId) && (status === 'streaming' || status === 'hitl')
    }
  )
  if (activeSubscriptionEntries.length === 0) return

  let disposed = false
  let timerId: ReturnType<typeof setTimeout> | null = null
  let inFlight = false

  const scheduleNext = (): void => {
    if (disposed) return
    timerId = setTimeout(() => {
      void runPoll()
    }, RUNTIME_CONVERGENCE_POLL_MS)
  }

  const runPoll = async (): Promise<void> => {
    if (disposed || inFlight) return
    inFlight = true
    try {
      for (const [sessionKey, subscription] of activeSubscriptionEntries) {
        if (abortControllersRef.current.has(sessionKey)) continue
        const executionId = typeof subscription.executionId === 'string'
          ? subscription.executionId.trim()
          : ''
        if (!executionId) continue

        const snapshot = await getExecutionStatus(executionId)
        if (disposed || !snapshot) continue

        applyRuntimePendingInputInjections(
          sessionKey,
          extractPendingInputInjectionsFromExecutionStatus(snapshot)
        )
        const pendingHitlRequest = extractPendingHitlRequestFromExecutionStatus(snapshot)
        const hitlResidue = extractHitlResidueFromExecutionStatus(snapshot)
        const nextStatus = deriveSubscriptionStatusFromExecutionSnapshot(snapshot)
        const currentStatus = typeof subscription.status === 'string'
          ? subscription.status.trim().toLowerCase()
          : ''

        if (pendingHitlRequest) {
          registerHitlRequest(pendingHitlRequest as Partial<HITLRequest>, sessionKey, {
            reveal: false,
          })
        } else if (isTerminalExecutionSubscriptionStatus(nextStatus)) {
          const liveHitlRequest = hitlRequestBySessionRef.current[sessionKey]
          const liveHitlExecutionId = typeof liveHitlRequest?.execution_id === 'string'
            ? liveHitlRequest.execution_id.trim()
            : ''
          if (liveHitlRequest && (!liveHitlExecutionId || liveHitlExecutionId === executionId)) {
            setHitlForSession(sessionKey, null, false)
          }
        }

        if (nextStatus === 'idle') {
          if (currentStatus === 'hitl' || currentStatus === 'streaming') {
            updateChatSubscriptionStatus(sessionKey, 'idle', { notify: false })
          }
          continue
        }
        if (nextStatus === 'streaming') {
          if (currentStatus !== 'streaming') {
            updateChatSubscriptionStatus(sessionKey, 'streaming', { notify: false })
          }
          continue
        }

        updateChatSubscriptionStatus(sessionKey, nextStatus, { notify: true })
        const currentSelectedSessionKey = resolveSessionKey(
          sessionId || activeSessionKeyRef.current || ''
        )
        const recoveredSessionId =
          (typeof snapshot.session_id === 'string' ? snapshot.session_id.trim() : '') ||
          (typeof subscription.sessionId === 'string' ? subscription.sessionId.trim() : '')
        if (!recoveredSessionId) continue

        if (currentSelectedSessionKey && currentSelectedSessionKey === sessionKey) {
          const pendingInputInjections = extractPendingInputInjectionsFromExecutionStatus(snapshot)
          await reconcileSelectedSessionRuntimeState(
            {
              sessionId: recoveredSessionId,
              activeCount: 0,
              activeExecutionIds: [],
              executionSource: null,
              pendingInputCount: extractPendingInputCountFromExecutionStatus(
                snapshot,
                pendingInputInjections.length
              ),
              pendingInputRevision: extractPendingInputRevisionFromExecutionStatus(snapshot),
              pendingInputInjections,
              hitlActionability: pendingHitlRequest,
              hitlResidue,
            },
            {
              previousActiveCount: 1,
              sourceLabel: 'selected session from execution status recovery',
            }
          )
        }
      }
    } finally {
      inFlight = false
      scheduleNext()
    }
  }

  void runPoll()
  return () => {
    disposed = true
    if (timerId) clearTimeout(timerId)
  }
}
