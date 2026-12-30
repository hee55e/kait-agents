import type { ExecutionStatusResponse } from '../../utils/streamChat'

export type SubscriptionExecutionStatus = 'idle' | 'streaming' | 'hitl' | 'completed' | 'error'

function normalizeExecutionStatusText(value: unknown): string {
  return typeof value === 'string' ? value.trim().toLowerCase() : ''
}

function isExecutionStatusActive(status: string): boolean {
  return status === 'pending' || status === 'queued' || status === 'running' || status === 'streaming'
}

function hasExecutionActionability(snapshot: ExecutionStatusResponse | null | undefined): boolean {
  const actionability = snapshot?.runtime_actionability
  return Boolean(actionability && typeof actionability === 'object' && !Array.isArray(actionability))
}

export function deriveSubscriptionStatusFromExecutionSnapshot(
  snapshot: ExecutionStatusResponse | null | undefined,
): SubscriptionExecutionStatus {
  const status = normalizeExecutionStatusText(snapshot?.status)
  if (!status) return 'idle'
  if (status === 'completed') return 'completed'
  if (status === 'failed' || status === 'timeout' || status === 'error') return 'error'
  // A live approval/question capability is more authoritative than a lagging
  // active execution status. Runtime snapshots can briefly report `running`
  // while already exposing actionability; projecting that combination as
  // streaming makes the recovery poll fight the HITL admission on every tick.
  if (hasExecutionActionability(snapshot)) return 'hitl'
  if (status === 'interrupted') return 'error'
  if (isExecutionStatusActive(status)) return 'streaming'
  return 'idle'
}

/**
 * True when the execution can no longer honour an approval.
 *
 * Terminality has to be an *active* clearing signal, not merely the absence of a
 * setting signal. A poll that only ever writes state on non-terminal snapshots
 * leaves the subscription pinned on its last value — and a subscription pinned
 * at `hitl` keeps the recovery poll alive forever while the rail shows a review
 * banner whose approval nobody is waiting for.
 */
export function isTerminalExecutionSubscriptionStatus(
  status: SubscriptionExecutionStatus,
): boolean {
  return status === 'completed' || status === 'error' || status === 'idle'
}
