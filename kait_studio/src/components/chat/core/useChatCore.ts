/**
 * useChatCore - Shared Chat Logic Hook
 *
 * Core logic shared across Full -> Panel -> Mini chat modes.
 * Each mode uses this hook and activates only the features it needs.
 *
 * Architecture:
 * - Full mode: All features enabled (source of truth)
 * - Panel mode: Sidebar use (some UI reduced)
 * - Mini mode: Extension/companion use (minimal UI)
 */

import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { shallow } from 'zustand/shallow'
import apiClient from '../../../api/client'
import type { ChatSubscription } from '../../../stores/chatStore'
import useStore from '../../../stores/useStore'
import { scheduleAfterNextPaint, schedulePostPaintIdle } from '../../../utils/postPaintIdle'
import {
  type ChatBlock,
  type ParallelSlot,
} from '../utils/messageHelpers'
import { resolveTraceIdentityFromUnknown } from '../contracts/traceIdentity'
import {
  extractLatestTokenGridFromMessages,
  type TokenGridState,
} from '../utils/tokenGrid'
import type { TokenSessionState } from '../utils/tokenSession'
import { usePerformanceStore } from '../../../stores/performanceStore'
import { segmentRegistry } from '../blocks/registry/index'
import {
  extractInjectedUserMessage,
  extractInjectedUserMetadata,
  getSteeringAttemptId,
} from './streaming/inputInjectionPayload'
import type { SSEEventData } from '../utils/streamChat'
import type { RuntimeResidue } from '../utils/streaming/persistence'
import type { SSEEvent as EventToBlocksSSEEvent } from '../utils/eventToBlocks'
import { eventBus, SyncTarget } from '../../../services/eventBus'
import { aiSessionCache } from './helpers/sessionRuntime'
import {
  doesSessionSelectionBelongToAI,
  resolveSendSessionTargetOwnershipPolicy,
} from './session/sessionSelectionOwnership'
import {
  AI_MANAGEMENT_TOOLS,
  GRAPH_EDITOR_TOOLS,
  PROCESSOR_MANAGEMENT_TOOLS,
  TOOL_MANAGEMENT_TOOLS,
} from './helpers/constants'

import {
  executeMessageDeleteWorkflow,
  executeMessageUpdateWorkflow,
  rebuildAuthoritativeHistoryAfterMessageMutation,
} from './messageMutationWorkflow'

import { hasLongInputAssetMetadata } from '../longInputManifest'
import {
  abortControllerMapEntries,
  abortControllerMapEntry,
} from './helpers/abortControllerMap'
import { resolveCustomToolSlotConfig } from './helpers/toolSlotConfig'
const CHAT_SCROLL_BOTTOM_SENTINEL = 1_000_000_000
const COMPOSER_DRAFT_SAVE_DEBOUNCE_MS = 250
const SESSION_HISTORY_OLDER_PAGE_SCROLL_THRESHOLD_PX = 80
import {
  toCoreChatMessages,
  toStoreChatMessages,
} from './helpers/checkpointStoreBridge'
import {
  selectStoreDraftBySessionKey,
  selectStoreLoadingBySessionKey,
  selectStoreMessagesBySessionKey,
  selectStoreSessionDraft,
  selectStoreSessionKey,
  selectStoreSessionMessages,
} from './helpers/chatStoreSessionSelectors'
import { attachScrollStabilityObserver } from './helpers/scrollStability'
import {
  executeUnloadRecovery,
  shouldSkipUnloadEvent,
} from './helpers/unloadRecovery'
import {
  clearComposerDraftFromStorage,
  isConcreteComposerDraftStorageKey,
  isEphemeralComposerDraftStorageKey,
  loadComposerDraftFromStorage,
  resolveComposerDraftStorageKey,
  saveComposerDraftToStorage,
} from './helpers/composerDraftPersistence'
import {
  collectRevocableAttachmentPreviewUrls,
  revokeAttachmentPreviewUrls,
} from './helpers/localAttachments'
import { resolveViewportScope } from './viewportScope'
import useChatVoiceController from './controllers/voice/useChatVoiceController'
import useChatSessionController from './controllers/session/useChatSessionController'
import { executeAIChangeSessionReconciliation } from './controllers/session/sessionLifecycleController'
import {
  executeConvergeSessionKeyOwner,
  executeMoveStreamSessionRefs,
  executeReconcileSyntheticSessionKeyForTerminalSync,
} from './controllers/session/sessionKeyController'
import useChatHitlController from './controllers/hitl/useChatHitlController'
import { executeChatStreamEvent } from './controllers/streaming/streamEventController'
import {
  executeExternalExecutionStream,
  executePrimaryChatStream,
} from './controllers/streaming/streamTransportController'
import { executeStopChatExecution } from './controllers/streaming/stopController'
import {
  executeApplyEventToBlocks,
  executeApplyLiveTurnBlocksThroughGate,
  executeResetSessionRuntimeState,
  executeResetStreamBlocks,
  executeTerminalizeVisibleStreamingAssistants,
  getOrCreateStreamState,
  hasActiveSessionRuntimeStreamGate as resolveActiveSessionRuntimeStreamGate,
  isSessionStreamInFlight as resolveSessionStreamInFlight,
  shouldPreserveSessionLiveProjection as resolveShouldPreserveSessionLiveProjection,
} from './controllers/streaming/streamStateController'
import { executeHandleChatScroll } from './controllers/surface/chatSurfaceController'
import {
  executeRuntimeSubscriptionSummarySync,
  executeSelectedSessionRuntimeReconciliation,
  runTerminalSessionSyncEffect,
  setupActiveSubscriptionStatusPoll,
  setupRuntimeResumeRefresh,
  setupSelectedSessionRuntimeBootstrap,
  setupSelectedSessionRuntimePoll,
} from './controllers/runtime/runtimeConvergenceController'
import {
  executeHydrateSessionMessages,
  executeLoadOlderSessionHistory,
  executeLoadSessionHistoryMessages,
  executeRecoverSessionHistory,
  executeRestoreOlderHistoryScroll,
  executeSessionMessageApply,
  resolveHasMoreOlderSessionHistory,
  shouldDeferHistoryPreloadUntilAfterApply,
  shouldSkipHistoryMessageApply,
} from './controllers/history/historyController'

import {
  executeAcknowledgeAcceptedInputInjection,
  executeAdmitDurableSteeringBoundary,
  executeApplyRuntimePendingInputInjections,
  executeCommitAcceptedInputInjectionState,
  executeHandleInputInjectionTurnStart,
  executeHydratePendingInputInjections,
  executeIsSessionBusyForInputInjection,
  executeNormalizeStaleRuntimeForFreshSend,
  executeRequestInputInjection,
  executeSetLatestUserPendingInputState,
  executeStagePendingInputInjectionBridge,
  setupPendingInputInjectionDrain,
} from './controllers/inputInjection/inputInjectionController'

import {
  executeCommitPendingStreamBlocksToAssistantIndex,
  executeEnsureCurrentTurnAssistantOwner,
  executeFinalizeAssistantTurn,
  executeFinalizeExecutionProgress,
  executePatchCurrentTurnAssistantBlocks,
  executePatchCurrentTurnAssistantMessage,
  executeRenderSyntheticUserTurnBoundary,
  executeResolveCurrentTurnAssistantOwner,
  executeSyncStreamStateBlocksFromOwner,
} from './controllers/turn/currentTurnController'
import {
  closeVoiceSessionBoundary as closeVoiceSessionBoundaryBridge,
  resetVoiceSessionSeedState as resetVoiceSessionSeedStateBridge,
  type VoiceSessionRefs,
} from './controllers/voice/voiceSessionBridge'
import {
  applyToolResultArtifactToViewport,
  resolveScopedViewportArtifactActions,
} from './viewportArtifactBridge'
import {
  areLiveViewportCandidateSlicesEqual,
  isViewportAttachmentEnabled,
  isViewportContextAttachment,
  mergeLiveViewportAttachment,
  resolveLiveViewportAttachmentCandidateFromSlices,
  selectLiveViewportCandidateSlices,
  upsertViewportContextAttachment,
  type LiveViewportSourceInstance,
} from './viewportAttachment'
import {
  buildChatMessagesFromHistory as buildChatMessagesFromHistoryRaw,
  createDraftSessionKey as createDraftSessionKeyRaw,
} from './session/historyBuilder'

import { resolveOldestSessionHistoryMessageOrder } from './session/sessionHistoryMerge'
import {
  invalidateDurableSessionHistoryStorage,
  invalidateSessionHistoryCacheStore,
  readSessionHistoryCacheStore,
  writeSessionHistoryCacheStore,
  type SessionHistoryCacheStore,
} from './session/sessionHistoryCache'

import {
  markOlderHistoryInitialWindowState,
  markOlderHistoryLoadingComplete,
  resetOlderHistoryPageStateStore,
  type SessionHistoryOlderPageStateStore,
} from './session/sessionOlderHistoryPageState'
import { collectSessionSubscriptionNameSyncPayloads } from './session/sessionSubscriptionNameSync'
import { resolveScopedSessionRuntimeConfig } from './session/sessionScopedRuntimeConfig'
import { normalizeSessionIdText } from './session/sessionTextNormalization'
import {
  clearScheduledSessionPlanningProjectionRefreshes,
  scheduleSessionPlanningProjectionRefreshOnToolFact,
} from './session/sessionPlanningProjectionRefresh'
import { shouldPruneEmptyAssistantTail } from './session/sessionEmptyAssistantTailPrunePolicy'
import { resolveSessionAliasChain } from './session/sessionAliasResolution'
import {
  filterSessionsForAI,
  trimFetchedSessionsPage,
} from './session/sessionList'
import { admitHitlRequest } from './session/sessionHitlSubscriptionAdmission'
import {
  extractSessionRuntimeSyncState,
  shouldRefreshSessionsListFromSync,
} from './sessionSyncPolicy'
import type { GoalLifecycleProjectionOverride } from '../goalLifecycleProjection'
import {
  ensureParallelContainerBlocks,
  updateParallelSlotBlocks,
} from './streaming/parallelBlocks'
import {
  resetUseChatCoreSharedRuntimeForTests,
  sharedChatRuntime,
  subscribePendingInputInjectionDrainOwnershipChanges,
  subscribePrimaryChatStreamOwnershipChanges,
  type StreamStateEntry,
} from './runtime/useChatCoreSharedRuntime'
import { IDLE_STREAMING_PHASE, notifyChatRuntimeMutation } from './runtime/chatRuntimeStore'
import {
  shouldProjectSessionUpdateToActiveSession,
  updateHitlProjectionState,
  updateHitlResidueProjectionState,
  updateStreamingPhaseProjectionState,
  updateTokenGridProjectionState,
  updateTokenSessionProjectionState,
} from './runtime/sessionProjectionState'
import {
  buildStreamEventFingerprint,
  registerStreamEventFingerprint,
} from './streaming/eventDedup'
import { createStreamBlockBuffer } from './streaming/streamBlockBuffer'
import {
  createLiveTurnReentryCatchup,
  type LiveTurnReentryCatchupRequest,
  type LiveTurnReentryProjectionCursor,
} from './streaming/liveTurnReentryCatchup'
import { applyCurrentTurnProjectionJournalDelta } from './streaming/currentTurnProjection'
import { fetchExecutionReentryJournalPage } from '../utils/streaming/execution'
import { getAuthToken } from '../utils/streaming/config'
import { getActiveStreamingDiagnosticsRecorder } from '../utils/streaming/streamDiagnostics'
import { shouldTreatStreamErrorAsBenignCompletionByPolicy } from './streaming/streamErrorCompletionPolicy'
import { isStreamTransportDelivering } from './streaming/streamTransportLiveness'
import type {
  CurrentTurnDurableSteeringSource,
  CurrentTurnProjectionAction,
} from './streaming/currentTurnProjection'

import type { CurrentTurnAssistantOwnerResolution } from './streaming/currentTurnAssistantOwnerResolution'
import {
  resolveActiveExternalExecutionTarget,
  type ExternalExecutionTarget,
} from './streaming/externalExecution'
import {
  normalizeScopedExternalTranscriptOwnerOverride,
  type StreamTranscriptOwner,
} from './streaming/externalTranscriptOwner'
import type { InputInjectionBoundaryRuntimeState } from './streaming/inputInjectionBoundary'
import {
  hasStreamTerminalEventReceived,
  markStreamTerminalEventReceived,
} from './streaming/streamTerminalState'
import { clearVoiceTurnBindingState } from './streaming/voiceTurnBindings'
import {
  logTurnOwnershipDebugEvent,
  type TurnOwnershipDebugPayload,
} from './streaming/streamDiagnostics'
import {
  executeHandleSend,
  type InputInjectionRequestResult,
  type ResolveSendSessionTargetParams,
  type SendSessionTarget,
} from './send/handleSendFlow'
import { shouldQueuePendingSendWithoutExecutionId } from './send/runtimeReadiness'
import type {
  Attachment,
  ChatMessage,
  HITLRequest,
  HistoryMessage,
  PendingMessagePayload,
  Session,
  SSEEvent,
  StreamingPhase,
  UseChatCoreOptions,
  UseChatCoreReturn,
  VoiceChatState,
} from './types'

export type {
  Attachment,
  ChatMessage,
  ContentPart,
  HITLDecisionParams,
  HITLRequest,
  HistoryMessage,
  PendingMessagePayload,
  Session,
  SSEEvent,
  StreamingPhase,
  UseChatCoreOptions,
  UseChatCoreReturn,
  VoiceChatState,
} from './types'

// ============================================================================
// Types
// ============================================================================

const STUDIO_SESSION_LIST_PAGE_SIZE = 100
const STUDIO_SESSION_LIST_REQUEST_LIMIT = STUDIO_SESSION_LIST_PAGE_SIZE + 1

interface EnsureCurrentTurnAssistantOwnerOptions {
  allowCreate?: boolean
  requireNewTurnBoundary?: boolean
  allowReuseCompletedCurrentTurnOwner?: boolean
  initializeNewTurnState?: boolean
  eventType?: string | null
  incomingTraceKey?: string | null
}

interface PatchCurrentTurnAssistantOwnerOptions {
  allowCreate?: boolean
  allowReuseCompletedCurrentTurnOwner?: boolean
  requireNewTurnBoundary?: boolean
  initializeNewTurnState?: boolean
  eventType?: string | null
  projectionAction?: CurrentTurnProjectionAction
  projectionSource?: string
}

interface ApplyStreamBlocksOptions {
  defer?: boolean
  preferNewTurnPlaceholder?: boolean
}
interface StreamBlockCommitTarget {
  // `false` means the commit did not land on any assistant owner message; the
  // stream block buffer keeps the staged snapshot and retries instead of
  // silently dropping the frame (the trailing-text loss seam).
  (updater: any, sessionKey?: string | null): void | false
}

export function __resetUseChatCoreSharedRuntimeForTests(): void {
  resetUseChatCoreSharedRuntimeForTests()
}

const hasActiveChatSurface = (): boolean => {
  const state = useStore.getState() as {
    chatPanelOpen?: boolean
    chatFullOpen?: boolean
    miniChatWindowIds?: string[]
  }
  return Boolean(
    state.chatPanelOpen ||
    state.chatFullOpen ||
    (Array.isArray(state.miniChatWindowIds) && state.miniChatWindowIds.length > 0)
  )
}

const SETTLED_HITL_RESUME_TOKEN_LIMIT_PER_SESSION = 8
const EMPTY_CHAT_MESSAGES: ReadonlyArray<unknown> = []
const EMPTY_AI_INSTANCES: ReadonlyArray<unknown> = []

type ChatSubscriptionEntry = ChatSubscription

// ============================================================================
// Hook Implementation
// ============================================================================

/**
 * useChatCore Hook
 *
 * @param options - Mode-specific options
 */
export function useChatCore(options: UseChatCoreOptions = {}): UseChatCoreReturn {
  const {
    enableVoice = true,
    enableGraphSync = true,
    enableSidebarRefresh = true,
    enableSlashCommands = true,
    enableDebugMode = true,
    enableSessionSelector = true,
    enableAutoCloseSidebar = true,
    scope,
  } = options

  const {
    isScopedRuntime,
    scopedDefaultSessionKey,
    scopedInitialSessionId,
    scopedInitialSessionKey,
  } = useMemo(() => resolveScopedSessionRuntimeConfig(scope), [
    scope?.id,
    scope?.initialSessionId,
    scope?.initialSessionKey,
  ])
  const viewportScope = useMemo(
    () => resolveViewportScope(scope?.viewport),
    [
      scope?.viewport?.bindMode,
      scope?.viewport?.canvasNodeId,
      scope?.viewport?.scopeKey,
      scope?.viewport?.targetAiId,
      scope?.viewport?.targetAiName,
    ]
  )
  const resolveScopedViewportScope = useCallback((ensureIfMissing = false) => {
    if (viewportScope) return viewportScope
    if (!ensureIfMissing) return null
    const ensureBoundViewport = scope?.viewport?.ensureBoundViewport
    if (typeof ensureBoundViewport !== 'function') return null
    const ensuredBinding = ensureBoundViewport()
    return resolveViewportScope(ensuredBinding)
  }, [scope?.viewport?.ensureBoundViewport, viewportScope])
  const scopedSessionCacheRef = useRef<Map<string, { sessionKey: string; sessionId: string | null }>>(new Map())
  const aiSessionCacheStore = isScopedRuntime ? scopedSessionCacheRef.current : aiSessionCache

  // Store state and actions
  const {
    addChatMessage,
    setChatMessages,
    updateLastChatMessage,
    updateChatMessage,
    removeChatMessage,
    setChatLoading,
    clearChat,
    activeSessionKey: storeActiveSessionKey,
    setActiveSessionKey: setStoreActiveSessionKey,
    migrateSessionKey,
    currentAI: storeCurrentAI,
    setCurrentAI,
    aiInstances,
    addNode,
    exportGraph,
    handleGraphSSEEvent,
    handleGraphExecutionEvent,
    resetExecutionState,
    scheduleExecutionReset,
    editModeEnabled,
    loadGraph,
    auth,
    addPendingMessage,
    consumePendingMessages,
    clearPendingMessages,

    consumePendingMessagesThrough,
    setChatInputDraft,
    refreshTools,
    refreshProcessors,
    refreshAIInstances,
    loadAllTools,
    getToolByName,
    sessionId: storeSessionId,
    sessionSyncVersion,
    lastSessionSyncEventType,
    lastSessionSyncEventData,
    chatSessionOpenRequest,
    setSessionId: setStoreSessionId,
    subscribeChatSession,
    unsubscribeChatSession,
    updateChatSubscriptionStatus,
    migrateChatSubscriptionKey,
    markChatSubscriptionSeen,
    chatSubscriptions,
  } = useStore((state) => ({
    addChatMessage: state.addChatMessage,
    setChatMessages: state.setChatMessages,
    updateLastChatMessage: state.updateLastChatMessage,
    updateChatMessage: state.updateChatMessage,
    removeChatMessage: state.removeChatMessage,
    setChatLoading: state.setChatLoading,
    clearChat: state.clearChat,
    activeSessionKey: state.activeSessionKey,
    setActiveSessionKey: state.setActiveSessionKey,
    migrateSessionKey: state.migrateSessionKey,
    currentAI: state.currentAI,
    setCurrentAI: (state as any).setCurrentAI,
    aiInstances: (state as any).aiInstances || EMPTY_AI_INSTANCES,
    addNode: state.addNode,
    exportGraph: state.exportGraph,
    handleGraphSSEEvent: state.handleGraphSSEEvent,
    handleGraphExecutionEvent: state.handleGraphExecutionEvent,
    resetExecutionState: state.resetExecutionState,
    scheduleExecutionReset: state.scheduleExecutionReset,
    editModeEnabled: state.editModeEnabled,
    loadGraph: state.loadGraph,
    auth: state.auth,
    addPendingMessage: state.addPendingMessage,
    consumePendingMessages: state.consumePendingMessages,
    clearPendingMessages: state.clearPendingMessages,

    consumePendingMessagesThrough: state.consumePendingMessagesThrough,
    setChatInputDraft: (state as any).setChatInputDraft ?? ((_: string, __?: string | null) => {}),
    refreshTools: state.refreshTools,
    refreshProcessors: state.refreshProcessors,
    refreshAIInstances: state.refreshAIInstances,
    loadAllTools: (state as any).loadAllTools,
    getToolByName: (state as any).getToolByName,
    sessionId: state.sessionId,
    sessionSyncVersion: (state as any).sessionSyncVersion || 0,
    lastSessionSyncEventType: (state as any).lastSessionSyncEventType || null,
    lastSessionSyncEventData: (state as any).lastSessionSyncEventData || null,
    chatSessionOpenRequest: (state as any).chatSessionOpenRequest || null,
    setSessionId: state.setSessionId,
    subscribeChatSession: (state as any).subscribeChatSession,
    unsubscribeChatSession: (state as any).unsubscribeChatSession,
    updateChatSubscriptionStatus: (state as any).updateChatSubscriptionStatus,
    migrateChatSubscriptionKey: (state as any).migrateChatSubscriptionKey,
    markChatSubscriptionSeen: (state as any).markChatSubscriptionSeen,
    chatSubscriptions: (state as any).chatSubscriptions || {},
  }), shallow)

  const [scopedSessionId, setScopedSessionId] = useState<string | null>(
    () => normalizeSessionIdText(scope?.initialSessionId) ?? null
  )
  const [scopedActiveSessionKey, setScopedActiveSessionKey] = useState<string>(scopedDefaultSessionKey)
  const scopedExternalSyncPendingRef = useRef(false)
  const lastScopedExternalSelectionRef = useRef<{
    sessionId: string | null
    sessionKey: string
  }>({
    sessionId: scopedInitialSessionId,
    sessionKey: scopedInitialSessionKey,
  })
  const [attachments, setAttachments] = useState<Attachment[]>([])
  const previousAttachmentPreviewUrlsRef = useRef<string[]>([])

  const sessionId = isScopedRuntime ? scopedSessionId : storeSessionId
  const activeSessionKey = isScopedRuntime ? scopedActiveSessionKey : storeActiveSessionKey
  const selectedChatMessages = useStore(
    useCallback((state) => {
      if (isScopedRuntime) {
        return selectStoreMessagesBySessionKey(state, scopedActiveSessionKey)
      }
      return selectStoreSessionMessages(
        state,
        storeActiveSessionKey || scopedDefaultSessionKey
      )
    }, [isScopedRuntime, scopedActiveSessionKey, storeActiveSessionKey, scopedDefaultSessionKey])
  )
  const selectedChatLoading = useStore(
    useCallback((state) => {
      if (isScopedRuntime) {
        return selectStoreLoadingBySessionKey(state, scopedActiveSessionKey)
      }
      return selectStoreLoadingBySessionKey(
        state,
        storeActiveSessionKey || scopedDefaultSessionKey
      )
    }, [isScopedRuntime, scopedActiveSessionKey, storeActiveSessionKey, scopedDefaultSessionKey])
  )

  const selectedPendingMessages = useStore(
    useCallback((state) => {
      const targetSessionKey = isScopedRuntime
        ? scopedActiveSessionKey
        : (storeActiveSessionKey || scopedDefaultSessionKey)
      return state.pendingMessagesBySession?.[targetSessionKey] || []
    }, [isScopedRuntime, scopedActiveSessionKey, storeActiveSessionKey, scopedDefaultSessionKey])
  )
  const currentInputScopeKey = isScopedRuntime
    ? scopedActiveSessionKey
    : (storeActiveSessionKey || scopedDefaultSessionKey)
  const selectedInputDraft = useStore(
    useCallback((state) => {
      if (isScopedRuntime) {
        return selectStoreDraftBySessionKey(state, scopedActiveSessionKey)
      }
      return selectStoreSessionDraft(
        state,
        storeActiveSessionKey || scopedDefaultSessionKey
      )
    }, [isScopedRuntime, scopedActiveSessionKey, storeActiveSessionKey, scopedDefaultSessionKey])
  )
  const currentAI = isScopedRuntime ? (scope?.currentAI as any) : (storeCurrentAI as any)
  const scopedExternalTranscriptOwnerOverride = isScopedRuntime
    ? normalizeScopedExternalTranscriptOwnerOverride(scope?.externalTranscriptOwner)
    : 'auto'
  const pendingGraphLoadCancelRef = useRef<(() => void) | null>(null)

  useEffect(() => {
    return () => {
      pendingGraphLoadCancelRef.current?.()
      pendingGraphLoadCancelRef.current = null
    }
  }, [])

  const scheduleGraphLoadAfterPaint = useCallback((
    cognitivePipeline: Parameters<typeof loadGraph>[0]
  ): void => {
    pendingGraphLoadCancelRef.current?.()
    pendingGraphLoadCancelRef.current = scheduleAfterNextPaint(() => {
      pendingGraphLoadCancelRef.current = null
      loadGraph(cognitivePipeline)
    })
  }, [loadGraph])

  const applyRequestedSessionOpenAIContext = useCallback((selectedAI: {
    ai_instance_id?: string | null
    cognitive_pipeline?: unknown
    [key: string]: unknown
  }): void => {
    if (isScopedRuntime) return
    setCurrentAI?.(selectedAI as any)
    scheduleGraphLoadAfterPaint((selectedAI.cognitive_pipeline ?? null) as Parameters<typeof loadGraph>[0])
  }, [isScopedRuntime, scheduleGraphLoadAfterPaint, setCurrentAI])
  const chatMessages = selectedChatMessages || EMPTY_CHAT_MESSAGES
  const chatLoading = selectedChatLoading
  const chatSubscriptionsRecord = (chatSubscriptions || {}) as Record<string, ChatSubscriptionEntry>
  const coreMessageCacheRef = useRef<WeakMap<object, ChatMessage>>(new WeakMap())
  const coreChatMessages = useMemo(
    () => toCoreChatMessages(chatMessages, coreMessageCacheRef.current),
    [chatMessages]
  )
  const normalizedCurrentAIId = typeof currentAI?.ai_instance_id === 'string'
    ? currentAI.ai_instance_id.trim()
    : ''
  const composerDraftStorageKey = resolveComposerDraftStorageKey({
    sessionId,
    activeSessionKey: currentInputScopeKey,
    currentAIId: normalizedCurrentAIId || null,
    isScopedRuntime,
    scopeId: scope?.id,
  })
  const shouldMaskMismatchedSessionSurface =
    !isScopedRuntime &&
    !doesSessionSelectionBelongToAI(
      {
        activeSessionKey,
        sessionId,
        chatSubscriptions: chatSubscriptionsRecord,
      },
      normalizedCurrentAIId || null,
    )
  const visibleActiveSessionKey = shouldMaskMismatchedSessionSurface ? 'default' : activeSessionKey
  const visibleSessionId = shouldMaskMismatchedSessionSurface ? null : sessionId
  const visibleCoreChatMessages = shouldMaskMismatchedSessionSurface ? [] : coreChatMessages
  const visibleChatLoading = shouldMaskMismatchedSessionSurface ? false : chatLoading

  useEffect(() => {
    setLocalInput(selectedInputDraft)
  }, [currentInputScopeKey, selectedInputDraft])

  const setInput = useCallback((value: string): void => {
    const nextValue = typeof value === 'string' ? value : ''
    const targetSessionKey = currentInputScopeKey || activeSessionKeyRef.current || sessionId || 'default'
    setLocalInput(nextValue)
    if (shouldMaskMismatchedSessionSurface) return
    setChatInputDraft(nextValue, targetSessionKey)
  }, [
    currentInputScopeKey,
    sessionId,
    setChatInputDraft,
    shouldMaskMismatchedSessionSurface,
  ])

  /**
   * Returns a rejected send to the composer without destroying newer work.
   *
   * The composer is cleared before the backend answers, so a terminal rejection
   * would otherwise leave the owner's text nowhere. Read the freshest draft from
   * the store rather than the render-time value: if the owner already started
   * typing something else, that text wins and the rejected input is not restored
   * over it.
   */
  const restoreRejectedInput = useCallback((text: string): void => {
    if (!text) return
    const snapshot = useStore.getState()
    const currentDraft = isScopedRuntime
      ? selectStoreDraftBySessionKey(snapshot, scopedActiveSessionKey)
      : selectStoreSessionDraft(snapshot, storeActiveSessionKey || scopedDefaultSessionKey)
    if (currentDraft) return
    setInput(text)
  }, [
    isScopedRuntime,
    scopedActiveSessionKey,
    scopedDefaultSessionKey,
    setInput,
    storeActiveSessionKey,
  ])

  const composerDraftSnapshotRef = useRef({
    attachments,
    composerDraftStorageKey,
    selectedInputDraft,
    shouldMaskMismatchedSessionSurface,
  })
  composerDraftSnapshotRef.current = {
    attachments,
    composerDraftStorageKey,
    selectedInputDraft,
    shouldMaskMismatchedSessionSurface,
  }

  const snapshotComposerDraft = useCallback((nextInput?: string, nextAttachments?: Attachment[]): void => {
    const {
      attachments,
      composerDraftStorageKey,
      selectedInputDraft,
      shouldMaskMismatchedSessionSurface,
    } = composerDraftSnapshotRef.current
    if (shouldMaskMismatchedSessionSurface) return
    const resolvedInput = typeof nextInput === 'string' ? nextInput : selectedInputDraft
    saveComposerDraftToStorage(composerDraftStorageKey, {
      input: resolvedInput,
      attachments: Array.isArray(nextAttachments) ? nextAttachments : attachments,
    })
  }, [])

  useEffect(() => {
    const previousPreviewUrls = previousAttachmentPreviewUrlsRef.current
    const nextPreviewUrls = collectRevocableAttachmentPreviewUrls(attachments)
    const nextPreviewSet = new Set(nextPreviewUrls)
    const removedPreviewUrls = previousPreviewUrls.filter((previewUrl) => !nextPreviewSet.has(previewUrl))
    if (removedPreviewUrls.length > 0) {
      revokeAttachmentPreviewUrls(removedPreviewUrls.map((previewUrl) => ({ preview_url: previewUrl } as Attachment)))
    }
    previousAttachmentPreviewUrlsRef.current = nextPreviewUrls
  }, [attachments])

  useEffect(() => {
    return () => {
      if (previousAttachmentPreviewUrlsRef.current.length === 0) return
      revokeAttachmentPreviewUrls(
        previousAttachmentPreviewUrlsRef.current.map((previewUrl) => ({ preview_url: previewUrl } as Attachment))
      )
      previousAttachmentPreviewUrlsRef.current = []
    }
  }, [])

  const effectiveViewportScope = viewportScope
  const activeViewportIdForLiveAttachment = useStore((state) => (
    (state as { activeViewportId?: string | null }).activeViewportId || null
  ))
  const liveViewportCandidateSlices = useStore(
    useCallback((state) => selectLiveViewportCandidateSlices({
      viewportInstances: (state as { viewportInstances?: Array<LiveViewportSourceInstance | null | undefined> }).viewportInstances,
    }), []),
    areLiveViewportCandidateSlicesEqual,
  )
  const derivedLiveViewportAttachment = useMemo(
    () => resolveLiveViewportAttachmentCandidateFromSlices({
      activeViewportId: activeViewportIdForLiveAttachment,
      candidateSlices: liveViewportCandidateSlices,
      scope: effectiveViewportScope,
    }),
    [activeViewportIdForLiveAttachment, effectiveViewportScope, liveViewportCandidateSlices]
  )
  const liveViewportAttachment = useMemo(
    () => mergeLiveViewportAttachment(derivedLiveViewportAttachment, attachments),
    [attachments, derivedLiveViewportAttachment]
  )
  const effectiveAttachments = useMemo(
    () => (
      liveViewportAttachment
        ? (upsertViewportContextAttachment(attachments as any, liveViewportAttachment as any) as Attachment[])
        : attachments
    ),
    [attachments, liveViewportAttachment]
  )

  useLayoutEffect(() => {
    const hasLiveViewportAttachment = attachments.some((attachment) => isViewportContextAttachment(attachment as any))
    if (!derivedLiveViewportAttachment && !hasLiveViewportAttachment) return
    setAttachments((prev) => {
      const next = upsertViewportContextAttachment(prev as any, derivedLiveViewportAttachment as any) as Attachment[]
      return next === prev ? prev : next
    })
  }, [attachments, derivedLiveViewportAttachment])

  const setAttachmentsPreservingLiveViewport = useCallback((
    next: Attachment[] | ((previous: Attachment[]) => Attachment[])
  ) => {
    setAttachments((prev) => {
      const resolved = typeof next === 'function'
        ? next(prev)
        : next
      const normalized = Array.isArray(resolved)
        ? resolved.filter((attachment): attachment is Attachment => Boolean(attachment))
        : []
      if (!liveViewportAttachment) {
        return normalized
      }
      const withoutLive = normalized.filter((attachment) => !isViewportContextAttachment(attachment as any))
      return upsertViewportContextAttachment(withoutLive as any, liveViewportAttachment as any) as Attachment[]
    })
  }, [liveViewportAttachment])

  const setSessionId = useCallback((id: string | null): void => {
    if (!isScopedRuntime) {
      setStoreSessionId(id)
      return
    }
    setScopedSessionId((prev) => {
      if (prev === id) return prev
      return id
    })
    if (id) {
      setScopedActiveSessionKey((prev) => (prev === id ? prev : id))
    }
  }, [isScopedRuntime, setStoreSessionId])

  const setActiveSessionKey = useCallback((sessionKey: string): void => {
    // Update ref synchronously so setStreamingPhaseForSession checks pass
    // for any SSE events that arrive before useEffect([activeSessionKey]) fires.
    if (typeof sessionKey === 'string' && sessionKey.trim().length > 0) {
      activeSessionKeyRef.current = sessionKey.trim()
    }
    if (!isScopedRuntime) {
      setStoreActiveSessionKey(sessionKey)
      return
    }
    const normalized = (typeof sessionKey === 'string' && sessionKey.trim().length > 0)
      ? sessionKey.trim()
      : scopedDefaultSessionKey
    setScopedActiveSessionKey((prev) => (prev === normalized ? prev : normalized))
  }, [isScopedRuntime, scopedDefaultSessionKey, setStoreActiveSessionKey])

  useLayoutEffect(() => {
    if (!isScopedRuntime) return
    const previous = lastScopedExternalSelectionRef.current
    if (
      previous.sessionId === scopedInitialSessionId
      && previous.sessionKey === scopedInitialSessionKey
    ) {
      return
    }
    lastScopedExternalSelectionRef.current = {
      sessionId: scopedInitialSessionId,
      sessionKey: scopedInitialSessionKey,
    }
    scopedExternalSyncPendingRef.current = true
    setScopedSessionId((prev) => (prev === scopedInitialSessionId ? prev : scopedInitialSessionId))
    setScopedActiveSessionKey((prev) => (prev === scopedInitialSessionKey ? prev : scopedInitialSessionKey))
  }, [isScopedRuntime, scopedInitialSessionId, scopedInitialSessionKey])

  useEffect(() => {
    if (!isScopedRuntime) return
    if (scopedExternalSyncPendingRef.current) {
      if (
        scopedSessionId === scopedInitialSessionId
        && scopedActiveSessionKey === scopedInitialSessionKey
      ) {
        scopedExternalSyncPendingRef.current = false
      }
      return
    }
    const currentScopedSelection = {
      sessionId: scopedSessionId,
      sessionKey: scopedActiveSessionKey || scopedInitialSessionKey,
    }
    if (
      currentScopedSelection.sessionId === scopedInitialSessionId
      && currentScopedSelection.sessionKey === scopedInitialSessionKey
    ) {
      return
    }
    scope?.onSessionSelectionChange?.(currentScopedSelection)
    if (!scope?.onSessionSelectionChange) {
      scope?.onSessionIdChange?.(currentScopedSelection.sessionId)
    }
  }, [
    isScopedRuntime,
    scope,
    scopedActiveSessionKey,
    scopedInitialSessionId,
    scopedInitialSessionKey,
    scopedSessionId,
  ])

  // Local state
  const [input, setLocalInput] = useState(() => selectedInputDraft)
  const [sessions, setSessions] = useState<Session[]>([])
  const [sessionsOpen, setSessionsOpen] = useState(false)
  const [loadingSessions, setLoadingSessions] = useState(false)
  const [loadingMoreSessions, setLoadingMoreSessions] = useState(false)
  const [refreshingSessions, setRefreshingSessions] = useState(false)
  const [hasMoreSessions, setHasMoreSessions] = useState(false)
  const [debugMode, setDebugMode] = useState(enableDebugMode)
  const [hitlRequest, setHitlRequest] = useState<HITLRequest | null>(null)
  const [hitlSubmitting, setHitlSubmitting] = useState(false)
  const [goalLifecycleOverride, setGoalLifecycleOverride] = useState<GoalLifecycleProjectionOverride | null>(null)
  const [hitlVisible, setHitlVisible] = useState(false)
  const [hitlResidue, setHitlResidue] = useState<RuntimeResidue | null>(null)
  const hasPendingHitl = Boolean(hitlRequest && hitlRequest.status !== 'not_accepted')
  const [interruptMode, setInterruptMode] = useState<string>(() => {
    try {
      return localStorage.getItem('kait-interrupt-mode') || 'save'
    } catch {
      return 'save'
    }
  })
  const [voiceSettingsOpen, setVoiceSettingsOpen] = useState(false)
  const [showScrollToLatest, setShowScrollToLatest] = useState(false)
  const [loadingOlderSessionHistory, setLoadingOlderSessionHistory] = useState(false)
  const [olderHistoryAvailabilityVersion, setOlderHistoryAvailabilityVersion] = useState(0)
  const previousComposerDraftStorageKeyRef = useRef<string | null>(null)
  const skipNextComposerDraftSaveKeyRef = useRef<string | null>(null)
  const pendingComposerDraftSaveRef = useRef<{
    composerDraftStorageKey: string
    input: string
    attachments: Attachment[]
  } | null>(null)
  const pendingComposerDraftSaveTimerRef = useRef<number | null>(null)
  const pendingComposerDraftSaveIdleCancelRef = useRef<(() => void) | null>(null)

  const cancelPendingComposerDraftSaveTimer = useCallback((): void => {
    if (pendingComposerDraftSaveTimerRef.current === null) return
    window.clearTimeout(pendingComposerDraftSaveTimerRef.current)
    pendingComposerDraftSaveTimerRef.current = null
  }, [])

  const cancelPendingComposerDraftSaveIdle = useCallback((): void => {
    const cancelIdle = pendingComposerDraftSaveIdleCancelRef.current
    pendingComposerDraftSaveIdleCancelRef.current = null
    cancelIdle?.()
  }, [])

  const flushPendingComposerDraftSave = useCallback((): void => {
    cancelPendingComposerDraftSaveTimer()
    cancelPendingComposerDraftSaveIdle()

    const pendingDraft = pendingComposerDraftSaveRef.current
    pendingComposerDraftSaveRef.current = null
    if (!pendingDraft) return

    saveComposerDraftToStorage(pendingDraft.composerDraftStorageKey, {
      input: pendingDraft.input,
      attachments: pendingDraft.attachments,
    })
  }, [cancelPendingComposerDraftSaveIdle, cancelPendingComposerDraftSaveTimer])

  const scheduleComposerDraftSave = useCallback((draft: {
    composerDraftStorageKey: string
    input: string
    attachments: Attachment[]
  }): void => {
    pendingComposerDraftSaveRef.current = draft
    cancelPendingComposerDraftSaveTimer()
    cancelPendingComposerDraftSaveIdle()

    pendingComposerDraftSaveTimerRef.current = window.setTimeout(() => {
      pendingComposerDraftSaveTimerRef.current = null
      pendingComposerDraftSaveIdleCancelRef.current = schedulePostPaintIdle(() => {
        pendingComposerDraftSaveIdleCancelRef.current = null
        flushPendingComposerDraftSave()
      })
    }, COMPOSER_DRAFT_SAVE_DEBOUNCE_MS)
  }, [cancelPendingComposerDraftSaveIdle, cancelPendingComposerDraftSaveTimer, flushPendingComposerDraftSave])

  useEffect(() => {
    return () => {
      flushPendingComposerDraftSave()
    }
  }, [flushPendingComposerDraftSave])

  useEffect(() => {
    if (shouldMaskMismatchedSessionSurface) return

    const previousStorageKey = previousComposerDraftStorageKeyRef.current
    if (previousStorageKey === composerDraftStorageKey) return
    flushPendingComposerDraftSave()

    const targetSessionKey = currentInputScopeKey || activeSessionKeyRef.current || sessionId || 'default'
    const hasLocalNonViewportAttachments = attachments.some(
      (attachment) => !isViewportContextAttachment(attachment as any)
    )

    if (
      previousStorageKey
      && previousStorageKey !== composerDraftStorageKey
      && isEphemeralComposerDraftStorageKey(previousStorageKey)
      && isConcreteComposerDraftStorageKey(composerDraftStorageKey)
      && (input.trim().length > 0 || hasLocalNonViewportAttachments)
    ) {
      saveComposerDraftToStorage(composerDraftStorageKey, {
        input,
        attachments,
      })
      clearComposerDraftFromStorage(previousStorageKey)
    }

    skipNextComposerDraftSaveKeyRef.current = composerDraftStorageKey

    const persistedDraft = loadComposerDraftFromStorage(composerDraftStorageKey)
    if (persistedDraft) {
      if (persistedDraft.input !== selectedInputDraft) {
        setChatInputDraft(persistedDraft.input, targetSessionKey)
      }
      setAttachmentsPreservingLiveViewport(persistedDraft.attachments as Attachment[])
    } else {
      setAttachmentsPreservingLiveViewport([])
    }

    previousComposerDraftStorageKeyRef.current = composerDraftStorageKey
  }, [
    attachments,
    composerDraftStorageKey,
    currentInputScopeKey,
    input,
    selectedInputDraft,
    sessionId,
    setAttachmentsPreservingLiveViewport,
    setChatInputDraft,
    shouldMaskMismatchedSessionSurface,
    flushPendingComposerDraftSave,
  ])

  useEffect(() => {
    if (shouldMaskMismatchedSessionSurface) return
    if (skipNextComposerDraftSaveKeyRef.current === composerDraftStorageKey) {
      skipNextComposerDraftSaveKeyRef.current = null
      return
    }
    scheduleComposerDraftSave({
      composerDraftStorageKey,
      input,
      attachments,
    })
  }, [attachments, composerDraftStorageKey, input, scheduleComposerDraftSave, shouldMaskMismatchedSessionSurface])

  // Ensure tool catalog is loaded for per-tool render overrides
  useEffect(() => {
    loadAllTools?.().catch(() => { })
  }, [loadAllTools])

  useEffect(() => {
    if (!enableSessionSelector || !subscribeChatSession) return

    collectSessionSubscriptionNameSyncPayloads({
      currentAI,
      sessions,
      subscriptions: chatSubscriptionsRecord,
    }).forEach((payload) => {
      subscribeChatSession(payload)
    })
  }, [chatSubscriptionsRecord, currentAI, enableSessionSelector, sessions, subscribeChatSession])

  const resolveToolSlotConfig = useCallback(
    (toolName: string) => resolveCustomToolSlotConfig(getToolByName, toolName),
    [getToolByName]
  )

  // Streaming phase state (for StreamingIndicator)
  const [streamingPhase, setStreamingPhase] = useState<StreamingPhase>({
    phase: 'idle',
    toolName: null,
    processorName: null,
    step: null,
    startTime: null,
  })
  const [tokenGrid, setTokenGrid] = useState<TokenGridState | null>(null)
  const [tokenSession, setTokenSession] = useState<TokenSessionState | null>(null)
  const [sessionExecutionActiveCount, setSessionExecutionActiveCount] = useState(0)

  const [primaryChatStreamOwnershipVersion, setPrimaryChatStreamOwnershipVersion] = useState(0)

  const [pendingInputInjectionDrainOwnershipVersion, setPendingInputInjectionDrainOwnershipVersion] = useState(0)
  const [deletingMessageIds, setDeletingMessageIds] = useState<Record<string, boolean>>({})
  const [deletingTurnMessageIds, setDeletingTurnMessageIds] = useState<Record<string, boolean>>({})

  // Refs
  const messagesEndRef = useRef<HTMLDivElement>(null)
  const scrollContainerRef = useRef<HTMLDivElement>(null)
  const shouldAutoScrollRef = useRef(true)
  const autoScrollRafRef = useRef<number | null>(null)
  const autoScrollEffectSessionKeyRef = useRef<string | null>(null)
  const programmaticScrollUntilRef = useRef(0)
  const showScrollToLatestRef = useRef(false)
  const lastObservedScrollTopRef = useRef<number | null>(null)
  const pendingSelectionAutoScrollRef = useRef<string | null>(null)
  const scrollLockDepthRef = useRef(0)
  const lockedAutoScrollRef = useRef<boolean | null>(null)
  const lockedScrollTopRef = useRef<number | null>(null)
  const olderHistoryScrollPreservationRef = useRef<{ sessionKey: string; until: number } | null>(null)
  const sessionIdRef = useRef<string | null>(sessionId)
  const prevAIIdRef = useRef<string | undefined>(currentAI?.ai_instance_id)
  const currentAIIdRef = useRef<string | undefined>(currentAI?.ai_instance_id)
  const isMountedRef = useRef(true)

  useEffect(() => subscribePrimaryChatStreamOwnershipChanges(() => {
    if (isMountedRef.current) {
      setPrimaryChatStreamOwnershipVersion((version) => version + 1)
    }
  }), [])

  useEffect(() => subscribePendingInputInjectionDrainOwnershipChanges(() => {
    if (isMountedRef.current) {
      setPendingInputInjectionDrainOwnershipVersion((version) => version + 1)
    }
  }), [])
  const unloadSnapshotDoneRef = useRef(false)

  // Ref to hold the latest stream event handler callback
  const handleStreamEventRef = useRef<((event: SSEEvent, sessionKey: string) => void | Promise<void>) | null>(null)
  const startExternalExecutionStreamRef = useRef<((target: ExternalExecutionTarget) => Promise<void>) | null>(null)

  const streamStateBySessionRef = useRef<Record<string, StreamStateEntry>>(sharedChatRuntime.streamStateBySession)
  const streamingContentBySessionRef = useRef<Record<string, string>>(sharedChatRuntime.streamingContentBySession)
  const nodeTerminalBySessionRef = useRef<Record<string, boolean>>(sharedChatRuntime.nodeTerminalBySession)
  const inputInjectionBoundaryStateRef = useRef<InputInjectionBoundaryRuntimeState>({
    pendingInputInjectionBySession: sharedChatRuntime.pendingInputInjectionBySession,
    pendingInputInjectionAwaitTerminalBySession: sharedChatRuntime.pendingInputInjectionAwaitTerminalBySession,
    pendingInputInjectionDeferredTurnStartBySession: sharedChatRuntime.pendingInputInjectionDeferredTurnStartBySession,
    pendingInputInjectionBoundaryAppliedBySession: sharedChatRuntime.pendingInputInjectionBoundaryAppliedBySession,
    pendingInputInjectionBufferedSignalEventsBySession: sharedChatRuntime.pendingInputInjectionBufferedSignalEventsBySession,
    pendingInputInjectionSuppressTerminalBySession: sharedChatRuntime.pendingInputInjectionSuppressTerminalBySession,
    handledInputInjectionBySession: sharedChatRuntime.handledInputInjectionBySession,
  })
  const streamingPhaseBySessionRef = useRef<Record<string, StreamingPhase>>(sharedChatRuntime.streamingPhaseBySession)
  const tokenGridBySessionRef = useRef<Record<string, TokenGridState | null>>(sharedChatRuntime.tokenGridBySession)
  const tokenSessionBySessionRef = useRef<Record<string, TokenSessionState | null>>(sharedChatRuntime.tokenSessionBySession)
  const hitlRequestBySessionRef = useRef<Record<string, HITLRequest | null>>(sharedChatRuntime.hitlRequestBySession)
  const hitlVisibleBySessionRef = useRef<Record<string, boolean>>(sharedChatRuntime.hitlVisibleBySession)
  const hitlResidueBySessionRef = useRef<Record<string, RuntimeResidue | null>>(sharedChatRuntime.hitlResidueBySession)
  const settledHitlResumeTokensBySessionRef = useRef<Record<string, Set<string>>>(
    sharedChatRuntime.settledHitlResumeTokensBySession
  )

  const hitlSubmissionInFlightByTokenRef = useRef<Map<string, Promise<unknown>>>(new Map())
  const abortControllersRef = useRef<Map<string, AbortController>>(sharedChatRuntime.abortControllers)

  const primaryChatStreamOwnersRef = useRef<Map<string, Set<symbol>>>(
    sharedChatRuntime.primaryChatStreamOwners
  )
  const pendingInputInjectionDrainOwnersRef = useRef<Map<string, symbol>>(
    sharedChatRuntime.pendingInputInjectionDrainOwners
  )
  const streamTransportActivityBySessionRef = useRef<Record<string, number>>(
    sharedChatRuntime.streamTransportActivityBySession
  )
  const executionIdBySessionRef = useRef<Map<string, string>>(sharedChatRuntime.executionIds)
  const externalExecutionSourceBySessionRef = useRef<Record<string, 'trigger' | 'delegation'>>({})
  const externalExecutionTranscriptOwnerBySessionRef = useRef<Record<string, StreamTranscriptOwner>>({})
  const sessionAliasRef = useRef<Map<string, string>>(sharedChatRuntime.sessionAliases)
  const pendingCancelBySessionRef = useRef<Set<string>>(sharedChatRuntime.pendingCancelSessions)
  const pendingReplayStartTimersRef = useRef<Map<string, ReturnType<typeof setTimeout>>>(
    sharedChatRuntime.pendingReplayStartTimers
  )
  const streamEventFingerprintsBySessionRef = useRef<Record<string, Map<string, number>>>(
    sharedChatRuntime.streamEventFingerprintsBySession
  )
  const lastRuntimeActiveCountBySessionRef = useRef<Record<string, number>>({})
  const activeGoalContinuationBySessionRef = useRef<Record<string, boolean>>({})
  const lastPendingRuntimeHydrationSignatureBySessionRef = useRef<Record<string, string>>({})
  const historyLoadingBySessionRef = useRef<Set<string>>(new Set())

  const handledTerminalSessionSyncVersionBySessionRef = useRef<Record<string, number>>({})
  const pendingTerminalSessionSyncVersionBySessionRef = useRef<Record<string, number>>({})
  const terminalSessionSyncRetryAttemptsBySessionRef = useRef<Record<string, number>>({})
  const terminalSessionSyncRetryTimersBySessionRef = useRef<Record<string, ReturnType<typeof setTimeout>>>({})
  const runtimeSubscriptionBootstrapBySessionRef = useRef<Set<string>>(new Set())
  const runtimePendingHydrationInFlightBySessionRef = useRef<Set<string>>(new Set())
  const preloadedSegmentTypesRef = useRef<Set<string>>(new Set())
  const handleSendDispatchGuardRef = useRef(false)
  const sessionSelectionVersionRef = useRef(0)
  const handledChatSessionOpenRequestIdRef = useRef(0)
  const loadSessionsRequestVersionRef = useRef(0)
  const visibleSessionsLoadRequestVersionRef = useRef(0)
  const sessionListRequestsByAiRef = useRef<Map<string, Promise<Session[]>>>(
    sharedChatRuntime.sessionListRequestsByAi
  )
  const loadingMoreSessionsRef = useRef(false)
  const refreshingSessionsRef = useRef(false)
  const sessionListLoadedCountByAiRef = useRef<Map<string, number>>(
    sharedChatRuntime.sessionListLoadedCountByAi
  )
  const sessionListHasMoreByAiRef = useRef<Map<string, boolean>>(
    sharedChatRuntime.sessionListHasMoreByAi
  )
  const historyAbortControllerBySessionRef = useRef<Map<string, AbortController>>(new Map())
  const olderHistoryAbortControllerBySessionRef = useRef<Map<string, AbortController>>(new Map())
  const olderHistoryPageStateBySessionRef = useRef<SessionHistoryOlderPageStateStore>(new Map())
  const sessionHistoryCacheRef = useRef<SessionHistoryCacheStore>(new Map())
  const activeSessionKeyRef = useRef<string>(activeSessionKey)
  const lastObservedSelectionKeyRef = useRef<string | null>(null)
  const lastActivatedSelectionRef = useRef<{
    sessionKey: string
    source: 'user_select' | 'reconcile' | 'restore' | 'draft_reset' | 'seed_reconcile'
  } | null>(null)
  const chatMessagesRef = useRef<ChatMessage[]>(coreChatMessages)
  const voiceCancelRef = useRef<(() => void) | null>(null)
  const voiceExitModeRef = useRef<(() => boolean) | null>(null)
  const isVoiceModeActiveRef = useRef(false)
  const voiceSessionSeedRef = useRef<string | null>(sessionId ?? null)
  const voiceSessionSeedPromiseRef = useRef<Promise<string | null> | null>(null)
  const voiceTurnSessionByIdRef = useRef<Map<string, string>>(new Map())
  const activeVoiceTurnIdRef = useRef<string | null>(null)
  const voiceTurnStartedRef = useRef<Set<string>>(new Set())
  const voiceTurnLastTranscriptRef = useRef<Map<string, string>>(new Map())
  const voiceSessionRefs: VoiceSessionRefs = {
    cancelRef: voiceCancelRef,
    exitModeRef: voiceExitModeRef,
    isModeActiveRef: isVoiceModeActiveRef,
    sessionSeedRef: voiceSessionSeedRef,
    sessionSeedPromiseRef: voiceSessionSeedPromiseRef,
    turnSessionByIdRef: voiceTurnSessionByIdRef,
    activeTurnIdRef: activeVoiceTurnIdRef,
    turnStartedRef: voiceTurnStartedRef,
    turnLastTranscriptRef: voiceTurnLastTranscriptRef,
  }
  const deletingMessageIdsRef = useRef<Record<string, boolean>>({})
  const deletingTurnMessageIdsRef = useRef<Record<string, boolean>>({})
  const lastEdgeTypeBySessionRef = useRef<Record<string, string>>(sharedChatRuntime.lastEdgeTypeBySession)
  const streamBlockCommitRef = useRef<StreamBlockCommitTarget | null>(null)
  const streamBlockBufferRef = useRef<ReturnType<typeof createStreamBlockBuffer> | null>(null)
  if (!streamBlockBufferRef.current) {
    streamBlockBufferRef.current = createStreamBlockBuffer((sessionKey, blocks) => {
      const commitTarget = streamBlockCommitRef.current
      if (!commitTarget) return false
      if (commitTarget({ blocks }, sessionKey) === false) return false
      getActiveStreamingDiagnosticsRecorder()?.recordStreamBlockBufferCommit(sessionKey)
      return undefined
    })
  }

  const preloadSegmentTypesIfNeeded = (types: string[]) => {
    if (types.length === 0) return
    const normalized = Array.from(new Set(types.map((type) => String(type || '').trim()).filter(Boolean)))
    if (normalized.length === 0) return

    const report = usePerformanceStore.getState().chatSessionOpenReport
    const aggressiveDedupe = report?.mostCommonBottleneck === 'preload'
    const unseen = normalized.filter((type) => !preloadedSegmentTypesRef.current.has(type))
    const target = aggressiveDedupe ? unseen : normalized
    if (target.length === 0) return

    target.forEach((type) => preloadedSegmentTypesRef.current.add(type))
    segmentRegistry.preloadTypes(target).catch(() => {})
  }

  useEffect(() => {
    currentAIIdRef.current = currentAI?.ai_instance_id
  }, [currentAI?.ai_instance_id])

  useEffect(() => {
    sessionIdRef.current = sessionId
  }, [sessionId])

  const readLiveCurrentAIId = useCallback((): string | undefined => {
    if (isScopedRuntime) return currentAIIdRef.current
    const live = useStore.getState().currentAI?.ai_instance_id
    return typeof live === 'string' ? live : undefined
  }, [isScopedRuntime])

  const resolveSessionKey = useCallback(
    (sessionKey?: string | null): string => {
      const fallbackSessionKey = sessionKey || activeSessionKeyRef.current || sessionId || 'default'
      return resolveSessionAliasChain(sessionAliasRef.current, fallbackSessionKey)
    },
    [sessionId]
  )

  const syncSessionDataId = useCallback((nextSessionId: string | null): void => {
    const normalizedSessionId = typeof nextSessionId === 'string' ? nextSessionId.trim() : ''
    setSessionId(normalizedSessionId || null)
  }, [setSessionId])

  const activateSession = useCallback((params: {
    sessionKey: string
    sessionId: string | null
    source: 'user_select' | 'reconcile' | 'restore' | 'draft_reset' | 'seed_reconcile'
  }): void => {
    const normalizedSessionKey = typeof params.sessionKey === 'string' ? params.sessionKey.trim() : ''
    if (!normalizedSessionKey) return

    const resolvedSelectionTargetKey = resolveSessionKey(normalizedSessionKey) || normalizedSessionKey
    lastActivatedSelectionRef.current = {
      sessionKey: resolvedSelectionTargetKey,
      source: params.source,
    }

    setActiveSessionKey(normalizedSessionKey)
    syncSessionDataId(params.sessionId)

    if (
      params.source === 'user_select' ||
      params.source === 'restore' ||
      params.source === 'draft_reset'
    ) {
      olderHistoryScrollPreservationRef.current = null
      pendingSelectionAutoScrollRef.current = normalizedSessionKey
      shouldAutoScrollRef.current = true
      programmaticScrollUntilRef.current = 0
      return
    }

    const pendingSelectionKey = pendingSelectionAutoScrollRef.current
    if (!pendingSelectionKey) return

    const resolvedPendingSelectionKey = resolveSessionKey(pendingSelectionKey)
    const resolvedActivatedSessionKey = resolveSessionKey(normalizedSessionKey)
    if (resolvedPendingSelectionKey !== resolvedActivatedSessionKey) {
      pendingSelectionAutoScrollRef.current = null
    }
  }, [resolveSessionKey, setActiveSessionKey, syncSessionDataId])

  const pruneEmptyAssistantTail = useCallback((sessionKey?: string | null): void => {
    const key = resolveSessionKey(sessionKey)
    const messages = toCoreChatMessages(
      selectStoreSessionMessages(useStore.getState(), key),
      coreMessageCacheRef.current
    )
    if (!messages.length) return
    const tailIndex = messages.length - 1
    const tail = messages[tailIndex]
    const streamedContent = streamingContentBySessionRef.current[key]
    if (shouldPruneEmptyAssistantTail(tail, streamedContent)) {
      removeChatMessage(tailIndex, key)
    }
  }, [resolveSessionKey, removeChatMessage])

  const markTerminalEventReceivedForSession = useCallback((sessionKey?: string | null, eventType?: string): void => {
    markStreamTerminalEventReceived(
      streamStateBySessionRef.current,
      resolveSessionKey(sessionKey),
      eventType,
    )
  }, [resolveSessionKey])

  const hasTerminalEventReceivedForSession = useCallback(
    (sessionKey?: string | null): boolean => {
      return hasStreamTerminalEventReceived(
        streamStateBySessionRef.current,
        resolveSessionKey(sessionKey),
      )
    },
    [resolveSessionKey]
  )

  const shouldTreatStreamErrorAsBenignCompletion = useCallback(
    (error: unknown, sessionKey?: string | null): boolean => {
      const key = resolveSessionKey(sessionKey)
      const messages = toCoreChatMessages(
        selectStoreSessionMessages(useStore.getState(), key),
        coreMessageCacheRef.current
      )
      const streamState = streamStateBySessionRef.current[key]

      return shouldTreatStreamErrorAsBenignCompletionByPolicy({
        error,
        messages,
        streamedContent: streamingContentBySessionRef.current[key],
        blocks: streamState?.blocks,
        terminalEventReceived: Boolean(streamState?.terminalEventReceived),
      })
    },
    [resolveSessionKey]
  )

  const setStreamingPhaseForSession = useCallback(
    (sessionKey: string, phase: StreamingPhase): void => {
      if (!updateStreamingPhaseProjectionState(streamingPhaseBySessionRef.current, sessionKey, phase)) return

      notifyChatRuntimeMutation({ type: 'streaming_phase', sessionKey })
      if (!isMountedRef.current) return
      // Resolve sessionKey through the alias chain. This handles the race window
      // where activeSessionKeyRef.current hasn't been updated yet (e.g. via the
      // scoped external-sync useEffect that bypasses setActiveSessionKey), but the
      // alias from session_initialized was already set.
      if (shouldProjectSessionUpdateToActiveSession({
        activeSessionKey: activeSessionKeyRef.current,
        sessionKey,
        sessionAliases: sessionAliasRef.current,
      })) {
        setStreamingPhase(phase)
      }
    },
    []
  )

  const setTokenGridForSession = useCallback(
    (sessionKey: string, next: TokenGridState | null): void => {
      if (!updateTokenGridProjectionState(tokenGridBySessionRef.current, sessionKey, next)) return
      notifyChatRuntimeMutation({ type: 'token_grid', sessionKey })
      if (isMountedRef.current && activeSessionKeyRef.current === sessionKey) {
        setTokenGrid(next)
      }
    },
    []
  )

  const setTokenSessionForSession = useCallback(
    (sessionKey: string, next: TokenSessionState | null): void => {
      if (!updateTokenSessionProjectionState(tokenSessionBySessionRef.current, sessionKey, next)) return
      notifyChatRuntimeMutation({ type: 'token_session', sessionKey })
      if (isMountedRef.current && activeSessionKeyRef.current === sessionKey) {
        setTokenSession(next)
      }
    },
    []
  )

  const restoreTokenGridProjectionFromMessages = useCallback(
    (sessionKey: string, messages: ChatMessage[] | null | undefined): TokenGridState | null => {
      if (!sessionKey || !Array.isArray(messages)) return null
      const recoveredTokenGrid = extractLatestTokenGridFromMessages(messages)
      if (recoveredTokenGrid) {
        setTokenGridForSession(sessionKey, recoveredTokenGrid)
      }
      return recoveredTokenGrid
    },
    [setTokenGridForSession]
  )

  const setHitlForSession = useCallback(
    (sessionKey: string, request: HITLRequest | null, visible: boolean): void => {
      if (!updateHitlProjectionState({
        hitlRequestBySession: hitlRequestBySessionRef.current,
        hitlVisibleBySession: hitlVisibleBySessionRef.current,
        sessionKey,
        request,
        visible,
      })) return
      notifyChatRuntimeMutation({ type: 'hitl', sessionKey })
      if (isMountedRef.current && activeSessionKeyRef.current === sessionKey) {
        setHitlRequest(request)
        setHitlVisible(visible)
      }
    },
    []
  )

  const isHitlResumeTokenSettled = useCallback((sessionKey: string, resumeToken: unknown): boolean => {
    const normalizedResumeToken = typeof resumeToken === 'string' ? resumeToken.trim() : ''
    if (!sessionKey || !normalizedResumeToken) return false
    return Boolean(settledHitlResumeTokensBySessionRef.current[sessionKey]?.has(normalizedResumeToken))
  }, [])

  const rememberSettledHitlResumeToken = useCallback((sessionKey: string, resumeToken: unknown): void => {
    const normalizedResumeToken = typeof resumeToken === 'string' ? resumeToken.trim() : ''
    if (!sessionKey || !normalizedResumeToken) return

    const settledTokens = settledHitlResumeTokensBySessionRef.current[sessionKey] || new Set<string>()
    // Refresh insertion order so the bounded set retains the most recently observed settlements.
    settledTokens.delete(normalizedResumeToken)
    settledTokens.add(normalizedResumeToken)
    while (settledTokens.size > SETTLED_HITL_RESUME_TOKEN_LIMIT_PER_SESSION) {
      const oldestToken = settledTokens.values().next().value
      if (typeof oldestToken !== 'string') break
      settledTokens.delete(oldestToken)
    }
    settledHitlResumeTokensBySessionRef.current[sessionKey] = settledTokens
  }, [])

  const clearHitlForSessionIfResumeToken = useCallback(
    (
      sessionKey: string,
      resumeToken: string,
      nextSubscriptionStatus: 'idle' | 'streaming' = 'idle'
    ): boolean => {
      const currentRequest = hitlRequestBySessionRef.current[sessionKey]
      if (!currentRequest || currentRequest.resume_token !== resumeToken) return false
      const normalizedInterruptType = (
        currentRequest.interrupt_type || currentRequest.input_type || ''
      ).trim().toLowerCase()
      if (normalizedInterruptType === 'question') {
        rememberSettledHitlResumeToken(sessionKey, resumeToken)
      }
      setHitlForSession(sessionKey, null, false)
      updateChatSubscriptionStatus(sessionKey, nextSubscriptionStatus, { notify: false })
      return true
    },
    [rememberSettledHitlResumeToken, setHitlForSession, updateChatSubscriptionStatus]
  )

  const setHitlResidueForSession = useCallback(
    (sessionKey: string, residue: RuntimeResidue | null): void => {
      if (!sessionKey) return
      if (!updateHitlResidueProjectionState(
        hitlResidueBySessionRef.current,
        sessionKey,
        residue,
      )) return
      notifyChatRuntimeMutation({ type: 'hitl', sessionKey })
      if (isMountedRef.current && activeSessionKeyRef.current === sessionKey) {
        setHitlResidue(residue)
      }
    },
    []
  )

  const clearPendingStreamBlocksForSession = useCallback((sessionKey?: string | null): void => {
    const key = resolveSessionKey(sessionKey)
    if (!key) return
    streamBlockBufferRef.current?.clear(key)
  }, [resolveSessionKey])

  const flushPendingStreamBlocksForSession = useCallback((sessionKey?: string | null): void => {
    const key = resolveSessionKey(sessionKey)
    if (!key) return
    streamBlockBufferRef.current?.flush(key)
  }, [resolveSessionKey])

  const finalizeStreamProgressForSession = useCallback((sessionKey?: string | null): void => {
    const key = resolveSessionKey(sessionKey)
    if (!key) return

    flushPendingStreamBlocksForSession(key)
    setChatLoading(false, key)
    setStreamingPhaseForSession(key, {
      phase: 'idle',
      toolName: null,
      processorName: null,
      step: null,
      startTime: null,
    })
  }, [
    flushPendingStreamBlocksForSession,
    resolveSessionKey,
    setChatLoading,
    setStreamingPhaseForSession,
  ])

  const invalidateDurableSessionHistoryCache = useCallback((sessionKey?: string | null): void => {
    const normalizedKey = sessionKey ? resolveSessionKey(sessionKey) : null
    invalidateDurableSessionHistoryStorage(
      typeof window === 'undefined' ? null : window.sessionStorage,
      normalizedKey,
    )
  }, [resolveSessionKey])

  const readSessionHistoryCache = useCallback((sessionKey: string): ChatMessage[] | null => {
    const normalizedKey = resolveSessionKey(sessionKey)
    return readSessionHistoryCacheStore(sessionHistoryCacheRef.current, normalizedKey)
  }, [resolveSessionKey])

  const writeSessionHistoryCache = useCallback((sessionKey: string, messages: ChatMessage[]): void => {
    const normalizedKey = resolveSessionKey(sessionKey)
    writeSessionHistoryCacheStore(sessionHistoryCacheRef.current, normalizedKey, messages)
  }, [resolveSessionKey])

  const bumpOlderHistoryAvailabilityVersion = useCallback((): void => {
    setOlderHistoryAvailabilityVersion((version) => version + 1)
  }, [])

  const resetOlderHistoryPageState = useCallback((sessionKey?: string | null): void => {
    const normalizedKey = sessionKey ? resolveSessionKey(sessionKey) : null
    resetOlderHistoryPageStateStore(olderHistoryPageStateBySessionRef.current, normalizedKey)
    bumpOlderHistoryAvailabilityVersion()
  }, [bumpOlderHistoryAvailabilityVersion, resolveSessionKey])

  const markOlderHistoryExhaustedIfInitialWindowStartsAtFirstMessage = useCallback((
    sessionKey: string,
    messages: ChatMessage[]
  ): void => {
    const normalizedKey = resolveSessionKey(sessionKey)
    if (!normalizedKey) return
    const oldestMessageOrder = resolveOldestSessionHistoryMessageOrder(messages)
    markOlderHistoryInitialWindowState(
      olderHistoryPageStateBySessionRef.current,
      normalizedKey,
      oldestMessageOrder,
    )
    bumpOlderHistoryAvailabilityVersion()
  }, [bumpOlderHistoryAvailabilityVersion, resolveSessionKey])

  const invalidateSessionHistoryCache = useCallback((sessionKey?: string | null): void => {
    const key = sessionKey ? resolveSessionKey(sessionKey) : null
    invalidateSessionHistoryCacheStore(sessionHistoryCacheRef.current, key)
    resetOlderHistoryPageState(key)
    invalidateDurableSessionHistoryCache(key)
  }, [invalidateDurableSessionHistoryCache, resetOlderHistoryPageState, resolveSessionKey])

  const abortSessionHistoryRequest = useCallback((sessionKey: string): void => {
    abortControllerMapEntry(historyAbortControllerBySessionRef.current, sessionKey)
  }, [])

  const abortSessionHistoryRequests = useCallback((exceptSessionKey?: string | null): void => {
    abortControllerMapEntries(historyAbortControllerBySessionRef.current, { exceptKey: exceptSessionKey })
  }, [])

  const abortOlderSessionHistoryRequest = useCallback((sessionKey: string): void => {
    const aborted = abortControllerMapEntry(olderHistoryAbortControllerBySessionRef.current, sessionKey)
    if (aborted) {
      markOlderHistoryLoadingComplete(olderHistoryPageStateBySessionRef.current, sessionKey)
    }
  }, [])

  const clearVoiceTurnBindings = useCallback((sessionKey?: string | null): void => {
    clearVoiceTurnBindingState(
      {
        voiceTurnSessionById: voiceTurnSessionByIdRef.current,
        voiceTurnStarted: voiceTurnStartedRef.current,
        voiceTurnLastTranscript: voiceTurnLastTranscriptRef.current,
        activeVoiceTurnIdRef,
      },
      sessionKey ? resolveSessionKey(sessionKey) : null,
    )
  }, [resolveSessionKey])

  const markProgrammaticScroll = useCallback((holdMs: number = 180): void => {
    const now = typeof performance !== 'undefined' ? performance.now() : Date.now()
    programmaticScrollUntilRef.current = now + holdMs
  }, [])

  const setScrollToLatestVisibility = useCallback((visible: boolean): void => {
    if (showScrollToLatestRef.current === visible) return
    showScrollToLatestRef.current = visible
    setShowScrollToLatest(visible)
  }, [])

  const isOlderHistoryScrollPreservationActive = useCallback((sessionKey?: string | null): boolean => {
    const preservation = olderHistoryScrollPreservationRef.current
    if (!preservation) return false
    const now = typeof performance !== 'undefined' ? performance.now() : Date.now()
    if (now > preservation.until) {
      olderHistoryScrollPreservationRef.current = null
      return false
    }
    const activeKey = resolveSessionKey(sessionKey || activeSessionKeyRef.current || '')
    return Boolean(activeKey && activeKey === preservation.sessionKey)
  }, [resolveSessionKey])

  const clearOlderHistoryScrollPreservation = useCallback((sessionKey?: string | null): void => {
    const preservation = olderHistoryScrollPreservationRef.current
    if (!preservation) return
    if (sessionKey) {
      const resolvedSessionKey = resolveSessionKey(sessionKey)
      if (resolvedSessionKey && resolvedSessionKey !== preservation.sessionKey) return
    }
    olderHistoryScrollPreservationRef.current = null
  }, [resolveSessionKey])

  const beginOlderHistoryScrollPreservation = useCallback((sessionKey: string, holdMs: number = 1200): void => {
    const resolvedSessionKey = resolveSessionKey(sessionKey)
    if (!resolvedSessionKey) return
    const now = typeof performance !== 'undefined' ? performance.now() : Date.now()
    olderHistoryScrollPreservationRef.current = {
      sessionKey: resolvedSessionKey,
      until: now + holdMs,
    }
    pendingSelectionAutoScrollRef.current = null
    shouldAutoScrollRef.current = false
    if (autoScrollRafRef.current !== null) {
      if (typeof cancelAnimationFrame === 'function') {
        cancelAnimationFrame(autoScrollRafRef.current)
      }
      autoScrollRafRef.current = null
    }
  }, [resolveSessionKey])

  const syncScrollToLatestVisibility = useCallback((container?: HTMLDivElement | null): void => {
    const target = container || scrollContainerRef.current
    if (!target) return
    const targetScrollTop = Math.max(0, target.scrollHeight - target.clientHeight)
    const isNearBottom = Math.abs(target.scrollTop - targetScrollTop) <= 80
    setScrollToLatestVisibility(!isNearBottom)
  }, [setScrollToLatestVisibility])

  const handleOlderHistoryReveal = useCallback((): void => {
    const targetSessionKey = resolveSessionKey(activeSessionKeyRef.current || sessionId || '')
    beginOlderHistoryScrollPreservation(targetSessionKey, 2000)
    syncScrollToLatestVisibility(scrollContainerRef.current)
  }, [beginOlderHistoryScrollPreservation, resolveSessionKey, sessionId, syncScrollToLatestVisibility])

  const scrollToBottom = useCallback((behavior: ScrollBehavior = 'auto'): void => {
    const container = scrollContainerRef.current
    if (!container) return
    const targetScrollTop = Math.max(0, container.scrollHeight - container.clientHeight)
    if (Math.abs(container.scrollTop - targetScrollTop) < 1) return
    markProgrammaticScroll(240)
    lastObservedScrollTopRef.current = targetScrollTop
    if (behavior === 'smooth') {
      container.scrollTo({ top: targetScrollTop, behavior })
      setScrollToLatestVisibility(false)
      return
    }
    container.scrollTop = targetScrollTop
    setScrollToLatestVisibility(false)
  }, [markProgrammaticScroll, setScrollToLatestVisibility])

  const scrollToBottomFast = useCallback((): void => {
    const container = scrollContainerRef.current
    if (!container) return
    markProgrammaticScroll(240)
    lastObservedScrollTopRef.current = null
    container.scrollTop = CHAT_SCROLL_BOTTOM_SENTINEL
    setScrollToLatestVisibility(false)
  }, [markProgrammaticScroll, setScrollToLatestVisibility])

  const isResizeContextActive = useCallback((container?: HTMLDivElement | null): boolean => {
    const target = container || scrollContainerRef.current
    if (!target) return false
    if (target.closest('[data-resizing="true"]')) return true
    if (target.closest('[data-layout-resizing="true"]')) return true
    return target.ownerDocument?.documentElement?.getAttribute('data-layout-resizing') === 'true'
  }, [])

  const scheduleAutoScrollToBottom = useCallback((options: { precise?: boolean } = {}): void => {
    if (autoScrollRafRef.current !== null) return
    if (isOlderHistoryScrollPreservationActive()) return
    const usePreciseScroll = Boolean(options.precise)
    markProgrammaticScroll(240)
    autoScrollRafRef.current = requestAnimationFrame(() => {
      autoScrollRafRef.current = null
      const container = scrollContainerRef.current
      if (!container) return
      if (scrollLockDepthRef.current > 0) return
      if (isResizeContextActive(container)) return
      if (isOlderHistoryScrollPreservationActive()) return
      if (!shouldAutoScrollRef.current) return
      if (usePreciseScroll) {
        scrollToBottom()
        return
      }
      scrollToBottomFast()
    })
  }, [isOlderHistoryScrollPreservationActive, isResizeContextActive, markProgrammaticScroll, scrollToBottom, scrollToBottomFast])

  const handleResizeStart = useCallback((): void => {
    scrollLockDepthRef.current += 1
    if (scrollLockDepthRef.current !== 1) return
    const container = scrollContainerRef.current
    lockedAutoScrollRef.current = shouldAutoScrollRef.current
    lockedScrollTopRef.current = container ? container.scrollTop : null
  }, [])

  const releaseResizeScrollLock = useCallback((): void => {
    if (scrollLockDepthRef.current === 0) return
    scrollLockDepthRef.current -= 1
    if (scrollLockDepthRef.current > 0) return

    const container = scrollContainerRef.current
    const shouldResumeAutoScroll = lockedAutoScrollRef.current === true
    const lockedScrollTop = lockedScrollTopRef.current

    lockedAutoScrollRef.current = null
    lockedScrollTopRef.current = null

    if (!container) return
    if (shouldResumeAutoScroll && !isOlderHistoryScrollPreservationActive()) {
      shouldAutoScrollRef.current = true
      scrollToBottom()
      return
    }

    shouldAutoScrollRef.current = false
    if (typeof lockedScrollTop === 'number' && Number.isFinite(lockedScrollTop)) {
      const maxScrollTop = Math.max(0, container.scrollHeight - container.clientHeight)
      const restoredScrollTop = Math.min(Math.max(0, lockedScrollTop), maxScrollTop)
      markProgrammaticScroll(180)
      lastObservedScrollTopRef.current = restoredScrollTop
      container.scrollTop = restoredScrollTop
    }
  }, [isOlderHistoryScrollPreservationActive, scrollToBottom])

  const handleResizeEnd = useCallback((): void => {
    if (scrollLockDepthRef.current === 0) return
    requestAnimationFrame(() => {
      releaseResizeScrollLock()
    })
  }, [releaseResizeScrollLock])

  const forceScrollBottomNextFrame = useCallback((): void => {
    clearOlderHistoryScrollPreservation()
    shouldAutoScrollRef.current = true
    requestAnimationFrame(() => {
      requestAnimationFrame(() => {
        scrollToBottom()
      })
    })
  }, [clearOlderHistoryScrollPreservation, scrollToBottom])

  const handleScrollToLatest = useCallback((): void => {
    shouldAutoScrollRef.current = true
    forceScrollBottomNextFrame()
  }, [forceScrollBottomNextFrame])

  const scheduleAutoScrollToBottomFast = useCallback((): void => {
    scheduleAutoScrollToBottom({ precise: false })
  }, [scheduleAutoScrollToBottom])

  const handleScrollSurfaceLayoutShift = useCallback((): void => {
    const container = scrollContainerRef.current
    if (!container) return
    if (scrollLockDepthRef.current > 0) return
    if (isResizeContextActive(container)) return
    if (isOlderHistoryScrollPreservationActive()) {
      syncScrollToLatestVisibility(container)
      return
    }

    if (!shouldAutoScrollRef.current) {
      syncScrollToLatestVisibility(container)
      return
    }

    scheduleAutoScrollToBottomFast()
  }, [isOlderHistoryScrollPreservationActive, isResizeContextActive, scheduleAutoScrollToBottomFast, syncScrollToLatestVisibility])

  const isScrollContainerAtBottom = useCallback((container?: HTMLDivElement | null): boolean => {
    if (!container) return false
    const targetScrollTop = Math.max(0, container.scrollHeight - container.clientHeight)
    return Math.abs(container.scrollTop - targetScrollTop) <= 2
  }, [])

  const settleSelectionScrollToBottom = useCallback((
    pendingSelectionKey: string,
    attemptsRemaining: number = 8,
  ): void => {
    if (pendingSelectionAutoScrollRef.current !== pendingSelectionKey) return
    if (isOlderHistoryScrollPreservationActive(pendingSelectionKey)) {
      pendingSelectionAutoScrollRef.current = null
      shouldAutoScrollRef.current = false
      return
    }
    if (!shouldAutoScrollRef.current) {
      pendingSelectionAutoScrollRef.current = null
      return
    }

    const container = scrollContainerRef.current
    if (!container) {
      if (attemptsRemaining <= 0) return
      requestAnimationFrame(() => {
        settleSelectionScrollToBottom(pendingSelectionKey, attemptsRemaining - 1)
      })
      return
    }

    shouldAutoScrollRef.current = true
    scrollToBottom()

    requestAnimationFrame(() => {
      if (pendingSelectionAutoScrollRef.current !== pendingSelectionKey) return
      const nextContainer = scrollContainerRef.current
      if (isScrollContainerAtBottom(nextContainer)) {
        pendingSelectionAutoScrollRef.current = null
        return
      }
      if (attemptsRemaining <= 0) return
      settleSelectionScrollToBottom(pendingSelectionKey, attemptsRemaining - 1)
    })
  }, [isOlderHistoryScrollPreservationActive, isScrollContainerAtBottom, scrollToBottom])

  const clearPendingReplayStartTimer = useCallback(
    (...sessionKeys: Array<string | null | undefined>): void => {
      for (const sessionKeyCandidate of sessionKeys) {
        const normalizedSessionKey =
          typeof sessionKeyCandidate === 'string' ? sessionKeyCandidate.trim() : ''
        if (!normalizedSessionKey) continue
        const timerId = pendingReplayStartTimersRef.current.get(normalizedSessionKey)
        if (!timerId) continue
        clearTimeout(timerId)
        pendingReplayStartTimersRef.current.delete(normalizedSessionKey)
      }
    },
    []
  )

  useEffect(() => (
    attachScrollStabilityObserver({
      getContainer: () => scrollContainerRef.current,
      getAnchor: () => messagesEndRef.current,
      shouldAutoScroll: () => shouldAutoScrollRef.current,
      isScrollLocked: () => scrollLockDepthRef.current > 0,
      isResizeContextActive,
      scheduleAutoScrollToBottom: scheduleAutoScrollToBottomFast,
    })
  ), [isResizeContextActive, scheduleAutoScrollToBottomFast])

  const resetSessionRuntimeState = useCallback((sessionKey?: string | null): void => {
    executeResetSessionRuntimeState({
      sessionKey,
      refs: {
        abortControllersRef,
        executionIdBySessionRef,
        pendingCancelBySessionRef,
        historyLoadingBySessionRef,
        runtimePendingHydrationInFlightBySessionRef,
        streamingContentBySessionRef,
        nodeTerminalBySessionRef,
        inputInjectionBoundaryStateRef,
        lastPendingRuntimeHydrationSignatureBySessionRef,
        streamEventFingerprintsBySessionRef,
        tokenGridBySessionRef,
        tokenSessionBySessionRef,
        settledHitlResumeTokensBySessionRef,
        streamStateBySessionRef,
        lastEdgeTypeBySessionRef,
      },
      actions: {
        resolveSessionKey,
        clearPendingReplayStartTimer,
        abortSessionHistoryRequest,
        abortOlderSessionHistoryRequest,
        resetOlderHistoryPageState,
        clearVoiceTurnBindings,
        clearPendingMessages,
        setChatLoading,
        setStreamingPhaseForSession,
        setHitlForSession,
        setHitlResidueForSession,
        setTokenGridForSession,
        setTokenSessionForSession,
        pruneEmptyAssistantTail,
      },
    })
  }, [
    abortOlderSessionHistoryRequest,
    abortSessionHistoryRequest,
    clearPendingReplayStartTimer,
    clearPendingMessages,
    clearVoiceTurnBindings,
    pruneEmptyAssistantTail,
    resetOlderHistoryPageState,
    resolveSessionKey,
    setChatLoading,
    setHitlForSession,
    setHitlResidueForSession,
    setTokenSessionForSession,
    setTokenGridForSession,
    setStreamingPhaseForSession,
  ])

  const resetVoiceSessionSeedState = useCallback((): void => {
    resetVoiceSessionSeedStateBridge(voiceSessionRefs)
  }, [])

  const closeVoiceSessionBoundary = useCallback((): void => {
    closeVoiceSessionBoundaryBridge(voiceSessionRefs)
  }, [])

  const isSessionStreamInFlight = useCallback((sessionKey?: string | null): boolean => (
    resolveSessionStreamInFlight({
      sessionKey,
      refs: { abortControllersRef, executionIdBySessionRef },
      resolveSessionKey,
    })
  ), [resolveSessionKey])

  const shouldPreserveSessionLiveProjection = useCallback(
    (sessionKey?: string | null): boolean => resolveShouldPreserveSessionLiveProjection({
      sessionKey,
      refs: {
        abortControllersRef,
        executionIdBySessionRef,
        streamingContentBySessionRef,
        streamStateBySessionRef,
        streamingPhaseBySessionRef,
        hitlVisibleBySessionRef,
        hitlRequestBySessionRef,
      },
      resolveSessionKey,
    }),
    [resolveSessionKey],
  )

  const hasActiveSessionRuntimeStreamGate = useCallback((sessionKey?: string | null): boolean => (
    resolveActiveSessionRuntimeStreamGate({
      sessionKey,
      refs: { abortControllersRef, executionIdBySessionRef },
      resolveSessionKey,
    })
  ), [resolveSessionKey])

  // ============================================================================
  // HITL Registration
  // ============================================================================

  const registerHitlRequest = useCallback(
    (
      incoming: Partial<HITLRequest> | null,
      sessionKey?: string | null,
      options?: { reveal?: boolean }
    ): void => {
      if (!incoming) return
      const key = resolveSessionKey(sessionKey)
      if (isHitlResumeTokenSettled(key, incoming.resume_token)) return
      const prevRequest = hitlRequestBySessionRef.current[key] || null
      const prevVisible = Boolean(hitlVisibleBySessionRef.current[key])
      const liveStoreState = useStore.getState()
      const liveSubscriptions = (liveStoreState.chatSubscriptions || {}) as Record<string, ChatSubscriptionEntry>
      const existingSubscription = liveSubscriptions[key] || chatSubscriptionsRecord[key]
      admitHitlRequest({
        previousRequest: prevRequest,
        previousVisible: prevVisible,
        incoming,
        reveal: options?.reveal,
        sessionKey: key,
        fallbackSessionId: sessionIdRef.current,
        currentAI,
        sessions,
        subscriptions: liveSubscriptions,
        source: existingSubscription?.source,
        transcriptOwner: existingSubscription?.transcriptOwner,
        notify: options?.reveal !== false,
        subscribeChatSession,
        setHitlForSession,
      })
    },
    [
      chatSubscriptionsRecord,
      currentAI,
      isHitlResumeTokenSettled,
      resolveSessionKey,
      sessions,
      setHitlForSession,
      subscribeChatSession,
    ]
  )

  const getStreamState = useCallback(
    (sessionKey: string) => getOrCreateStreamState(sessionKey, streamStateBySessionRef),
    []
  )

  const resetStreamBlocks = useCallback(
    (
      sessionKey: string,
      blocks: ChatBlock[] = [],
      options: { preserveExistingStreamingBlocks?: boolean } = {}
    ): void => executeResetStreamBlocks({
      sessionKey,
      blocks,
      options,
      refs: {
        streamStateBySessionRef,
        lastEdgeTypeBySessionRef,
        streamEventFingerprintsBySessionRef,
      },
      actions: {
        resolveSessionKey,
        clearPendingStreamBlocksForSession,
      },
    }),
    [clearPendingStreamBlocksForSession, resolveSessionKey]
  )

  const terminalizeVisibleStreamingAssistantsForSession = useCallback((
    sessionKey?: string | null,
    assistantIndices?: number[]
  ): string => executeTerminalizeVisibleStreamingAssistants({
    sessionKey,
    assistantIndices,
    refs: { coreMessageCacheRef },
    actions: {
      resolveSessionKey,
      flushPendingStreamBlocksForSession,
      updateChatMessage,
    },
  }), [flushPendingStreamBlocksForSession, resolveSessionKey, updateChatMessage])

  const closeVisibleStreamingAssistantsForSession = useCallback((sessionKey?: string | null): string => (
    terminalizeVisibleStreamingAssistantsForSession(sessionKey)
  ), [terminalizeVisibleStreamingAssistantsForSession])

  const logTurnOwnershipDebug = useCallback((payload: TurnOwnershipDebugPayload): void => {
    logTurnOwnershipDebugEvent(payload, {
      enabled: debugMode || import.meta.env.DEV,
    })
  }, [debugMode])

  const resolveCurrentTurnAssistantOwner = useCallback((
    sessionKey?: string | null,
    options: EnsureCurrentTurnAssistantOwnerOptions = {}
  ): CurrentTurnAssistantOwnerResolution => executeResolveCurrentTurnAssistantOwner({
    sessionKey,
    options,
    refs: { coreMessageCacheRef },
    actions: { resolveSessionKey },
  }), [resolveSessionKey])

  const ensureCurrentTurnAssistantOwner = useCallback((
    sessionKey?: string | null,
    options: EnsureCurrentTurnAssistantOwnerOptions = {}
  ): CurrentTurnAssistantOwnerResolution => executeEnsureCurrentTurnAssistantOwner({
    sessionKey,
    options,
    refs: {
      coreMessageCacheRef,
      streamingContentBySessionRef,
      nodeTerminalBySessionRef,
    },
    actions: {
      resolveSessionKey,
      resolveCurrentTurnAssistantOwner,
      logTurnOwnershipDebug,
      terminalizeVisibleStreamingAssistantsForSession,
      closeVisibleStreamingAssistantsForSession,
      removeChatMessage,
      resetStreamBlocks,
      setTokenGridForSession,
      addChatMessage,
    },
  }), [
    addChatMessage,
    closeVisibleStreamingAssistantsForSession,
    logTurnOwnershipDebug,
    removeChatMessage,
    resetStreamBlocks,
    resolveCurrentTurnAssistantOwner,
    resolveSessionKey,
    setTokenGridForSession,
    terminalizeVisibleStreamingAssistantsForSession,
  ])

  const syncStreamStateBlocksFromOwner = useCallback((sessionKey?: string | null): void => {
    executeSyncStreamStateBlocksFromOwner({
      sessionKey,
      refs: { coreMessageCacheRef },
      actions: {
        resolveSessionKey,
        resolveCurrentTurnAssistantOwner,
        getStreamState,
      },
    })
  }, [getStreamState, resolveCurrentTurnAssistantOwner, resolveSessionKey])

  const commitPendingStreamBlocksToAssistantIndex = useCallback((
    sessionKey: string,
    assistantIndex: number
  ): void => {
    executeCommitPendingStreamBlocksToAssistantIndex({
      sessionKey,
      assistantIndex,
      refs: { streamBlockCommitRef },
      actions: {
        resolveSessionKey,
        updateChatMessage,
        flushPendingStreamBlocksForSession,
      },
    })
  }, [flushPendingStreamBlocksForSession, resolveSessionKey, updateChatMessage])

  const patchCurrentTurnAssistantMessage = useCallback((
    sessionKey: string | null | undefined,
    updater: Partial<ChatMessage> | ((message: ChatMessage) => Partial<ChatMessage> | null),
    options: PatchCurrentTurnAssistantOwnerOptions = {}
  ): CurrentTurnAssistantOwnerResolution => executePatchCurrentTurnAssistantMessage({
    sessionKey,
    updater,
    options,
    actions: {
      ensureCurrentTurnAssistantOwner,
      updateChatMessage,
      resolveCurrentTurnAssistantOwner,
    },
  }), [
    ensureCurrentTurnAssistantOwner,
    resolveCurrentTurnAssistantOwner,
    updateChatMessage,
  ])

  /**
   * Reads the live owner's durable projection cursor for gap catch-up. `null`
   * when the session has no current-turn owner, so no run can start.
   */
  const readLiveTurnReentryCursor = useCallback((
    sessionKey: string
  ): LiveTurnReentryProjectionCursor | null => {
    const key = resolveSessionKey(sessionKey)
    if (!key) return null
    const resolution = resolveCurrentTurnAssistantOwner(key, {
      allowReuseCompletedCurrentTurnOwner: true,
    })
    if (typeof resolution.targetMessageIndex !== 'number') return null
    const message = (useStore.getState().chatMessagesBySession?.[key] || [])[resolution.targetMessageIndex]
    const metadata = (message?.metadata || {}) as Record<string, unknown>
    const projection = (metadata.current_turn_projection || {}) as Record<string, unknown>
    const watermark = typeof projection.journal_watermark === 'number' && Number.isFinite(projection.journal_watermark)
      ? Math.max(0, Math.floor(projection.journal_watermark))
      : 0
    const executionId = typeof projection.execution_id === 'string' && projection.execution_id.trim()
      ? projection.execution_id.trim()
      : (typeof metadata.execution_id === 'string' && metadata.execution_id.trim() ? metadata.execution_id.trim() : null)
    const hasGap = Boolean(projection.journal_gap && typeof projection.journal_gap === 'object')
      || Boolean(metadata.live_turn_reentry_reset_required && typeof metadata.live_turn_reentry_reset_required === 'object')
    return { executionId, journalWatermark: watermark, hasGap }
  }, [resolveCurrentTurnAssistantOwner, resolveSessionKey])

  const admitDurableSteeringBoundaryRef = useRef<(
    source: CurrentTurnDurableSteeringSource, value: unknown, sessionKey: string
  ) => void>(() => {})
  const liveTurnReentryCatchupRef = useRef<ReturnType<typeof createLiveTurnReentryCatchup> | null>(null)
  if (liveTurnReentryCatchupRef.current === null) {
    liveTurnReentryCatchupRef.current = createLiveTurnReentryCatchup({
      fetchPage: (executionId, afterSeq, signal) => fetchExecutionReentryJournalPage({
        executionId,
        afterSeq,
        token: getAuthToken(),
        signal,
      }),
      admitDelta: (sessionKey, delta) => {
        admitDurableSteeringBoundaryRef.current('journal_delta', delta, sessionKey)
      },
      applyDelta: (sessionKey, delta) => {
        patchCurrentTurnAssistantMessageRef.current?.(
          sessionKey,
          (previous) => applyCurrentTurnProjectionJournalDelta(previous as any, delta) as Partial<ChatMessage>,
          {
            allowCreate: false,
            allowReuseCompletedCurrentTurnOwner: true,
            eventType: 'execution_reentry_journal_delta',
            projectionAction: 'applyJournalDelta',
            projectionSource: 'reentry_catchup',
          }
        )
      },
      readCursor: (sessionKey) => readLiveTurnReentryCursorRef.current?.(sessionKey) ?? null,
      onDiagnostic: (event) => {
        if (event.stage === 'exhausted' || event.stage === 'failed') {
          console.warn('[useChatCore] live-turn re-entry catch-up did not close the gap', event)
        }
      },
    })
  }
  const patchCurrentTurnAssistantMessageRef = useRef(patchCurrentTurnAssistantMessage)
  patchCurrentTurnAssistantMessageRef.current = patchCurrentTurnAssistantMessage
  const readLiveTurnReentryCursorRef = useRef(readLiveTurnReentryCursor)
  readLiveTurnReentryCursorRef.current = readLiveTurnReentryCursor

  const requestLiveTurnReentryCatchup = useCallback((request: LiveTurnReentryCatchupRequest): void => {
    liveTurnReentryCatchupRef.current?.request(request)
  }, [])

  const patchCurrentTurnAssistantBlocks = useCallback((
    sessionKey: string | null | undefined,
    updater: (blocks: ChatBlock[], resolution: CurrentTurnAssistantOwnerResolution) => ChatBlock[],
    options: PatchCurrentTurnAssistantOwnerOptions = {}
  ): CurrentTurnAssistantOwnerResolution => executePatchCurrentTurnAssistantBlocks({
    sessionKey,
    updater,
    options,
    actions: { patchCurrentTurnAssistantMessage, resolveCurrentTurnAssistantOwner },
  }), [patchCurrentTurnAssistantMessage, resolveCurrentTurnAssistantOwner])

  streamBlockCommitRef.current = (
    updater: any,
    sessionKey?: string | null
  ) => {
    const commitSessionKey = resolveSessionKey(sessionKey)
    const resolution = patchCurrentTurnAssistantMessage(
      commitSessionKey,
      (previousMessage) => (
        typeof updater === 'function' ? updater(previousMessage) : updater
      ),
      {
        allowCreate: false,
        allowReuseCompletedCurrentTurnOwner: true,
        eventType: 'stream_block_buffer_flush',
      }
    )
    if (typeof resolution.targetMessageIndex !== 'number') return false
    return undefined
  }

  const finalizeExecutionProgressForSession = useCallback((sessionKey?: string | null): void => {
    executeFinalizeExecutionProgress({
      sessionKey,
      actions: {
        resolveSessionKey,
        logTurnOwnershipDebug,
        resolveCurrentTurnAssistantOwner,
        flushPendingStreamBlocksForSession,
        setChatLoading,
        setStreamingPhaseForSession,
      },
    })
  }, [
    flushPendingStreamBlocksForSession,
    logTurnOwnershipDebug,
    resolveCurrentTurnAssistantOwner,
    resolveSessionKey,
    setChatLoading,
    setStreamingPhaseForSession,
  ])

  const finalizeAssistantTurnForSession = useCallback((
    sessionKey?: string | null,
    options: { eventType?: string | null } = {}
  ): void => {
    executeFinalizeAssistantTurn({
      sessionKey,
      options,
      refs: { streamStateBySessionRef },
      actions: {
        resolveSessionKey,
        resolveCurrentTurnAssistantOwner,
        logTurnOwnershipDebug,
        flushPendingStreamBlocksForSession,
        patchCurrentTurnAssistantMessage,
        clearPendingStreamBlocksForSession,
        syncStreamStateBlocksFromOwner,
        pruneEmptyAssistantTail,
        setChatLoading,
        setStreamingPhaseForSession,
      },
    })
  }, [
    clearPendingStreamBlocksForSession,
    flushPendingStreamBlocksForSession,
    logTurnOwnershipDebug,
    patchCurrentTurnAssistantMessage,
    pruneEmptyAssistantTail,
    resolveCurrentTurnAssistantOwner,
    resolveSessionKey,
    setChatLoading,
    setStreamingPhaseForSession,
    syncStreamStateBlocksFromOwner,
  ])

  const renderSyntheticUserTurnBoundary = useCallback(
    (
      effectiveSessionKey: string,
      userMessage: unknown,
      userMetadata?: ChatMessage['metadata']
    ): void => {
      executeRenderSyntheticUserTurnBoundary({
        effectiveSessionKey,
        userMessage,
        userMetadata,
        refs: { streamingContentBySessionRef, nodeTerminalBySessionRef },
        actions: {
          commitPendingStreamBlocksToAssistantIndex,
          closeVisibleStreamingAssistantsForSession,
          addChatMessage,
          resetStreamBlocks,
          setTokenGridForSession,
          setStreamingPhaseForSession,
          setChatLoading,
        },
      })
    },
    [
      addChatMessage,
      closeVisibleStreamingAssistantsForSession,
      commitPendingStreamBlocksToAssistantIndex,
      resetStreamBlocks,
      setChatLoading,
      setStreamingPhaseForSession,
      setTokenGridForSession,
    ]
  )

  const hasVisibleStreamingAssistantForSession = useCallback(
    (sessionKeyHint: string): boolean => {
      const targetSessionKey = resolveSessionKey(sessionKeyHint)
      if (!targetSessionKey) return false
      const currentMessages = selectStoreSessionMessages(useStore.getState(), targetSessionKey)
      return currentMessages.some(
        (message) => message?.role === 'assistant' && Boolean(message?.isStreaming)
      )
    },
    [resolveSessionKey]
  )

  const stagePendingInputInjectionBridge = useCallback(
    (
      sessionKeyHint: string,
      userMessage: unknown,
      userMetadata?: ChatMessage['metadata'],
      options?: { allowImmediateBoundary?: boolean }
    ): boolean => executeStagePendingInputInjectionBridge({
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
    }),
    [
      hasVisibleStreamingAssistantForSession,
      renderSyntheticUserTurnBoundary,
      resolveSessionKey,
    ]
  )

  const setLatestUserPendingInputState = useCallback(
    (
      state: ChatMessage['pendingInputState'] | null,
      sessionKeyHint?: string | null,
      comparableContentHint?: string,
      injectionId?: string
    ): void => executeSetLatestUserPendingInputState({
      state,
      sessionKeyHint,
      comparableContentHint,
      injectionId,
      refs: { activeSessionKeyRef },
      actions: { resolveSessionKey, updateChatMessage },
    }),
    [
      resolveSessionKey,
      updateChatMessage,
    ]
  )

  const applyEventToBlocks = useCallback(
    (
      sessionKey: string,
      event: EventToBlocksSSEEvent,
      blocks?: ChatBlock[]
    ): { blocks: ChatBlock[]; status: unknown; meta: unknown; skipped?: boolean } => (
      executeApplyEventToBlocks({
        sessionKey,
        event,
        blocks,
        refs: { lastEdgeTypeBySessionRef },
        actions: {
          getStreamState,
          resolveToolSlotConfig,
          registerHitlRequest,
          setChatLoading,
        },
      })
    ),
    [getStreamState, registerHitlRequest, setChatLoading]
  )

  // Cleanup on unmount
  useEffect(() => {
    isMountedRef.current = true
    const controllers = abortControllersRef.current
    const historyControllers = historyAbortControllerBySessionRef.current
    const olderHistoryControllers = olderHistoryAbortControllerBySessionRef.current
    const terminalSessionSyncRetryTimers = terminalSessionSyncRetryTimersBySessionRef.current
    const planningProjectionRefreshTimers = planningProjectionRefreshTimerBySessionRef.current
    return () => {
      isMountedRef.current = false
      clearVoiceTurnBindings()
      streamBlockBufferRef.current?.dispose()
      liveTurnReentryCatchupRef.current?.dispose()
      if (controllers.size > 0) {
        if (hasActiveChatSurface()) {
          console.log('[useChatCore] Preserving pending requests across chat mode transition')
        } else {
          console.log('[useChatCore] Preserving pending requests across unmount')
        }
      }
      Object.keys(terminalSessionSyncRetryTimers).forEach((key) => {
        clearTimeout(terminalSessionSyncRetryTimers[key])
        delete terminalSessionSyncRetryTimers[key]
      })
      clearScheduledSessionPlanningProjectionRefreshes(planningProjectionRefreshTimers)
      Object.keys(pendingTerminalSessionSyncVersionBySessionRef.current).forEach((key) => {
        delete pendingTerminalSessionSyncVersionBySessionRef.current[key]
      })

      Object.keys(terminalSessionSyncRetryAttemptsBySessionRef.current).forEach((key) => {
        delete terminalSessionSyncRetryAttemptsBySessionRef.current[key]
      })
      abortControllerMapEntries(historyControllers)
      abortControllerMapEntries(olderHistoryControllers)
    }
  }, [clearVoiceTurnBindings])

  useEffect(() => {
    activeSessionKeyRef.current = activeSessionKey
    const preservation = olderHistoryScrollPreservationRef.current
    if (preservation && resolveSessionKey(activeSessionKey) !== preservation.sessionKey) {
      olderHistoryScrollPreservationRef.current = null
    }
    const phase = streamingPhaseBySessionRef.current[activeSessionKey] || IDLE_STREAMING_PHASE
    streamingPhaseBySessionRef.current[activeSessionKey] = phase
    setStreamingPhase(phase)
    setTokenGrid(tokenGridBySessionRef.current[activeSessionKey] || null)
    setTokenSession(tokenSessionBySessionRef.current[activeSessionKey] || null)
    setHitlRequest(hitlRequestBySessionRef.current[activeSessionKey] || null)
    setHitlVisible(Boolean(hitlVisibleBySessionRef.current[activeSessionKey]))
    setHitlResidue(hitlResidueBySessionRef.current[activeSessionKey] || null)
    lastObservedScrollTopRef.current = null
  }, [activeSessionKey, resolveSessionKey])

  useEffect(() => {
    if (!activeSessionKey) return

    const resolvedActiveSessionKey = resolveSessionKey(activeSessionKey)
    if (!resolvedActiveSessionKey) return

    const previousObservedSelectionKey = lastObservedSelectionKeyRef.current
    lastObservedSelectionKeyRef.current = resolvedActiveSessionKey

    if (previousObservedSelectionKey === resolvedActiveSessionKey) return

    const pendingSelectionKey = pendingSelectionAutoScrollRef.current
    const resolvedPendingSelectionKey = pendingSelectionKey
      ? resolveSessionKey(pendingSelectionKey)
      : null
    if (resolvedPendingSelectionKey === resolvedActiveSessionKey) return

    const lastActivatedSelection = lastActivatedSelectionRef.current
    if (
      lastActivatedSelection?.sessionKey === resolvedActiveSessionKey &&
      (
        lastActivatedSelection.source === 'reconcile' ||
        lastActivatedSelection.source === 'seed_reconcile'
      )
    ) {
      return
    }

    if (isOlderHistoryScrollPreservationActive(resolvedActiveSessionKey)) return

    pendingSelectionAutoScrollRef.current = resolvedActiveSessionKey
    shouldAutoScrollRef.current = true
    programmaticScrollUntilRef.current = 0
    lastObservedScrollTopRef.current = null
  }, [activeSessionKey, isOlderHistoryScrollPreservationActive, resolveSessionKey])

  useEffect(() => {
    if (!activeSessionKey) return

    const pendingSelectionKey = pendingSelectionAutoScrollRef.current
    if (!pendingSelectionKey) return

    const resolvedPendingSelectionKey = resolveSessionKey(pendingSelectionKey)
    const resolvedActiveSessionKey = resolveSessionKey(activeSessionKey)
    if (resolvedPendingSelectionKey !== resolvedActiveSessionKey) return
    if (chatLoading && coreChatMessages.length === 0) return
    if (isOlderHistoryScrollPreservationActive(resolvedActiveSessionKey)) {
      pendingSelectionAutoScrollRef.current = null
      shouldAutoScrollRef.current = false
      return
    }

    shouldAutoScrollRef.current = true
    lastObservedScrollTopRef.current = null
    settleSelectionScrollToBottom(pendingSelectionKey)
  }, [
    activeSessionKey,
    chatLoading,
    coreChatMessages.length,
    isOlderHistoryScrollPreservationActive,
    resolveSessionKey,
    settleSelectionScrollToBottom,
  ])

  useEffect(() => {
    if (!activeSessionKey) return
    markChatSubscriptionSeen(activeSessionKey)
  }, [activeSessionKey, markChatSubscriptionSeen])

  useEffect(() => {
    chatMessagesRef.current = coreChatMessages
  }, [coreChatMessages])

  useEffect(() => {
    deletingMessageIdsRef.current = deletingMessageIds
  }, [deletingMessageIds])

  useEffect(() => {
    deletingTurnMessageIdsRef.current = deletingTurnMessageIds
  }, [deletingTurnMessageIds])


  const moveStreamSessionRefs = useCallback(
    (fromKey: string, toKey: string): void => executeMoveStreamSessionRefs({
      fromKey,
      toKey,
      refs: {
        activeSessionKeyRef,
        streamingPhaseBySessionRef,
        streamBlockBufferRef,
        abortControllersRef,
        primaryChatStreamOwnersRef,
        pendingInputInjectionDrainOwnersRef,
        historyAbortControllerBySessionRef,
        olderHistoryAbortControllerBySessionRef,
        executionIdBySessionRef,
        externalExecutionSourceBySessionRef,
        externalExecutionTranscriptOwnerBySessionRef,
        streamStateBySessionRef,
        streamingContentBySessionRef,
        nodeTerminalBySessionRef,
        inputInjectionBoundaryStateRef,
        lastPendingRuntimeHydrationSignatureBySessionRef,
        runtimePendingHydrationInFlightBySessionRef,
        hitlRequestBySessionRef,
        hitlVisibleBySessionRef,
        settledHitlResumeTokensBySessionRef,
        streamEventFingerprintsBySessionRef,
        tokenGridBySessionRef,
        tokenSessionBySessionRef,
        pendingCancelBySessionRef,
        pendingReplayStartTimersRef,
        historyLoadingBySessionRef,
        sessionHistoryCacheRef,
        olderHistoryPageStateBySessionRef,
        voiceTurnSessionByIdRef,
      },
      actions: {
        logTurnOwnershipDebug,
        resolveCurrentTurnAssistantOwner,
      },
    }),
    [logTurnOwnershipDebug, resolveCurrentTurnAssistantOwner]
  )

  const convergeSessionKeyOwner = useCallback(
    (
      fromKey: string,
      toKey: string,
      options?: {
        sessionId?: string | null
      }
    ): void => executeConvergeSessionKeyOwner({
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
    }),
    [
      activeSessionKey,
      activateSession,
      migrateChatSubscriptionKey,
      migrateSessionKey,
      moveStreamSessionRefs,
      sessionId,
      setSessionId,
    ]
  )

  const reconcileSyntheticSessionKeyForTerminalSync = useCallback(
    (terminalSessionId: string): string => executeReconcileSyntheticSessionKeyForTerminalSync({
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
    }),
    [
      migrateChatSubscriptionKey,
      migrateSessionKey,
      moveStreamSessionRefs,
      resolveSessionKey,
      activeSessionKey,
      sessionId,
      setActiveSessionKey,
      setSessionId,
    ]
  )

  const composerSessionSeedPromiseRef = useRef<Promise<string | null> | null>(null)

  /**
   * A draft composer has no session id until its first turn. A composer control
   * that must bind to the session (model / effort / approval mode) asks for the
   * server-issued seed here, so the selection lands on the session the first
   * turn will use instead of being dropped.
   */
  const ensureComposerSessionSeedAsync = useCallback(async (): Promise<string | null> => {
    const liveSessionId = isScopedRuntime
      ? scopedSessionId
      : ((useStore.getState() as { sessionId?: string | null }).sessionId || null)
    if (liveSessionId) return liveSessionId
    if (composerSessionSeedPromiseRef.current) return composerSessionSeedPromiseRef.current

    const seedPromise = (async () => {
      try {
        const result = await apiClient.issueConversationSessionSeed()
        const seed = typeof result?.session_seed === 'string' ? result.session_seed.trim() : ''
        if (!seed) return null
        const currentSessionKey = activeSessionKeyRef.current || resolveSessionKey()
        if (currentSessionKey && currentSessionKey !== seed) {
          sessionAliasRef.current.set(currentSessionKey, seed)
          migrateSessionKey(currentSessionKey, seed)
          migrateChatSubscriptionKey(currentSessionKey, seed)
          moveStreamSessionRefs(currentSessionKey, seed)
        }
        activateSession({ sessionKey: seed, sessionId: seed, source: 'seed_reconcile' })
        if (currentAI?.ai_instance_id) {
          aiSessionCacheStore.set(currentAI.ai_instance_id, { sessionKey: seed, sessionId: seed })
        }
        return seed
      } catch (error) {
        console.warn('[ChatCore] Failed to issue composer session seed:', error)
        return null
      }
    })()

    composerSessionSeedPromiseRef.current = seedPromise
    try {
      return await seedPromise
    } finally {
      if (composerSessionSeedPromiseRef.current === seedPromise) {
        composerSessionSeedPromiseRef.current = null
      }
    }
  }, [
    isScopedRuntime,
    scopedSessionId,
    resolveSessionKey,
    migrateSessionKey,
    migrateChatSubscriptionKey,
    moveStreamSessionRefs,
    activateSession,
    currentAI?.ai_instance_id,
    aiSessionCacheStore,
  ])

  const shouldSkipDuplicateStreamEvent = useCallback(
    (
      sessionKey: string,
      eventType: string | null | undefined,
      data: SSEEventData | undefined
    ): boolean => {
      const fingerprint = buildStreamEventFingerprint(eventType, data)
      if (!fingerprint) return false

      const cacheBySession = streamEventFingerprintsBySessionRef.current
      if (!cacheBySession[sessionKey]) {
        cacheBySession[sessionKey] = new Map<string, number>()
      }
      return registerStreamEventFingerprint(cacheBySession[sessionKey], fingerprint)
    },
    []
  )

  const createDraftSessionKey = useCallback((): string => createDraftSessionKeyRaw(), [])

  const buildChatMessagesFromHistory = useCallback(
    (history: HistoryMessage[] = []): ChatMessage[] => buildChatMessagesFromHistoryRaw(history),
    []
  )

  const applyRuntimePendingInputInjections = useCallback(
    (
      sessionKeyHint: string,
      rawPendingInputInjections: unknown
    ): boolean => executeApplyRuntimePendingInputInjections({
      sessionKeyHint,
      rawPendingInputInjections,
      refs: { inputInjectionBoundaryStateRef, coreMessageCacheRef },
      actions: {
        resolveSessionKey,
        addChatMessage,
        setLatestUserPendingInputState,
        stagePendingInputInjectionBridge,
      },
    }),
    [
      addChatMessage,
      resolveSessionKey,
      setLatestUserPendingInputState,
      stagePendingInputInjectionBridge,
    ]
  )

  const hydratePendingInputInjectionsFromRuntimeStatus = useCallback(
    (
      sessionKeyHint: string,
      runtimeState: {
        sessionId: string
        activeExecutionIds: string[]
        pendingInputCount: number
        pendingInputRevision: number
      }
    ): Promise<void> => executeHydratePendingInputInjections({
      sessionKeyHint,
      runtimeState,
      refs: {
        lastPendingRuntimeHydrationSignatureBySessionRef,
        runtimePendingHydrationInFlightBySessionRef,
      },
      actions: { applyRuntimePendingInputInjections, resolveSessionKey },
    }),
    [applyRuntimePendingInputInjections, resolveSessionKey]
  )

  const loadSessionHistoryMessages = useCallback(
    (
      sessionKey: string,
      options?: {
        onDiagnostics?: (diagnostics: import('../performance/sessionOpenTrace').SessionHistoryLoadDiagnostics) => void
      }
    ): Promise<ChatMessage[] | null> => executeLoadSessionHistoryMessages({
      sessionKey,
      options,
      refs: {
        historyAbortControllerBySessionRef,
        coreMessageCacheRef,
      },
      actions: {
        readSessionHistoryCache,
        writeSessionHistoryCache,
        abortSessionHistoryRequest,
        buildChatMessagesFromHistory,
        markOlderHistoryExhaustedIfInitialWindowStartsAtFirstMessage,
      },
    }),
    [
      abortSessionHistoryRequest,
      buildChatMessagesFromHistory,
      markOlderHistoryExhaustedIfInitialWindowStartsAtFirstMessage,
      readSessionHistoryCache,
      writeSessionHistoryCache,
    ]
  )

  const restoreScrollPositionAfterOlderHistoryPrepend = useCallback((
    container: HTMLDivElement,
    previousScrollHeight: number,
    previousScrollTop: number,
    sessionKey: string
  ): void => executeRestoreOlderHistoryScroll({
    container,
    previousScrollHeight,
    previousScrollTop,
    sessionKey,
    refs: {
      scrollContainerRef,
      activeSessionKeyRef,
      lastObservedScrollTopRef,
    },
    actions: {
      beginOlderHistoryScrollPreservation,
      resolveSessionKey,
      syncScrollToLatestVisibility,
      markProgrammaticScroll,
    },
  }), [beginOlderHistoryScrollPreservation, markProgrammaticScroll, resolveSessionKey, syncScrollToLatestVisibility])

  const loadOlderSessionHistoryMessages = useCallback(
    (container?: HTMLDivElement | null): Promise<void> => executeLoadOlderSessionHistory({
      container,
      state: { activeSessionKey, sessionId },
      refs: {
        scrollContainerRef,
        activeSessionKeyRef,
        coreMessageCacheRef,
        olderHistoryPageStateBySessionRef,
        olderHistoryAbortControllerBySessionRef,
      },
      actions: {
        resolveSessionKey,
        beginOlderHistoryScrollPreservation,
        syncScrollToLatestVisibility,
        bumpOlderHistoryAvailabilityVersion,
        abortOlderSessionHistoryRequest,
        setLoadingOlderSessionHistory,
        buildChatMessagesFromHistory,
        setScrollToLatestVisibility,
        writeSessionHistoryCache,
        setChatMessages,
        restoreScrollPositionAfterOlderHistoryPrepend,
      },
    }),
    [
      abortOlderSessionHistoryRequest,
      activeSessionKey,
      beginOlderHistoryScrollPreservation,
      buildChatMessagesFromHistory,
      bumpOlderHistoryAvailabilityVersion,
      resolveSessionKey,
      restoreScrollPositionAfterOlderHistoryPrepend,
      sessionId,
      setChatMessages,
      setScrollToLatestVisibility,
      syncScrollToLatestVisibility,
      writeSessionHistoryCache,
    ]
  )

  const hasMoreOlderSessionHistory = useMemo(() => resolveHasMoreOlderSessionHistory({
    state: { activeSessionKey, sessionId },
    refs: {
      activeSessionKeyRef,
      olderHistoryPageStateBySessionRef,
      coreMessageCacheRef,
    },
    actions: { resolveSessionKey },
  }), [activeSessionKey, olderHistoryAvailabilityVersion, sessionId, visibleCoreChatMessages.length, resolveSessionKey])

  const requestOlderSessionHistory = useCallback(async (): Promise<void> => {
    await loadOlderSessionHistoryMessages(scrollContainerRef.current)
  }, [loadOlderSessionHistoryMessages])

  const recoverSessionHistoryIfMoreComplete = useCallback(
    (
      sessionKey: string,
      options?: {
        allowStreamingLocalAssistant?: boolean
        allowRuntimeFinalityConvergence?: boolean
        deferEqualIncompleteTerminalProjection?: boolean
      }
    ): Promise<boolean> => executeRecoverSessionHistory({
      sessionKey,
      options,
      refs: {
        executionIdBySessionRef,
        coreMessageCacheRef,
      },
      actions: {
        resolveSessionKey,
        buildChatMessagesFromHistory,
        flushPendingStreamBlocksForSession,
        shouldPreserveSessionLiveProjection,
        invalidateSessionHistoryCache,
        writeSessionHistoryCache,
        setChatMessages,
        restoreTokenGridProjectionFromMessages,
        pruneEmptyAssistantTail,
      },
    }),
    [
      buildChatMessagesFromHistory,
      flushPendingStreamBlocksForSession,
      invalidateSessionHistoryCache,
      pruneEmptyAssistantTail,
      resolveSessionKey,
      restoreTokenGridProjectionFromMessages,
      setChatMessages,
      shouldPreserveSessionLiveProjection,
      writeSessionHistoryCache,
    ]
  )

  const shouldDeferPreloadUntilAfterApply = useCallback(
    (): boolean => shouldDeferHistoryPreloadUntilAfterApply(),
    []
  )

  const shouldSkipApplySessionMessages = useCallback(
    (sessionKey: string, messages: ChatMessage[]): boolean => shouldSkipHistoryMessageApply({
      sessionKey,
      messages,
      coreMessageCacheRef,
    }),
    []
  )

  const applySessionMessages = useCallback(
    (messages: ChatMessage[], sessionKey: string): Promise<void> => executeSessionMessageApply({
      messages,
      sessionKey,
      setChatMessages,
    }),
    [setChatMessages]
  )

  const hydrateSessionMessagesIfNeeded = useCallback(
    (
      targetSessionId: string,
      options: {
        targetSessionKey?: string | null
        sourceLabel: string
        activeExecutionId?: string | null
      }
    ): Promise<ChatMessage[] | null> => executeHydrateSessionMessages({
      targetSessionId,
      options,
      refs: {
        historyLoadingBySessionRef,
        executionIdBySessionRef,
        coreMessageCacheRef,
      },
      actions: {
        resolveSessionKey,
        shouldPreserveSessionLiveProjection,
        invalidateSessionHistoryCache,
        loadSessionHistoryMessages,
        flushPendingStreamBlocksForSession,
        writeSessionHistoryCache,
        setChatMessages,
        pruneEmptyAssistantTail,
      },
    }),
    [
      flushPendingStreamBlocksForSession,
      invalidateSessionHistoryCache,
      loadSessionHistoryMessages,
      pruneEmptyAssistantTail,
      shouldPreserveSessionLiveProjection,
      resolveSessionKey,
      setChatMessages,
      writeSessionHistoryCache,
    ]
  )

  /**
   * Whether this session still has a stream transport that is actually
   * delivering — the question every runtime-convergence gate below means to
   * ask. A registered controller alone answers "a stream started", which is
   * why a transport that went silent without a terminal event used to disable
   * its own recovery and leave the composer locked until the session was
   * reopened.
   */
  const hasDeliveringStreamTransport = useCallback((sessionKey: string): boolean => {
    if (!sessionKey) return false
    if (!abortControllersRef.current.has(sessionKey)) return false
    return isStreamTransportDelivering(streamTransportActivityBySessionRef.current, sessionKey)
  }, [])

  /**
   * Same question, for the sites that treat a locally remembered execution id
   * as attachment too. The staleness rule stays in `streamTransportLiveness`;
   * only what counts as "attached" differs between the two callers.
   */
  const hasDeliveringStreamAttachment = useCallback((sessionKey: string): boolean => {
    if (!sessionKey) return false
    if (
      !abortControllersRef.current.has(sessionKey) &&
      !executionIdBySessionRef.current.has(sessionKey)
    ) {
      return false
    }
    return isStreamTransportDelivering(streamTransportActivityBySessionRef.current, sessionKey)
  }, [])

  const reconcileSelectedSessionRuntimeState = useCallback(
    (
      runtimeState: {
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
      },
      options: {
        previousActiveCount?: number
        sourceLabel: string
      }
    ): Promise<boolean> => executeSelectedSessionRuntimeReconciliation({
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
    }),
    [
      applyRuntimePendingInputInjections,
      aiInstances,
      isHitlResumeTokenSettled,
      currentAI,
      finalizeStreamProgressForSession,
      hasDeliveringStreamAttachment,
      hasTerminalEventReceivedForSession,
      hasVisibleStreamingAssistantForSession,
      hydratePendingInputInjectionsFromRuntimeStatus,
      recoverSessionHistoryIfMoreComplete,
      resolveSessionKey,
      sessionId,
      setChatLoading,
      setSessionExecutionActiveCount,
      setHitlForSession,
      setHitlResidueForSession,
      setStreamingPhaseForSession,
      subscribeChatSession,
      updateChatSubscriptionStatus,
    ]
  )

  const syncRuntimeSubscriptionsFromSessionSummaries = useCallback((
    sessionSummaries: Session[],
    options?: {
      aiInstanceId?: string | null
      preserveExistingStreamingSubscriptions?: boolean
    }
  ): void => {
    executeRuntimeSubscriptionSummarySync({
      sessionSummaries,
      options,
      state: { currentAI, aiInstances },
      actions: { subscribeChatSession, updateChatSubscriptionStatus },
    })
  }, [aiInstances, currentAI, subscribeChatSession, updateChatSubscriptionStatus])

  // ============================================================================
  // Session Management
  // ============================================================================

  const {
    loadSessions,
    refreshSessions,
    loadMoreSessions,
    handleSelectSession,
    handleNewSession,
    handleDeleteSession,
    handleRenameSession,
    handleTogglePinSession,
  } = useChatSessionController({
    list: {
      enableSessionSelector,
      currentAI,
      sessions,
      setSessions,
      loadingState: {
        hasMoreSessions,
        setHasMoreSessions,
        setLoadingSessions,
        setLoadingMoreSessions,
        setRefreshingSessions,
      },
      requestRefs: {
        loadSessionsRequestVersionRef,
        visibleSessionsLoadRequestVersionRef,
        sessionListRequestsByAiRef,
        sessionListLoadedCountByAiRef,
        sessionListHasMoreByAiRef,
        loadingMoreSessionsRef,
        refreshingSessionsRef,
      },
      sessionListPageSize: STUDIO_SESSION_LIST_PAGE_SIZE,
      sessionListRequestLimit: STUDIO_SESSION_LIST_REQUEST_LIMIT,
      // These refs intentionally retain their later accepted hook positions.
      // The controller only dereferences these accessors from callbacks/effects.
      getSessionListCache: () => sessionListCacheByAiRef.current,
      readLiveCurrentAIId,
      syncRuntimeSubscriptionsFromSessionSummaries,
    },
    history: {
      activeSessionKeyRef,
      sessionIdRef,
      historyLoadingBySessionRef,
      coreMessageCacheRef,
      executionIdBySessionRef,
      resolveSessionKey,
      isSessionStreamInFlight,
      hydrateSessionMessagesIfNeeded,
      invalidateSessionHistoryCache,
      loadSessionHistoryMessages,
      flushPendingStreamBlocksForSession,
      shouldPreserveSessionLiveProjection,
      applySessionMessages,
      pruneEmptyAssistantTail,
      writeSessionHistoryCache,
      buildChatMessagesFromHistory,
      recoverSessionHistoryIfMoreComplete,
      shouldDeferPreloadUntilAfterApply,
      shouldSkipApplySessionMessages,
    },
    selection: {
      enableAutoCloseSidebar,
      isScopedRuntime,
      sessionId,
      chatSubscriptionsRecord,
      setSessionsOpen,
      setChatLoading,
      setChatMessages,
      clearChat,
      setAttachments,
      setSessionId,
      setActiveSessionKey,
      sessionSelectionVersionRef,
      pendingSelectionAutoScrollRef,
      abortSessionHistoryRequests,
      resetSessionRuntimeState,
      closeVoiceSessionBoundary,
      clearVoiceTurnBindings,
      activateSession,
      createDraftSessionKey,
      tokenSessionBySessionRef,
      setTokenGridForSession,
      setTokenSessionForSession,
      preloadSegmentTypesIfNeeded,
      unsubscribeChatSession,
      sessionAliasRef,
      abortControllersRef,
    },
    lifecycle: {
      lastSessionSyncEventType,
      lastSessionSyncEventData,
      visibleActiveSessionKey,
      setGoalLifecycleOverride,
      activeGoalContinuationBySessionRef,
      lastRuntimeActiveCountBySessionRef,
      streamingPhaseBySessionRef,
      getPlanningProjectionRefreshTimers: () => planningProjectionRefreshTimerBySessionRef.current,
      setStreamingPhaseForSession,
      reconcileSelectedSessionRuntimeState,
    },
    open: {
      chatSessionOpenRequest,
      handledChatSessionOpenRequestIdRef,
      aiInstances,
      applyRequestedSessionOpenAIContext,
    },
  })

  // ============================================================================
  // Graph/Sidebar Sync
  // ============================================================================

  const handleGraphToolComplete = useCallback(
    async (toolName: string): Promise<void> => {
      if (!enableGraphSync || !currentAI) return
      if (!GRAPH_EDITOR_TOOLS.includes(toolName as (typeof GRAPH_EDITOR_TOOLS)[number]))
        return

      try {
        const freshAI = await apiClient.getAIInstance(currentAI.ai_instance_id)
        loadGraph(freshAI?.cognitive_pipeline as any)
        console.log('[ChatCore] Graph reloaded after tool:', toolName)
      } catch (error) {
        console.error('[ChatCore] Failed to reload graph:', error)
      }
    },
    [enableGraphSync, currentAI, loadGraph]
  )

  const handleSidebarRefresh = useCallback(
    (toolName: string): void => {
      if (!enableSidebarRefresh) return

      if (
        TOOL_MANAGEMENT_TOOLS.includes(toolName as (typeof TOOL_MANAGEMENT_TOOLS)[number])
      ) {
        refreshTools()
      } else if (
        PROCESSOR_MANAGEMENT_TOOLS.includes(
          toolName as (typeof PROCESSOR_MANAGEMENT_TOOLS)[number]
        )
      ) {
        refreshProcessors()
      } else if (
        AI_MANAGEMENT_TOOLS.includes(toolName as (typeof AI_MANAGEMENT_TOOLS)[number])
      ) {
        refreshAIInstances()
      }
    },
    [enableSidebarRefresh, refreshTools, refreshProcessors, refreshAIInstances]
  )

  const handledToolLifecycleRefs = useRef(new Set<string>())

  useEffect(() => {
    handledToolLifecycleRefs.current.clear()
  }, [sessionId, currentAI?.ai_instance_id])

  // Plan tool-call FACTS drive the Planner strip pulse. The backend planning
  // projection is the state SSOT; a terminal plan tool result in a session is
  // itself the realtime signal to re-read it — independent of whether the plan
  // block is (or ever becomes) visible in the rendered transcript.
  const planningProjectionRefreshTimerBySessionRef = useRef<Record<string, ReturnType<typeof setTimeout>>>({})

  const refreshSessionPlanningProjectionOnPlanFact = useCallback((
    toolName: string,
    sessionKey?: string | null
  ): void => {
    scheduleSessionPlanningProjectionRefreshOnToolFact({
      toolName,
      sessionKey,
      timers: planningProjectionRefreshTimerBySessionRef.current,
      resolveSessionKey,
      getSessionPlanningProjection: (key) => apiClient.getSessionPlanningProjection(key),
      setSessionPlanningProjection: (key, projection) => {
        useStore.getState().setSessionPlanningProjection?.(key, projection)
      },
      onError: (error) => {
        if (process.env.NODE_ENV === 'development') {
          console.debug('[ChatCore] Failed to refresh planning projection on plan fact:', error)
        }
      },
    })
  }, [resolveSessionKey])

  // ============================================================================
  // Voice Mode
  // ============================================================================

  const voiceRealtimeSyncedRef = useRef(false)
  const sessionListCacheByAiRef = useRef<Map<string, Session[]>>(new Map())

  const {
    voiceChat,
    canStop,
    isDeleteBlockedForSession,
    resolveSubscribedSessionIdForKey,
    ensureVoiceSessionSeedAsync,
    hasActiveVoiceTurn,
    cancelActiveVoiceTurn,
  } = useChatVoiceController({
    enableVoice,
    currentAI,
    refs: voiceSessionRefs,
    voiceRealtimeSyncedRef,
    projection: {
      coreMessageCacheRef,
      addChatMessage: (message, sessionKey) => addChatMessage(message as any, sessionKey),
      setChatMessages,
      ensureCurrentTurnAssistantOwner,
      patchCurrentTurnAssistantMessage,
      pruneEmptyAssistantTail,
    },
    history: {
      selectionVersionRef: sessionSelectionVersionRef,
      historyLoadingBySessionRef,
      loadSessions,
      loadSessionHistoryMessages,
    },
    session: {
      sessionId,
      visibleSessionId,
      activeSessionKeyRef,
      sessionAliasRef,
      resolveSessionKey,
      syncSessionDataId,
      activateSession,
      migrateSessionKey,
      migrateChatSubscriptionKey,
      moveStreamSessionRefs,
      isScopedRuntime,
      aiSessionCacheStore,
    },
    stream: {
      streamingContentBySessionRef,
      nodeTerminalBySessionRef,
      handleStreamEventRef,
      setStreamingPhaseForSession,
      setChatLoading,
      subscribeChatSession,
      updateChatSubscriptionStatus,
      resetStreamBlocks,
    },
    execution: {
      sessionExecutionActiveCount,
      abortControllersRef,
      executionIdBySessionRef,
      pendingCancelBySessionRef,
    },
  })

  // ============================================================================
  // Live Turn Blocks Write Gate (single staging lineage)
  // ============================================================================

  // Every live-turn blocks mutation flows through this gate: the transform is
  // computed from streamState.blocks (the single staging lineage, seeded from
  // the owner when empty), streamState is updated synchronously, and the owner
  // message is only ever a frame-projection of that lineage. Commits are
  // acknowledged — a commit that lands nowhere keeps the lineage in the buffer
  // retry lane instead of silently dropping the frame. This removes the
  // dual-base seam: clearing the pending frame after a landed immediate commit
  // is lossless by construction because the commit carries the same lineage.
  const applyLiveTurnBlocksThroughGate = useCallback(
    (
      sessionKey: string | null | undefined,
      compute: (baseBlocks: ChatBlock[], key: string) => ChatBlock[],
      options: {
        defer?: boolean
        eventType?: string | null
        seedFromOwner?: boolean
        ensure?: {
          allowCreate?: boolean
          requireNewTurnBoundary?: boolean
          allowReuseCompletedCurrentTurnOwner?: boolean
          initializeNewTurnState?: boolean
          incomingTraceKey?: string | null
        }
        patch?: {
          allowCreate?: boolean
          allowReuseCompletedCurrentTurnOwner?: boolean
          projectionAction?: CurrentTurnProjectionAction
          projectionSource?: string
        }
      }
    ): { key: string; blocks: ChatBlock[] } => executeApplyLiveTurnBlocksThroughGate({
      sessionKey,
      compute,
      options,
      refs: { streamBlockBufferRef, coreMessageCacheRef },
      actions: {
        ensureCurrentTurnAssistantOwner,
        getStreamState,
        patchCurrentTurnAssistantBlocks,
        clearPendingStreamBlocksForSession,
      },
    }),
    [
      clearPendingStreamBlocksForSession,
      ensureCurrentTurnAssistantOwner,
      getStreamState,
      patchCurrentTurnAssistantBlocks,
    ]
  )

  // ============================================================================
  // Parallel Container Helpers
  // ============================================================================

  const ensureParallelContainer = useCallback(
    (groupId: string, expectedNodes: string[] = [], sessionKey?: string | null): void => {
      if (!groupId) return
      applyLiveTurnBlocksThroughGate(
        resolveSessionKey(sessionKey),
        (blocks) => ensureParallelContainerBlocks(blocks, groupId, expectedNodes),
        {
          eventType: 'parallel_group_start',
          patch: {
            allowCreate: true,
            allowReuseCompletedCurrentTurnOwner: true,
            projectionAction: 'patchParallelLane',
            projectionSource: 'parallel_container',
          },
        }
      )
    },
    [applyLiveTurnBlocksThroughGate, resolveSessionKey]
  )

  const updateParallelSlot = useCallback(
    (
      groupId: string,
      nodeId: string,
      updater: (slot: ParallelSlot) => ParallelSlot,
      expectedNodes: string[] = [],
      sessionKey?: string | null
    ): boolean => {
      if (!groupId || !nodeId) return false
      applyLiveTurnBlocksThroughGate(
        resolveSessionKey(sessionKey),
        (blocks) => updateParallelSlotBlocks(blocks, groupId, nodeId, updater, expectedNodes),
        {
          eventType: 'processor_complete',
          patch: {
            allowCreate: true,
            allowReuseCompletedCurrentTurnOwner: true,
            projectionAction: 'patchParallelLane',
            projectionSource: 'parallel_slot',
          },
        }
      )
      return true
    },
    [applyLiveTurnBlocksThroughGate, resolveSessionKey]
  )

  const applyStreamBlocksToLastMessage = useCallback(
    (
      event: SSEEvent,
      sessionKey?: string | null,
      options: ApplyStreamBlocksOptions = {}
    ): { blocks: ChatBlock[]; status: unknown; meta: unknown } | null => {
      const eventType = event.event || event.type || null
      const incomingTraceKey = resolveTraceIdentityFromUnknown(event)?.key ?? null
      let result: { blocks: ChatBlock[]; status: unknown; meta: unknown } | null = null
      applyLiveTurnBlocksThroughGate(
        sessionKey,
        (baseBlocks, key) => {
          result = applyEventToBlocks(key, event, baseBlocks)
          return result.blocks
        },
        {
          defer: options.defer,
          eventType,
          seedFromOwner: Boolean(options.preferNewTurnPlaceholder),
          ensure: {
            allowCreate: true,
            requireNewTurnBoundary: Boolean(options.preferNewTurnPlaceholder),
            allowReuseCompletedCurrentTurnOwner: !options.preferNewTurnPlaceholder,
            initializeNewTurnState: options.preferNewTurnPlaceholder ? true : undefined,
            incomingTraceKey,
          },
        }
      )
      return result
    },
    [applyEventToBlocks, applyLiveTurnBlocksThroughGate]
  )

  const handleToolLifecycle = useCallback((
    toolName: string,
    toolCallId?: string,
    terminalResult = true,
    sessionKey?: string
  ): void => {
    if (!terminalResult) return
    const key = toolCallId ? `${toolCallId}` : `tool:${toolName}`
    if (toolCallId && handledToolLifecycleRefs.current.has(key)) {
      return
    }

    if (toolCallId) {
      handledToolLifecycleRefs.current.add(key)
    }

    handleGraphToolComplete(toolName)
    handleSidebarRefresh(toolName)
    refreshSessionPlanningProjectionOnPlanFact(toolName, sessionKey)
  }, [handleGraphToolComplete, handleSidebarRefresh, refreshSessionPlanningProjectionOnPlanFact])

  const getScopedViewportActions = useCallback((options?: { ensureScopeForCreate?: boolean }) => (
    resolveScopedViewportArtifactActions({
      snapshot: useStore.getState(),
      scope: resolveScopedViewportScope(Boolean(options?.ensureScopeForCreate)),
    })
  ), [resolveScopedViewportScope])

  const handleToolResultArtifactData = useCallback((artifactData: Record<string, unknown>): void => {
    const result = applyToolResultArtifactToViewport(
      getScopedViewportActions({ ensureScopeForCreate: true }),
      artifactData
    )
    if (result.status === 'ignored') return
    console.log(
      `[useChatCore] ${result.status === 'updated' ? 'Updated artifact' : 'Created app'} viewport:`,
      result.viewportId,
      result.action
    )
  }, [getScopedViewportActions])

  const applySyntheticUserTurnBoundary = useCallback(
    (
      effectiveSessionKey: string,
      userMessage: unknown,
      userMetadata?: ChatMessage['metadata']
    ): void => {
      renderSyntheticUserTurnBoundary(effectiveSessionKey, userMessage, userMetadata)
    },
    [
      renderSyntheticUserTurnBoundary,
    ]
  )

  const commitAcceptedInputInjectionState = useCallback(
    (
      resolvedSessionKey: string,
      data: SSEEventData | undefined
    ) => executeCommitAcceptedInputInjectionState({
      resolvedSessionKey,
      data,
      refs: { inputInjectionBoundaryStateRef },
      actions: {
        setLatestUserPendingInputState,
        extractInjectedUserMessage,
        extractInjectedUserMetadata,
      },
    }),
    [setLatestUserPendingInputState]
  )

  const handleInputInjectionTurnStart = useCallback(
    (resolvedSessionKey: string, data: SSEEventData | undefined, admittedJournalWatermark?: number): void => {
      executeHandleInputInjectionTurnStart({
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
      })
    },
    [
      applySyntheticUserTurnBoundary,
      commitAcceptedInputInjectionState,
      ensureCurrentTurnAssistantOwner,
      patchCurrentTurnAssistantMessage,
    ]
  )

  // ============================================================================
  // Streaming Event Handler

  const admitDurableSteeringBoundary = useCallback(
    (
      source: CurrentTurnDurableSteeringSource,
      value: unknown,
      sessionKey: string
    ): void => executeAdmitDurableSteeringBoundary({
      source,
      value,
      sessionKey,
      activeExecutionId: executionIdBySessionRef.current.get(resolveSessionKey(sessionKey)),
      boundaryState: inputInjectionBoundaryStateRef.current,
      actions: {
        resolveSessionKey,
        resolveCurrentTurnAssistantOwner,
        handleInputInjectionTurnStart,
      },
    }),
    [
      handleInputInjectionTurnStart,
      resolveCurrentTurnAssistantOwner,
      resolveSessionKey,
    ]
  )
  admitDurableSteeringBoundaryRef.current = admitDurableSteeringBoundary
  // ============================================================================

  const handleStreamEvent = useCallback(
    (event: SSEEvent, sessionKey: string): void => {
      executeChatStreamEvent({
      event,
      sessionKey,
    state: {
      debugMode,
      editModeEnabled,
      isScopedRuntime,
      sessionId,
      scopedExternalTranscriptOwnerOverride,
      chatSubscriptionsRecord,
    },
    refs: {
      streamTransportActivityBySessionRef,
      inputInjectionBoundaryStateRef,
      externalExecutionSourceBySessionRef,
      externalExecutionTranscriptOwnerBySessionRef,
      executionIdBySessionRef,
      abortControllersRef,
      streamingPhaseBySessionRef,
      activeSessionKeyRef,
      streamingContentBySessionRef,
      nodeTerminalBySessionRef,
      tokenGridBySessionRef,
      tokenSessionBySessionRef,
      sessionAliasRef,
    },
    actions: {
      resolveSessionKey,
      shouldSkipDuplicateStreamEvent,
      flushPendingStreamBlocksForSession,
      invalidateSessionHistoryCache,
      setStreamingPhaseForSession,
      applySyntheticUserTurnBoundary,
      commitAcceptedInputInjectionState,
      getStreamState,
      patchCurrentTurnAssistantMessage,
      syncStreamStateBlocksFromOwner,
      updateChatSubscriptionStatus,
      admitDurableSteeringBoundary,
      requestLiveTurnReentryCatchup,
      updateParallelSlot,
      applyStreamBlocksToLastMessage,
      handleToolLifecycle,
      handleToolResultArtifactData,
      registerHitlRequest,
      setChatLoading,
      setHitlForSession,
      clearHitlForSessionIfResumeToken,
      getScopedViewportActions,
      setTokenGridForSession,
      setTokenSessionForSession,
      ensureParallelContainer,
      resetExecutionState,
      resetStreamBlocks,
      scheduleExecutionReset,
      finalizeExecutionProgressForSession,
      finalizeAssistantTurnForSession,
      applyLiveTurnBlocksThroughGate,
      markTerminalEventReceivedForSession,
      migrateSessionKey,
      migrateChatSubscriptionKey,
      moveStreamSessionRefs,
      activateSession,
      syncSessionDataId,
      setSessions,
      handleGraphSSEEvent,
      handleGraphExecutionEvent,
      handleInputInjectionTurnStart,
      closeVisibleStreamingAssistantsForSession,
    },
  })
    },
    [
      debugMode,
      updateLastChatMessage,
      editModeEnabled,
      handleGraphSSEEvent,
      handleGraphExecutionEvent,
      syncStreamStateBlocksFromOwner,
      handleToolLifecycle,
      handleToolResultArtifactData,
      shouldSkipDuplicateStreamEvent,
      registerHitlRequest,
      applyStreamBlocksToLastMessage,
      resetExecutionState,
      resetStreamBlocks,
      scheduleExecutionReset,
      flushPendingStreamBlocksForSession,
      finalizeStreamProgressForSession,
      scopedExternalTranscriptOwnerOverride,
      markTerminalEventReceivedForSession,
      ensureParallelContainer,
      updateParallelSlot,
      resolveSessionKey,
      getStreamState,
      setStreamingPhaseForSession,
      setActiveSessionKey,
      migrateSessionKey,
      migrateChatSubscriptionKey,
      moveStreamSessionRefs,
      syncSessionDataId,
      setChatLoading,
      setHitlForSession,
      clearHitlForSessionIfResumeToken,
      setTokenSessionForSession,
      setTokenGridForSession,
      updateChatSubscriptionStatus,
      applySyntheticUserTurnBoundary,
      admitDurableSteeringBoundary,
      requestLiveTurnReentryCatchup,
      invalidateSessionHistoryCache,
      handleInputInjectionTurnStart,
      chatSubscriptionsRecord,
      closeVisibleStreamingAssistantsForSession,
      getScopedViewportActions,
    ]
  )

  useEffect(() => {
    handleStreamEventRef.current = handleStreamEvent
  }, [handleStreamEvent])

  const {
    closeHitlPrompt,
    openHitlPrompt,
    handleInlineHitlDecision,
    handleHitlDecision,
  } = useChatHitlController({
    hitlSubmitting,
    hitlRequest,
    currentAI,
    chatSubscriptionsRecord,
    refs: {
      hitlRequestBySessionRef,
      hitlSubmissionInFlightByTokenRef,
      abortControllersRef,
      isMountedRef,
      startExternalExecutionStreamRef,
    },
    actions: {
      resolveSessionKey,
      setHitlSubmitting,
      setHitlForSession,
      clearHitlForSessionIfResumeToken,
      rememberSettledHitlResumeToken,
      updateChatSubscriptionStatus,
      setChatLoading,
      setStreamingPhaseForSession,
      finalizeAssistantTurnForSession,
      patchCurrentTurnAssistantMessage,
    },
    stream: {
      handleStreamEvent,
    },
  })

  // ============================================================================
  // Streaming Start
  // ============================================================================

  const syncSessionAfterStream = useCallback(
    async (
      sessionKey: string,
      streamAiInstanceId?: string | null,
      options?: { recoverAuthoritativeHistory?: boolean }
    ): Promise<void> => {
      const normalizedAiInstanceId =
        typeof streamAiInstanceId === 'string' ? streamAiInstanceId.trim() : ''
      const isActive = activeSessionKeyRef.current === sessionKey

      if (enableSessionSelector && normalizedAiInstanceId) {
        try {
          const result = await apiClient.listSessions(normalizedAiInstanceId, {
            limit: STUDIO_SESSION_LIST_REQUEST_LIMIT,
            offset: 0,
            includeDisplayMessageCounts: false,
          })
          const fetchedResult = filterSessionsForAI(
            (Array.isArray(result) ? result : (result as any)?.sessions || []) as Session[],
            normalizedAiInstanceId
          )
          const { page: fetched, hasMore } = trimFetchedSessionsPage(
            fetchedResult,
            STUDIO_SESSION_LIST_PAGE_SIZE
          )
          if (fetched.length > 0) {
            const activeAiInstanceId = readLiveCurrentAIId()
            const canApplyToVisibleSessionList = activeAiInstanceId === normalizedAiInstanceId

            if (canApplyToVisibleSessionList && isMountedRef.current) {
              setSessions(fetched)
              setHasMoreSessions(hasMore)
              sessionListLoadedCountByAiRef.current.set(normalizedAiInstanceId, fetched.length)
              sessionListHasMoreByAiRef.current.set(normalizedAiInstanceId, hasMore)
              sessionListCacheByAiRef.current.set(normalizedAiInstanceId, fetched)
            }
            const hasSessionId = isScopedRuntime ? Boolean(sessionId) : Boolean(useStore.getState().sessionId)
            if (canApplyToVisibleSessionList && isActive && !hasSessionId) {
              const mappedSessionId = sessionAliasRef.current.get(sessionKey)
              const preferredId = mappedSessionId || sessionKey
              const matched = fetched.find((s: Session) => s.session_id === preferredId)
              if (matched) {
                syncSessionDataId(matched.session_id)
              }
            }
          }
        } catch (error) {
          console.error('[ChatCore] Failed to sync session after stream:', error)
        }
      }

      if (options?.recoverAuthoritativeHistory) {
        await recoverSessionHistoryIfMoreComplete(sessionKey)
      }
    },
    [
      enableSessionSelector,
      isScopedRuntime,
      readLiveCurrentAIId,
      recoverSessionHistoryIfMoreComplete,
      sessionId,
      setSessions,
      setSessionId,
    ]
  )

  const startExternalExecutionStream = useCallback(
    async (target: ExternalExecutionTarget): Promise<void> => {
      await executeExternalExecutionStream({
        target,
        state: {
          scopedExternalTranscriptOwnerOverride,
        },
        refs: {
          activeSessionKeyRef,
          abortControllersRef,
          executionIdBySessionRef,
          streamingContentBySessionRef,
          nodeTerminalBySessionRef,
          inputInjectionBoundaryStateRef,
          tokenSessionBySessionRef,
          coreMessageCacheRef,
          externalExecutionSourceBySessionRef,
          externalExecutionTranscriptOwnerBySessionRef,
          pendingCancelBySessionRef,
          handleStreamEventRef,
          streamStateBySessionRef,
          streamingPhaseBySessionRef,
          hitlRequestBySessionRef,
        },
        actions: {
          resolveSessionKey,
          invalidateSessionHistoryCache,
          flushPendingStreamBlocksForSession,
          resetStreamBlocks,
          setTokenGridForSession,
          setTokenSessionForSession,
          subscribeChatSession,
          setChatLoading,
          setStreamingPhaseForSession,
          addChatMessage,
          handleStreamEvent,
          shouldTreatStreamErrorAsBenignCompletion,
          hasTerminalEventReceivedForSession,
          recoverSessionHistoryIfMoreComplete,
          patchCurrentTurnAssistantMessage,
          updateChatSubscriptionStatus,
          finalizeAssistantTurnForSession,
          syncSessionAfterStream,
          pruneEmptyAssistantTail,
        },
      })
    },
    [
      addChatMessage,
      flushPendingStreamBlocksForSession,
      hasTerminalEventReceivedForSession,
      handleStreamEvent,
      invalidateSessionHistoryCache,
      pruneEmptyAssistantTail,
      recoverSessionHistoryIfMoreComplete,
      resetStreamBlocks,
      resolveSessionKey,
      setChatLoading,
      setStreamingPhaseForSession,
      setTokenGridForSession,
      setTokenSessionForSession,
      scopedExternalTranscriptOwnerOverride,
      subscribeChatSession,
      syncSessionAfterStream,
      shouldTreatStreamErrorAsBenignCompletion,
      updateChatSubscriptionStatus,
      finalizeAssistantTurnForSession,
      patchCurrentTurnAssistantMessage,
    ]
  )

  useEffect(() => {
    startExternalExecutionStreamRef.current = startExternalExecutionStream
  }, [startExternalExecutionStream])

    const startStreaming = useCallback(
    async ({
      aiId,
      sessionId: sessionSnapshot,
      sessionKey,
      messagePayload,
      nonMediaAttachments,
      metadata,
    }: PendingMessagePayload): Promise<void> => {
      await executePrimaryChatStream({
        payload: {
          aiId,
          sessionId: sessionSnapshot,
          sessionKey,
          messagePayload,
          nonMediaAttachments,
          metadata,
        },
        state: {
          currentAI,
          isScopedRuntime,
          interruptMode,
          sessionId,
        },
        refs: {
          primaryChatStreamOwnersRef,
          streamingContentBySessionRef,
          nodeTerminalBySessionRef,
          inputInjectionBoundaryStateRef,
          tokenSessionBySessionRef,
          abortControllersRef,
          executionIdBySessionRef,
          pendingCancelBySessionRef,
          coreMessageCacheRef,
          streamStateBySessionRef,
          hitlRequestBySessionRef,
          activeSessionKeyRef,
          sessionAliasRef,
          pendingReplayStartTimersRef,
        },
        actions: {
          addChatMessage,
          resolveSessionKey,
          clearPendingReplayStartTimer,
          handleStreamEvent,
          invalidateSessionHistoryCache,
          flushPendingStreamBlocksForSession,
          resetStreamBlocks,
          setTokenGridForSession,
          setTokenSessionForSession,
          hasVisibleStreamingAssistantForSession,
          setLatestUserPendingInputState,
          subscribeChatSession,
          setChatLoading,
          setStreamingPhaseForSession,
          shouldTreatStreamErrorAsBenignCompletion,
          hasTerminalEventReceivedForSession,
          patchCurrentTurnAssistantMessage,
          recoverSessionHistoryIfMoreComplete,
          finalizeAssistantTurnForSession,
          updateChatSubscriptionStatus,
          startExternalExecutionStream,
          syncSessionAfterStream,
          pruneEmptyAssistantTail,
          activateSession,
          consumePendingMessages,
          replayPrimaryStream: startStreaming,
        },
      })
    },
    [
      addChatMessage,
      clearPendingReplayStartTimer,
      flushPendingStreamBlocksForSession,
      hasTerminalEventReceivedForSession,
      handleStreamEvent,
      recoverSessionHistoryIfMoreComplete,
      setChatLoading,
      updateLastChatMessage,
      pruneEmptyAssistantTail,
      consumePendingMessages,
      syncSessionAfterStream,
      startExternalExecutionStream,
      resetStreamBlocks,
      resolveSessionKey,
      invalidateSessionHistoryCache,
      setTokenGridForSession,
      setTokenSessionForSession,
      setStreamingPhaseForSession,
      setActiveSessionKey,
      setSessionId,
      subscribeChatSession,
      shouldTreatStreamErrorAsBenignCompletion,
      updateChatSubscriptionStatus,
      currentAI,
      isScopedRuntime,
      interruptMode,
      sessionId,
      hasVisibleStreamingAssistantForSession,
      setLatestUserPendingInputState,
    ]
  )

  useEffect(() => {
    const target = resolveActiveExternalExecutionTarget({
      activeSessionKey,
      activeSessionId: sessionId,
      chatSubscriptions,
      resolveSessionKey,
    })
    if (!target) return
    void startExternalExecutionStream(target)
  }, [
    activeSessionKey,
    chatSubscriptions,
    resolveSessionKey,
    sessionId,
    startExternalExecutionStream,
  ])

  // ============================================================================
  // Message Send
  // ============================================================================

  const shouldDeferPendingSendWithoutExecutionId = useCallback(
    (candidateKeys: Iterable<string>): boolean => {
      const snapshot = useStore.getState() as {
        sessionId?: string | null
        activeSessionKey?: string | null
        chatSubscriptions?: Record<
          string,
          {
            status?: string | null
            executionStatus?: string | null
          }
        >
      }
      return shouldQueuePendingSendWithoutExecutionId({
        candidateKeys,
        snapshot,
        resolveSessionKey,
        isScopedRuntime,
        sessionId,
        activeSessionKey: activeSessionKeyRef.current,
        sessionExecutionActiveCount,
        hasAbortController: (key) => abortControllersRef.current.has(key),
        hasExecutionId: (key) => executionIdBySessionRef.current.has(key),
        isSessionLoading: (candidateSnapshot, key) =>
          selectStoreLoadingBySessionKey(candidateSnapshot as any, key),
      })
    },
    [isScopedRuntime, resolveSessionKey, sessionExecutionActiveCount, sessionId]
  )

  const requestInputInjection = useCallback(
    (
      payload: PendingMessagePayload,
      sessionKeyHint?: string
    ): Promise<InputInjectionRequestResult> => executeRequestInputInjection({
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
    }),
    [
      isScopedRuntime,
      resolveSessionKey,
      resolveSubscribedSessionIdForKey,
      shouldDeferPendingSendWithoutExecutionId,
    ]
  )

  const isSessionBusyForInputInjection = useCallback(
    (sessionKeyHint?: string | null): boolean => executeIsSessionBusyForInputInjection({
      sessionKeyHint,
      state: { isScopedRuntime, sessionId, sessionExecutionActiveCount },
      refs: { activeSessionKeyRef, executionIdBySessionRef, abortControllersRef },
      actions: { resolveSessionKey },
    }),
    [isScopedRuntime, resolveSessionKey, sessionExecutionActiveCount, sessionId]
  )

  const normalizeStaleRuntimeForFreshSend = useCallback((sessionKeyHint?: string | null): void => {
    executeNormalizeStaleRuntimeForFreshSend({
      sessionKeyHint,
      refs: { activeSessionKeyRef },
      actions: {
        resolveSessionKey,
        resetSessionRuntimeState,
        setSessionExecutionActiveCount,
        updateChatSubscriptionStatus,
      },
    })
  }, [
    resolveSessionKey,
    resetSessionRuntimeState,
    setSessionExecutionActiveCount,
    updateChatSubscriptionStatus,
  ])

  const acknowledgeAcceptedInputInjection = useCallback(
    (payload: PendingMessagePayload, sessionKeyHint: string, acceptedExecutionId: string): void => {
      const attemptId = getSteeringAttemptId(payload.metadata)
      if (attemptId) {
        const key = resolveSessionKey(sessionKeyHint || payload.sessionKey || payload.sessionId || activeSessionKeyRef.current)
        if (key) {
          const bubble = selectStoreSessionMessages(useStore.getState(), key).find((message) =>
            message.role === 'user' && getSteeringAttemptId(message.metadata) === attemptId)
          if (bubble?.pendingInputState === 'not_applied') return
          const currentExecutionId = executionIdBySessionRef.current.get(key) ||
            useStore.getState().chatSubscriptions?.[key]?.executionId
          if (hasTerminalEventReceivedForSession(key) || currentExecutionId !== acceptedExecutionId) {
            // An ACK after finalization cannot create a synthetic boundary for the next turn.
            void recoverSessionHistoryIfMoreComplete(key)
            return
          }
        }
      }
      executeAcknowledgeAcceptedInputInjection({
        payload,
        sessionKeyHint,
        refs: { activeSessionKeyRef },
        actions: { resolveSessionKey, stagePendingInputInjectionBridge },
      })
    },
    [
      hasTerminalEventReceivedForSession,
      recoverSessionHistoryIfMoreComplete,
      resolveSessionKey,
      stagePendingInputInjectionBridge,
    ]
  )

  useEffect(() => setupPendingInputInjectionDrain({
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
  }), [
    acknowledgeAcceptedInputInjection,
    consumePendingMessagesThrough,
    currentInputScopeKey,

    pendingInputInjectionDrainOwnershipVersion,
    primaryChatStreamOwnershipVersion,
    readLiveCurrentAIId,
    resolveSessionKey,
    resolveSubscribedSessionIdForKey,
    selectedPendingMessages,
    setLatestUserPendingInputState,
  ])

  const toggleLiveViewportAttachmentEnabled = useCallback(() => {
    setAttachments((prev) => {
      const existingLive = prev.find((attachment) => isViewportContextAttachment(attachment as any)) as Attachment | undefined
      const baseAttachment = liveViewportAttachment || existingLive || null
      if (!baseAttachment) return prev
      const nextEnabled = !isViewportAttachmentEnabled(existingLive || baseAttachment)
      const withoutLive = prev.filter((attachment) => !isViewportContextAttachment(attachment as any))
      return upsertViewportContextAttachment(withoutLive as any, {
        ...(existingLive || {}),
        ...(baseAttachment as any),
        enabled: nextEnabled,
      }) as Attachment[]
    })
  }, [liveViewportAttachment])

  const resolveSendSessionTarget = useCallback(({
    aiId,
    storeSnapshot,
    sessionKey,
    sessionId: candidateSessionId,
    fallbackSessionKey,
    aiMismatch,
  }: ResolveSendSessionTargetParams): SendSessionTarget | null => {
    const decision = resolveSendSessionTargetOwnershipPolicy({
      aiId,
      sessionKey,
      sessionId: candidateSessionId,
      fallbackSessionKey,
      aiMismatch,
      isScopedRuntime,
      chatSubscriptions: storeSnapshot.chatSubscriptions || {},
      previousAiInstanceId: prevAIIdRef.current,
      sessionSummaries: sessions,
      aiSessionCacheEntries: aiSessionCacheStore.entries(),
    })

    if (decision.action === 'use-current') {
      return decision.target
    }

    const draftKey = createDraftSessionKey()
    activateSession({
      sessionKey: draftKey,
      sessionId: null,
      source: 'draft_reset',
    })
    clearChat(draftKey)
    resetSessionRuntimeState(draftKey)
    aiSessionCacheStore.set(decision.targetAiInstanceId, {
      sessionKey: draftKey,
      sessionId: null,
    })
    return {
      sessionKey: draftKey,
      sessionId: null,
    }
  }, [
    activateSession,
    aiSessionCacheStore,
    clearChat,
    createDraftSessionKey,
    isScopedRuntime,
    resetSessionRuntimeState,
    sessions,
  ])

  const handleSend = useCallback(async (textOverride?: string): Promise<void> => {
    if (handleSendDispatchGuardRef.current) {
      return
    }
    handleSendDispatchGuardRef.current = true

    try {
      await executeHandleSend({
        textOverride,
        input,
        attachments: effectiveAttachments,
        enableVoice,
        voiceChat,
        ensureVoiceSessionSeedAsync,
        setInput,
        setAttachments: setAttachmentsPreservingLiveViewport,
        addChatMessage: (message, sessionKey) =>
          addChatMessage(message as any, sessionKey || resolveSessionKey()),
        restoreRejectedInput,
        enableSlashCommands,
        slashCommandRuntime: {
          addNode,
          exportGraph: exportGraph as unknown as () => Record<string, unknown>,
          clearChatForSlashCommand: () => {
            const targetKey = resolveSessionKey()
            clearChat(targetKey)
            clearPendingMessages(targetKey)
            syncSessionDataId(null)
          },
          setDebugMode,
          debugMode,
        },
        currentAI,
        getStoreSnapshot: () => {
          const snapshot = useStore.getState() as any
          if (!isScopedRuntime) return snapshot
          return {
            ...snapshot,
            sessionId,
            activeSessionKey: activeSessionKeyRef.current || resolveSessionKey(),
          }
        },
        sessionId,
        fallbackSessionKey: activeSessionKeyRef.current || resolveSessionKey(),
        chatLoading,
        isSessionBusyForInputInjection,
        addPendingMessage: (payload, sessionKey) =>
          addPendingMessage(payload as any, sessionKey || resolveSessionKey()),
        requestInputInjection: (payload, sessionKey) =>
          requestInputInjection(payload as PendingMessagePayload, sessionKey),
        setLatestUserPendingInputState,
        acknowledgeAcceptedInputInjection,
        normalizeStaleRuntimeForFreshSend,
        resolveSendSessionTarget,
        startStreaming,
        setChatLoading,
        setStreamingPhaseForSession,
      })
    } catch (error) {
      console.error('[ChatCore] handleSend failed:', error)
    } finally {
      queueMicrotask(() => {
        handleSendDispatchGuardRef.current = false
      })
    }
    }, [
      input,
      attachments,
      enableVoice,
      voiceChat,
      ensureVoiceSessionSeedAsync,
    addChatMessage,
    enableSlashCommands,
    addNode,
    exportGraph,
    clearChat,
    clearPendingMessages,
    setSessionId,
    setDebugMode,
    debugMode,
    currentAI,
    isScopedRuntime,
    sessionId,
    chatLoading,
    isSessionBusyForInputInjection,
    addPendingMessage,
    requestInputInjection,
    setLatestUserPendingInputState,
    acknowledgeAcceptedInputInjection,
    normalizeStaleRuntimeForFreshSend,
    resolveSendSessionTarget,
    resolveSessionKey,
    startStreaming,
    setChatLoading,
    setStreamingPhaseForSession,
  ])

  // ============================================================================
  // Interrupt/Cancel
  // ============================================================================

  const toggleInterruptMode = useCallback((): void => {
    const newMode = interruptMode === 'cancel' ? 'save' : 'cancel'
    setInterruptMode(newMode)
    try {
      localStorage.setItem('kait-interrupt-mode', newMode)
    } catch {
      // Ignore localStorage errors
    }
  }, [interruptMode])

  const handleStop = useCallback((): Promise<void> => executeStopChatExecution({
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
  }), [
    clearPendingReplayStartTimer,
    interruptMode,
    sessionId,
    hasActiveVoiceTurn,
    cancelActiveVoiceTurn,
    clearPendingMessages,
    clearVoiceTurnBindings,
    flushPendingStreamBlocksForSession,
    setSessionExecutionActiveCount,
    resolveSessionKey,
    resolveSubscribedSessionIdForKey,
    updateChatSubscriptionStatus,
    normalizeStaleRuntimeForFreshSend,
    convergeSessionKeyOwner,
    markTerminalEventReceivedForSession,
    finalizeAssistantTurnForSession,
  ])

  // ============================================================================
  // Message Edit/Delete
  // ============================================================================

  const handleUpdateMessage = useCallback(
    async (messageId: string, newContent: string): Promise<void> => {
      const resolvedSessionKey = resolveSessionKey()
      const targetMessage = chatMessagesRef.current.find(
        (message) => message.message_id === messageId,
      )
      const requiresAuthoritativeReload = hasLongInputAssetMetadata(
        targetMessage?.metadata,
      )
      await executeMessageUpdateWorkflow({
        messageId,
        newContent,
        updateRemote: (targetMessageId, content) => apiClient.updateMessage(targetMessageId, content),
        findLocalMessageIndex: (targetMessageId) => (
          chatMessagesRef.current.findIndex((message) => message.message_id === targetMessageId)
        ),
        updateLocalMessage: (messageIndex, content) => {
          updateChatMessage(messageIndex, { content }, resolvedSessionKey)
        },
        rebuildAuthoritativeHistory: requiresAuthoritativeReload
          ? () => rebuildAuthoritativeHistoryAfterMessageMutation<HistoryMessage, ChatMessage>(
              resolvedSessionKey,
              {
                invalidate: invalidateSessionHistoryCache,
                fetchHistory: async (targetSessionKey) => (
                  await apiClient.getSessionHistory(targetSessionKey) as unknown as HistoryMessage[]
                ),
                buildMessages: buildChatMessagesFromHistory,
                writeCache: writeSessionHistoryCache,
                applyMessages: (targetSessionKey, messages) => {
                  setChatMessages(toStoreChatMessages(messages), targetSessionKey)
                },
                pruneEmptyAssistantTail,
              },
            )
          : undefined,
        reportError: (error) => {
          console.error('Failed to update message:', error)
        },
      })
    },
    [
      buildChatMessagesFromHistory,
      invalidateSessionHistoryCache,
      pruneEmptyAssistantTail,
      resolveSessionKey,
      setChatMessages,
      updateChatMessage,
      writeSessionHistoryCache,
    ]
  )

  const handleDeleteMessage = useCallback(
    async (messageId: string): Promise<void> => {
      if (!messageId) return
      const resolvedSessionKey = resolveSessionKey()
      await executeMessageDeleteWorkflow({
        messageId,
        sessionKey: resolvedSessionKey,
        isDeleteBlocked: isDeleteBlockedForSession,
        pendingLane: {
          read: () => deletingMessageIdsRef.current,
          readCompeting: () => deletingTurnMessageIdsRef.current,
          write: (nextPending) => {
            deletingMessageIdsRef.current = nextPending
            setDeletingMessageIds(nextPending)
          },
        },
        deleteRemote: (targetMessageId) => apiClient.deleteMessage(targetMessageId),
        rebuildAuthoritativeHistory: (sessionKey) => (
          rebuildAuthoritativeHistoryAfterMessageMutation<HistoryMessage, ChatMessage>(
            sessionKey,
            {
              invalidate: invalidateSessionHistoryCache,
              fetchHistory: async (targetSessionKey) => (
                await apiClient.getSessionHistory(targetSessionKey) as unknown as HistoryMessage[]
              ),
              buildMessages: buildChatMessagesFromHistory,
              writeCache: writeSessionHistoryCache,
              applyMessages: (targetSessionKey, messages) => {
                setChatMessages(toStoreChatMessages(messages), targetSessionKey)
              },
              pruneEmptyAssistantTail,
            },
          )
        ),
        reportError: (error) => {
          console.error('Failed to delete message:', error)
        },
      })
    },
    [
      buildChatMessagesFromHistory,
      isDeleteBlockedForSession,
      invalidateSessionHistoryCache,
      pruneEmptyAssistantTail,
      resolveSessionKey,
      setChatMessages,
      writeSessionHistoryCache,
    ]
  )

  const handleDeleteTurn = useCallback(
    async (messageId: string): Promise<void> => {
      if (!messageId) return
      const resolvedSessionKey = resolveSessionKey()
      await executeMessageDeleteWorkflow({
        messageId,
        sessionKey: resolvedSessionKey,
        isDeleteBlocked: isDeleteBlockedForSession,
        pendingLane: {
          read: () => deletingTurnMessageIdsRef.current,
          readCompeting: () => deletingMessageIdsRef.current,
          write: (nextPending) => {
            deletingTurnMessageIdsRef.current = nextPending
            setDeletingTurnMessageIds(nextPending)
          },
        },
        deleteRemote: (targetMessageId) => apiClient.deleteTurn(targetMessageId),
        rebuildAuthoritativeHistory: (sessionKey) => (
          rebuildAuthoritativeHistoryAfterMessageMutation<HistoryMessage, ChatMessage>(
            sessionKey,
            {
              invalidate: invalidateSessionHistoryCache,
              fetchHistory: async (targetSessionKey) => (
                await apiClient.getSessionHistory(targetSessionKey) as unknown as HistoryMessage[]
              ),
              buildMessages: buildChatMessagesFromHistory,
              writeCache: writeSessionHistoryCache,
              applyMessages: (targetSessionKey, messages) => {
                setChatMessages(toStoreChatMessages(messages), targetSessionKey)
              },
              pruneEmptyAssistantTail,
            },
          )
        ),
        reportError: (error) => {
          console.error('Failed to delete turn:', error)
        },
      })
    },
    [
      buildChatMessagesFromHistory,
      isDeleteBlockedForSession,
      invalidateSessionHistoryCache,
      pruneEmptyAssistantTail,
      resolveSessionKey,
      setChatMessages,
      writeSessionHistoryCache,
    ]
  )

  // ============================================================================
  // Effects
  // ============================================================================

  // AI change detection - restore cached session per AI (in-memory) or create draft.
  // This is session/store reconciliation, not DOM measurement. Keep it out of
  // layout effects so SidebarItem selection can commit without sync DOM-phase work.
  useEffect(() => {
    executeAIChangeSessionReconciliation({
      state: {
        currentAIId: currentAI?.ai_instance_id,
        isScopedRuntime,
        aiSessionCacheStore,
      },
      refs: {
        prevAIIdRef,
        voiceSessionSeedRef,
        voiceSessionSeedPromiseRef,
        sessionSelectionVersionRef,
        sessionListCacheByAiRef,
        sessionListHasMoreByAiRef,
        activeSessionKeyRef,
      },
      actions: {
        abortSessionHistoryRequests,
        clearVoiceTurnBindings,
        setSessions,
        setHasMoreSessions,
        setAttachments,
        loadSessions,
        closeVoiceSessionBoundary,
        activateSession,
        isSessionStreamInFlight,
        resetSessionRuntimeState,
        pruneEmptyAssistantTail,
        createDraftSessionKey,
        clearChat,
      },
    })
  }, [
    currentAI?.ai_instance_id,
    aiSessionCacheStore,
    abortSessionHistoryRequests,
    closeVoiceSessionBoundary,
    clearVoiceTurnBindings,
    loadSessions,
    clearChat,
    isScopedRuntime,
    setSessionId,
    setActiveSessionKey,
    createDraftSessionKey,
    isSessionStreamInFlight,
    pruneEmptyAssistantTail,
    resetSessionRuntimeState,
  ])

  // Chat is the owner of sessions focus while mounted.
  useEffect(() => {
    if (!enableSessionSelector) return
    if (isScopedRuntime) return
    eventBus.setFocus(SyncTarget.SESSIONS)
    return () => {
      eventBus.clearFocus(SyncTarget.SESSIONS)
    }
  }, [enableSessionSelector, isScopedRuntime])

  // Track active session resource for inactive_resource alert policy.
  useEffect(() => {
    if (!enableSessionSelector) return
    if (isScopedRuntime) return
    if (sessionId) {
      eventBus.setActiveResource(SyncTarget.SESSIONS, sessionId)
      return () => {
        eventBus.clearActiveResource(SyncTarget.SESSIONS)
      }
    }
    eventBus.clearActiveResource(SyncTarget.SESSIONS)
    return () => {
      eventBus.clearActiveResource(SyncTarget.SESSIONS)
    }
  }, [enableSessionSelector, isScopedRuntime, sessionId])

  // Session sync signal: global SSE sessions events trigger list refresh.
  useEffect(() => {
    if (!enableSessionSelector) return
    if (isScopedRuntime) return
    if (!currentAI?.ai_instance_id) return
    if (sessionSyncVersion <= 0) return
    if (!shouldRefreshSessionsListFromSync(lastSessionSyncEventType, lastSessionSyncEventData)) return
    loadSessions()
  }, [
    sessionSyncVersion,
    enableSessionSelector,
    isScopedRuntime,
    currentAI?.ai_instance_id,
    lastSessionSyncEventType,
    lastSessionSyncEventData,
    loadSessions,
  ])

  // Scoped runtime canonical key sync:
  // Restore payload can contain stale sessionKey while sessionId is already resolved.
  // Align active key to sessionId to prevent "session selected but empty canvas chat" state.
  useEffect(() => {
    if (!isScopedRuntime) return
    const normalizedSessionId = typeof sessionId === 'string' ? sessionId.trim() : ''
    if (!normalizedSessionId) return
    const currentKey = resolveSessionKey(activeSessionKeyRef.current || '')
    if (currentKey === normalizedSessionId) return
    activateSession({
      sessionKey: normalizedSessionId,
      sessionId: normalizedSessionId,
      source: 'reconcile',
    })
  }, [activateSession, isScopedRuntime, resolveSessionKey, sessionId])

  // Terminal session completion sync:
  // active 세션이 아니더라도 chat/trigger/delegation 결과가 DB에 반영되면
  // 해당 세션 히스토리를 즉시 동기화한다.
  useEffect(() => {
    runTerminalSessionSyncEffect({
      state: {
        enableSessionSelector,
        isScopedRuntime,
        sessionSyncVersion,
        lastSessionSyncEventData,
        currentAiInstanceId: currentAI?.ai_instance_id,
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
    })
  }, [
    activeSessionKey,
    currentAI?.ai_instance_id,
    enableSessionSelector,
    chatLoading,
    isScopedRuntime,
    hasActiveSessionRuntimeStreamGate,
    lastSessionSyncEventData,
    reconcileSyntheticSessionKeyForTerminalSync,
    recoverSessionHistoryIfMoreComplete,
    sessionExecutionActiveCount,
    sessionId,
    sessionSyncVersion,
  ])

  useEffect(() => {
    const runtimeState = extractSessionRuntimeSyncState(lastSessionSyncEventType, lastSessionSyncEventData)
    if (!runtimeState) return
    const targetSessionKey = resolveSessionKey(runtimeState.sessionId)
    const previousActiveCount = targetSessionKey
      ? (lastRuntimeActiveCountBySessionRef.current[targetSessionKey] || 0)
      : 0
    void reconcileSelectedSessionRuntimeState({
      ...runtimeState,
      pendingInputInjections: runtimeState.pendingInputInjections,
    }, {
      previousActiveCount,
      sourceLabel: 'selected session after runtime completion',
    })
  }, [
    lastSessionSyncEventType,
    lastSessionSyncEventData,
    reconcileSelectedSessionRuntimeState,
    resolveSessionKey,
  ])

  useEffect(() => setupSelectedSessionRuntimeBootstrap({
    state: {
      enableSessionSelector,
      sessionId,
      isScopedRuntime,
      currentAI,
    },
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
  }), [
    currentAI,
    enableSessionSelector,
    hydrateSessionMessagesIfNeeded,
    hasActiveSessionRuntimeStreamGate,
    isScopedRuntime,
    reconcileSelectedSessionRuntimeState,
    resolveSessionKey,
    shouldPreserveSessionLiveProjection,
    sessionId,
  ])

  useEffect(() => setupRuntimeResumeRefresh({
    enableSessionSelector,
    loadSessions,
  }), [enableSessionSelector, loadSessions])

  useEffect(() => setupSelectedSessionRuntimePoll({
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
  }), [
    chatLoading,
    chatSubscriptionsRecord,
    enableSessionSelector,
    hasDeliveringStreamTransport,
    reconcileSelectedSessionRuntimeState,
    resolveSessionKey,
    sessionExecutionActiveCount,
    sessionId,
  ])

  useEffect(() => setupActiveSubscriptionStatusPoll({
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
  }), [
    applyRuntimePendingInputInjections,
    chatSubscriptionsRecord,
    registerHitlRequest,
    reconcileSelectedSessionRuntimeState,
    resolveSessionKey,
    sessionId,
    setHitlForSession,
    updateChatSubscriptionStatus,
  ])

  // Reset unload guard whenever a new stream can start.
  useEffect(() => {
    if (chatLoading) {
      unloadSnapshotDoneRef.current = false
    }
  }, [chatLoading, activeSessionKey])

  // On hard refresh/close/navigation, only detach the local stream.
  // Backend execution ownership must remain server-side.
  useEffect(() => {
    const flushOnUnload = (event?: Event): void => {
      if (shouldSkipUnloadEvent(event)) return

      if (unloadSnapshotDoneRef.current) return
      unloadSnapshotDoneRef.current = true

      const state = useStore.getState()

      const rawSessionKey =
        selectStoreSessionKey(state, activeSessionKeyRef.current || sessionId || 'default')
      const targetSessionKey = resolveSessionKey(rawSessionKey)
      const isSessionLoading = selectStoreLoadingBySessionKey(state, targetSessionKey)

      const controller = abortControllersRef.current.get(targetSessionKey)
      executeUnloadRecovery({
        isSessionLoading,
        controller,
      })
    }

    const onBeforeUnload = (event: BeforeUnloadEvent): void => {
      flushOnUnload(event)
    }
    const onPageHide = (event: PageTransitionEvent): void => {
      flushOnUnload(event)
    }

    window.addEventListener('beforeunload', onBeforeUnload)
    window.addEventListener('pagehide', onPageHide)

    return () => {
      window.removeEventListener('beforeunload', onBeforeUnload)
      window.removeEventListener('pagehide', onPageHide)
    }
  }, [activeSessionKey, resolveSessionKey, sessionId])

  // Scroll event handler: disable auto-scroll when user intentionally scrolls upward.
  const handleScroll = useCallback((): void => {
    executeHandleChatScroll({
      state: {
        sessionId,
        olderPageThresholdPx: SESSION_HISTORY_OLDER_PAGE_SCROLL_THRESHOLD_PX,
      },
      refs: {
        scrollContainerRef,
        scrollLockDepthRef,
        lastObservedScrollTopRef,
        activeSessionKeyRef,
        shouldAutoScrollRef,
        pendingSelectionAutoScrollRef,
        programmaticScrollUntilRef,
        autoScrollRafRef,
      },
      actions: {
        isResizeContextActive,
        syncScrollToLatestVisibility,
        resolveSessionKey,
        beginOlderHistoryScrollPreservation,
        setScrollToLatestVisibility,
        loadOlderSessionHistoryMessages,
        isOlderHistoryScrollPreservationActive,
      },
    })
  }, [
    beginOlderHistoryScrollPreservation,
    isOlderHistoryScrollPreservationActive,
    isResizeContextActive,
    loadOlderSessionHistoryMessages,
    resolveSessionKey,
    sessionId,
    setScrollToLatestVisibility,
    syncScrollToLatestVisibility,
  ])

  useEffect(() => {
    lastObservedScrollTopRef.current = null
    setLoadingOlderSessionHistory(false)
    setScrollToLatestVisibility(false)
  }, [activeSessionKey, setScrollToLatestVisibility])

  // Auto-scroll only when user is at bottom.
  // Include streaming phase/loading so live chunks stay pinned in mini/full chat.
  useEffect(() => {
    const container = scrollContainerRef.current
    if (!container) return
    // 메시지가 없으면 스크롤할 대상이 없다. 빈 상태(환영 카드)는 패널보다 높을 수 있는데
    // 하단 고정 스크롤이 걸리면 카드 위쪽이 화면 밖으로 밀려 첫 사용자가 제목·행동 버튼을 못 본다.
    if (chatMessages.length === 0 && !chatLoading) {
      if (container.scrollTop !== 0) {
        markProgrammaticScroll(240)
        container.scrollTop = 0
      }
      syncScrollToLatestVisibility(container)
      return
    }
    if (scrollLockDepthRef.current > 0) return
    if (isResizeContextActive(container)) return
    if (isOlderHistoryScrollPreservationActive()) {
      syncScrollToLatestVisibility(container)
      return
    }
    if (shouldAutoScrollRef.current) {
      const activeSessionChanged = autoScrollEffectSessionKeyRef.current !== activeSessionKey
      autoScrollEffectSessionKeyRef.current = activeSessionKey
      setScrollToLatestVisibility(false)
      scheduleAutoScrollToBottom({ precise: activeSessionChanged })
      return
    }
    syncScrollToLatestVisibility(container)
  }, [
    chatLoading,
    chatMessages,
    streamingPhase.phase,
    activeSessionKey,
    scheduleAutoScrollToBottom,
    isOlderHistoryScrollPreservationActive,
    isResizeContextActive,
    setScrollToLatestVisibility,
    syncScrollToLatestVisibility,
    markProgrammaticScroll,
  ])

  useEffect(() => () => {
    if (autoScrollRafRef.current !== null) {
      cancelAnimationFrame(autoScrollRafRef.current)
      autoScrollRafRef.current = null
    }
  }, [])

  const handleVoiceModeToggle = useCallback((): void => {
    if (!enableVoice) return
    if (!voiceChat.isVoiceMode) {
      void ensureVoiceSessionSeedAsync()
    }
    voiceChat.toggleVoiceMode()
  }, [enableVoice, ensureVoiceSessionSeedAsync, voiceChat])

  const handleVoiceModeExit = useCallback((): void => {
    if (!enableVoice) return
    resetVoiceSessionSeedState()
    isVoiceModeActiveRef.current = false
    voiceChat.exitVoiceMode()
  }, [enableVoice, resetVoiceSessionSeedState, voiceChat])

  const handleVoiceListeningToggle = useCallback((): void => {
    if (!enableVoice) return
    if (!voiceChat.isListening) {
      void ensureVoiceSessionSeedAsync()
    }
    voiceChat.toggleListening()
  }, [enableVoice, ensureVoiceSessionSeedAsync, voiceChat])

  const handleVoiceTextSend = useCallback((text: string): void => {
    void (async () => {
      const effectiveVoiceSessionId = await ensureVoiceSessionSeedAsync()
      await voiceChat.sendText(text, null, effectiveVoiceSessionId)
    })().catch((error) => {
      console.error('[ChatCore] voice text send failed:', error)
    })
  }, [ensureVoiceSessionSeedAsync, voiceChat])

  const voice: VoiceChatState | null = enableVoice
    ? {
        isVoiceMode: voiceChat.isVoiceMode,
        isListening: voiceChat.isListening,
        isProcessing: voiceChat.isProcessing,
        isSpeaking: voiceChat.isSpeaking,
        isSupported: voiceChat.isSupported,
        error: voiceChat.error,
        continuousMode: voiceChat.continuousMode,
        transportMode: voiceChat.transportMode,
        voiceSLO: voiceChat.voiceSLO,
        liveTranscript: voiceChat.liveTranscript,
        toggleVoiceMode: handleVoiceModeToggle,
        exitVoiceMode: handleVoiceModeExit,
        toggleListening: handleVoiceListeningToggle,
        stopAudioPlayback: voiceChat.stopAudioPlayback,
        sendText: handleVoiceTextSend,
        interrupt: voiceChat.interrupt,
      }
    : null

  // ============================================================================
  // Return
  // ============================================================================

  return {
    // State
    input,
    setInput,
    sessionId: visibleSessionId,
    sessions,
    sessionsOpen,
    setSessionsOpen,
    loadingSessions,
    loadingMoreSessions,
    refreshingSessions,
    loadingOlderSessionHistory,
    hasMoreOlderSessionHistory,
    requestOlderSessionHistory,
    hasMoreSessions,
    debugMode,
    setDebugMode,
    attachments,
    setAttachments,
    snapshotComposerDraft,
    liveViewportAttachment,
    toggleLiveViewportAttachmentEnabled,
    interruptMode,
    activeSessionKey: visibleActiveSessionKey,
    hitlRequest,
    hasPendingHitl,
    hitlSubmitting,
    hitlVisible,
    hitlResidue,
    voiceSettingsOpen,
    setVoiceSettingsOpen,
    messagesEndRef,
    scrollContainerRef,
    handleScroll,
    showScrollToLatest,
    handleScrollToLatest,
    handleOlderHistoryReveal,
    handleScrollSurfaceLayoutShift,
    handleResizeStart,
    handleResizeEnd,

    // Store state
    chatMessages: visibleCoreChatMessages,
    chatLoading: visibleChatLoading,
    canStop: shouldMaskMismatchedSessionSurface ? false : canStop(),
    isDeleteBlocked: shouldMaskMismatchedSessionSurface ? false : isDeleteBlockedForSession(),
    deletingMessageIds,
    deletingTurnMessageIds,
    streamingPhase: shouldMaskMismatchedSessionSurface
      ? {
          phase: 'idle',
          toolName: null,
          processorName: null,
          step: null,
          startTime: null,
        }
      : streamingPhase,
    effectiveStreamingPhase: shouldMaskMismatchedSessionSurface
      ? {
          phase: 'idle',
          toolName: null,
          processorName: null,
          step: null,
          startTime: null,
        }
      : streamingPhase,
    tokenGrid: shouldMaskMismatchedSessionSurface ? null : tokenGrid,
    tokenSession: shouldMaskMismatchedSessionSurface ? null : tokenSession,
    goalLifecycleOverride: shouldMaskMismatchedSessionSurface ? null : goalLifecycleOverride,
    currentAI: currentAI as any,
    auth: auth as unknown as { [key: string]: unknown; isAuthenticated: boolean; userId: string },
    editModeEnabled,

    // Session management
    loadSessions,
    loadMoreSessions,
    refreshSessions,
    handleSelectSession,
    handleNewSession,
    handleDeleteSession,
    handleRenameSession,
    handleTogglePinSession,
    ensureComposerSessionSeedAsync,
    currentSession: shouldMaskMismatchedSessionSurface
      ? undefined
      : (Array.isArray(sessions) ? sessions : []).find((s) => s.session_id === visibleSessionId),

    // Message management
    handleSend,
    handleStop,
    handleHitlDecision,
    handleInlineHitlDecision,
    openHitlPrompt,
    closeHitlPrompt,
    toggleInterruptMode,
    handleUpdateMessage,
    handleDeleteMessage,
    handleDeleteTurn,

    // Voice (conditional public surface; controller hook is unconditional)
    voice,
  }

}

export default useChatCore
