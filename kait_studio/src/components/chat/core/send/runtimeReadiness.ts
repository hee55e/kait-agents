export interface PendingSendSubscriptionSnapshot {
  status?: string | null
  executionStatus?: string | null
  executionId?: string | null
}

export interface PendingSendStoreSnapshot {
  sessionId?: string | null
  activeSessionKey?: string | null
  chatSubscriptions?: Record<string, PendingSendSubscriptionSnapshot>
}

export interface PendingSendReadinessArgs {
  candidateKeys: Iterable<string>
  snapshot: PendingSendStoreSnapshot
  resolveSessionKey: (sessionKey: string) => string
  isScopedRuntime: boolean
  sessionId: string | null
  activeSessionKey: string | null
  sessionExecutionActiveCount: number
  hasAbortController: (sessionKey: string) => boolean
  hasExecutionId: (sessionKey: string) => boolean
  isSessionLoading: (snapshot: PendingSendStoreSnapshot, sessionKey: string) => boolean
}

export interface PendingSendBusyArgs extends Omit<PendingSendReadinessArgs, 'candidateKeys'> {
  sessionKey: string
}

function normalizeLowerText(value: unknown): string {
  return typeof value === 'string' ? value.trim().toLowerCase() : ''
}

function normalizeText(value: unknown): string {
  return typeof value === 'string' ? value.trim() : ''
}

function normalizeSessionKey(
  value: unknown,
  resolveSessionKey: (sessionKey: string) => string
): string {
  if (typeof value !== 'string') return ''
  const normalized = value.trim()
  if (!normalized) return ''
  return resolveSessionKey(normalized)
}

function isSubscriptionActive(subscription: PendingSendSubscriptionSnapshot | undefined): boolean {
  const status = normalizeLowerText(subscription?.status)
  const executionStatus = normalizeLowerText(subscription?.executionStatus)
  const executionId = normalizeText(subscription?.executionId)
  return (
    ((status === 'streaming' || status === 'hitl') && executionId.length > 0) ||
    executionStatus === 'queued' ||
    executionStatus === 'streaming' ||
    executionStatus === 'hitl'
  )
}

function resolveActiveRuntimeKey({
  snapshot,
  resolveSessionKey,
  isScopedRuntime,
  sessionId,
  activeSessionKey,
}: Omit<
  PendingSendBusyArgs,
  'sessionKey' | 'sessionExecutionActiveCount' | 'hasAbortController' | 'hasExecutionId' | 'isSessionLoading'
>): string {
  return normalizeSessionKey(
    sessionId ||
      (isScopedRuntime ? null : snapshot.sessionId) ||
      activeSessionKey ||
      (isScopedRuntime ? null : snapshot.activeSessionKey) ||
      '',
    resolveSessionKey
  )
}

export function isPendingSendRuntimeBusy({
  sessionKey,
  snapshot,
  resolveSessionKey,
  isScopedRuntime,
  sessionId,
  activeSessionKey,
  sessionExecutionActiveCount,
  hasAbortController,
  hasExecutionId,
  isSessionLoading,
}: PendingSendBusyArgs): boolean {
  const normalizedSessionKey = normalizeSessionKey(sessionKey, resolveSessionKey)
  if (!normalizedSessionKey) return false
  if (hasAbortController(normalizedSessionKey)) return true
  if (hasExecutionId(normalizedSessionKey)) return true
  if (isSubscriptionActive(snapshot.chatSubscriptions?.[normalizedSessionKey])) return true
  if (isSessionLoading(snapshot, normalizedSessionKey)) return true

  const activeRuntimeKey = resolveActiveRuntimeKey({
    snapshot,
    resolveSessionKey,
    isScopedRuntime,
    sessionId,
    activeSessionKey,
  })
  return normalizedSessionKey === activeRuntimeKey && sessionExecutionActiveCount > 0
}

export function shouldQueuePendingSendWithoutExecutionId({
  candidateKeys,
  snapshot,
  resolveSessionKey,
  isScopedRuntime,
  sessionId,
  activeSessionKey,
  sessionExecutionActiveCount,
  hasAbortController,
  hasExecutionId,
  isSessionLoading,
}: PendingSendReadinessArgs): boolean {
  const normalizedKeys = new Set<string>()
  const addCandidate = (value?: string | null): void => {
    if (typeof value !== 'string') return
    const normalized = value.trim()
    if (!normalized) return
    normalizedKeys.add(normalized)
    normalizedKeys.add(resolveSessionKey(normalized))
  }

  for (const key of candidateKeys) {
    addCandidate(key)
  }

  addCandidate(isScopedRuntime ? sessionId : (snapshot.sessionId || null))
  addCandidate(activeSessionKey)
  addCandidate(isScopedRuntime ? null : (snapshot.activeSessionKey || null))

  for (const key of normalizedKeys) {
    if (
      isPendingSendRuntimeBusy({
        sessionKey: key,
        snapshot,
        resolveSessionKey,
        isScopedRuntime,
        sessionId,
        activeSessionKey,
        sessionExecutionActiveCount,
        hasAbortController,
        hasExecutionId,
        isSessionLoading,
      })
    ) {
      return true
    }
  }

  return false
}
