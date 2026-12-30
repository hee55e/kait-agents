export const TERMINAL_TRIGGER_EXECUTION_STATUSES = new Set(['completed', 'error', 'hitl'])
export const FINAL_TRIGGER_DELIVERY_STATUSES = new Set(['persisted', 'failed'])
export const TERMINAL_SESSION_SYNC_SOURCES = new Set(['chat', 'trigger', 'delegation'])
export const RUNTIME_EXECUTION_SOURCE_HINTS = new Set(['chat', 'trigger', 'delegation'])

function normalizeText(value: unknown): string {
  return typeof value === 'string' ? value.trim() : ''
}

function pickFirstRuntimeText(payload: Record<string, unknown>, keys: string[]): string {
  for (const key of keys) {
    const value = normalizeText(payload[key])
    if (value) return value
  }
  return ''
}

function extractRuntimeAiInstanceId(payload: Record<string, unknown>): string {
  // Runtime activity chrome must identify the execution target AI. Session owner
  // fields are fallback-only because they can point at the caller/orchestrator
  // scope for delegated or autonomous executions.
  return pickFirstRuntimeText(payload, [
    'target_ai_instance_id',
    'targetAiInstanceId',
    'target_ai_id',
    'targetAiId',
    'ai_instance_id',
    'aiInstanceId',
    'bound_ai_instance_id',
    'boundAiInstanceId',
    'bound_ai_id',
    'boundAiId',
    'owner_ai_instance_id',
    'ownerAiInstanceId',
    'owner_profile_id',
    'ownerProfileId',
    'owner_id',
    'ownerId',
  ])
}

function extractRuntimeAiName(payload: Record<string, unknown>): string {
  return pickFirstRuntimeText(payload, [
    'ai_name',
    'aiName',
    'target_ai_name',
    'targetAiName',
    'bound_ai_name',
    'boundAiName',
    'owner_ai_name',
    'ownerAiName',
  ])
}

function extractRuntimeProfileImageUrl(payload: Record<string, unknown>): string {
  return pickFirstRuntimeText(payload, [
    'profile_image_url',
    'profileImageUrl',
    'ai_profile_image_url',
    'aiProfileImageUrl',
    'target_ai_profile_image_url',
    'targetAiProfileImageUrl',
    'bound_ai_profile_image_url',
    'boundAiProfileImageUrl',
    'owner_ai_profile_image_url',
    'ownerAiProfileImageUrl',
  ])
}

function extractRuntimeExecutionSourceHint(
  payload: Record<string, unknown>,
  activeExecutionIds: string[]
): 'chat' | 'trigger' | 'delegation' | null {
  const latestExecutionId = activeExecutionIds[activeExecutionIds.length - 1] || ''
  const sourceMap =
    payload.runtime_active_execution_sources &&
    typeof payload.runtime_active_execution_sources === 'object' &&
    !Array.isArray(payload.runtime_active_execution_sources)
      ? (payload.runtime_active_execution_sources as Record<string, unknown>)
      : null
  const sourceFromMap = latestExecutionId && sourceMap
    ? (typeof sourceMap[latestExecutionId] === 'string' ? sourceMap[latestExecutionId].trim().toLowerCase() : '')
    : ''
  if (sourceFromMap && RUNTIME_EXECUTION_SOURCE_HINTS.has(sourceFromMap)) {
    return sourceFromMap as 'chat' | 'trigger' | 'delegation'
  }

  const runtimeExecutionSource = typeof payload.runtime_execution_source === 'string'
    ? payload.runtime_execution_source.trim().toLowerCase()
    : ''
  if (runtimeExecutionSource && RUNTIME_EXECUTION_SOURCE_HINTS.has(runtimeExecutionSource)) {
    return runtimeExecutionSource as 'chat' | 'trigger' | 'delegation'
  }

  return null
}

function extractRuntimePendingInputCount(payload: Record<string, unknown>): number {
  const rawCount = payload.runtime_pending_input_count
  if (typeof rawCount !== 'number' || !Number.isFinite(rawCount)) return 0
  return Math.max(0, Math.trunc(rawCount))
}

function extractRuntimePendingInputRevision(payload: Record<string, unknown>): number {
  const rawRevision = payload.runtime_pending_input_revision
  if (typeof rawRevision !== 'number' || !Number.isFinite(rawRevision)) return 0
  return Math.max(0, Math.trunc(rawRevision))
}

function extractRuntimePendingInputInjections(
  payload: Record<string, unknown>
): Array<Record<string, unknown>> {
  const rawEntries = payload.runtime_pending_input_injections
  if (!Array.isArray(rawEntries)) return []
  return rawEntries.filter(
    (entry): entry is Record<string, unknown> => Boolean(entry) && typeof entry === 'object' && !Array.isArray(entry)
  )
}

function extractGoalContinuationStatus(payload: Record<string, unknown>): 'scheduled' | 'running' | 'completed' | 'skipped' | 'failed' | null {
  const raw = pickFirstRuntimeText(payload, ['lifecycle_status', 'status', 'goal_continuation_status']).toLowerCase()
  if (raw === 'scheduled' || raw === 'running' || raw === 'completed' || raw === 'skipped' || raw === 'failed') {
    return raw
  }
  if (raw.startsWith('goal_status_')) return 'skipped'
  if (raw === 'no_active_goal' || raw === 'goal_budget_exhausted') return 'skipped'
  return null
}

function extractOptionalNumber(value: unknown): number | null {
  if (typeof value !== 'number' || !Number.isFinite(value)) return null
  return Math.max(0, Math.trunc(value))
}

export function extractGoalContinuationSyncState(
  eventType: string | null | undefined,
  syncData: unknown
): {
  sessionId: string
  status: 'scheduled' | 'running' | 'completed' | 'skipped' | 'failed'
  active: boolean
  executionId: string
  reviewedExecutionId: string
  reviewedTurnId: string
  goalId: string
  cycleIndex: number | null
  reason: string
  eventsCount: number | null
  aiInstanceId?: string
  aiName?: string
  profileImageUrl?: string
} | null {
  const normalizedEventType = typeof eventType === 'string'
    ? eventType.trim().toLowerCase()
    : ''
  if (normalizedEventType !== 'state_update') return null
  if (!syncData || typeof syncData !== 'object' || Array.isArray(syncData)) return null

  const payload = syncData as Record<string, unknown>
  const runtimeKind = typeof payload.runtime_kind === 'string'
    ? payload.runtime_kind.trim().toLowerCase()
    : ''
  if (runtimeKind !== 'goal_continuation') return null
  const target = typeof payload.target === 'string'
    ? payload.target.trim().toLowerCase()
    : ''
  if (target && target !== 'sessions') return null
  const sessionId = typeof payload.session_id === 'string' ? payload.session_id.trim() : ''
  if (!sessionId) return null
  const status = extractGoalContinuationStatus(payload)
  if (!status) return null
  const activeRaw = payload.active
  const active = typeof activeRaw === 'boolean'
    ? activeRaw
    : status === 'scheduled' || status === 'running'
  const aiInstanceId = extractRuntimeAiInstanceId(payload)
  const aiName = extractRuntimeAiName(payload)
  const profileImageUrl = extractRuntimeProfileImageUrl(payload)

  return {
    sessionId,
    status,
    active,
    executionId: pickFirstRuntimeText(payload, ['execution_id', 'executionId']),
    reviewedExecutionId: pickFirstRuntimeText(payload, ['reviewed_execution_id', 'reviewedExecutionId']),
    reviewedTurnId: pickFirstRuntimeText(payload, ['reviewed_turn_id', 'reviewedTurnId']),
    goalId: pickFirstRuntimeText(payload, ['goal_id', 'goalId']),
    cycleIndex: extractOptionalNumber(payload.cycle_index),
    reason: pickFirstRuntimeText(payload, ['reason', 'message']),
    eventsCount: extractOptionalNumber(payload.events_count),
    ...(aiInstanceId ? { aiInstanceId } : {}),
    ...(aiName ? { aiName } : {}),
    ...(profileImageUrl ? { profileImageUrl } : {}),
  }
}

export function extractSessionRuntimeSyncState(
  eventType: string | null | undefined,
  syncData: unknown
): {
  sessionId: string
  activeCount: number
  activeExecutionIds: string[]
  executionSource: 'chat' | 'trigger' | 'delegation' | null
  pendingInputCount: number
  pendingInputInjections: Array<Record<string, unknown>>
  pendingInputRevision: number
  hitlActionability: Record<string, unknown> | null
  hitlResidue: Record<string, unknown> | null
  aiInstanceId?: string
  aiName?: string
  profileImageUrl?: string
} | null {
  const normalizedEventType = typeof eventType === 'string'
    ? eventType.trim().toLowerCase()
    : ''
  if (normalizedEventType !== 'state_update') return null
  if (!syncData || typeof syncData !== 'object' || Array.isArray(syncData)) return null

  const payload = syncData as Record<string, unknown>
  const runtimeKind = typeof payload.runtime_kind === 'string'
    ? payload.runtime_kind.trim().toLowerCase()
    : ''
  if (runtimeKind !== 'execution_runtime') return null

  const target = typeof payload.target === 'string'
    ? payload.target.trim().toLowerCase()
    : ''
  if (target && target !== 'sessions') return null

  const sessionId = typeof payload.session_id === 'string' ? payload.session_id.trim() : ''
  if (!sessionId) return null

  const rawCount = payload.runtime_active_count
  const activeCount = typeof rawCount === 'number' && Number.isFinite(rawCount)
    ? Math.max(0, Math.trunc(rawCount))
    : 0
  const activeExecutionIds = Array.isArray(payload.runtime_active_execution_ids)
    ? payload.runtime_active_execution_ids
      .map((value) => (typeof value === 'string' ? value.trim() : ''))
      .filter((value) => value.length > 0)
    : []
  const hitlActionability =
    payload.runtime_actionability &&
    typeof payload.runtime_actionability === 'object' &&
    !Array.isArray(payload.runtime_actionability)
      ? (payload.runtime_actionability as Record<string, unknown>)
      : null

  const hitlResidue =
    payload.runtime_residue &&
    typeof payload.runtime_residue === 'object' &&
    !Array.isArray(payload.runtime_residue)
      ? (payload.runtime_residue as Record<string, unknown>)
      : (
          payload.runtime_pending_hitl_request &&
          typeof payload.runtime_pending_hitl_request === 'object' &&
          !Array.isArray(payload.runtime_pending_hitl_request)
            ? ({
                kind: 'hitl_interrupted_residue',
                ...(payload.runtime_pending_hitl_request as Record<string, unknown>),
                source: 'legacy_runtime_pending_hitl_request',
                recoverable: Boolean(
                  (payload.runtime_pending_hitl_request as Record<string, unknown>).checkpoint_id
                ),
              } as Record<string, unknown>)
            : null
        )

  const aiInstanceId = extractRuntimeAiInstanceId(payload)
  const aiName = extractRuntimeAiName(payload)
  const profileImageUrl = extractRuntimeProfileImageUrl(payload)

  return {
    sessionId,
    activeCount,
    activeExecutionIds,
    executionSource: extractRuntimeExecutionSourceHint(payload, activeExecutionIds),
    pendingInputCount: extractRuntimePendingInputCount(payload),
    pendingInputInjections: extractRuntimePendingInputInjections(payload),
    pendingInputRevision: extractRuntimePendingInputRevision(payload),
    hitlActionability,
    hitlResidue,
    ...(aiInstanceId ? { aiInstanceId } : {}),
    ...(aiName ? { aiName } : {}),
    ...(profileImageUrl ? { profileImageUrl } : {}),
  }
}

export function extractTerminalSyncSessionId(
  syncData: unknown,
  currentAiInstanceId?: string | null
): string | null {
  if (!syncData || typeof syncData !== 'object' || Array.isArray(syncData)) return null
  const payload = syncData as Record<string, unknown>
  const source = typeof payload.source === 'string' ? payload.source.trim().toLowerCase() : ''
  if (!TERMINAL_SESSION_SYNC_SOURCES.has(source)) return null

  const sessionId = typeof payload.session_id === 'string' ? payload.session_id.trim() : ''
  if (!sessionId) return null

  if (currentAiInstanceId) {
    const payloadAiId = typeof payload.ai_instance_id === 'string'
      ? payload.ai_instance_id.trim()
      : ''
    if (payloadAiId && payloadAiId !== currentAiInstanceId) return null
  }

  const deliveryStatus = typeof payload.delivery_status === 'string'
    ? payload.delivery_status.trim().toLowerCase()
    : ''
  if (deliveryStatus) {
    return FINAL_TRIGGER_DELIVERY_STATUSES.has(deliveryStatus) ? sessionId : null
  }

  const executionStatusRaw = payload.execution_status ?? payload.trigger_status
  const executionStatus = typeof executionStatusRaw === 'string'
    ? executionStatusRaw.trim().toLowerCase()
    : ''
  if (!TERMINAL_TRIGGER_EXECUTION_STATUSES.has(executionStatus)) return null
  return sessionId
}

export function shouldRefreshSessionsListFromSync(
  eventType: string | null | undefined,
  syncData: unknown
): boolean {
  const normalizedEventType = typeof eventType === 'string'
    ? eventType.trim().toLowerCase()
    : ''
  if (!normalizedEventType) return false

  // Runtime heartbeat updates should only drive active count and must not refetch session list.
  if (extractSessionRuntimeSyncState(normalizedEventType, syncData)) return false
  if (extractGoalContinuationSyncState(normalizedEventType, syncData)) return false

  if (
    normalizedEventType === 'session_created' ||
    normalizedEventType === 'session_deleted' ||
    normalizedEventType === 'session_initialized'
  ) {
    return true
  }

  if (normalizedEventType !== 'session_updated') return true
  if (!syncData || typeof syncData !== 'object' || Array.isArray(syncData)) return true

  const payload = syncData as Record<string, unknown>
  const source = typeof payload.source === 'string'
    ? payload.source.trim().toLowerCase()
    : ''
  if (!TERMINAL_SESSION_SYNC_SOURCES.has(source)) return true

  const deliveryStatus = typeof payload.delivery_status === 'string'
    ? payload.delivery_status.trim().toLowerCase()
    : ''
  if (deliveryStatus) {
    return FINAL_TRIGGER_DELIVERY_STATUSES.has(deliveryStatus)
  }

  const executionStatusRaw = payload.execution_status ?? payload.trigger_status
  const executionStatus = typeof executionStatusRaw === 'string'
    ? executionStatusRaw.trim().toLowerCase()
    : ''
  if (!executionStatus) return true

  return TERMINAL_TRIGGER_EXECUTION_STATUSES.has(executionStatus)
}
