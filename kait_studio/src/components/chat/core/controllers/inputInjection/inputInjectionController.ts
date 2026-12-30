import type {
  ChatStore,
  ChatSubscription,
  PendingMessagePayload as StorePendingMessagePayload,
} from '../../../../../stores/chatStore'
import useStore from '../../../../../stores/useStore'
import { extractMessageActor } from '../../../utils/actorIdentity'
import {
  getSessionRuntimeStatus,
  requestExecutionInputInjection,
} from '../../../utils/streamChat'
import { toCoreChatMessages, toStoreChatMessages } from '../../helpers/checkpointStoreBridge'
import { restoreClosedSteeringTurns } from '../../session/sessionRecoveredHistoryLiveMerge'
import {
  selectStoreLoadingBySessionKey,
  selectStoreSessionMessages,
} from '../../helpers/chatStoreSessionSelectors'
import { normalizeSessionId } from '../../helpers/sessionRuntime'
import { isHydratableSessionHistoryKey } from '../../session/sessionKeyIdentity'
import {
  extractPendingInputInjectionsFromRuntimeStatus,
  extractPendingInputRevisionFromRuntimeStatus,
} from '../../session/sessionPendingInputProjection'
import {
  extractActiveExecutionIdsFromRuntimeStatus,
  extractRuntimeActiveCountFromRuntimeStatus,
} from '../../session/sessionRuntimeExecutionProjection'
import { isTerminalExecutionSubscriptionStatus } from '../../session/sessionExecutionStatusProjection'
import type { InputInjectionRequestResult } from '../../send/handleSendFlow'
import { isPendingSendRuntimeBusy } from '../../send/runtimeReadiness'
import {
  clearAcceptedInputInjectionTurnStartState,
  isInputInjectionBoundaryApplied,
  markHandledInputInjectionContent,
  mergeHandledInputInjectionContents,
  stagePendingInputInjectionBridgeState,
  type InputInjectionBoundaryRuntimeState,
} from '../../streaming/inputInjectionBoundary'
import {
  extractInjectedUserMetadata,
  extractPendingPayloadMessage,
  extractPendingPayloadMetadata,
  getSteeringAttemptId,
  inFlightSteeringQueueItems,
  extractRuntimePendingInputInjectionEntries,
  normalizeMessageMetadata,
  toComparableUserInputSignature,
} from '../../streaming/inputInjectionPayload'
import {
  readClosedSteeringTurns,
  reduceCurrentTurnDurableSteeringBoundary,
  resolveCurrentTurnSteeringBoundaryDescriptor,
  type CurrentTurnDurableSteeringSource,
  type CurrentTurnProjectionActorBoundary,
  type CurrentTurnProjectionAction,
} from '../../streaming/currentTurnProjection'
import {
  notifyPendingInputInjectionDrainOwnershipChanged,
} from '../../runtime/useChatCoreSharedRuntime'
import type {
  ChatMessage,
  PendingMessagePayload,
  SSEEventData,
} from '../../types'

const INPUT_INJECTION_EXECUTION_ID_WAIT_MS = 2000
const INPUT_INJECTION_EXECUTION_ID_RETRY_INTERVAL_MS = 50

interface CurrentTurnOwnerResolution {
  targetMessageIndex?: number | null
}

interface CurrentTurnOwnerOptions {
  allowCreate?: boolean
  allowReuseCompletedCurrentTurnOwner?: boolean
  requireNewTurnBoundary?: boolean
  initializeNewTurnState?: boolean
  eventType?: string | null
  incomingTraceKey?: string | null
}

interface PatchCurrentTurnAssistantOwnerOptions extends CurrentTurnOwnerOptions {
  projectionAction?: CurrentTurnProjectionAction
  projectionSource?: string
}

interface InputInjectionRuntimeRefs {
  inputInjectionBoundaryStateRef: { current: InputInjectionBoundaryRuntimeState }
  activeSessionKeyRef: { current: string }
  coreMessageCacheRef: { current: WeakMap<object, ChatMessage> }
  lastPendingRuntimeHydrationSignatureBySessionRef: { current: Record<string, string> }
  runtimePendingHydrationInFlightBySessionRef: { current: Set<string> }
  executionIdBySessionRef: { current: Map<string, string> }
}

export interface ExecuteStagePendingInputInjectionBridgeParams {
  sessionKeyHint: string
  userMessage: unknown
  userMetadata?: ChatMessage['metadata']
  options?: { allowImmediateBoundary?: boolean }
  refs: Pick<InputInjectionRuntimeRefs, 'inputInjectionBoundaryStateRef'>
  actions: {
    resolveSessionKey: (sessionKey?: string | null) => string
    hasVisibleStreamingAssistantForSession: (sessionKeyHint: string) => boolean
    renderSyntheticUserTurnBoundary: (
      effectiveSessionKey: string,
      userMessage: unknown,
      userMetadata?: ChatMessage['metadata']
    ) => void
  }
}

export function executeStagePendingInputInjectionBridge({
  sessionKeyHint,
  userMessage,
  userMetadata,
  options,
  refs: { inputInjectionBoundaryStateRef },
  actions: {
    resolveSessionKey,
    hasVisibleStreamingAssistantForSession,
    renderSyntheticUserTurnBoundary,
  },
}: ExecuteStagePendingInputInjectionBridgeParams): boolean {
  const targetSessionKey = resolveSessionKey(sessionKeyHint)
  if (!targetSessionKey) return false

  const hasStreamingAssistant = hasVisibleStreamingAssistantForSession(targetSessionKey)
  const currentMessages = selectStoreSessionMessages(useStore.getState(), targetSessionKey)
  const hasRenderableAnchor = currentMessages.length > 0
  const shouldApplyImmediateBoundary =
    Boolean(options?.allowImmediateBoundary) && !hasStreamingAssistant && hasRenderableAnchor

  const boundaryApplied = stagePendingInputInjectionBridgeState(
    inputInjectionBoundaryStateRef.current,
    targetSessionKey,
    userMessage,
    userMetadata,
    shouldApplyImmediateBoundary
  )
  if (!boundaryApplied) return false

  renderSyntheticUserTurnBoundary(targetSessionKey, userMessage, userMetadata)
  return true
}

export interface ExecuteSetLatestUserPendingInputStateParams {
  state: ChatMessage['pendingInputState'] | null
  sessionKeyHint?: string | null
  comparableContentHint?: string
  injectionId?: string
  refs: Pick<InputInjectionRuntimeRefs, 'activeSessionKeyRef'>
  actions: {
    resolveSessionKey: (sessionKey?: string | null) => string
    updateChatMessage: ChatStore['updateChatMessage']
  }
}

export function executeSetLatestUserPendingInputState({
  state,
  sessionKeyHint,
  comparableContentHint,
  injectionId,
  refs: { activeSessionKeyRef },
  actions: { resolveSessionKey, updateChatMessage },
}: ExecuteSetLatestUserPendingInputStateParams): void {
  const targetSessionKey = resolveSessionKey(sessionKeyHint || activeSessionKeyRef.current)
  if (!targetSessionKey) return

  const currentMessages = selectStoreSessionMessages(useStore.getState(), targetSessionKey)
  const indexesToClear: number[] = []
  let targetIndex = -1
  for (let index = currentMessages.length - 1; index >= 0; index -= 1) {
    const candidate = currentMessages[index]
    if (candidate?.role !== 'user') continue
    const hasPendingState =
      candidate.pendingInputState === 'queued' || candidate.pendingInputState === 'accepted'
    if (hasPendingState && !injectionId && state !== 'not_applied') indexesToClear.push(index)
    if (candidate.pendingInputState === 'not_applied' && state !== 'not_applied') continue
    if (targetIndex >= 0) continue
    if (injectionId) {
      if (getSteeringAttemptId(candidate.metadata) !== injectionId) continue
    } else if (comparableContentHint) {
      const comparableCandidate = toComparableUserInputSignature(
        candidate.content,
        normalizeMessageMetadata(candidate.metadata)
      )
      if (comparableCandidate !== comparableContentHint) continue
    }
    targetIndex = index
  }

  indexesToClear.forEach((index) => {
    if (index === targetIndex) return
    updateChatMessage(index, { pendingInputState: undefined }, targetSessionKey)
  })
  if (targetIndex < 0) return
  updateChatMessage(
    targetIndex,
    { pendingInputState: state ?? undefined },
    targetSessionKey
  )
}

export interface ExecuteApplyRuntimePendingInputInjectionsParams {
  sessionKeyHint: string
  rawPendingInputInjections: unknown
  refs: Pick<
    InputInjectionRuntimeRefs,
    'inputInjectionBoundaryStateRef' | 'coreMessageCacheRef'
  >
  actions: {
    resolveSessionKey: (sessionKey?: string | null) => string
    addChatMessage: ChatStore['addChatMessage']
    setLatestUserPendingInputState: (
      state: ChatMessage['pendingInputState'] | null,
      sessionKeyHint?: string | null,
      comparableContentHint?: string
    ) => void
    stagePendingInputInjectionBridge: (
      sessionKeyHint: string,
      userMessage: unknown,
      userMetadata?: ChatMessage['metadata'],
      options?: { allowImmediateBoundary?: boolean }
    ) => boolean
  }
}

export function executeApplyRuntimePendingInputInjections({
  sessionKeyHint,
  rawPendingInputInjections,
  refs: { inputInjectionBoundaryStateRef, coreMessageCacheRef },
  actions: {
    resolveSessionKey,
    addChatMessage,
    setLatestUserPendingInputState,
    stagePendingInputInjectionBridge,
  },
}: ExecuteApplyRuntimePendingInputInjectionsParams): boolean {
  const targetSessionKey = resolveSessionKey(sessionKeyHint)
  if (!targetSessionKey) return false

  const pendingEntries = extractRuntimePendingInputInjectionEntries(rawPendingInputInjections)
  if (pendingEntries.length === 0) return false
  mergeHandledInputInjectionContents(
    inputInjectionBoundaryStateRef.current,
    targetSessionKey,
    pendingEntries.map((entry) => entry.comparableContent)
  )

  const currentMessages = toCoreChatMessages(
    selectStoreSessionMessages(useStore.getState(), targetSessionKey),
    coreMessageCacheRef.current
  )
  // Identity, not text. A pending injection is the same occurrence as the
  // optimistic row only when both carry the same input_injection_id. Comparing
  // comparable content instead made two different owner inputs with equal text
  // collapse into one, and made the same input survive as two rows whenever the
  // text differed by whitespace or attachments.
  const existingAttemptIds = new Set(
    currentMessages
      .filter((message) => message?.role === 'user')
      .map((message) => getSteeringAttemptId(message.metadata))
      .filter((attemptId): attemptId is string => Boolean(attemptId))
  )

  const pendingEntriesToAppend = pendingEntries.filter((entry) => {
    const attemptId = getSteeringAttemptId(entry.metadata)
    return !attemptId || !existingAttemptIds.has(attemptId)
  })
  pendingEntriesToAppend.forEach((entry) => {
    addChatMessage(
      {
        role: 'user',
        content: entry.userMessage as string,
        timestamp: new Date().toISOString(),
        metadata: entry.metadata,
        pendingInputState: 'accepted',
      },
      targetSessionKey
    )
  })

  const latestPendingEntry = pendingEntries[pendingEntries.length - 1]
  if (latestPendingEntry) {
    setLatestUserPendingInputState(
      'accepted',
      targetSessionKey,
      latestPendingEntry.comparableContent
    )
    stagePendingInputInjectionBridge(
      targetSessionKey,
      latestPendingEntry.userMessage,
      latestPendingEntry.metadata,
      { allowImmediateBoundary: false }
    )
  }
  return pendingEntriesToAppend.length > 0
}

export interface ExecuteHydratePendingInputInjectionsParams {
  sessionKeyHint: string
  runtimeState: {
    sessionId: string
    activeExecutionIds: string[]
    pendingInputCount: number
    pendingInputRevision: number
  }
  refs: Pick<
    InputInjectionRuntimeRefs,
    | 'lastPendingRuntimeHydrationSignatureBySessionRef'
    | 'runtimePendingHydrationInFlightBySessionRef'
  >
  actions: {
    resolveSessionKey: (sessionKey?: string | null) => string
    applyRuntimePendingInputInjections: (
      sessionKeyHint: string,
      rawPendingInputInjections: unknown
    ) => boolean
  }
}

export async function executeHydratePendingInputInjections({
  sessionKeyHint,
  runtimeState,
  refs: {
    lastPendingRuntimeHydrationSignatureBySessionRef,
    runtimePendingHydrationInFlightBySessionRef,
  },
  actions: { resolveSessionKey, applyRuntimePendingInputInjections },
}: ExecuteHydratePendingInputInjectionsParams): Promise<void> {
  const targetSessionKey = resolveSessionKey(sessionKeyHint || runtimeState.sessionId)
  const normalizedSessionId = typeof runtimeState.sessionId === 'string'
    ? runtimeState.sessionId.trim()
    : ''
  if (!targetSessionKey || !normalizedSessionId || runtimeState.pendingInputCount <= 0) return

  const latestExecutionId =
    runtimeState.activeExecutionIds[runtimeState.activeExecutionIds.length - 1] || ''
  const hydrationSignature = [
    normalizedSessionId,
    latestExecutionId,
    String(runtimeState.pendingInputRevision),
  ].join('|')
  if (
    lastPendingRuntimeHydrationSignatureBySessionRef.current[targetSessionKey] ===
    hydrationSignature
  ) {
    return
  }
  if (runtimePendingHydrationInFlightBySessionRef.current.has(targetSessionKey)) return

  runtimePendingHydrationInFlightBySessionRef.current.add(targetSessionKey)
  try {
    const status = await getSessionRuntimeStatus(normalizedSessionId)
    if (!status) return
    const pendingInputInjections = extractPendingInputInjectionsFromRuntimeStatus(status)
    applyRuntimePendingInputInjections(targetSessionKey, pendingInputInjections)

    const statusActiveExecutionIds = extractActiveExecutionIdsFromRuntimeStatus(status)
    const statusLatestExecutionId =
      statusActiveExecutionIds[statusActiveExecutionIds.length - 1] || latestExecutionId
    const resolvedPendingInputRevision = extractPendingInputRevisionFromRuntimeStatus(status)
    if (pendingInputInjections.length > 0 || runtimeState.pendingInputCount === 0) {
      lastPendingRuntimeHydrationSignatureBySessionRef.current[targetSessionKey] = [
        normalizedSessionId,
        statusLatestExecutionId,
        String(resolvedPendingInputRevision),
      ].join('|')
    }
  } finally {
    runtimePendingHydrationInFlightBySessionRef.current.delete(targetSessionKey)
  }
}

export interface AcceptedInputInjectionState {
  effectiveSessionKey: string
  injectedUserMessage: unknown
  injectedUserMetadata: ChatMessage['metadata'] | undefined
  comparableInjectedContent: string
  boundaryAlreadyApplied: boolean
}

export interface ExecuteCommitAcceptedInputInjectionStateParams {
  resolvedSessionKey: string
  data: SSEEventData | undefined
  refs: Pick<InputInjectionRuntimeRefs, 'inputInjectionBoundaryStateRef'>
  actions: {
    setLatestUserPendingInputState: (
      state: ChatMessage['pendingInputState'] | null,
      sessionKeyHint?: string | null,
      comparableContentHint?: string,
      injectionId?: string
    ) => void
    extractInjectedUserMessage: (data: SSEEventData | null | undefined) => unknown
    extractInjectedUserMetadata: (data: unknown) => ChatMessage['metadata'] | undefined
  }
}

export function executeCommitAcceptedInputInjectionState({
  resolvedSessionKey,
  data,
  refs: { inputInjectionBoundaryStateRef },
  actions: {
    setLatestUserPendingInputState,
    extractInjectedUserMessage,
    extractInjectedUserMetadata,
  },
}: ExecuteCommitAcceptedInputInjectionStateParams): AcceptedInputInjectionState {
  const pendingPayload =
    inputInjectionBoundaryStateRef.current.pendingInputInjectionBySession[resolvedSessionKey]
  const eventMessage = extractInjectedUserMessage(data)
  const eventMetadata = extractInjectedUserMetadata(data)
  const eventAttemptId = getSteeringAttemptId(eventMetadata)
  const pendingMetadata = extractInjectedUserMetadata(pendingPayload)
  const pendingAttemptId = getSteeringAttemptId(pendingMetadata)
  // A consumed/turn-start payload with an attempt identity belongs to that
  // occurrence, not to whichever request last populated the local bridge.
  const hasConfirmedPayload = Boolean(eventAttemptId && toComparableUserInputSignature(eventMessage, eventMetadata))
  const matchesStagedAttempt = !hasConfirmedPayload || eventAttemptId === pendingAttemptId
  const boundaryAlreadyApplied = matchesStagedAttempt && isInputInjectionBoundaryApplied(
    inputInjectionBoundaryStateRef.current,
    resolvedSessionKey
  )
  const useEventPayload = hasConfirmedPayload || pendingPayload == null
  const injectedUserMessage = useEventPayload ? eventMessage : extractInjectedUserMessage(pendingPayload)
  const injectedUserMetadata = useEventPayload ? eventMetadata : pendingMetadata
  const comparableInjectedContent = toComparableUserInputSignature(
    injectedUserMessage,
    injectedUserMetadata
  )

  markHandledInputInjectionContent(
    inputInjectionBoundaryStateRef.current,
    resolvedSessionKey,
    comparableInjectedContent
  )
  setLatestUserPendingInputState(
    null,
    resolvedSessionKey,
    comparableInjectedContent || undefined,
    getSteeringAttemptId(injectedUserMetadata)
  )
  return {
    effectiveSessionKey: resolvedSessionKey,
    injectedUserMessage,
    injectedUserMetadata,
    comparableInjectedContent,
    boundaryAlreadyApplied,
  }
}

export interface ExecuteHandleInputInjectionTurnStartParams {
  resolvedSessionKey: string
  data: SSEEventData | undefined
  /** Proven prefix supplied only by durable journal admission, never event payload. */
  admittedJournalWatermark?: number
  refs: Pick<
    InputInjectionRuntimeRefs,
    'inputInjectionBoundaryStateRef' | 'executionIdBySessionRef'
  >
  actions: {
    commitAcceptedInputInjectionState: (
      resolvedSessionKey: string,
      data: SSEEventData | undefined
    ) => AcceptedInputInjectionState
    ensureCurrentTurnAssistantOwner: (
      sessionKey?: string | null,
      options?: CurrentTurnOwnerOptions
    ) => CurrentTurnOwnerResolution
    applySyntheticUserTurnBoundary: (
      effectiveSessionKey: string,
      userMessage: unknown,
      userMetadata?: ChatMessage['metadata']
    ) => void
    patchCurrentTurnAssistantMessage: (
      sessionKey: string | null | undefined,
      updater: Partial<ChatMessage> | ((message: ChatMessage) => Partial<ChatMessage> | null),
      options?: PatchCurrentTurnAssistantOwnerOptions
    ) => CurrentTurnOwnerResolution
  }
}

export function executeHandleInputInjectionTurnStart({
  resolvedSessionKey,
  data,
  admittedJournalWatermark,
  refs: { inputInjectionBoundaryStateRef, executionIdBySessionRef },
  actions: {
    commitAcceptedInputInjectionState,
    ensureCurrentTurnAssistantOwner,
    applySyntheticUserTurnBoundary,
    patchCurrentTurnAssistantMessage,
  },
}: ExecuteHandleInputInjectionTurnStartParams): void {
  const {
    effectiveSessionKey,
    injectedUserMessage,
    injectedUserMetadata,
    boundaryAlreadyApplied,
  } = commitAcceptedInputInjectionState(resolvedSessionKey, data)

  clearAcceptedInputInjectionTurnStartState(
    inputInjectionBoundaryStateRef.current,
    resolvedSessionKey
  )
  if (boundaryAlreadyApplied) {
    ensureCurrentTurnAssistantOwner(effectiveSessionKey, {
      allowCreate: true,
      allowReuseCompletedCurrentTurnOwner: false,
      initializeNewTurnState: false,
      eventType: 'input_injection_turn_start',
    })
  } else {
    applySyntheticUserTurnBoundary(
      effectiveSessionKey,
      injectedUserMessage,
      injectedUserMetadata
    )
  }

  const steeringDescriptor = resolveCurrentTurnSteeringBoundaryDescriptor(data, {
    executionId: executionIdBySessionRef.current.get(effectiveSessionKey),
  })
  const injectedActor = extractMessageActor(injectedUserMetadata)
  const actorBoundary: CurrentTurnProjectionActorBoundary | null =
    steeringDescriptor?.actor_boundary || (
      injectedActor?.kind === 'worker_fact' && injectedActor.id
        ? { kind: 'worker_fact', id: injectedActor.id }
        : null
    )
  if (!steeringDescriptor && !actorBoundary) return

  patchCurrentTurnAssistantMessage(
    effectiveSessionKey,
    {
      metadata: {
        current_turn_projection: {
          ...(steeringDescriptor?.execution_id
            ? { execution_id: steeringDescriptor.execution_id }
            : {}),
          ...(steeringDescriptor
            ? {
                steering_boundary_identity: steeringDescriptor.identity,
                steering_boundary_journal_seq: steeringDescriptor.journal_seq,
                ...(admittedJournalWatermark !== undefined
                  ? { journal_watermark: admittedJournalWatermark }
                  : {}),
              }
            : {}),
          ...(actorBoundary ? { actor_boundary: actorBoundary } : {}),
        },
      },
    },
    {
      allowCreate: false,
      allowReuseCompletedCurrentTurnOwner: false,
      eventType: 'input_injection_turn_start',
      projectionAction: 'openSteeringBoundary',
      projectionSource: steeringDescriptor
        ? 'canonical_steering_boundary'
        : 'worker_actor_boundary',
    }
  )
}

export interface ExecuteAdmitDurableSteeringBoundaryParams {
  source: CurrentTurnDurableSteeringSource
  value: unknown
  sessionKey: string
  activeExecutionId?: string
  boundaryState?: InputInjectionBoundaryRuntimeState
  actions: {
    resolveSessionKey: (sessionKey?: string | null) => string
    resolveCurrentTurnAssistantOwner: (
      sessionKey?: string | null,
      options?: CurrentTurnOwnerOptions
    ) => CurrentTurnOwnerResolution
    handleInputInjectionTurnStart: (
      resolvedSessionKey: string,
      data: SSEEventData | undefined,
      admittedJournalWatermark?: number
    ) => void
  }
}

export function executeAdmitDurableSteeringBoundary({
  source,
  value,
  sessionKey,
  activeExecutionId,
  boundaryState,
  actions: {
    resolveSessionKey,
    resolveCurrentTurnAssistantOwner,
    handleInputInjectionTurnStart,
  },
}: ExecuteAdmitDurableSteeringBoundaryParams): void {
  const targetSessionKey = resolveSessionKey(sessionKey)
  if (!targetSessionKey) return
  const store = useStore.getState()
  const currentMessages = selectStoreSessionMessages(store, targetSessionKey)
  if (source === 'snapshot' && activeExecutionId) {
    const restored = restoreClosedSteeringTurns(toCoreChatMessages(currentMessages), value, activeExecutionId)
    if (restored) {
      if (restored.changed) store.setChatMessages(toStoreChatMessages(restored.messages), targetSessionKey)
      if (boundaryState) {
        const pendingAttempt = getSteeringAttemptId(extractInjectedUserMetadata(boundaryState.pendingInputInjectionBySession[targetSessionKey]))
        if (pendingAttempt && readClosedSteeringTurns(value).some(({ boundary }) => getSteeringAttemptId(boundary.metadata) === pendingAttempt)) {
          clearAcceptedInputInjectionTurnStartState(boundaryState, targetSessionKey)
        }
      }
      return
    }
  }
  const resolution = resolveCurrentTurnAssistantOwner(targetSessionKey, {
    allowReuseCompletedCurrentTurnOwner: true,
  })
  if (typeof resolution.targetMessageIndex !== 'number') return

  const descriptor = reduceCurrentTurnDurableSteeringBoundary(
    currentMessages[resolution.targetMessageIndex],
    value,
    source
  )
  if (!descriptor) return
  // Admission proved seq === previous watermark + 1. The fresh assistant
  // inherits that prefix; applying the incoming delta still advances its seq.
  handleInputInjectionTurnStart(
    targetSessionKey,
    descriptor as unknown as SSEEventData,
    source === 'journal_delta' && descriptor.journal_seq !== null
      ? descriptor.journal_seq - 1
      : undefined
  )
}

export interface ExecuteRequestInputInjectionParams {
  payload: PendingMessagePayload
  sessionKeyHint?: string
  state: {
    isScopedRuntime: boolean
    sessionId: string | null
  }
  refs: Pick<
    InputInjectionRuntimeRefs,
    'activeSessionKeyRef' | 'executionIdBySessionRef'
  > & {
    sessionIdRef: { current: string | null }
    currentAIIdRef: { current: string | undefined }
  }
  actions: {
    resolveSessionKey: (sessionKey?: string | null) => string
    resolveSubscribedSessionIdForKey: (sessionKeyHint?: string | null) => string | null
    shouldDeferPendingSendWithoutExecutionId: (candidateKeys: Iterable<string>) => boolean
  }
}

export async function executeRequestInputInjection({
  payload,
  sessionKeyHint,
  state: { isScopedRuntime, sessionId },
  refs: {
    activeSessionKeyRef,
    executionIdBySessionRef,
    sessionIdRef,
    currentAIIdRef,
  },
  actions: {
    resolveSessionKey,
    resolveSubscribedSessionIdForKey,
    shouldDeferPendingSendWithoutExecutionId,
  },
}: ExecuteRequestInputInjectionParams): Promise<InputInjectionRequestResult> {
  const addCandidate = (bucket: Set<string>, value?: string | null): void => {
    if (typeof value !== 'string') return
    const normalized = value.trim()
    if (!normalized) return
    bucket.add(normalized)
    bucket.add(resolveSessionKey(normalized))
  }

  const candidateKeys = new Set<string>()
  addCandidate(candidateKeys, sessionKeyHint || payload.sessionKey)
  addCandidate(candidateKeys, payload.sessionId)
  addCandidate(candidateKeys, activeSessionKeyRef.current)

  const resolveExecutionId = (): string | null => {
    const snapshot = useStore.getState() as {
      sessionId?: string | null
      chatSubscriptions?: Record<string, Partial<ChatSubscription>>
    }
    addCandidate(candidateKeys, isScopedRuntime ? sessionId : (snapshot.sessionId || null))
    addCandidate(candidateKeys, activeSessionKeyRef.current)
    for (const key of candidateKeys) {
      const found = executionIdBySessionRef.current.get(key)
      if (typeof found === 'string' && found.trim()) return found.trim()
    }
    const subscriptions = snapshot.chatSubscriptions || {}
    for (const key of candidateKeys) {
      const subscription = subscriptions[key]
      // The retained ID still locates the finished turn, but is not a live input target.
      if (subscription?.status && isTerminalExecutionSubscriptionStatus(subscription.status)) continue
      const executionIdFromSubscription = subscription?.executionId
      if (typeof executionIdFromSubscription === 'string' && executionIdFromSubscription.trim()) {
        return executionIdFromSubscription.trim()
      }
    }
    return null
  }

  const resolveRuntimeSessionId = (): string => {
    const snapshot = useStore.getState() as { sessionId?: string | null }
    const runtimeSessionIdCandidates = [
      payload.sessionId,
      resolveSubscribedSessionIdForKey(sessionKeyHint || payload.sessionKey),
      resolveSubscribedSessionIdForKey(activeSessionKeyRef.current),
      isScopedRuntime ? sessionIdRef.current : (snapshot.sessionId || sessionIdRef.current),
      ...Array.from(candidateKeys).filter(isHydratableSessionHistoryKey),
    ]
    return runtimeSessionIdCandidates.find(
      (candidate): candidate is string =>
        typeof candidate === 'string' && candidate.trim().length > 0
    )?.trim() || ''
  }

  let lastRuntimeSessionId = ''
  let lastRuntimeActiveCount: number | null = null
  const recoverExecutionIdFromRuntimeStatus = async (): Promise<{
    executionId: string | null
    activeCount: number
  } | null> => {
    const runtimeSessionId = resolveRuntimeSessionId()
    lastRuntimeSessionId = runtimeSessionId
    if (!runtimeSessionId) return null
    const runtimeStatus = await getSessionRuntimeStatus(runtimeSessionId)
    if (!runtimeStatus) return null

    const activeExecutionIds = Array.from(
      new Set(extractActiveExecutionIdsFromRuntimeStatus(runtimeStatus))
    )
    const recoveryResult = {
      executionId: null as string | null,
      activeCount: Math.max(activeExecutionIds.length, Number(runtimeStatus.active_count || 0)),
    }
    if (activeExecutionIds.length !== 1) return recoveryResult

    const runtimeAiInstanceId = typeof runtimeStatus.ai_instance_id === 'string'
      ? runtimeStatus.ai_instance_id.trim()
      : ''
    const currentAiInstanceId = typeof currentAIIdRef.current === 'string'
      ? currentAIIdRef.current.trim()
      : ''
    if (
      runtimeAiInstanceId &&
      currentAiInstanceId &&
      runtimeAiInstanceId !== currentAiInstanceId
    ) {
      return recoveryResult
    }

    const recoveredExecutionId = activeExecutionIds[0]
    addCandidate(candidateKeys, runtimeStatus.session_id)
    for (const key of candidateKeys) {
      executionIdBySessionRef.current.set(key, recoveredExecutionId)
    }
    recoveryResult.executionId = recoveredExecutionId
    return recoveryResult
  }

  let executionId: string | null = resolveExecutionId()
  if (!executionId && shouldDeferPendingSendWithoutExecutionId(candidateKeys)) {
    const waitUntil = Date.now() + INPUT_INJECTION_EXECUTION_ID_WAIT_MS
    while (!executionId && Date.now() < waitUntil) {
      await new Promise((resolve) =>
        setTimeout(resolve, INPUT_INJECTION_EXECUTION_ID_RETRY_INTERVAL_MS)
      )
      executionId = resolveExecutionId()
    }
  }
  if (!executionId) {
    const runtimeRecovery = await recoverExecutionIdFromRuntimeStatus()
    executionId = runtimeRecovery?.executionId || null
    lastRuntimeActiveCount = runtimeRecovery?.activeCount ?? null
  }
  if (!executionId) {
    return shouldDeferPendingSendWithoutExecutionId(candidateKeys) ? 'deferred' : 'stale'
  }

  const requestInjection = (targetExecutionId: string) => requestExecutionInputInjection(
    targetExecutionId,
    {
      userMessage: payload.messagePayload as string | Array<Record<string, unknown>>,
      attachments: Array.isArray(payload.nonMediaAttachments)
        ? payload.nonMediaAttachments as Array<Record<string, unknown>>
        : undefined,
      metadata: payload.metadata as Record<string, unknown> | undefined,
    }
  )
  const response = await requestInjection(executionId)
  const settlement = getSettledInputInjectionResult(response)
  if (settlement) return settlement
  if (response?.accepted) return { acceptedExecutionId: executionId }

  const runtimeRecovery = await recoverExecutionIdFromRuntimeStatus()
  lastRuntimeActiveCount = runtimeRecovery?.activeCount ?? null
  const recoveredExecutionId = runtimeRecovery?.executionId || null
  if (recoveredExecutionId && recoveredExecutionId !== executionId) {
    const retryResponse = await requestInjection(recoveredExecutionId)
    const retrySettlement = getSettledInputInjectionResult(retryResponse)
    if (retrySettlement) return retrySettlement
    if (retryResponse?.accepted) return { acceptedExecutionId: recoveredExecutionId }
  }
  if (!lastRuntimeSessionId) return 'deferred'
  if (lastRuntimeActiveCount !== null && lastRuntimeActiveCount > 0) return 'deferred'
  return 'stale'
}

function getSettledInputInjectionResult(
  response: Awaited<ReturnType<typeof requestExecutionInputInjection>>,
): 'not_applied_terminal' | 'unsettled' | 'already_consumed' | null {
  switch (response?.reason) {
    case 'not_applied_terminal':
    case 'already_consumed':
      return response.reason
    case 'actor_input_command_conflict':
    case 'actor_input_command_verification_required':
    case 'delivery_unconfirmed':
      return 'unsettled'
    default:
      return null
  }
}
export interface ExecuteIsSessionBusyForInputInjectionParams {
  sessionKeyHint?: string | null
  state: {
    isScopedRuntime: boolean
    sessionId: string | null
    sessionExecutionActiveCount: number
  }
  refs: Pick<
    InputInjectionRuntimeRefs,
    'activeSessionKeyRef' | 'executionIdBySessionRef'
  > & {
    abortControllersRef: { current: Map<string, AbortController> }
  }
  actions: {
    resolveSessionKey: (sessionKey?: string | null) => string
  }
}

export function executeIsSessionBusyForInputInjection({
  sessionKeyHint,
  state: { isScopedRuntime, sessionId, sessionExecutionActiveCount },
  refs: { activeSessionKeyRef, executionIdBySessionRef, abortControllersRef },
  actions: { resolveSessionKey },
}: ExecuteIsSessionBusyForInputInjectionParams): boolean {
  const key = resolveSessionKey(sessionKeyHint || activeSessionKeyRef.current)
  if (!key) return false
  const snapshot = useStore.getState() as {
    sessionId?: string | null
    activeSessionKey?: string | null
    chatSubscriptions?: Record<string, Partial<ChatSubscription>>
  }
  return isPendingSendRuntimeBusy({
    sessionKey: key,
    snapshot,
    resolveSessionKey,
    isScopedRuntime,
    sessionId,
    activeSessionKey: activeSessionKeyRef.current,
    sessionExecutionActiveCount,
    hasAbortController: (candidateKey) => abortControllersRef.current.has(candidateKey),
    hasExecutionId: (candidateKey) => executionIdBySessionRef.current.has(candidateKey),
    isSessionLoading: (candidateSnapshot, candidateKey) =>
      selectStoreLoadingBySessionKey(candidateSnapshot as any, candidateKey),
  })
}

export interface ExecuteNormalizeStaleRuntimeForFreshSendParams {
  sessionKeyHint?: string | null
  refs: Pick<InputInjectionRuntimeRefs, 'activeSessionKeyRef'>
  actions: {
    resolveSessionKey: (sessionKey?: string | null) => string
    resetSessionRuntimeState: (sessionKey?: string | null) => void
    setSessionExecutionActiveCount: (count: number) => void
    updateChatSubscriptionStatus: (
      sessionKey: string,
      status: 'idle',
      options?: { notify?: boolean }
    ) => void
  }
}

export function executeNormalizeStaleRuntimeForFreshSend({
  sessionKeyHint,
  refs: { activeSessionKeyRef },
  actions: {
    resolveSessionKey,
    resetSessionRuntimeState,
    setSessionExecutionActiveCount,
    updateChatSubscriptionStatus,
  },
}: ExecuteNormalizeStaleRuntimeForFreshSendParams): void {
  const targetSessionKey = resolveSessionKey(sessionKeyHint || activeSessionKeyRef.current)
  if (!targetSessionKey) return
  resetSessionRuntimeState(targetSessionKey)
  setSessionExecutionActiveCount(0)
  updateChatSubscriptionStatus(targetSessionKey, 'idle', { notify: false })
}

export interface ExecuteAcknowledgeAcceptedInputInjectionParams {
  payload: PendingMessagePayload
  sessionKeyHint?: string
  refs: Pick<InputInjectionRuntimeRefs, 'activeSessionKeyRef'>
  actions: {
    resolveSessionKey: (sessionKey?: string | null) => string
    stagePendingInputInjectionBridge: (
      sessionKeyHint: string,
      userMessage: unknown,
      userMetadata?: ChatMessage['metadata'],
      options?: { allowImmediateBoundary?: boolean }
    ) => boolean
  }
}

export function executeAcknowledgeAcceptedInputInjection({
  payload,
  sessionKeyHint,
  refs: { activeSessionKeyRef },
  actions: { resolveSessionKey, stagePendingInputInjectionBridge },
}: ExecuteAcknowledgeAcceptedInputInjectionParams): void {
  const targetSessionKey = resolveSessionKey(
    sessionKeyHint || payload.sessionKey || payload.sessionId || activeSessionKeyRef.current
  )
  if (!targetSessionKey) return
  stagePendingInputInjectionBridge(
    targetSessionKey,
    extractPendingPayloadMessage(payload),
    extractPendingPayloadMetadata(payload),
    { allowImmediateBoundary: false }
  )
}

export interface SetupPendingInputInjectionDrainParams {
  state: {
    currentInputScopeKey: string
    selectedPendingMessages: StorePendingMessagePayload[]
  }
  refs: {
    sessionAliasRef: { current: Map<string, string> }
    inputInjectionBoundaryStateRef: { current: InputInjectionBoundaryRuntimeState }
    sessionIdRef: { current: string | null }
    pendingInputInjectionDrainOwnersRef: { current: Map<string, symbol> }
    executionIdBySessionRef: { current: Map<string, string> }
  }
  actions: {
    resolveSessionKey: (sessionKey?: string | null) => string
    resolveSubscribedSessionIdForKey: (sessionKeyHint?: string | null) => string | null
    readLiveCurrentAIId: () => string | undefined
    setLatestUserPendingInputState: (
      state: ChatMessage['pendingInputState'] | null,
      sessionKeyHint?: string | null,
      comparableContentHint?: string,
      injectionId?: string
    ) => void
    acknowledgeAcceptedInputInjection: (
      payload: PendingMessagePayload,
      sessionKeyHint: string,
      acceptedExecutionId: string
    ) => void
    consumePendingMessagesThrough: ChatStore['consumePendingMessagesThrough']
  }
}

/** Drains one persisted queued follow-up into the sole active runtime execution. */
export function setupPendingInputInjectionDrain({
  state: { currentInputScopeKey, selectedPendingMessages },
  refs: {
    sessionAliasRef,
    inputInjectionBoundaryStateRef,
    sessionIdRef,
    pendingInputInjectionDrainOwnersRef,
    executionIdBySessionRef,
  },
  actions: {
    resolveSessionKey,
    resolveSubscribedSessionIdForKey,
    readLiveCurrentAIId,
    setLatestUserPendingInputState,
    acknowledgeAcceptedInputInjection,
    consumePendingMessagesThrough,
  },
}: SetupPendingInputInjectionDrainParams): (() => void) | void {
  const targetSessionKey = resolveSessionKey(currentInputScopeKey)
  if (!targetSessionKey || selectedPendingMessages.length === 0) return

  const equivalentSessionKeys = new Set<string>([targetSessionKey, currentInputScopeKey])
  for (const aliasKey of sessionAliasRef.current.keys()) {
    if (resolveSessionKey(aliasKey) === targetSessionKey) equivalentSessionKeys.add(aliasKey)
  }

  const handledComparableContents = new Set<string>()
  for (const candidateSessionKey of equivalentSessionKeys) {
    const handledForSession =
      inputInjectionBoundaryStateRef.current.handledInputInjectionBySession[candidateSessionKey] || []
    handledForSession.forEach((content) => {
      if (typeof content === 'string' && content.length > 0) {
        handledComparableContents.add(content)
      }
    })
  }

  const replayablePendingMessages = selectedPendingMessages.filter((pendingMessage) => {
    const comparablePendingContent = toComparableUserInputSignature(
      extractPendingPayloadMessage(pendingMessage as unknown as PendingMessagePayload),
      extractPendingPayloadMetadata(pendingMessage as unknown as PendingMessagePayload)
    )
    return !comparablePendingContent || !handledComparableContents.has(comparablePendingContent)
  })
  if (replayablePendingMessages.length === 0) return

  const pendingPayload = replayablePendingMessages[replayablePendingMessages.length - 1]
  const runtimeSessionIdCandidates = [
    pendingPayload.sessionId,
    resolveSubscribedSessionIdForKey(targetSessionKey),
    sessionIdRef.current,
    isHydratableSessionHistoryKey(targetSessionKey)
      ? normalizeSessionId(targetSessionKey, null)
      : null,
  ]
  const runtimeSessionId = runtimeSessionIdCandidates.find(
    (candidate): candidate is string =>
      typeof candidate === 'string' && candidate.trim().length > 0
  )?.trim() || ''
  if (!runtimeSessionId) return

  const resolvedTargetSessionKey = resolveSessionKey(targetSessionKey)
  const hasDrainOwner = Array.from(pendingInputInjectionDrainOwnersRef.current.keys()).some(
    (ownerSessionKey) => resolveSessionKey(ownerSessionKey) === resolvedTargetSessionKey
  )
  if (hasDrainOwner) return

  const drainOwner = Symbol(`pending-input-injection-drain:${targetSessionKey}`)
  pendingInputInjectionDrainOwnersRef.current.set(targetSessionKey, drainOwner)
  let disposed = false

  const resolvePendingQueueOwnerKey = (): string | null => {
    const pendingMessagesBySession = useStore.getState().pendingMessagesBySession || {}
    const currentResolvedTargetSessionKey = resolveSessionKey(targetSessionKey)
    const candidateSessionKeys = new Set<string>([
      targetSessionKey,
      currentInputScopeKey,
      currentResolvedTargetSessionKey,
      pendingPayload.sessionKey || '',
      pendingPayload.sessionId || '',
      runtimeSessionId,
    ])
    for (const aliasKey of sessionAliasRef.current.keys()) {
      if (resolveSessionKey(aliasKey) === currentResolvedTargetSessionKey) {
        candidateSessionKeys.add(aliasKey)
      }
    }
    for (const queueSessionKey of Object.keys(pendingMessagesBySession)) {
      if (resolveSessionKey(queueSessionKey) === currentResolvedTargetSessionKey) {
        candidateSessionKeys.add(queueSessionKey)
      }
    }
    for (const candidateSessionKey of candidateSessionKeys) {
      if (!candidateSessionKey) continue
      const pendingQueue = pendingMessagesBySession[candidateSessionKey] || []
      if (pendingQueue.includes(pendingPayload)) return candidateSessionKey
    }
    return null
  }

  void (async () => {
    try {
      const runtimeStatus = await getSessionRuntimeStatus(runtimeSessionId)
      if (disposed || !runtimeStatus) return
      const runtimeStatusSessionId = typeof runtimeStatus.session_id === 'string'
        ? runtimeStatus.session_id.trim()
        : ''
      if (runtimeStatusSessionId && runtimeStatusSessionId !== runtimeSessionId) return

      const activeExecutionIds = Array.from(
        new Set(extractActiveExecutionIdsFromRuntimeStatus(runtimeStatus))
      )
      const activeCount = extractRuntimeActiveCountFromRuntimeStatus(
        runtimeStatus,
        activeExecutionIds
      )
      if (activeExecutionIds.length !== 1 || activeCount !== 1) return

      const payloadAiInstanceId = typeof pendingPayload.aiId === 'string'
        ? pendingPayload.aiId.trim()
        : ''
      const currentAiInstanceId = readLiveCurrentAIId()?.trim() || ''
      if (
        payloadAiInstanceId &&
        currentAiInstanceId &&
        payloadAiInstanceId !== currentAiInstanceId
      ) {
        return
      }
      const runtimeAiInstanceId = typeof runtimeStatus.ai_instance_id === 'string'
        ? runtimeStatus.ai_instance_id.trim()
        : ''
      const expectedAiInstanceId = payloadAiInstanceId || currentAiInstanceId
      if (
        runtimeAiInstanceId &&
        expectedAiInstanceId &&
        runtimeAiInstanceId !== expectedAiInstanceId
      ) {
        return
      }

      const currentResolvedTargetSessionKey = resolveSessionKey(targetSessionKey)
      const stillOwnsDrain = Array.from(
        pendingInputInjectionDrainOwnersRef.current.entries()
      ).some(([ownerSessionKey, owner]) => (
        owner === drainOwner &&
        resolveSessionKey(ownerSessionKey) === currentResolvedTargetSessionKey
      ))
      if (disposed || !stillOwnsDrain) return

      const queueOwnerSessionKey = resolvePendingQueueOwnerKey()
      if (!queueOwnerSessionKey) return
      const executionId = activeExecutionIds[0]
      const liveExecutionFor = (key: string) => executionIdBySessionRef.current.get(key) ||
        useStore.getState().chatSubscriptions?.[key]?.executionId
      const hadExecutionAuthority = [...equivalentSessionKeys].some((key) => liveExecutionFor(key) === executionId)
      inFlightSteeringQueueItems.add(pendingPayload)
      const response = await requestExecutionInputInjection(executionId, {
        userMessage: extractPendingPayloadMessage(
          pendingPayload as unknown as PendingMessagePayload
        ) as string | Array<Record<string, unknown>>,
        attachments: Array.isArray(pendingPayload.nonMediaAttachments)
          ? pendingPayload.nonMediaAttachments as Array<Record<string, unknown>>
          : undefined,
        metadata: pendingPayload.metadata as Record<string, unknown> | undefined,
      })
      const settlement = getSettledInputInjectionResult(response)
      if (settlement) {
        const ownerKey = resolvePendingQueueOwnerKey()
        if (!ownerKey) return
        const signature = toComparableUserInputSignature(
          extractPendingPayloadMessage(pendingPayload as unknown as PendingMessagePayload),
          extractPendingPayloadMetadata(pendingPayload as unknown as PendingMessagePayload)
        )
        const attemptId = getSteeringAttemptId(extractPendingPayloadMetadata(pendingPayload as unknown as PendingMessagePayload))
        setLatestUserPendingInputState(
          settlement === 'already_consumed' ? null : settlement === 'unsettled' ? 'unsettled' : 'not_applied',
          ownerKey, signature || undefined, attemptId,
        )
        consumePendingMessagesThrough(pendingPayload, ownerKey, 'exact')
        return
      }
      if (!response?.accepted) return

      const comparablePendingContent = toComparableUserInputSignature(
        extractPendingPayloadMessage(pendingPayload as unknown as PendingMessagePayload),
        extractPendingPayloadMetadata(pendingPayload as unknown as PendingMessagePayload)
      )
      const acceptedQueueOwnerSessionKey = resolvePendingQueueOwnerKey()
      if (!acceptedQueueOwnerSessionKey) return
      const authorityKeys = new Set([
        ...equivalentSessionKeys, resolveSessionKey(acceptedQueueOwnerSessionKey), runtimeStatusSessionId,
      ].filter(Boolean))
      const authority = [...authorityKeys].map(liveExecutionFor).filter(Boolean)
      const changedAuthority = authority.some((id) => id !== executionId) ||
        (hadExecutionAuthority && !authority.includes(executionId))
      if (!changedAuthority) {
        for (const key of authorityKeys) executionIdBySessionRef.current.set(key, executionId)
      }
      setLatestUserPendingInputState(
        'accepted',
        acceptedQueueOwnerSessionKey,
        comparablePendingContent || undefined,
        getSteeringAttemptId(extractPendingPayloadMetadata(pendingPayload as unknown as PendingMessagePayload))
      )
      acknowledgeAcceptedInputInjection(
        pendingPayload as unknown as PendingMessagePayload,
        acceptedQueueOwnerSessionKey,
        executionId
      )
      if (changedAuthority) {
        consumePendingMessagesThrough(pendingPayload, acceptedQueueOwnerSessionKey, 'exact')
      } else {
        consumePendingMessagesThrough(pendingPayload, acceptedQueueOwnerSessionKey)
      }
    } catch (error) {
      if (!disposed) {
        console.warn('[ChatCore] Failed to drain queued input injection:', error)
      }
    } finally {
      inFlightSteeringQueueItems.delete(pendingPayload)
      let releasedDrainOwner = false
      for (const [ownerSessionKey, owner] of pendingInputInjectionDrainOwnersRef.current.entries()) {
        if (owner !== drainOwner) continue
        pendingInputInjectionDrainOwnersRef.current.delete(ownerSessionKey)
        releasedDrainOwner = true
      }
      if (releasedDrainOwner && disposed) {
        notifyPendingInputInjectionDrainOwnershipChanged()
      }
    }
  })()

  return () => {
    disposed = true
  }
}
