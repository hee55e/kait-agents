export type DeletePendingState = Record<string, boolean>

export function beginDeletePendingState(params: {
  messageId: string
  pending: DeletePendingState
  competingPending: DeletePendingState
}): DeletePendingState | null {
  const { messageId, pending, competingPending } = params
  if (!messageId) return null
  if (pending[messageId] || competingPending[messageId]) return null
  return {
    ...pending,
    [messageId]: true,
  }
}

export function completeDeletePendingState(
  pending: DeletePendingState,
  messageId: string,
): DeletePendingState {
  const nextPending = { ...pending }
  delete nextPending[messageId]
  return nextPending
}
