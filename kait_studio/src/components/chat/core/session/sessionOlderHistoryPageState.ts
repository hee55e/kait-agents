export interface SessionHistoryOlderPageState {
  loading: boolean
  exhausted: boolean
  nextBeforeMessageOrder: number | null
  lastRequestedBeforeMessageOrder: number | null
}

export type SessionHistoryOlderPageStateStore = Map<string, SessionHistoryOlderPageState>

export type OlderHistoryLoadState =
  | {
      status: 'blocked'
      reason: 'loading' | 'exhausted' | 'missing_oldest_order'
      pageState: SessionHistoryOlderPageState | null
      beforeMessageOrder: null
    }
  | {
      status: 'exhausted'
      pageState: SessionHistoryOlderPageState
      beforeMessageOrder: number
    }
  | {
      status: 'ready'
      pageState: SessionHistoryOlderPageState
      beforeMessageOrder: number
    }

export interface OlderHistoryPageResultParams {
  beforeMessageOrder: number
  hasMore: boolean
  hasNewOlderMessages: boolean
  pageNextBeforeMessageOrder: number | null
  pageOldestMessageOrder: number | null
  mergedOldestMessageOrder: number | null
}

export interface OlderHistoryPageResultFromPageParams {
  beforeMessageOrder: number
  hasMore: unknown
  hasNewOlderMessages: boolean
  nextBeforeMessageOrder: unknown
  oldestMessageOrder: unknown
  mergedOldestMessageOrder: number | null
}

function normalizeOlderHistoryPageOrderHint(value: unknown): number | null {
  if (typeof value !== 'number' || !Number.isFinite(value)) return null
  return Math.trunc(value)
}

export function createOlderHistoryPageStateFromOldestMessageOrder(
  oldestMessageOrder: number,
  existingState?: SessionHistoryOlderPageState | null
): SessionHistoryOlderPageState {
  return {
    loading: false,
    exhausted: oldestMessageOrder <= 0 || existingState?.exhausted === true,
    nextBeforeMessageOrder: oldestMessageOrder,
    lastRequestedBeforeMessageOrder: existingState?.lastRequestedBeforeMessageOrder ?? null,
  }
}

export function resetOlderHistoryPageStateStore(
  store: SessionHistoryOlderPageStateStore,
  sessionKey?: string | null
): boolean {
  if (!sessionKey) {
    const hadEntries = store.size > 0
    store.clear()
    return hadEntries
  }
  return store.delete(sessionKey)
}

export function markOlderHistoryInitialWindowState(
  store: SessionHistoryOlderPageStateStore,
  sessionKey: string,
  oldestMessageOrder: number | null
): void {
  if (oldestMessageOrder === null) {
    store.delete(sessionKey)
    return
  }
  const existingState = store.get(sessionKey)
  store.set(
    sessionKey,
    createOlderHistoryPageStateFromOldestMessageOrder(oldestMessageOrder, existingState)
  )
}

export function markOlderHistoryLoadingComplete(
  store: SessionHistoryOlderPageStateStore,
  sessionKey: string
): boolean {
  const pageState = store.get(sessionKey)
  if (!pageState?.loading) return false
  store.set(sessionKey, {
    ...pageState,
    loading: false,
  })
  return true
}

export function resolveOlderHistoryLoadState(
  store: SessionHistoryOlderPageStateStore,
  sessionKey: string,
  localOldestMessageOrder: number | null
): OlderHistoryLoadState {
  if (localOldestMessageOrder === null) {
    return {
      status: 'blocked',
      reason: 'missing_oldest_order',
      pageState: null,
      beforeMessageOrder: null,
    }
  }

  const pageState = store.get(sessionKey) || createOlderHistoryPageStateFromOldestMessageOrder(localOldestMessageOrder)
  if (pageState.loading) {
    return {
      status: 'blocked',
      reason: 'loading',
      pageState,
      beforeMessageOrder: null,
    }
  }
  if (pageState.exhausted) {
    return {
      status: 'blocked',
      reason: 'exhausted',
      pageState,
      beforeMessageOrder: null,
    }
  }

  const beforeMessageOrder = pageState.nextBeforeMessageOrder ?? localOldestMessageOrder
  if (beforeMessageOrder <= 0) {
    return {
      status: 'exhausted',
      pageState: {
        ...pageState,
        loading: false,
        exhausted: true,
        nextBeforeMessageOrder: beforeMessageOrder,
      },
      beforeMessageOrder,
    }
  }

  return {
    status: 'ready',
    pageState,
    beforeMessageOrder,
  }
}

export function markOlderHistoryRequestStarted(
  store: SessionHistoryOlderPageStateStore,
  sessionKey: string,
  pageState: SessionHistoryOlderPageState,
  beforeMessageOrder: number
): void {
  store.set(sessionKey, {
    ...pageState,
    loading: true,
    lastRequestedBeforeMessageOrder: beforeMessageOrder,
  })
}

export function resolveOlderHistoryPageResultState({
  beforeMessageOrder,
  hasMore,
  hasNewOlderMessages,
  pageNextBeforeMessageOrder,
  pageOldestMessageOrder,
  mergedOldestMessageOrder,
}: OlderHistoryPageResultParams): SessionHistoryOlderPageState {
  const nextBeforeMessageOrder = pageNextBeforeMessageOrder
    ?? pageOldestMessageOrder
    ?? mergedOldestMessageOrder
    ?? beforeMessageOrder
  const exhausted =
    !hasMore ||
    !hasNewOlderMessages ||
    nextBeforeMessageOrder <= 0 ||
    nextBeforeMessageOrder >= beforeMessageOrder

  return {
    loading: false,
    exhausted,
    nextBeforeMessageOrder,
    lastRequestedBeforeMessageOrder: beforeMessageOrder,
  }
}

export function resolveOlderHistoryPageResultStateFromPage({
  beforeMessageOrder,
  hasMore,
  hasNewOlderMessages,
  nextBeforeMessageOrder,
  oldestMessageOrder,
  mergedOldestMessageOrder,
}: OlderHistoryPageResultFromPageParams): SessionHistoryOlderPageState {
  return resolveOlderHistoryPageResultState({
    beforeMessageOrder,
    hasMore: Boolean(hasMore),
    hasNewOlderMessages,
    pageNextBeforeMessageOrder: normalizeOlderHistoryPageOrderHint(nextBeforeMessageOrder),
    pageOldestMessageOrder: normalizeOlderHistoryPageOrderHint(oldestMessageOrder),
    mergedOldestMessageOrder,
  })
}

export function hasMoreOlderHistoryFromPageState(
  pageState: SessionHistoryOlderPageState | null | undefined,
  localOldestMessageOrder: number | null
): boolean {
  if (pageState) {
    return !pageState.exhausted && pageState.loading !== true
  }
  return localOldestMessageOrder !== null && localOldestMessageOrder > 0
}
