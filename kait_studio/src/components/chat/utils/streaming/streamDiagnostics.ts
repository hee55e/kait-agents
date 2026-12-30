import type { EventTransport, SSEEventData } from './contracts'
import { isTerminalEventType } from '../../contracts/realtimeEvents'
import type {
  CurrentTurnProjectionLane,
} from '../../core/streaming/currentTurnProjection'

type TimingMetricName =
  | 'receive_parse'
  | 'dispatch'
  | 'token_handler'
  | 'apply_stream_blocks'
  | 'update_last_chat_message'
  | 'cognitive_snapshot_merge'
  | 'terminal_finalization'
  | 'terminal_receive_to_final_commit'

const TOKEN_EVENT_TYPES = new Set(['llm_token', 'intermediate_token', 'content_chunk', 'final_chunk'])
const TIMING_SAMPLE_LIMIT = 2048

interface TimingStats {
  count: number
  totalMs: number
  maxMs: number
  samples: number[]
}

export interface StreamingDiagnosticsSessionSnapshot {
  sessionKey: string
  streamEventsReceived: number
  tokenEventsReceived: number
  tokenCharsReceived: number
  tokensReceivedAfterTerminal: number
  firstTokenReceiveMs: number | null
  lastTokenReceiveMs: number | null
  interReceiveGapMs: DistributionSnapshot
  serverEmitToBrowserReceiveMs: DistributionSnapshot
  rawPayloadBytesReceived: number
  applyStreamBlocksToLastMessageCount: number
  streamBlockBufferCommitCount: number
  updateLastChatMessageCount: number
  frontendFlushCount: number
  requestAnimationFrame: {
    frameGapMs: DistributionSnapshot
    paintLagMs: DistributionSnapshot
  }
  longTasks: {
    count: number
    totalDurationMs: number
    maxDurationMs: number
  }
  cognitiveSnapshotMergeCount: number
  cognitiveSnapshotMergeDurationMsTotal: number
  terminalFinalizationCount: number
  terminalFinalizationDurationMsTotal: number
  currentTurnProjectionPatchCountByLane: Partial<Record<CurrentTurnProjectionLane, number>>
  timing: Record<TimingMetricName, DistributionSnapshot>
}

export interface DistributionSnapshot {
  count: number
  totalMs: number
  maxMs: number
  p50Ms: number
  p95Ms: number
}

interface MutableSessionStats {
  streamEventsReceived: number
  tokenEventsReceived: number
  tokenCharsReceived: number
  tokensReceivedAfterTerminal: number
  firstTokenReceiveMs: number | null
  lastTokenReceiveMs: number | null
  interReceiveGap: TimingStats
  serverEmitToBrowserReceive: TimingStats
  rawPayloadBytesReceived: number
  applyStreamBlocksToLastMessageCount: number
  streamBlockBufferCommitCount: number
  updateLastChatMessageCount: number
  frontendFlushCount: number
  frameGap: TimingStats
  paintLag: TimingStats
  longTaskCount: number
  longTaskDurationMsTotal: number
  longTaskDurationMsMax: number
  terminalReceivedAtMs: number | null
  cognitiveSnapshotMergeCount: number
  cognitiveSnapshotMergeDurationMsTotal: number
  terminalFinalizationCount: number
  terminalFinalizationDurationMsTotal: number
  currentTurnProjectionPatchCountByLane: Map<CurrentTurnProjectionLane, number>
  timing: Record<TimingMetricName, TimingStats>
}

let activeRecorder: StreamingDiagnosticsRecorder | null = null

const STREAMING_E2E_DIAGNOSTIC_TRUE_VALUES = new Set(['1', 'true', 'yes', 'on'])

function normalizeDiagnosticFlag(value: unknown): string {
  if (typeof value === 'boolean') return value ? 'true' : 'false'
  if (typeof value === 'number') return value === 0 ? 'false' : 'true'
  return String(value ?? '').trim().toLowerCase()
}

function isDiagnosticFlagEnabled(value: unknown): boolean {
  return STREAMING_E2E_DIAGNOSTIC_TRUE_VALUES.has(normalizeDiagnosticFlag(value))
}

function readLocalStorageFlag(): unknown {
  try {
    return globalThis.localStorage?.getItem('KAIT_STREAMING_E2E_DIAGNOSTICS') ??
      globalThis.localStorage?.getItem('kait.streaming.e2eDiagnostics')
  } catch {
    return undefined
  }
}

function readLocationFlag(): unknown {
  try {
    const search = globalThis.location?.search
    if (!search) return undefined
    const params = new URLSearchParams(search)
    return params.get('streaming_e2e_diagnostics') ??
      params.get('kait_streaming_e2e_diagnostics') ??
      params.get('KAIT_STREAMING_E2E_DIAGNOSTICS')
  } catch {
    return undefined
  }
}

function readViteFlag(): unknown {
  try {
    return (import.meta as unknown as { env?: Record<string, unknown> }).env
      ?.VITE_KAIT_STREAMING_E2E_DIAGNOSTICS
  } catch {
    return undefined
  }
}

function readGlobalFlag(): unknown {
  return (globalThis as Record<string, unknown>).KAIT_STREAMING_E2E_DIAGNOSTICS
}

export function shouldEnableStreamingDiagnosticsFromRuntime(): boolean {
  return [readGlobalFlag(), readLocationFlag(), readLocalStorageFlag(), readViteFlag()].some(
    isDiagnosticFlagEnabled
  )
}

function installStreamingDiagnosticsConsoleAccessors(): void {
  const globalRecord = globalThis as Record<string, unknown>
  globalRecord.streaming_frontend_e2e_diagnostic = () => activeRecorder?.snapshot() || null
  globalRecord.streaming_frontend_e2e_diagnostic_enable = () => {
    setActiveStreamingDiagnosticsRecorder(new StreamingDiagnosticsRecorder())
    return activeRecorder?.snapshot() || null
  }
  globalRecord.streaming_frontend_e2e_diagnostic_disable = () => {
    setActiveStreamingDiagnosticsRecorder(null)
    return null
  }
}

export function ensureActiveStreamingDiagnosticsRecorder(): StreamingDiagnosticsRecorder | null {
  if (activeRecorder) return activeRecorder
  if (!shouldEnableStreamingDiagnosticsFromRuntime()) return null
  setActiveStreamingDiagnosticsRecorder(new StreamingDiagnosticsRecorder())
  return activeRecorder
}

function nowMs(): number {
  const perf = globalThis.performance
  if (perf && typeof perf.now === 'function') return perf.now()
  return Date.now()
}

function createTimingStats(): TimingStats {
  return { count: 0, totalMs: 0, maxMs: 0, samples: [] }
}

function createSessionStats(): MutableSessionStats {
  return {
    streamEventsReceived: 0,
    tokenEventsReceived: 0,
    tokenCharsReceived: 0,
    tokensReceivedAfterTerminal: 0,
    firstTokenReceiveMs: null,
    lastTokenReceiveMs: null,
    interReceiveGap: createTimingStats(),
    serverEmitToBrowserReceive: createTimingStats(),
    rawPayloadBytesReceived: 0,
    applyStreamBlocksToLastMessageCount: 0,
    streamBlockBufferCommitCount: 0,
    updateLastChatMessageCount: 0,
    frontendFlushCount: 0,
    frameGap: createTimingStats(),
    paintLag: createTimingStats(),
    longTaskCount: 0,
    longTaskDurationMsTotal: 0,
    longTaskDurationMsMax: 0,
    terminalReceivedAtMs: null,
    cognitiveSnapshotMergeCount: 0,
    cognitiveSnapshotMergeDurationMsTotal: 0,
    terminalFinalizationCount: 0,
    terminalFinalizationDurationMsTotal: 0,
    currentTurnProjectionPatchCountByLane: new Map(),
    timing: {
      receive_parse: createTimingStats(),
      dispatch: createTimingStats(),
      token_handler: createTimingStats(),
      apply_stream_blocks: createTimingStats(),
      update_last_chat_message: createTimingStats(),
      cognitive_snapshot_merge: createTimingStats(),
      terminal_finalization: createTimingStats(),
      terminal_receive_to_final_commit: createTimingStats(),
    },
  }
}

function percentile(samples: number[], percentileValue: number): number {
  if (samples.length === 0) return 0
  const sorted = [...samples].sort((left, right) => left - right)
  const index = Math.min(sorted.length - 1, Math.max(0, Math.round((sorted.length - 1) * percentileValue)))
  return Number(sorted[index].toFixed(3))
}

function snapshotTiming(stats: TimingStats): DistributionSnapshot {
  return {
    count: stats.count,
    totalMs: Number(stats.totalMs.toFixed(3)),
    maxMs: Number(stats.maxMs.toFixed(3)),
    p50Ms: percentile(stats.samples, 0.50),
    p95Ms: percentile(stats.samples, 0.95),
  }
}

function resolvePayloadData(data: SSEEventData | undefined): SSEEventData | undefined {
  if (!data || typeof data !== 'object' || Array.isArray(data)) return data
  const nested = (data as Record<string, unknown>).data
  if (nested && typeof nested === 'object' && !Array.isArray(nested)) {
    return nested as SSEEventData
  }
  return data
}

function resolveSessionKey(data: SSEEventData | undefined, fallbackSessionKey?: string | null): string {
  const payload = resolvePayloadData(data)
  const direct = typeof payload?.session_id === 'string' ? payload.session_id.trim() : ''
  if (direct) return direct
  const executionId = typeof payload?.execution_id === 'string' ? payload.execution_id.trim() : ''
  if (executionId) return `execution:${executionId}`
  const fallback = typeof fallbackSessionKey === 'string' ? fallbackSessionKey.trim() : ''
  return fallback || 'unknown'
}

function resolveTokenChars(data: SSEEventData | undefined): number {
  const payload = resolvePayloadData(data)
  const candidates: unknown[] = [payload?.content, payload?.token]
  const delta = payload?.delta
  if (delta && typeof delta === 'object' && !Array.isArray(delta)) {
    candidates.push((delta as Record<string, unknown>).text)
  }
  const text = candidates.find((candidate): candidate is string => typeof candidate === 'string')
  return text ? text.length : 0
}

function recordTimingStats(stats: TimingStats, durationMs: number): void {
  const resolvedDuration = Math.max(0, durationMs)
  stats.count += 1
  stats.totalMs += resolvedDuration
  stats.maxMs = Math.max(stats.maxMs, resolvedDuration)
  if (stats.samples.length < TIMING_SAMPLE_LIMIT) {
    stats.samples.push(resolvedDuration)
  }
}

function resolveServerEmitUnixMs(data: SSEEventData | undefined): number | null {
  const payload = resolvePayloadData(data)
  const direct = payload?.server_emit_unix_ms
  if (typeof direct === 'number' && Number.isFinite(direct)) return direct
  const epoch = payload?.server_emit_epoch_ms
  if (typeof epoch === 'number' && Number.isFinite(epoch)) return epoch
  return null
}

export class StreamingDiagnosticsRecorder {
  private sessions = new Map<string, MutableSessionStats>()
  private stopped = false
  private frameRequestId: number | null = null
  private lastFrameTimestamp: number | null = null
  private longTaskObserver: PerformanceObserver | null = null

  constructor() {
    this.startFrameSampler()
    this.startLongTaskObserver()
  }

  private getSession(sessionKey: string): MutableSessionStats {
    const key = sessionKey || 'unknown'
    let stats = this.sessions.get(key)
    if (!stats) {
      stats = createSessionStats()
      this.sessions.set(key, stats)
    }
    return stats
  }

  recordEventReceived(params: {
    eventType?: string | null
    data?: SSEEventData
    transport?: EventTransport | 'websocket'
    rawPayloadBytes?: number
    fallbackSessionKey?: string | null
    receivedAtMs?: number
    receivedWallMs?: number
  }): string {
    const sessionKey = resolveSessionKey(params.data, params.fallbackSessionKey)
    const stats = this.getSession(sessionKey)
    const receivedAtMs = typeof params.receivedAtMs === 'number' ? params.receivedAtMs : nowMs()
    const receivedWallMs = typeof params.receivedWallMs === 'number' ? params.receivedWallMs : Date.now()
    stats.streamEventsReceived += 1
    stats.rawPayloadBytesReceived += Math.max(0, params.rawPayloadBytes || 0)
    const eventType = String(params.eventType || '').trim()
    if (TOKEN_EVENT_TYPES.has(eventType)) {
      stats.tokenEventsReceived += 1
      stats.tokenCharsReceived += resolveTokenChars(params.data)
      if (stats.terminalReceivedAtMs !== null) {
        stats.tokensReceivedAfterTerminal += 1
      }
      if (stats.firstTokenReceiveMs === null) {
        stats.firstTokenReceiveMs = receivedAtMs
      }
      if (stats.lastTokenReceiveMs !== null) {
        recordTimingStats(stats.interReceiveGap, receivedAtMs - stats.lastTokenReceiveMs)
      }
      stats.lastTokenReceiveMs = receivedAtMs
      const serverEmitUnixMs = resolveServerEmitUnixMs(params.data)
      if (serverEmitUnixMs !== null) {
        recordTimingStats(stats.serverEmitToBrowserReceive, receivedWallMs - serverEmitUnixMs)
      }
    }
    if (isTerminalEventType(eventType) && stats.terminalReceivedAtMs === null) {
      stats.terminalReceivedAtMs = receivedAtMs
    }
    return sessionKey
  }

  recordTiming(sessionKey: string, metric: TimingMetricName, durationMs: number): void {
    const stats = this.getSession(sessionKey)
    const timing = stats.timing[metric]
    recordTimingStats(timing, durationMs)
  }

  measure<T>(sessionKey: string, metric: TimingMetricName, callback: () => T): T {
    const startedAt = nowMs()
    try {
      return callback()
    } finally {
      this.recordTiming(sessionKey, metric, nowMs() - startedAt)
    }
  }

  recordApplyStreamBlocks(sessionKey: string, durationMs?: number): void {
    this.getSession(sessionKey).applyStreamBlocksToLastMessageCount += 1
    if (typeof durationMs === 'number') {
      this.recordTiming(sessionKey, 'apply_stream_blocks', durationMs)
    }
  }

  recordStreamBlockBufferCommit(sessionKey: string): void {
    this.getSession(sessionKey).streamBlockBufferCommitCount += 1
  }

  recordUpdateLastChatMessage(sessionKey: string, durationMs?: number): void {
    this.getSession(sessionKey).updateLastChatMessageCount += 1
    if (typeof durationMs === 'number') {
      this.recordTiming(sessionKey, 'update_last_chat_message', durationMs)
    }
  }

  recordProjectionPatch(sessionKey: string, lane: CurrentTurnProjectionLane): void {
    const stats = this.getSession(sessionKey)
    stats.currentTurnProjectionPatchCountByLane.set(
      lane,
      (stats.currentTurnProjectionPatchCountByLane.get(lane) || 0) + 1
    )
  }

  recordFrontendFlush(sessionKey: string): void {
    this.getSession(sessionKey).frontendFlushCount += 1
  }

  recordCognitiveSnapshotMerge(sessionKey: string, durationMs: number): void {
    const stats = this.getSession(sessionKey)
    stats.cognitiveSnapshotMergeCount += 1
    stats.cognitiveSnapshotMergeDurationMsTotal += Math.max(0, durationMs)
    this.recordTiming(sessionKey, 'cognitive_snapshot_merge', durationMs)
  }

  recordTerminalFinalization(sessionKey: string, durationMs: number): void {
    const stats = this.getSession(sessionKey)
    stats.terminalFinalizationCount += 1
    stats.terminalFinalizationDurationMsTotal += Math.max(0, durationMs)
    this.recordTiming(sessionKey, 'terminal_finalization', durationMs)
    if (stats.terminalReceivedAtMs !== null) {
      this.recordTiming(sessionKey, 'terminal_receive_to_final_commit', nowMs() - stats.terminalReceivedAtMs)
    }
  }

  stop(): void {
    this.stopped = true
    if (this.frameRequestId !== null && typeof globalThis.cancelAnimationFrame === 'function') {
      globalThis.cancelAnimationFrame(this.frameRequestId)
    }
    this.frameRequestId = null
    this.longTaskObserver?.disconnect()
    this.longTaskObserver = null
  }

  private activeStreamingSessions(): MutableSessionStats[] {
    return [...this.sessions.values()].filter(
      (stats) => stats.tokenEventsReceived > 0 && stats.terminalReceivedAtMs === null
    )
  }

  private startFrameSampler(): void {
    if (typeof globalThis.requestAnimationFrame !== 'function') return
    const tick = (timestamp: number): void => {
      if (this.stopped) return
      const currentNow = nowMs()
      const activeSessions = this.activeStreamingSessions()
      if (this.lastFrameTimestamp !== null && activeSessions.length > 0) {
        const frameGap = Math.max(0, timestamp - this.lastFrameTimestamp)
        const paintLag = Math.max(0, currentNow - timestamp)
        for (const stats of activeSessions) {
          recordTimingStats(stats.frameGap, frameGap)
          recordTimingStats(stats.paintLag, paintLag)
        }
      }
      this.lastFrameTimestamp = timestamp
      this.frameRequestId = globalThis.requestAnimationFrame(tick)
    }
    this.frameRequestId = globalThis.requestAnimationFrame(tick)
  }

  private startLongTaskObserver(): void {
    const Observer = globalThis.PerformanceObserver
    if (typeof Observer !== 'function') return
    try {
      this.longTaskObserver = new Observer((list) => {
        for (const entry of list.getEntries()) {
          const durationMs = Math.max(0, Number(entry.duration) || 0)
          for (const stats of this.activeStreamingSessions()) {
            stats.longTaskCount += 1
            stats.longTaskDurationMsTotal += durationMs
            stats.longTaskDurationMsMax = Math.max(stats.longTaskDurationMsMax, durationMs)
          }
        }
      })
      this.longTaskObserver.observe({ entryTypes: ['longtask'] })
    } catch {
      this.longTaskObserver = null
    }
  }

  snapshot(): { sessions: Record<string, StreamingDiagnosticsSessionSnapshot> } {
    const sessions: Record<string, StreamingDiagnosticsSessionSnapshot> = {}
    for (const [sessionKey, stats] of this.sessions.entries()) {
      sessions[sessionKey] = {
        sessionKey,
        streamEventsReceived: stats.streamEventsReceived,
        tokenEventsReceived: stats.tokenEventsReceived,
        tokenCharsReceived: stats.tokenCharsReceived,
        tokensReceivedAfterTerminal: stats.tokensReceivedAfterTerminal,
        firstTokenReceiveMs: stats.firstTokenReceiveMs === null ? null : Number(stats.firstTokenReceiveMs.toFixed(3)),
        lastTokenReceiveMs: stats.lastTokenReceiveMs === null ? null : Number(stats.lastTokenReceiveMs.toFixed(3)),
        interReceiveGapMs: snapshotTiming(stats.interReceiveGap),
        serverEmitToBrowserReceiveMs: snapshotTiming(stats.serverEmitToBrowserReceive),
        rawPayloadBytesReceived: stats.rawPayloadBytesReceived,
        applyStreamBlocksToLastMessageCount: stats.applyStreamBlocksToLastMessageCount,
        streamBlockBufferCommitCount: stats.streamBlockBufferCommitCount,
        updateLastChatMessageCount: stats.updateLastChatMessageCount,
        frontendFlushCount: stats.frontendFlushCount,
        requestAnimationFrame: {
          frameGapMs: snapshotTiming(stats.frameGap),
          paintLagMs: snapshotTiming(stats.paintLag),
        },
        longTasks: {
          count: stats.longTaskCount,
          totalDurationMs: Number(stats.longTaskDurationMsTotal.toFixed(3)),
          maxDurationMs: Number(stats.longTaskDurationMsMax.toFixed(3)),
        },
        cognitiveSnapshotMergeCount: stats.cognitiveSnapshotMergeCount,
        cognitiveSnapshotMergeDurationMsTotal: Number(stats.cognitiveSnapshotMergeDurationMsTotal.toFixed(3)),
        terminalFinalizationCount: stats.terminalFinalizationCount,
        terminalFinalizationDurationMsTotal: Number(stats.terminalFinalizationDurationMsTotal.toFixed(3)),
        currentTurnProjectionPatchCountByLane: Object.fromEntries(
          stats.currentTurnProjectionPatchCountByLane.entries()
        ) as Partial<Record<CurrentTurnProjectionLane, number>>,
        timing: {
          receive_parse: snapshotTiming(stats.timing.receive_parse),
          dispatch: snapshotTiming(stats.timing.dispatch),
          token_handler: snapshotTiming(stats.timing.token_handler),
          apply_stream_blocks: snapshotTiming(stats.timing.apply_stream_blocks),
          update_last_chat_message: snapshotTiming(stats.timing.update_last_chat_message),
          cognitive_snapshot_merge: snapshotTiming(stats.timing.cognitive_snapshot_merge),
          terminal_finalization: snapshotTiming(stats.timing.terminal_finalization),
          terminal_receive_to_final_commit: snapshotTiming(stats.timing.terminal_receive_to_final_commit),
        },
      }
    }
    return { sessions }
  }
}

export function setActiveStreamingDiagnosticsRecorder(
  recorder: StreamingDiagnosticsRecorder | null
): void {
  if (activeRecorder && activeRecorder !== recorder) {
    activeRecorder.stop()
  }
  activeRecorder = recorder
  installStreamingDiagnosticsConsoleAccessors()
}

export function getActiveStreamingDiagnosticsRecorder(): StreamingDiagnosticsRecorder | null {
  return activeRecorder
}

installStreamingDiagnosticsConsoleAccessors()
ensureActiveStreamingDiagnosticsRecorder()
