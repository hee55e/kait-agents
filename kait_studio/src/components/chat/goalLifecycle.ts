import apiClient from '../../api/client'
import useStore from '../../stores/useStore'
import type { SessionGoalLifecycleResponse } from '../../api/conversationCorpus.contract'
import type { GoalLifecycleIntent, GoalLifecycleProjectionOverride } from './goalLifecycleProjection'

export type GoalLifecycleNotice = {
  type: 'success' | 'error'
  message: string
}

function readText(value: unknown): string | undefined {
  if (typeof value === 'string') {
    const trimmed = value.trim()
    return trimmed || undefined
  }
  if (typeof value === 'number' || typeof value === 'boolean') return String(value)
  return undefined
}

function responseGoalSnapshot(response: SessionGoalLifecycleResponse): Record<string, unknown> | null {
  if (response.goal && typeof response.goal === 'object') return response.goal
  const resultGoal = response.result?.goal
  return resultGoal && typeof resultGoal === 'object' && !Array.isArray(resultGoal)
    ? resultGoal as Record<string, unknown>
    : null
}

export function buildGoalLifecycleProjectionOverride(
  response: SessionGoalLifecycleResponse,
  fallbackIntent?: GoalLifecycleIntent
): GoalLifecycleProjectionOverride | null {
  if (!response.success) return null
  const goal = responseGoalSnapshot(response)
  const removed = response.removed === true || response.goal_action === 'clear'
  return {
    goalAction: response.goal_action || fallbackIntent?.action,
    goalId: readText(response.goal_id) || readText(goal?.goal_id) || fallbackIntent?.goalId,
    goalStatus: removed
      ? 'cleared'
      : readText(response.goal_status) || readText(goal?.status) || fallbackIntent?.goalStatus,
    objective: removed
      ? undefined
      : readText(goal?.objective) || fallbackIntent?.objective,
    removed,
  }
}

export function shouldAutoDismissGoalLifecycleNotice(notice: GoalLifecycleNotice | null): boolean {
  return notice?.type === 'success'
}

interface RunGoalLifecycleMutationOptions {
  sessionId?: string | null
  intent: GoalLifecycleIntent
  setNotice?: (notice: GoalLifecycleNotice | null) => void
}

function actionVerb(action: GoalLifecycleIntent['action']): string {
  if (action === 'pause') return 'paused'
  if (action === 'resume') return 'resumed'
  return 'cleared'
}

export async function runSessionGoalLifecycleMutation({
  sessionId,
  intent,
  setNotice,
}: RunGoalLifecycleMutationOptions): Promise<SessionGoalLifecycleResponse | null> {
  const normalizedSessionId = typeof sessionId === 'string' ? sessionId.trim() : ''
  if (!normalizedSessionId) {
    setNotice?.({ type: 'error', message: 'Open a persisted chat session before changing the active goal.' })
    return null
  }

  setNotice?.(null)
  try {
    const response = await apiClient.updateSessionGoalLifecycle(normalizedSessionId, {
      action: intent.action,
      goal_id: intent.goalId,
    })
    if (response.planning_projection) {
      useStore.getState().setSessionPlanningProjection?.(normalizedSessionId, response.planning_projection)
    }
    if (!response.success) {
      setNotice?.({ type: 'error', message: response.message || 'Failed to update the active goal.' })
      return response
    }
    setNotice?.({
      type: 'success',
      message: response.message || `Active goal ${actionVerb(intent.action)}.`,
    })
    return response
  } catch (error) {
    const message = error instanceof Error ? error.message : 'Failed to update the active goal.'
    setNotice?.({ type: 'error', message })
    return null
  }
}
