import { useCallback, useEffect, useRef, useState } from 'react'

import type { CompanionStatus } from './motionAvatarLayout'
import type { MotionAvatarRuntimeStatus } from './motionAvatarStatus'

export const MOTION_AVATAR_REVIEW_MS = 6000

interface MotionAvatarReactionInput {
  aiInstanceId: string | null
  isStreaming: boolean
  runtimeStatus: MotionAvatarRuntimeStatus
  reviewMs?: number
}

interface ProjectionState {
  aiInstanceId: string | null
  wasStreaming: boolean
  previousRuntimeStatus: MotionAvatarRuntimeStatus
}

/**
 * Project terminal execution events into a bounded review reaction.
 *
 * The review timer is intentionally not an effect cleanup: unrelated status
 * changes during the reaction must not cancel its eventual return to idle.
 * Timers are cleared only when the displayed AI changes, a newer completion
 * replaces the reaction, or the host unmounts.
 */
export function useMotionAvatarReaction({
  aiInstanceId,
  isStreaming,
  runtimeStatus,
  reviewMs = MOTION_AVATAR_REVIEW_MS,
}: MotionAvatarReactionInput): CompanionStatus | null {
  const [reaction, setReaction] = useState<{ aiInstanceId: string; status: CompanionStatus } | null>(null)
  const projectionRef = useRef<ProjectionState>({
    aiInstanceId,
    wasStreaming: isStreaming,
    previousRuntimeStatus: runtimeStatus,
  })
  const startTimerRef = useRef<number | null>(null)
  const endTimerRef = useRef<number | null>(null)

  const clearTimers = useCallback(() => {
    if (startTimerRef.current !== null) window.clearTimeout(startTimerRef.current)
    if (endTimerRef.current !== null) window.clearTimeout(endTimerRef.current)
    startTimerRef.current = null
    endTimerRef.current = null
  }, [])

  useEffect(() => () => clearTimers(), [clearTimers])

  useEffect(() => {
    const previous = projectionRef.current
    if (previous.aiInstanceId !== aiInstanceId) {
      clearTimers()
      projectionRef.current = {
        aiInstanceId,
        wasStreaming: isStreaming,
        previousRuntimeStatus: runtimeStatus,
      }
      return
    }

    const streamJustEnded = previous.wasStreaming && !isStreaming
    const executionJustCompleted = runtimeStatus === 'completed'
      && previous.previousRuntimeStatus !== 'completed'
    projectionRef.current = {
      aiInstanceId,
      wasStreaming: isStreaming,
      previousRuntimeStatus: runtimeStatus,
    }
    if (!aiInstanceId || (!streamJustEnded && !executionJustCompleted)) return

    clearTimers()
    startTimerRef.current = window.setTimeout(() => {
      startTimerRef.current = null
      setReaction({ aiInstanceId, status: 'review' })
      endTimerRef.current = window.setTimeout(() => {
        endTimerRef.current = null
        setReaction((current) => current?.aiInstanceId === aiInstanceId ? null : current)
      }, Math.max(0, reviewMs))
    }, 0)
  }, [aiInstanceId, clearTimers, isStreaming, reviewMs, runtimeStatus])

  return reaction?.aiInstanceId === aiInstanceId ? reaction.status : null
}
