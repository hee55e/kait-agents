import type { StreamingPhase } from '../types'

export function areStreamingPhasesEqual(
  previous: StreamingPhase | null | undefined,
  next: StreamingPhase | null | undefined,
): boolean {
  if (previous === next) return true
  if (!previous || !next) return false
  return (
    previous.phase === next.phase &&
    previous.toolName === next.toolName &&
    previous.processorName === next.processorName &&
    previous.step === next.step &&
    previous.startTime === next.startTime &&
    previous.compactionKey === next.compactionKey &&
    previous.summaryProgress?.seq === next.summaryProgress?.seq &&
    previous.summaryProgress?.stage === next.summaryProgress?.stage &&
    previous.summaryProgress?.characters === next.summaryProgress?.characters
  )
}
