import type {
  TokenGridState,
  normalizeTokenGridFromEvent as normalizeTokenGridFromEventType,
  normalizeTokenGridFromUsageEvent as normalizeTokenGridFromUsageEventType,
} from '../../utils/tokenGrid'
import type {
  TokenSessionState,
  normalizeTokenSessionFromLedgerHistory as normalizeTokenSessionFromLedgerHistoryType,
} from '../../utils/tokenSession'
import type { ChatMessage, HistoryMessage, Session } from '../types'
import type { SessionHistoryLoadDiagnostics } from '../../performance/sessionOpenTrace'

interface RunSessionSelectionFlowParams {
  session: Session
  enableAutoCloseSidebar: boolean
  setSessionsOpen: (open: boolean) => void
  historyLoadingBySession: Set<string>
  bumpSelectionVersion: () => void
  abortSessionHistoryRequests: (exceptSessionKey?: string | null) => void
  shouldPreserveSessionLiveProjection: (sessionKey?: string | null) => boolean
  hasSessionBucketState: (sessionKey: string) => boolean
  setChatLoading: (loading: boolean, sessionKey?: string | null) => void
  pruneEmptyAssistantTail: (sessionKey?: string | null) => void
  getActiveSessionKey: () => string
  resetSessionRuntimeState: (sessionKey?: string | null) => void
  cancelVoiceSessionSwitch: () => void
  clearVoiceTurnBindings: (sessionKey?: string | null) => void
  activateSession: (params: {
    sessionKey: string
    sessionId: string | null
    source: 'user_select'
  }) => void
  getStoreMessagesBySessionKey: (sessionKey: string) => ChatMessage[]
  extractLatestTokenGridFromMessages: (messages: ChatMessage[]) => TokenGridState | null
  tokenSessionBySession: Record<string, TokenSessionState | null>
  setTokenGridForSession: (sessionKey: string, next: TokenGridState | null) => void
  setTokenSessionForSession: (
    sessionKey: string,
    next: TokenSessionState | null
  ) => void
  loadSessionHistoryMessages: (
    sessionId: string,
    options?: {
      onDiagnostics?: (diagnostics: SessionHistoryLoadDiagnostics) => void
    }
  ) => Promise<ChatMessage[] | null>
  fetchSessionHistory: (sessionId: string) => Promise<HistoryMessage[]>
  buildChatMessagesFromHistory: (history: HistoryMessage[]) => ChatMessage[]
  writeSessionHistoryCache: (sessionKey: string, messages: ChatMessage[]) => void
  preloadSegmentTypes: (types: string[]) => void
  applySessionMessages: (messages: ChatMessage[], sessionKey: string) => Promise<void> | void
  fetchSessionTokenLedger: (sessionId: string) => Promise<any>
  normalizeTokenGridFromEvent: typeof normalizeTokenGridFromEventType
  normalizeTokenGridFromUsageEvent: typeof normalizeTokenGridFromUsageEventType
  normalizeTokenSessionFromLedgerHistory: typeof normalizeTokenSessionFromLedgerHistoryType
  isCancelledRequestError: (error: unknown) => boolean
  onSelectionCommitted?: (sessionKey: string) => void
  onHistoryResolved?: (sessionKey: string, diagnostics: SessionHistoryLoadDiagnostics) => void
  onPreloadComplete?: (sessionKey: string, durationMs: number) => void
  onMessagesApplied?: (sessionKey: string, params: { durationMs: number; messageCount: number }) => void
  onTokenRecoveryComplete?: (sessionKey: string, durationMs: number) => void
  shouldDeferPreloadUntilAfterApply?: (sessionKey: string) => boolean
  shouldSkipApplySessionMessages?: (sessionKey: string, messages: ChatMessage[]) => boolean
  shouldApplyRecoveredTokens?: (sessionKey: string) => boolean
  onComplete?: (sessionKey: string) => void
  onCancelled?: (sessionKey: string) => void
  onError?: (sessionKey: string, error: unknown) => void
}

function preloadMessageBlockTypes(
  processedMessages: ChatMessage[],
  preloadSegmentTypes: (types: string[]) => void
): void {
  const blockTypes = new Set<string>()
  processedMessages.forEach((msg) => {
    if (!msg.blocks) return
    msg.blocks.forEach((block) => block?.type && blockTypes.add(block.type))
  })
  if (blockTypes.size > 0) {
    preloadSegmentTypes(Array.from(blockTypes))
  }
}

async function resolveProcessedMessages(
  params: Pick<
    RunSessionSelectionFlowParams,
    | 'session'
    | 'loadSessionHistoryMessages'
  > & {
    onDiagnostics?: (diagnostics: SessionHistoryLoadDiagnostics) => void
  }
): Promise<ChatMessage[] | null> {
  const resolvedMessages = await params.loadSessionHistoryMessages(params.session.session_id, {
    onDiagnostics: params.onDiagnostics,
  })
  if (resolvedMessages !== null) return resolvedMessages

  return null
}

function chooseRicherTokenGrid(
  current: TokenGridState | null,
  candidate: TokenGridState | null
): TokenGridState | null {
  if (!current) return candidate
  if (!candidate) return current

  const currentHasIteration = Boolean(current.iteration_grid)
  const candidateHasIteration = Boolean(candidate.iteration_grid)
  if (!currentHasIteration && candidateHasIteration) return candidate

  const currentHasContextTrace = Boolean(current.context_token_trace)
  const candidateHasContextTrace = Boolean(candidate.context_token_trace)
  if (!currentHasContextTrace && candidateHasContextTrace) return candidate

  const currentHasToolTrace = Boolean(current.tool_context_trace)
  const candidateHasToolTrace = Boolean(candidate.tool_context_trace)
  if (!currentHasToolTrace && candidateHasToolTrace) return candidate

  const currentSegmentCount = Array.isArray(current.segments) ? current.segments.length : 0
  const candidateSegmentCount = Array.isArray(candidate.segments) ? candidate.segments.length : 0
  if (candidateSegmentCount > currentSegmentCount) return candidate

  return current
}

async function resolveTokenRecovery(
  params: Pick<
    RunSessionSelectionFlowParams,
    | 'session'
    | 'fetchSessionTokenLedger'
    | 'normalizeTokenGridFromEvent'
    | 'normalizeTokenGridFromUsageEvent'
    | 'normalizeTokenSessionFromLedgerHistory'
  > & {
    initialTokenGrid: TokenGridState | null
    initialTokenSession: TokenSessionState | null
  }
): Promise<{ tokenGrid: TokenGridState | null; tokenSession: TokenSessionState | null }> {
  let recoveredTokenGrid = params.initialTokenGrid
  let recoveredTokenSession = params.initialTokenSession

  try {
    const ledgerHistory = await params.fetchSessionTokenLedger(params.session.session_id)
    const latestEntry = Array.isArray(ledgerHistory?.entries)
      ? ledgerHistory.entries[ledgerHistory.entries.length - 1]
      : null

    const fromLedgerGrid = params.normalizeTokenGridFromEvent(
      latestEntry?.token_grid,
      recoveredTokenGrid
    )
    const ledgerUsage: Record<string, number> = {}
    if (typeof latestEntry?.input_tokens === 'number') ledgerUsage.input_tokens = latestEntry.input_tokens
    if (typeof latestEntry?.output_tokens === 'number') ledgerUsage.output_tokens = latestEntry.output_tokens
    if (typeof latestEntry?.total_tokens === 'number') ledgerUsage.total_tokens = latestEntry.total_tokens
    if (typeof latestEntry?.cached_tokens === 'number') ledgerUsage.cached_tokens = latestEntry.cached_tokens
    if (typeof latestEntry?.reasoning_tokens === 'number') ledgerUsage.reasoning_tokens = latestEntry.reasoning_tokens
    const fromLedgerUsage = params.normalizeTokenGridFromUsageEvent(
      {
        token_usage: latestEntry?.token_usage || undefined,
        ...(Object.keys(ledgerUsage).length > 0 ? { usage: ledgerUsage } : {}),
      },
      fromLedgerGrid || recoveredTokenGrid
    )
    recoveredTokenGrid = chooseRicherTokenGrid(
      recoveredTokenGrid,
      fromLedgerUsage || fromLedgerGrid
    )

    recoveredTokenSession = params.normalizeTokenSessionFromLedgerHistory(
      ledgerHistory,
      recoveredTokenSession
    )
  } catch {
    // Ignore token ledger fetch errors - chat history remains usable.
  }

  return {
    tokenGrid: recoveredTokenGrid,
    tokenSession: recoveredTokenSession,
  }
}

export async function runSessionSelectionFlow({
  session,
  enableAutoCloseSidebar,
  setSessionsOpen,
  historyLoadingBySession,
  bumpSelectionVersion,
  abortSessionHistoryRequests,
  shouldPreserveSessionLiveProjection,
  hasSessionBucketState,
  setChatLoading,
  pruneEmptyAssistantTail,
  getActiveSessionKey,
  resetSessionRuntimeState,
  cancelVoiceSessionSwitch,
  clearVoiceTurnBindings,
  activateSession,
  getStoreMessagesBySessionKey,
  extractLatestTokenGridFromMessages,
  tokenSessionBySession,
  setTokenGridForSession,
  setTokenSessionForSession,
  loadSessionHistoryMessages,
  preloadSegmentTypes,
  applySessionMessages,
  fetchSessionTokenLedger,
  normalizeTokenGridFromEvent,
  normalizeTokenGridFromUsageEvent,
  normalizeTokenSessionFromLedgerHistory,
  isCancelledRequestError,
  onSelectionCommitted,
  onHistoryResolved,
  onPreloadComplete,
  onMessagesApplied,
  onTokenRecoveryComplete,
  shouldDeferPreloadUntilAfterApply,
  shouldSkipApplySessionMessages,
  shouldApplyRecoveredTokens,
  onComplete,
  onCancelled,
  onError,
}: RunSessionSelectionFlowParams): Promise<void> {
  if (enableAutoCloseSidebar) {
    setSessionsOpen(false)
  }
  const sessionKey = session.session_id
  if (historyLoadingBySession.has(sessionKey)) {
    return
  }
  const previousSessionKey = getActiveSessionKey()
  const preserveLiveProjection = shouldPreserveSessionLiveProjection(sessionKey)
  if (previousSessionKey === sessionKey && preserveLiveProjection) {
    return
  }
  bumpSelectionVersion()
  abortSessionHistoryRequests(sessionKey)
  historyLoadingBySession.add(sessionKey)

  try {
    const hasLocalBucketState = hasSessionBucketState(sessionKey)
    if (!preserveLiveProjection) {
      setChatLoading(hasLocalBucketState ? false : true, sessionKey)
      pruneEmptyAssistantTail(sessionKey)
    }

    if (previousSessionKey && previousSessionKey !== sessionKey) {
      if (!shouldPreserveSessionLiveProjection(previousSessionKey)) {
        resetSessionRuntimeState(previousSessionKey)
      }
      cancelVoiceSessionSwitch()
    }

    clearVoiceTurnBindings()

    activateSession({
      sessionKey,
      sessionId: sessionKey,
      source: 'user_select',
    })
    onSelectionCommitted?.(sessionKey)

    if (preserveLiveProjection) {
      const liveMessages = getStoreMessagesBySessionKey(sessionKey)
      onHistoryResolved?.(sessionKey, {
        source: 'live_stream',
        totalMs: 0,
        fetchMs: null,
        buildMs: null,
        historyRowCount: null,
        messageCount: liveMessages.length,
      })
      const liveTokenGrid = extractLatestTokenGridFromMessages(liveMessages)
      const liveTokenSession = tokenSessionBySession[sessionKey] || null
      setTokenGridForSession(sessionKey, liveTokenGrid)
      setTokenSessionForSession(sessionKey, liveTokenSession)
      onComplete?.(sessionKey)
      return
    }

    let historyDiagnostics: SessionHistoryLoadDiagnostics | null = null
    const processedMessages = await resolveProcessedMessages({
      session,
      loadSessionHistoryMessages: async (
        targetSessionId: string,
        options?: {
          onDiagnostics?: (diagnostics: SessionHistoryLoadDiagnostics) => void
        }
      ) => loadSessionHistoryMessages(targetSessionId, options),
      onDiagnostics: (diagnostics) => {
        historyDiagnostics = diagnostics
      },
    })

    if (processedMessages === null) {
      setChatLoading(false, sessionKey)
      onCancelled?.(sessionKey)
      return
    }

    if (historyDiagnostics) {
      onHistoryResolved?.(sessionKey, historyDiagnostics)
    }

    const deferPreloadUntilAfterApply = shouldDeferPreloadUntilAfterApply?.(sessionKey) ?? false
    let applyStartedAt = typeof performance !== 'undefined' ? performance.now() : Date.now()
    if (!deferPreloadUntilAfterApply) {
      const preloadStartedAt = applyStartedAt
      preloadMessageBlockTypes(processedMessages, preloadSegmentTypes)
      const preloadCompletedAt = typeof performance !== 'undefined' ? performance.now() : Date.now()
      onPreloadComplete?.(sessionKey, preloadCompletedAt - preloadStartedAt)
      applyStartedAt = preloadCompletedAt
    }

    const shouldSkipApply = shouldSkipApplySessionMessages?.(sessionKey, processedMessages) ?? false
    if (!shouldSkipApply) {
      await applySessionMessages(processedMessages, sessionKey)
    }
    const applyCompletedAt = typeof performance !== 'undefined' ? performance.now() : Date.now()
    onMessagesApplied?.(sessionKey, {
      durationMs: shouldSkipApply ? 0 : (applyCompletedAt - applyStartedAt),
      messageCount: processedMessages.length,
    })
    if (deferPreloadUntilAfterApply) {
      const preloadStartedAt = typeof performance !== 'undefined' ? performance.now() : Date.now()
      preloadMessageBlockTypes(processedMessages, preloadSegmentTypes)
      const preloadCompletedAt = typeof performance !== 'undefined' ? performance.now() : Date.now()
      onPreloadComplete?.(sessionKey, preloadCompletedAt - preloadStartedAt)
    }
    setChatLoading(false, sessionKey)

    const recoveredTokenGrid = extractLatestTokenGridFromMessages(processedMessages)
    const recoveredTokenSession = tokenSessionBySession[sessionKey] || null
    setTokenGridForSession(sessionKey, recoveredTokenGrid)
    setTokenSessionForSession(sessionKey, recoveredTokenSession)

    pruneEmptyAssistantTail(sessionKey)
    onComplete?.(sessionKey)

    void (async () => {
      const tokenRecoveryStartedAt = typeof performance !== 'undefined' ? performance.now() : Date.now()
      const recoveredTokens = await resolveTokenRecovery({
        session,
        fetchSessionTokenLedger,
        normalizeTokenGridFromEvent,
        normalizeTokenGridFromUsageEvent,
        normalizeTokenSessionFromLedgerHistory,
        initialTokenGrid: recoveredTokenGrid,
        initialTokenSession: recoveredTokenSession,
      })
      const tokenRecoveryCompletedAt = typeof performance !== 'undefined' ? performance.now() : Date.now()
      if (shouldApplyRecoveredTokens && !shouldApplyRecoveredTokens(sessionKey)) {
        return
      }
      setTokenGridForSession(sessionKey, recoveredTokens.tokenGrid)
      setTokenSessionForSession(sessionKey, recoveredTokens.tokenSession)
      onTokenRecoveryComplete?.(sessionKey, tokenRecoveryCompletedAt - tokenRecoveryStartedAt)
    })()
  } catch (error) {
    if (isCancelledRequestError(error)) {
      setChatLoading(false, sessionKey)
      onCancelled?.(sessionKey)
      return
    }
    setChatLoading(false, sessionKey)
    onError?.(sessionKey, error)
    console.error('Failed to load session history:', error)
  } finally {
    historyLoadingBySession.delete(sessionKey)
  }
}
