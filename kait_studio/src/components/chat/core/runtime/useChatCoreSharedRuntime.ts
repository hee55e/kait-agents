import type { ChatBlock } from '../../utils/messageHelpers'
import type { TokenGridState } from '../../utils/tokenGrid'
import type { TokenSessionState } from '../../utils/tokenSession'
import { aiSessionCache } from '../helpers/sessionRuntime'
import type { HITLRequest, Session, StreamingPhase } from '../types'
import type { InputInjectionBoundaryRuntimeState } from '../streaming/inputInjectionBoundary'
import {
  chatRuntimeStore,
  clearChatRuntimeLiveProjectionState,
} from './chatRuntimeStore'

export type StreamStateEntry = {
  blocks: ChatBlock[]
  hasTokens: boolean
  terminalEventReceived: boolean
  terminalEventType: string | null
}


type PrimaryChatStreamOwnershipListener = () => void

type PendingInputInjectionDrainOwnershipListener = () => void

// Shared runtime keeps in-flight stream state across ChatFull <-> ChatPanel remounts.
export const sharedChatRuntime = {
  streamStateBySession: {} as Record<string, StreamStateEntry>,
  streamingContentBySession: {} as Record<string, string>,
  nodeTerminalBySession: {} as Record<string, boolean>,
  pendingInputInjectionBySession: {} as InputInjectionBoundaryRuntimeState['pendingInputInjectionBySession'],
  pendingInputInjectionAwaitTerminalBySession: {} as InputInjectionBoundaryRuntimeState['pendingInputInjectionAwaitTerminalBySession'],
  pendingInputInjectionDeferredTurnStartBySession: {} as InputInjectionBoundaryRuntimeState['pendingInputInjectionDeferredTurnStartBySession'],
  pendingInputInjectionBoundaryAppliedBySession: {} as InputInjectionBoundaryRuntimeState['pendingInputInjectionBoundaryAppliedBySession'],
  pendingInputInjectionBufferedSignalEventsBySession: {} as InputInjectionBoundaryRuntimeState['pendingInputInjectionBufferedSignalEventsBySession'],
  pendingInputInjectionSuppressTerminalBySession: {} as InputInjectionBoundaryRuntimeState['pendingInputInjectionSuppressTerminalBySession'],
  handledInputInjectionBySession: {} as InputInjectionBoundaryRuntimeState['handledInputInjectionBySession'],
  streamingPhaseBySession: chatRuntimeStore.getState().streamingPhaseBySession,
  tokenGridBySession: chatRuntimeStore.getState().tokenGridBySession,
  tokenSessionBySession: chatRuntimeStore.getState().tokenSessionBySession,
  hitlRequestBySession: chatRuntimeStore.getState().hitlRequestBySession,
  hitlVisibleBySession: chatRuntimeStore.getState().hitlVisibleBySession,
  hitlResidueBySession: chatRuntimeStore.getState().hitlResidueBySession,
  // Resolved question tokens stay locally settled across ChatFull/ChatPanel remounts
  // until the owning session runtime is reset or terminally reconciled. Runtime
  // actionability can lag the REST/SSE resolution and must not reopen the same gate.
  settledHitlResumeTokensBySession: {} as Record<string, Set<string>>,
  abortControllers: new Map<string, AbortController>(),

  // Primary chat streams own local pending replay. External execution streams
  // share abortControllers but intentionally do not acquire this ownership.
  primaryChatStreamOwners: new Map<string, Set<symbol>>(),

  primaryChatStreamOwnershipListeners: new Set<PrimaryChatStreamOwnershipListener>(),
  // Recovery drains are shared across remounted chat surfaces so only one
  // accepted-after-clear attempt can own a session queue at a time.
  pendingInputInjectionDrainOwners: new Map<string, symbol>,

  pendingInputInjectionDrainOwnershipListeners: new Set<PendingInputInjectionDrainOwnershipListener>(),
  // Last time each session's stream transport actually delivered an event.
  // Registration in `abortControllers` only proves a stream started; runtime
  // convergence needs to tell a delivering transport from a silent one.
  streamTransportActivityBySession: {} as Record<string, number>,
  executionIds: new Map<string, string>(),
  sessionAliases: new Map<string, string>(),
  pendingCancelSessions: new Set<string>(),
  pendingReplayStartTimers: new Map<string, ReturnType<typeof setTimeout>>(),
  sessionListRequestsByAi: new Map<string, Promise<Session[]>>(),
  sessionListLoadedCountByAi: new Map<string, number>(),
  sessionListHasMoreByAi: new Map<string, boolean>(),
  lastEdgeTypeBySession: {} as Record<string, string>,
  streamEventFingerprintsBySession: {} as Record<string, Map<string, number>>,
}

export function subscribePrimaryChatStreamOwnershipChanges(
  listener: PrimaryChatStreamOwnershipListener
): () => void {
  sharedChatRuntime.primaryChatStreamOwnershipListeners.add(listener)
  return () => {
    sharedChatRuntime.primaryChatStreamOwnershipListeners.delete(listener)
  }
}

export function notifyPrimaryChatStreamOwnershipChanged(): void {
  for (const listener of Array.from(sharedChatRuntime.primaryChatStreamOwnershipListeners)) {
    listener()
  }
}


export function subscribePendingInputInjectionDrainOwnershipChanges(
  listener: PendingInputInjectionDrainOwnershipListener
): () => void {
  sharedChatRuntime.pendingInputInjectionDrainOwnershipListeners.add(listener)
  return () => {
    sharedChatRuntime.pendingInputInjectionDrainOwnershipListeners.delete(listener)
  }
}

export function notifyPendingInputInjectionDrainOwnershipChanged(): void {
  for (const listener of Array.from(sharedChatRuntime.pendingInputInjectionDrainOwnershipListeners)) {
    listener()
  }
}

function clearSharedChatRuntimeRecord<T>(record: Record<string, T>): void {
  Object.keys(record).forEach((key) => {
    delete record[key]
  })
}

function clearSharedChatRuntimeTimerMap(timerMap: Map<string, ReturnType<typeof setTimeout>>): void {
  for (const timerId of timerMap.values()) {
    clearTimeout(timerId)
  }
  timerMap.clear()
}

export function resetUseChatCoreSharedRuntimeForTests(): void {
  clearSharedChatRuntimeRecord(sharedChatRuntime.streamStateBySession)
  clearSharedChatRuntimeRecord(sharedChatRuntime.streamingContentBySession)
  clearSharedChatRuntimeRecord(sharedChatRuntime.nodeTerminalBySession)
  clearSharedChatRuntimeRecord(sharedChatRuntime.pendingInputInjectionBySession)
  clearSharedChatRuntimeRecord(sharedChatRuntime.pendingInputInjectionAwaitTerminalBySession)
  clearSharedChatRuntimeRecord(sharedChatRuntime.pendingInputInjectionDeferredTurnStartBySession)
  clearSharedChatRuntimeRecord(sharedChatRuntime.pendingInputInjectionBoundaryAppliedBySession)
  clearSharedChatRuntimeRecord(sharedChatRuntime.pendingInputInjectionBufferedSignalEventsBySession)
  clearSharedChatRuntimeRecord(sharedChatRuntime.pendingInputInjectionSuppressTerminalBySession)
  clearSharedChatRuntimeRecord(sharedChatRuntime.handledInputInjectionBySession)
  clearChatRuntimeLiveProjectionState('useChatCore_test_reset')
  Object.values(sharedChatRuntime.settledHitlResumeTokensBySession).forEach((tokens) => tokens.clear())
  clearSharedChatRuntimeRecord(sharedChatRuntime.settledHitlResumeTokensBySession)
  clearSharedChatRuntimeRecord(sharedChatRuntime.lastEdgeTypeBySession)
  Object.values(sharedChatRuntime.streamEventFingerprintsBySession).forEach((fingerprints) => {
    fingerprints?.clear()
  })
  clearSharedChatRuntimeRecord(sharedChatRuntime.streamEventFingerprintsBySession)
  sharedChatRuntime.abortControllers.clear()

  sharedChatRuntime.primaryChatStreamOwners.clear()

  sharedChatRuntime.primaryChatStreamOwnershipListeners.clear()
  sharedChatRuntime.pendingInputInjectionDrainOwners.clear()

  sharedChatRuntime.pendingInputInjectionDrainOwnershipListeners.clear()
  clearSharedChatRuntimeRecord(sharedChatRuntime.streamTransportActivityBySession)
  sharedChatRuntime.executionIds.clear()
  sharedChatRuntime.sessionAliases.clear()
  sharedChatRuntime.pendingCancelSessions.clear()
  clearSharedChatRuntimeTimerMap(sharedChatRuntime.pendingReplayStartTimers)
  sharedChatRuntime.sessionListRequestsByAi.clear()
  sharedChatRuntime.sessionListLoadedCountByAi.clear()
  sharedChatRuntime.sessionListHasMoreByAi.clear()
  aiSessionCache.clear()
}
