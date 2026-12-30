export interface ExternalExecutionStreamFinalizationParams {
  missingTerminalEvent: boolean
  recoveredAuthoritativeHistory: boolean
  preservePendingInputInjectionBoundary: boolean
  source?: string | null
  executionStatus?: string | null
  currentPhase?: string | null
  shouldMarkCompletedAfterBenignClose: boolean
}

export interface ExternalExecutionStreamFinalizationDecision {
  shouldRecoverAuthoritativeHistory: boolean
  shouldPreserveActiveRefreshRecovery: boolean
  shouldFinalizeLocalStreamState: boolean
  shouldClearInputInjectionBoundary: boolean
  shouldMarkSubscriptionCompleted: boolean
  shouldPruneEmptyAssistantTail: boolean
}

export function shouldSurfaceExternalExecutionStreamError(params: {
  hasPendingError: boolean
  missingTerminalEvent: boolean
  recoveredAuthoritativeHistory: boolean
  hasActionableHitl: boolean
  shouldFinalizeLocalStreamState: boolean
}): boolean {
  return (
    params.hasPendingError &&
    params.missingTerminalEvent &&
    !params.recoveredAuthoritativeHistory &&
    !params.hasActionableHitl &&
    params.shouldFinalizeLocalStreamState
  )
}

export function resolveExternalExecutionStreamFinalizationDecision(
  params: ExternalExecutionStreamFinalizationParams
): ExternalExecutionStreamFinalizationDecision {
  const shouldRecoverAuthoritativeHistory =
    params.missingTerminalEvent && !params.recoveredAuthoritativeHistory
  const shouldPreserveActiveRefreshRecovery =
    !params.preservePendingInputInjectionBoundary &&
    params.source === 'chat' &&
    params.executionStatus === 'streaming' &&
    shouldRecoverAuthoritativeHistory &&
    params.currentPhase !== 'idle'
  const shouldFinalizeLocalStreamState =
    !params.preservePendingInputInjectionBoundary && !shouldPreserveActiveRefreshRecovery

  return {
    shouldRecoverAuthoritativeHistory,
    shouldPreserveActiveRefreshRecovery,
    shouldFinalizeLocalStreamState,
    shouldClearInputInjectionBoundary: shouldFinalizeLocalStreamState,
    shouldMarkSubscriptionCompleted:
      shouldFinalizeLocalStreamState &&
      (params.shouldMarkCompletedAfterBenignClose || params.recoveredAuthoritativeHistory),
    shouldPruneEmptyAssistantTail: shouldFinalizeLocalStreamState,
  }
}

export interface PrimaryChatStreamFinalizationParams {
  missingTerminalEvent: boolean
  recoveredAuthoritativeHistory: boolean
  preservePendingInputInjectionBoundary: boolean
  hasChatStreamRecoveryTarget: boolean
  hasActionableHitl: boolean
  shouldMarkCompletedAfterBenignClose: boolean
}

export interface PrimaryChatStreamFinalizationDecision {
  shouldRecoverAuthoritativeHistory: boolean
  shouldPreserveStreamingRecovery: boolean
  shouldFinalizeLocalStreamState: boolean
  shouldClearInputInjectionBoundary: boolean
  shouldMarkSubscriptionCompleted: boolean
  shouldReattachExternalExecutionStream: boolean
  shouldSyncSessionAfterStream: boolean
  shouldPruneEmptyAssistantTail: boolean
}

export function resolvePrimaryChatStreamFinalizationDecision(
  params: PrimaryChatStreamFinalizationParams
): PrimaryChatStreamFinalizationDecision {
  const shouldRecoverAuthoritativeHistory =
    params.missingTerminalEvent && !params.recoveredAuthoritativeHistory
  const shouldPreserveStreamingRecovery =
    params.hasChatStreamRecoveryTarget && shouldRecoverAuthoritativeHistory
  const shouldFinalizeLocalStreamState =
    !params.preservePendingInputInjectionBoundary && !shouldPreserveStreamingRecovery
  const shouldReattachExternalExecutionStream = shouldPreserveStreamingRecovery

  return {
    shouldRecoverAuthoritativeHistory,
    shouldPreserveStreamingRecovery,
    shouldFinalizeLocalStreamState,
    shouldClearInputInjectionBoundary: shouldFinalizeLocalStreamState,
    shouldMarkSubscriptionCompleted:
      shouldFinalizeLocalStreamState &&
      !params.hasActionableHitl &&
      (params.shouldMarkCompletedAfterBenignClose || params.recoveredAuthoritativeHistory),
    shouldReattachExternalExecutionStream,
    shouldSyncSessionAfterStream: !shouldReattachExternalExecutionStream,
    shouldPruneEmptyAssistantTail:
      !params.preservePendingInputInjectionBoundary && !shouldReattachExternalExecutionStream,
  }
}
