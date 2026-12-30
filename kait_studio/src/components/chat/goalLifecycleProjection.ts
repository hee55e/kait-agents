export type GoalLifecycleAction = 'pause' | 'resume' | 'clear'

export interface GoalLifecycleIntent {
  action: GoalLifecycleAction
  goalId?: string
  goalStatus?: string
  objective?: string
}

export interface GoalLifecycleProjectionOverride {
  goalAction?: GoalLifecycleAction | string
  goalId?: string
  goalStatus?: string
  objective?: string
  removed?: boolean
}

export interface ResolveGoalLifecycleProjectionOverrideInput {
  syncOverride?: GoalLifecycleProjectionOverride | null
  localOverride?: GoalLifecycleProjectionOverride | null
}

export interface GoalContinuationSyncProjectionInput {
  status?: string | null
  active?: boolean | null
  goalId?: string | null
  reason?: string | null
}

function normalizeText(value: unknown): string {
  return typeof value === 'string' ? value.trim() : ''
}

function isRemovedGoalLifecycleOverride(override?: GoalLifecycleProjectionOverride | null): boolean {
  if (!override) return false
  if (override.removed === true) return true
  const normalizedStatus = normalizeText(override.goalStatus).toLowerCase()
  const normalizedAction = normalizeText(override.goalAction).toLowerCase()
  return normalizedAction === 'clear' || ['cleared', 'completed', 'complete', 'blocked', 'budget_limited', 'failed'].includes(normalizedStatus)
}

function refersToDifferentGoals(
  left?: GoalLifecycleProjectionOverride | null,
  right?: GoalLifecycleProjectionOverride | null,
): boolean {
  const leftGoalId = normalizeText(left?.goalId)
  const rightGoalId = normalizeText(right?.goalId)
  return Boolean(leftGoalId && rightGoalId && leftGoalId !== rightGoalId)
}

export function resolveGoalLifecycleProjectionOverride({
  syncOverride,
  localOverride,
}: ResolveGoalLifecycleProjectionOverrideInput): GoalLifecycleProjectionOverride | null {
  if (!syncOverride) return localOverride || null
  if (!localOverride) return syncOverride

  const syncRemoved = isRemovedGoalLifecycleOverride(syncOverride)
  const localRemoved = isRemovedGoalLifecycleOverride(localOverride)

  // A new backend goal identity supersedes any local override from the previous
  // goal. For the same goal, backend/session-sync finality is authoritative, but
  // a non-terminal heartbeat must not hide a just-confirmed local action.
  if (refersToDifferentGoals(syncOverride, localOverride)) return syncOverride
  if (syncRemoved && !localRemoved) return syncOverride
  return localOverride
}

function statusFromGoalContinuationReason(reason: string): string | null {
  if (!reason) return null
  if (reason.startsWith('goal_status_')) {
    const goalStatus = reason.slice('goal_status_'.length).trim()
    return goalStatus || null
  }
  // Both no-goal reasons mean there is no Goal to project. The backend keeps
  // them distinct so the runtime can record an unbacked follow-up promise, but
  // that distinction is an internal audit signal, not a goal status: mapping it
  // to 'cleared' keeps the raw reason token out of the status strip.
  if (reason === 'no_active_goal' || reason === 'no_active_goal_open_commitment') return 'cleared'
  if (reason === 'goal_budget_exhausted') return 'budget_limited'
  return null
}

export function buildGoalLifecycleProjectionOverrideFromSyncState(
  syncState: GoalContinuationSyncProjectionInput | null | undefined
): GoalLifecycleProjectionOverride | null {
  if (!syncState) return null

  const lifecycleStatus = normalizeText(syncState.status).toLowerCase()
  const reason = normalizeText(syncState.reason).toLowerCase()
  const active = syncState.active === true || lifecycleStatus === 'scheduled' || lifecycleStatus === 'running'
  const goalStatus = statusFromGoalContinuationReason(reason)
    || (active ? 'active' : lifecycleStatus || 'inactive')
  const goalId = normalizeText(syncState.goalId)
  const removed = ['cleared', 'completed', 'complete', 'blocked', 'budget_limited', 'failed'].includes(goalStatus)

  return {
    ...(removed ? { goalAction: 'clear' as const } : {}),
    ...(goalId ? { goalId } : {}),
    goalStatus,
    removed,
  }
}
