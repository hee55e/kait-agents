export type MotionAvatarRuntimeStatus = 'idle' | 'streaming' | 'hitl' | 'completed' | 'error'

export interface MotionAvatarSubscriptionLike {
  aiInstanceId?: unknown
  status?: unknown
  executionStatus?: unknown
  lastUpdatedAt?: unknown
}

function normalizeText(value: unknown): string {
  return typeof value === 'string' ? value.trim().toLowerCase() : ''
}

function normalizeRuntimeStatus(subscription: MotionAvatarSubscriptionLike): MotionAvatarRuntimeStatus {
  const status = normalizeText(subscription.executionStatus) || normalizeText(subscription.status)
  if (status === 'hitl' || status === 'interrupted') return 'hitl'
  if (status === 'streaming' || status === 'running' || status === 'queued' || status === 'pending') return 'streaming'
  if (status === 'completed') return 'completed'
  if (status === 'error' || status === 'failed' || status === 'timeout') return 'error'
  return 'idle'
}

function timestamp(value: unknown): number {
  return typeof value === 'number' && Number.isFinite(value) ? value : 0
}

/** Pick the freshest persisted subscription projection for the displayed AI. */
export function resolveMotionAvatarRuntimeStatus(
  aiInstanceId: string | null | undefined,
  subscriptions: Record<string, MotionAvatarSubscriptionLike> | null | undefined,
  order: string[] | null | undefined,
): MotionAvatarRuntimeStatus {
  if (!aiInstanceId || !subscriptions) return 'idle'
  const orderRank = new Map((order || []).map((key, index) => [key, index]))
  let selected: { value: MotionAvatarSubscriptionLike; time: number; rank: number } | null = null

  for (const [key, value] of Object.entries(subscriptions)) {
    if (normalizeText(value?.aiInstanceId) !== normalizeText(aiInstanceId)) continue
    const candidate = {
      value,
      time: timestamp(value.lastUpdatedAt),
      rank: orderRank.get(key) ?? -1,
    }
    if (!selected || candidate.time > selected.time || (
      candidate.time === selected.time && candidate.rank > selected.rank
    )) {
      selected = candidate
    }
  }

  return selected ? normalizeRuntimeStatus(selected.value) : 'idle'
}
