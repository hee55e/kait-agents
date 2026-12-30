export const SPLIT_TURN_OWNERSHIP_ANTI_PATTERN = 'Split Turn Ownership'

export const SPLIT_TURN_OWNERSHIP_DERIVED_SYMPTOMS = [
  'Late Event Re-Ownering',
  'Execution Progress Closing Message Owner',
  'Same-turn Result Multi-Ownership',
] as const

export interface TurnOwnershipResolutionSnapshot {
  latestUserIndex?: number | null
  latestStreamingAssistantIndex?: number | null
  hasCompletedAssistantForCurrentTurn?: boolean | null
  ownerState?: string | null
  targetMessageIndex?: number | null
}

export interface TurnOwnershipDebugPayload {
  sessionKey?: string | null
  resolvedSessionKey?: string | null
  eventType?: string | null
  resolution?: TurnOwnershipResolutionSnapshot | null
  action: string
  stage?: string | null
}

export interface TurnOwnershipDebugOptions {
  enabled: boolean
  logger?: Pick<Console, 'debug'>
}

export function logTurnOwnershipDebugEvent(
  payload: TurnOwnershipDebugPayload,
  options: TurnOwnershipDebugOptions
): void {
  if (!options.enabled) return
  const resolution = payload.resolution
  const logger = options.logger ?? console
  logger.debug('[ChatCore][TurnOwnership]', {
    antiPattern: SPLIT_TURN_OWNERSHIP_ANTI_PATTERN,
    derivedSymptoms: [...SPLIT_TURN_OWNERSHIP_DERIVED_SYMPTOMS],
    sessionKey: payload.sessionKey || null,
    resolvedSessionKey: payload.resolvedSessionKey || null,
    eventType: payload.eventType || null,
    latestUserIndex: resolution?.latestUserIndex ?? null,
    latestStreamingAssistantIndex: resolution?.latestStreamingAssistantIndex ?? null,
    hasCompletedAssistantForCurrentTurn: Boolean(resolution?.hasCompletedAssistantForCurrentTurn),
    action: payload.action,
    ownerState: resolution?.ownerState ?? 'none',
    targetMessageIndex: resolution?.targetMessageIndex ?? null,
    stage: payload.stage || null,
  })
}
