import type {
  SessionPlanningProjection,
  SessionPlanningProjectionResponse,
} from '../../../../api/conversationCorpus.contract'
import { isHydratableSessionHistoryKey } from './sessionKeyIdentity'

export const SESSION_PLANNING_PROJECTION_REFRESH_DEBOUNCE_MS = 250

type PlanningProjectionRefreshTimer = ReturnType<typeof setTimeout>

type ScheduleTimer = (
  callback: () => void,
  delayMs: number,
) => PlanningProjectionRefreshTimer

type CancelTimer = (timer: PlanningProjectionRefreshTimer) => void

interface ScheduleSessionPlanningProjectionRefreshBaseParams {
  sessionKey?: string | null
  timers: Record<string, PlanningProjectionRefreshTimer>
  resolveSessionKey: (sessionKey?: string | null) => string
  getSessionPlanningProjection: (sessionId: string) => Promise<SessionPlanningProjectionResponse>
  setSessionPlanningProjection: (
    sessionId: string,
    projection: SessionPlanningProjection,
  ) => void
  debounceMs?: number
  schedule?: ScheduleTimer
  cancel?: CancelTimer
  onError?: (error: unknown) => void
}

export interface ScheduleSessionPlanningProjectionRefreshParams
  extends ScheduleSessionPlanningProjectionRefreshBaseParams {
  toolName: string
}

export type ScheduleSessionPlanningProjectionRefreshOnLifecycleParams =
  ScheduleSessionPlanningProjectionRefreshBaseParams

export function isPlanningProjectionFactTool(toolName: string): boolean {
  const normalizedToolName = toolName.trim().toLowerCase()
  return ['plan', 'planning', 'goal'].includes(normalizedToolName)
}

/**
 * Schedule a planning-projection refresh from terminal planning tool facts.
 *
 * The rendered transcript is not the planning state SSOT. A terminal `plan` or
 * `goal` tool result only signals that the backend session planning projection
 * should be re-read and mirrored into the chat store. This helper owns the timer
 * policy so `useChatCore` only wires dependencies.
 */
function scheduleSessionPlanningProjectionRefresh(
  params: ScheduleSessionPlanningProjectionRefreshBaseParams,
): boolean {
  const key = params.resolveSessionKey(params.sessionKey)
  if (!key || !isHydratableSessionHistoryKey(key)) return false

  const schedule = params.schedule ?? ((callback, delayMs) => setTimeout(callback, delayMs))
  const cancel = params.cancel ?? ((timer) => clearTimeout(timer))
  const debounceMs = params.debounceMs ?? SESSION_PLANNING_PROJECTION_REFRESH_DEBOUNCE_MS

  const existingTimer = params.timers[key]
  if (existingTimer) cancel(existingTimer)

  params.timers[key] = schedule(() => {
    delete params.timers[key]
    void params.getSessionPlanningProjection(key)
      .then((response) => {
        params.setSessionPlanningProjection(key, response.planning_projection)
      })
      .catch((error) => {
        params.onError?.(error)
      })
  }, debounceMs)

  return true
}

export function scheduleSessionPlanningProjectionRefreshOnLifecycle(
  params: ScheduleSessionPlanningProjectionRefreshOnLifecycleParams,
): boolean {
  return scheduleSessionPlanningProjectionRefresh(params)
}

export function scheduleSessionPlanningProjectionRefreshOnToolFact(
  params: ScheduleSessionPlanningProjectionRefreshParams,
): boolean {
  if (!isPlanningProjectionFactTool(params.toolName)) return false
  return scheduleSessionPlanningProjectionRefresh(params)
}

export function clearScheduledSessionPlanningProjectionRefreshes(
  timers: Record<string, PlanningProjectionRefreshTimer>,
  cancel: CancelTimer = (timer) => clearTimeout(timer),
): void {
  Object.keys(timers).forEach((key) => {
    cancel(timers[key])
    delete timers[key]
  })
}
