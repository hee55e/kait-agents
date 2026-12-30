import {
  moveInputInjectionBoundarySessionState,
  type InputInjectionBoundaryRuntimeState,
} from './inputInjectionBoundary'

interface MutableRef<T> {
  current: T
}

interface StreamBlockBufferMover {
  move: (fromKey: string, toKey: string) => void
}

export interface StreamSessionMigrationState {
  activeSessionKeyRef: MutableRef<string>
  streamingPhaseBySession: Record<string, unknown>
  streamBlockBuffer?: StreamBlockBufferMover | null
  abortControllers: Map<string, AbortController>

  primaryChatStreamOwners: Map<string, Set<symbol>>
  pendingInputInjectionDrainOwners: Map<string, symbol>
  historyAbortControllers: Map<string, AbortController>
  olderHistoryAbortControllers: Map<string, AbortController>
  executionIds: Map<string, string>
  externalExecutionSourceBySession: Record<string, unknown>
  externalExecutionTranscriptOwnerBySession: Record<string, unknown>
  streamStateBySession: Record<string, unknown>
  streamingContentBySession: Record<string, string>
  nodeTerminalBySession: Record<string, boolean>
  inputInjectionBoundaryState: InputInjectionBoundaryRuntimeState
  lastPendingRuntimeHydrationSignatureBySession: Record<string, string>
  runtimePendingHydrationInFlight: Set<string>
  hitlRequestBySession: Record<string, unknown>
  hitlVisibleBySession: Record<string, boolean>
  settledHitlResumeTokensBySession: Record<string, Set<string>>
  streamEventFingerprintsBySession: Record<string, unknown>
  tokenGridBySession: Record<string, unknown>
  tokenSessionBySession: Record<string, unknown>
  pendingCancelSessions: Set<string>
  pendingReplayStartTimers: Map<string, ReturnType<typeof setTimeout>>
  historyLoadingSessions: Set<string>
  sessionHistoryCache: Map<string, unknown>
  olderHistoryPageStateBySession: Map<string, unknown>
  voiceTurnSessionById: Map<string, string>
}

export interface StreamSessionMigrationParams {
  fromKey: string
  toKey: string
  state: StreamSessionMigrationState
}

function hasOwn(record: Record<string, unknown>, key: string): boolean {
  return Object.prototype.hasOwnProperty.call(record, key)
}

function moveOwnedRecordValue<T>(record: Record<string, T>, fromKey: string, toKey: string): boolean {
  if (!hasOwn(record as Record<string, unknown>, fromKey)) return false
  record[toKey] = record[fromKey]
  delete record[fromKey]
  return true
}

function moveTruthyRecordValue<T>(record: Record<string, T>, fromKey: string, toKey: string): boolean {
  if (!record[fromKey]) return false
  record[toKey] = record[fromKey]
  delete record[fromKey]
  return true
}

function moveMapValue<T>(
  map: Map<string, T>,
  fromKey: string,
  toKey: string,
  options: { preserveExistingTarget?: boolean; requireTruthy?: boolean } = {}
): boolean {
  if (!map.has(fromKey)) return false
  const value = map.get(fromKey)
  if ((!options.requireTruthy || Boolean(value)) && (!options.preserveExistingTarget || !map.has(toKey))) {
    map.set(toKey, value as T)
  }
  map.delete(fromKey)
  return true
}

function moveOwnerTokenSet(
  map: Map<string, Set<symbol>>,
  fromKey: string,
  toKey: string
): boolean {
  const fromOwners = map.get(fromKey)
  if (!fromOwners) return false
  const toOwners = map.get(toKey)
  if (toOwners && toOwners !== fromOwners) {
    fromOwners.forEach((owner) => toOwners.add(owner))
  } else if (!toOwners) {
    map.set(toKey, fromOwners)
  }
  map.delete(fromKey)
  return true
}

function moveSetMembership(set: Set<string>, fromKey: string, toKey: string): boolean {
  if (!set.has(fromKey)) return false
  set.delete(fromKey)
  set.add(toKey)
  return true
}

function remapVoiceTurnSessions(voiceTurnSessionById: Map<string, string>, fromKey: string, toKey: string): boolean {
  let changed = false
  for (const [turnId, boundSessionKey] of voiceTurnSessionById.entries()) {
    if (boundSessionKey !== fromKey) continue
    voiceTurnSessionById.set(turnId, toKey)
    changed = true
  }
  return changed
}

export function migrateStreamSessionState({
  fromKey,
  toKey,
  state,
}: StreamSessionMigrationParams): boolean {
  if (!fromKey || !toKey || fromKey === toKey) return false
  let migrated = false

  if (state.activeSessionKeyRef.current === fromKey) {
    state.activeSessionKeyRef.current = toKey
    migrated = true
  }

  migrated = moveOwnedRecordValue(state.streamingPhaseBySession, fromKey, toKey) || migrated
  state.streamBlockBuffer?.move(fromKey, toKey)

  migrated = moveMapValue(state.abortControllers, fromKey, toKey) || migrated

  migrated = moveOwnerTokenSet(state.primaryChatStreamOwners, fromKey, toKey) || migrated
  migrated = moveMapValue(state.pendingInputInjectionDrainOwners, fromKey, toKey) || migrated
  migrated = moveMapValue(state.historyAbortControllers, fromKey, toKey) || migrated
  migrated = moveMapValue(state.olderHistoryAbortControllers, fromKey, toKey) || migrated
  migrated = moveMapValue(state.executionIds, fromKey, toKey) || migrated

  migrated = moveTruthyRecordValue(state.externalExecutionSourceBySession, fromKey, toKey) || migrated
  migrated = moveTruthyRecordValue(state.externalExecutionTranscriptOwnerBySession, fromKey, toKey) || migrated
  migrated = moveTruthyRecordValue(state.streamStateBySession, fromKey, toKey) || migrated
  migrated = moveOwnedRecordValue(state.streamingContentBySession, fromKey, toKey) || migrated
  migrated = moveOwnedRecordValue(state.nodeTerminalBySession, fromKey, toKey) || migrated

  moveInputInjectionBoundarySessionState(state.inputInjectionBoundaryState, fromKey, toKey)

  migrated = moveTruthyRecordValue(state.lastPendingRuntimeHydrationSignatureBySession, fromKey, toKey) || migrated
  if (state.runtimePendingHydrationInFlight.has(fromKey)) {
    state.runtimePendingHydrationInFlight.delete(fromKey)
    migrated = true
  }

  migrated = moveOwnedRecordValue(state.hitlRequestBySession, fromKey, toKey) || migrated
  migrated = moveOwnedRecordValue(state.hitlVisibleBySession, fromKey, toKey) || migrated
  migrated = moveOwnedRecordValue(state.settledHitlResumeTokensBySession, fromKey, toKey) || migrated
  migrated = moveTruthyRecordValue(state.streamEventFingerprintsBySession, fromKey, toKey) || migrated
  migrated = moveTruthyRecordValue(state.tokenGridBySession, fromKey, toKey) || migrated
  migrated = moveTruthyRecordValue(state.tokenSessionBySession, fromKey, toKey) || migrated

  migrated = moveSetMembership(state.pendingCancelSessions, fromKey, toKey) || migrated
  migrated = moveMapValue(state.pendingReplayStartTimers, fromKey, toKey) || migrated
  migrated = moveSetMembership(state.historyLoadingSessions, fromKey, toKey) || migrated
  migrated = moveMapValue(state.sessionHistoryCache, fromKey, toKey, {
    preserveExistingTarget: true,
    requireTruthy: true,
  }) || migrated
  migrated = moveMapValue(state.olderHistoryPageStateBySession, fromKey, toKey, {
    preserveExistingTarget: true,
    requireTruthy: true,
  }) || migrated
  migrated = remapVoiceTurnSessions(state.voiceTurnSessionById, fromKey, toKey) || migrated

  return migrated
}
