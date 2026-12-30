import type { ExternalExecutionTarget } from './externalExecution'

export interface PrimaryChatStreamRecoveryAiIdentity {
  ai_instance_id?: string | null
  name?: string | null
  profile_image_url?: string | null
}

export interface PrimaryChatStreamRecoveryDecisionParams {
  sessionKey: string
  sessionId: string | null
  streamExecutionId: string | null
  streamEventsUrl: string | null
  currentAI?: PrimaryChatStreamRecoveryAiIdentity | null
  terminalEventReceived: boolean
  shouldSuppressErrorUx: boolean
}

export interface PrimaryChatStreamRecoveryDecision {
  recoveryTarget: ExternalExecutionTarget | null
  shouldMarkCompletedAfterBenignClose: boolean
  shouldRenderErrorUx: boolean
  logLevel: 'info' | 'warn' | null
}

function normalizeText(value: unknown): string {
  return typeof value === 'string' ? value.trim() : ''
}

export function resolvePrimaryChatStreamRecoveryDecision({
  sessionKey,
  sessionId,
  streamExecutionId,
  streamEventsUrl,
  currentAI,
  terminalEventReceived,
  shouldSuppressErrorUx,
}: PrimaryChatStreamRecoveryDecisionParams): PrimaryChatStreamRecoveryDecision {
  const executionId = normalizeText(streamExecutionId)
  const aiInstanceId = normalizeText(currentAI?.ai_instance_id)
  const shouldAttemptExecutionRecovery =
    Boolean(executionId) &&
    Boolean(aiInstanceId) &&
    !terminalEventReceived

  if (shouldAttemptExecutionRecovery) {
    return {
      recoveryTarget: {
        source: 'chat',
        sessionKey,
        sessionId,
        aiInstanceId,
        aiName: normalizeText(currentAI?.name) || undefined,
        profileImageUrl: normalizeText(currentAI?.profile_image_url) || null,
        executionId,
        executionStatus: 'streaming',
        eventsUrl: streamEventsUrl,
      },
      shouldMarkCompletedAfterBenignClose: false,
      shouldRenderErrorUx: false,
      logLevel: shouldSuppressErrorUx ? 'info' : 'warn',
    }
  }

  return {
    recoveryTarget: null,
    shouldMarkCompletedAfterBenignClose: shouldSuppressErrorUx,
    shouldRenderErrorUx: !shouldSuppressErrorUx,
    logLevel: shouldSuppressErrorUx ? 'info' : null,
  }
}
