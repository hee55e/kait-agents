import { usePerformanceStore, type ChatSessionOpenSnapshot } from '../../../stores/performanceStore'

export type ChatSessionHistorySource =
  | 'memory_cache'
  | 'durable_cache'
  | 'fetched_history'
  | 'local_fallback'
  | 'live_stream'

export interface SessionHistoryLoadDiagnostics {
  source: ChatSessionHistorySource
  totalMs: number
  fetchMs: number | null
  buildMs: number | null
  historyRowCount: number | null
  messageCount: number
}

type TraceStatus = ChatSessionOpenSnapshot['status']

type TraceMarkKey =
  | 'selection_started'
  | 'selection_committed'
  | 'history_resolved'
  | 'preload_complete'
  | 'messages_applied'
  | 'token_recovery_complete'
  | 'session_ready'
  | 'visible_ready'
  | 'cancelled'
  | 'error'

interface InternalTrace {
  sessionKey: string
  actionLabel: string | null
  startedAtMs: number
  marks: ChatSessionOpenSnapshot['marks']
  status: TraceStatus
  historySource: ChatSessionHistorySource | null
  historyTotalMs: number | null
  historyFetchMs: number | null
  historyBuildMs: number | null
  preloadMs: number | null
  applyMs: number | null
  tokenRecoveryMs: number | null
  renderReadyMs: number | null
  renderCommitWaitMs: number | null
  messageCount: number | null
  visibleMessageCount: number | null
  hiddenCountAtReady: number | null
  errorMessage: string | null
  applyCompletedAtMs: number | null
  completedAtMs: number | null
  visibleReadyAtMs: number | null
}

const activeTraces = new Map<string, InternalTrace>()
export const MAX_ACTIVE_CHAT_SESSION_OPEN_TRACES = 64

function nowMs(): number {
  return typeof performance !== 'undefined' && typeof performance.now === 'function'
    ? performance.now()
    : Date.now()
}

function toRelativeMs(trace: InternalTrace, atMs: number): number {
  return Math.max(0, atMs - trace.startedAtMs)
}

function pushMark(trace: InternalTrace, key: TraceMarkKey, label: string, atMs: number): void {
  const nextRelativeMs = toRelativeMs(trace, atMs)
  const existingIndex = trace.marks.findIndex((mark) => mark.key === key)
  const nextMark = {
    key,
    label,
    atMs: nextRelativeMs,
  }
  if (existingIndex >= 0) {
    trace.marks[existingIndex] = nextMark
    return
  }
  trace.marks.push(nextMark)
}

function resolveBottleneck(trace: InternalTrace): Pick<ChatSessionOpenSnapshot, 'bottleneckKey' | 'bottleneckMs'> {
  const candidates: Array<{ key: ChatSessionOpenSnapshot['bottleneckKey']; ms: number | null }> = [
    { key: 'history_fetch', ms: trace.historyFetchMs },
    { key: 'history_build', ms: trace.historyBuildMs },
    { key: 'preload', ms: trace.preloadMs },
    { key: 'apply', ms: trace.applyMs },
    { key: 'token_recovery', ms: trace.tokenRecoveryMs },
    { key: 'render_commit_wait', ms: trace.renderCommitWaitMs },
  ]

  const winner = candidates.reduce<{ key: ChatSessionOpenSnapshot['bottleneckKey']; ms: number | null }>(
    (best, candidate) => {
      if (candidate.ms == null) return best
      if (best.ms == null || candidate.ms > best.ms) return candidate
      return best
    },
    { key: null, ms: null }
  )

  return {
    bottleneckKey: winner.key,
    bottleneckMs: winner.ms,
  }
}

function publish(trace: InternalTrace): void {
  const { bottleneckKey, bottleneckMs } = resolveBottleneck(trace)
  const snapshot: ChatSessionOpenSnapshot = {
    sessionKey: trace.sessionKey,
    actionLabel: trace.actionLabel,
    status: trace.status,
    totalMs: trace.completedAtMs == null ? null : toRelativeMs(trace, trace.completedAtMs),
    historySource: trace.historySource,
    historyTotalMs: trace.historyTotalMs,
    historyFetchMs: trace.historyFetchMs,
    historyBuildMs: trace.historyBuildMs,
    preloadMs: trace.preloadMs,
    applyMs: trace.applyMs,
    tokenRecoveryMs: trace.tokenRecoveryMs,
    renderReadyMs: trace.renderReadyMs,
    renderCommitWaitMs: trace.renderCommitWaitMs,
    messageCount: trace.messageCount,
    visibleMessageCount: trace.visibleMessageCount,
    hiddenCountAtReady: trace.hiddenCountAtReady,
    bottleneckKey,
    bottleneckMs,
    errorMessage: trace.errorMessage,
    marks: [...trace.marks],
  }
  usePerformanceStore.getState().setLatestChatSessionOpen(snapshot)
}

function ensureTrace(sessionKey: string): InternalTrace | null {
  if (!sessionKey) return null
  return activeTraces.get(sessionKey) || null
}

function canEvictActiveTrace(trace: InternalTrace): boolean {
  return trace.status !== 'loading' && (trace.status !== 'ready' || trace.visibleReadyAtMs != null)
}

function releaseActiveTrace(sessionKey: string): void {
  activeTraces.delete(sessionKey)
}

function finalizeTraceVisibleReady(
  trace: InternalTrace,
  params: { visibleMessageCount: number; hiddenCount: number },
  atMs: number,
): void {
  if (trace.visibleReadyAtMs != null) return
  trace.visibleReadyAtMs = atMs
  trace.renderReadyMs = toRelativeMs(trace, trace.visibleReadyAtMs)
  trace.visibleMessageCount = params.visibleMessageCount
  trace.hiddenCountAtReady = params.hiddenCount
  if (trace.applyCompletedAtMs != null) {
    trace.renderCommitWaitMs = Math.max(0, trace.visibleReadyAtMs - trace.applyCompletedAtMs)
  }
  pushMark(trace, 'visible_ready', 'visible ready', trace.visibleReadyAtMs)
}

function compactActiveTraces(preserveSessionKey?: string): void {
  if (activeTraces.size <= MAX_ACTIVE_CHAT_SESSION_OPEN_TRACES) return

  for (const [sessionKey, trace] of activeTraces) {
    if (activeTraces.size <= MAX_ACTIVE_CHAT_SESSION_OPEN_TRACES) break
    if (sessionKey === preserveSessionKey) continue
    if (!canEvictActiveTrace(trace)) continue
    activeTraces.delete(sessionKey)
  }
}

export function beginChatSessionOpenTrace(sessionKey: string, actionLabel?: string | null): void {
  if (!sessionKey) return
  compactActiveTraces()
  const trace: InternalTrace = {
    sessionKey,
    actionLabel: typeof actionLabel === 'string' && actionLabel.trim().length > 0 ? actionLabel.trim() : null,
    startedAtMs: nowMs(),
    marks: [],
    status: 'loading',
    historySource: null,
    historyTotalMs: null,
    historyFetchMs: null,
    historyBuildMs: null,
    preloadMs: null,
    applyMs: null,
    tokenRecoveryMs: null,
    renderReadyMs: null,
    renderCommitWaitMs: null,
    messageCount: null,
    visibleMessageCount: null,
    hiddenCountAtReady: null,
    errorMessage: null,
    applyCompletedAtMs: null,
    completedAtMs: null,
    visibleReadyAtMs: null,
  }
  pushMark(trace, 'selection_started', 'selection start', trace.startedAtMs)
  activeTraces.set(sessionKey, trace)
  compactActiveTraces(sessionKey)
  publish(trace)
}

export function markChatSessionSelectionCommitted(sessionKey: string): void {
  const trace = ensureTrace(sessionKey)
  if (!trace) return
  pushMark(trace, 'selection_committed', 'selection committed', nowMs())
  publish(trace)
}

export function recordChatSessionHistoryLoad(sessionKey: string, diagnostics: SessionHistoryLoadDiagnostics): void {
  const trace = ensureTrace(sessionKey)
  if (!trace) return
  trace.historySource = diagnostics.source
  trace.historyTotalMs = diagnostics.totalMs
  trace.historyFetchMs = diagnostics.fetchMs
  trace.historyBuildMs = diagnostics.buildMs
  trace.messageCount = diagnostics.messageCount
  pushMark(trace, 'history_resolved', `history resolved · ${diagnostics.source}`, nowMs())
  publish(trace)
}

export function recordChatSessionPreload(sessionKey: string, durationMs: number): void {
  const trace = ensureTrace(sessionKey)
  if (!trace) return
  trace.preloadMs = durationMs
  pushMark(trace, 'preload_complete', 'segment preload complete', nowMs())
  publish(trace)
}

export function recordChatSessionMessagesApplied(
  sessionKey: string,
  params: { durationMs: number; messageCount: number }
): void {
  const trace = ensureTrace(sessionKey)
  if (!trace) return
  trace.applyMs = params.durationMs
  trace.messageCount = params.messageCount
  trace.applyCompletedAtMs = nowMs()
  pushMark(trace, 'messages_applied', 'messages applied', trace.applyCompletedAtMs)
  publish(trace)
}

export function recordChatSessionTokenRecovery(sessionKey: string, durationMs: number): void {
  const trace = ensureTrace(sessionKey)
  if (!trace) return
  trace.tokenRecoveryMs = durationMs
  pushMark(trace, 'token_recovery_complete', 'token recovery complete', nowMs())
  publish(trace)
}

export function completeChatSessionOpenTrace(
  sessionKey: string,
  status: Exclude<TraceStatus, 'loading'>,
  errorMessage?: string | null
): void {
  const trace = ensureTrace(sessionKey)
  if (!trace) return
  trace.status = status
  trace.errorMessage = errorMessage || null
  trace.completedAtMs = nowMs()
  const markKey: TraceMarkKey = status === 'ready'
    ? 'session_ready'
    : status === 'cancelled'
      ? 'cancelled'
      : 'error'
  const label = status === 'ready'
    ? 'session ready'
    : status === 'cancelled'
      ? 'selection cancelled'
      : 'selection failed'
  pushMark(trace, markKey, label, trace.completedAtMs)

  if (status === 'ready' && trace.visibleReadyAtMs == null && (trace.messageCount ?? 0) === 0) {
    finalizeTraceVisibleReady(trace, { visibleMessageCount: 0, hiddenCount: 0 }, trace.completedAtMs)
    publish(trace)
    releaseActiveTrace(sessionKey)
    compactActiveTraces()
    return
  }

  publish(trace)

  if (status === 'ready' && trace.visibleReadyAtMs == null) {
    compactActiveTraces(sessionKey)
    return
  }

  releaseActiveTrace(sessionKey)
  compactActiveTraces()
}

export function markChatSessionVisibleReady(
  sessionKey: string,
  params: { visibleMessageCount: number; hiddenCount: number }
): void {
  const trace = ensureTrace(sessionKey)
  if (!trace) return
  finalizeTraceVisibleReady(trace, params, nowMs())
  publish(trace)
  releaseActiveTrace(sessionKey)
  compactActiveTraces()
}

export function __getActiveChatSessionOpenTraceCountForTests(): number {
  return activeTraces.size
}

export function __hasActiveChatSessionOpenTraceForTests(sessionKey: string): boolean {
  return activeTraces.has(sessionKey)
}

export function __resetChatSessionOpenTracesForTests(): void {
  activeTraces.clear()
}
