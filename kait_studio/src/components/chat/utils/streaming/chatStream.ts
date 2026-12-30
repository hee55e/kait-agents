import { decodeRealtimeTransportPayload } from '../../../../utils/realtimeEventNormalizer'
import { buildRuntimeWebSocketUrl, isAbsoluteHttpUrl } from '../../../../utils/runtimeOrigin'
import {
  getAuthToken,
  getCommunicationMode,
  getStreamReconnectPolicy,
  getStreamSilenceTimeoutMs,
} from './config'
import type {
  Attachment,
  SSEEventCallback,
  SSEEventData,
  StreamReconnectCallback,
  StreamReconnectPolicy,
} from './contracts'
import { createSSEPayloadHandler } from './eventPipeline'
import { applyStreamEventScope } from './eventScope'
import { routeToEventBus, shouldStopStreaming } from './eventRouting'
import { startExecutionRequest } from './execution'
import { authFetch } from './http'
import { consumeSSEReader, getResponseReader } from './sseReader'
import { getActiveStreamingDiagnosticsRecorder } from './streamDiagnostics'
import { resolveTerminalResponseContent } from './terminalPayload'

interface StreamExecutionEventsSSEOptions {
  executionId?: string
  eventsUrl: string
  token: string | null
  onEvent: SSEEventCallback
  signal?: AbortSignal
  mapEvent?: (data: SSEEventData) => SSEEventData
  stopWhen?: (data: SSEEventData, eventType: string) => boolean
  reconnectPolicy?: StreamReconnectPolicy
  onReconnect?: StreamReconnectCallback
}

interface StreamExecutionEventsWebSocketOptions extends StreamExecutionEventsSSEOptions {
  executionId: string
  requestUrl?: string | null
}

const INPUT_INJECTION_EVENT = 'input_injection'
const INPUT_INJECTION_TURN_START_EVENT = 'input_injection_turn_start'
const USER_INPUT_INJECTION_SOURCE_TOOL = 'user_input_injection'
const RESUME_AFTER_INJECTION_EVENTS = new Set([
  INPUT_INJECTION_TURN_START_EVENT,
  'session_initialized',
  'pipeline_start',
])
const DEFERRED_TERMINAL_EVENTS_DURING_INJECTION = new Set([
  'pipeline_end',
  'pipeline_complete',
  'pipeline_status_update',
])
const POST_INJECTION_TURN_ACTIVITY_EVENTS = new Set([
  'recursion_step_update',
  'pipeline_start',
  'node_start',
  'processor_start',
  'parallel_group_start',
  'llm_token',
  'intermediate_token',
  'content_chunk',
  'final_chunk',
  'thinking',
  'reasoning_start',
  'tool_call_start',
  'tool_call_partial',
  'tool_call',
  'native_tool_call',
])
const WEBSOCKET_TRANSPORT_HEARTBEAT_EVENT = 'transport_heartbeat'
const WEBSOCKET_IDLE_TIMEOUT_MS = 75_000
const WEBSOCKET_IDLE_CHECK_INTERVAL_MS = 5_000
const ACTIVE_EXECUTION_STATUSES = new Set(['pending', 'running', 'queued', 'streaming'])
const TERMINAL_EXECUTION_STATUSES = new Set(['completed', 'failed', 'timeout', 'interrupted'])
const EVENTS_CONNECT_ERROR_STATUSES = new Set([408, 429, 500, 502, 503, 504])
const SSE_RECONNECT_NON_PROGRESS_EVENTS = new Set([
  'connected',
  'heartbeat',
  WEBSOCKET_TRANSPORT_HEARTBEAT_EVENT,
  'session_initialized',
  'execution_reentry_snapshot',
  'event_stream_error',
])

class StreamSilenceTimeoutError extends Error {
  constructor(timeoutMs: number) {
    super(`Execution event stream was silent for ${timeoutMs}ms`)
    this.name = 'StreamSilenceTimeoutError'
  }
}

interface ExecutionStatusSnapshot {
  status?: string | null
  error_info?: Record<string, unknown> | null
  error_traceback?: string | null
}

interface ExecutionResultSnapshot {
  final_output?: unknown
}

type EventStreamConnectFailureClassification = 'recoverable' | 'fatal'

export function classifyEventStreamConnectFailureStatus(
  status: number
): EventStreamConnectFailureClassification {
  if (EVENTS_CONNECT_ERROR_STATUSES.has(status)) return 'recoverable'
  return 'fatal'
}

export interface InputInjectionStopState {
  waitingForInjectedTurn: boolean
  suppressNextTerminalAfterTurnStart?: boolean
  suppressedTerminalAfterTurnStart?: boolean
  postInjectionActivityAfterSuppressedTerminal?: boolean
}

function isInternalToolInputInjection(data: SSEEventData | undefined): boolean {
  const sourceTool = typeof data?.source_tool === 'string' ? data.source_tool.trim() : ''
  if (sourceTool && sourceTool !== USER_INPUT_INJECTION_SOURCE_TOOL) return true

  const metadata = data?.metadata
  if (metadata && typeof metadata === 'object' && !Array.isArray(metadata)) {
    const hint = (metadata as Record<string, unknown>).canonical_turn_transcript_hint
    if (hint === 'skill_input_injection') return true
    if ((metadata as Record<string, unknown>).skill_invocation) return true
  }

  return false
}

function isIdlePipelineStatusEvent(
  eventType: string | undefined,
  data: SSEEventData | undefined
): boolean {
  if (eventType !== 'pipeline_status_update') return false
  const directStatus = typeof data?.status === 'string' ? data.status.trim().toLowerCase() : ''
  if (directStatus === 'idle') {
    return true
  }
  const nestedStatus =
    data?.data && typeof data.data === 'object' && !Array.isArray(data.data)
      ? data.data.status
      : undefined
  const status = typeof nestedStatus === 'string' ? nestedStatus.trim().toLowerCase() : ''
  return status === 'idle'
}

export function shouldStopStreamingForChatEvent(
  eventType: string | undefined,
  data: SSEEventData | undefined,
  state: InputInjectionStopState
): boolean {
  if (!eventType) return false

  if (eventType === INPUT_INJECTION_EVENT) {
    state.waitingForInjectedTurn = !isInternalToolInputInjection(data)
    state.suppressNextTerminalAfterTurnStart = false
    state.suppressedTerminalAfterTurnStart = false
    state.postInjectionActivityAfterSuppressedTerminal = false
    return false
  }

  if (state.waitingForInjectedTurn && eventType === INPUT_INJECTION_TURN_START_EVENT) {
    state.waitingForInjectedTurn = false
    state.suppressNextTerminalAfterTurnStart = true
    state.suppressedTerminalAfterTurnStart = false
    state.postInjectionActivityAfterSuppressedTerminal = false
    return false
  }

  if (state.waitingForInjectedTurn && RESUME_AFTER_INJECTION_EVENTS.has(eventType)) {
    state.waitingForInjectedTurn = false
    state.suppressNextTerminalAfterTurnStart = false
    state.suppressedTerminalAfterTurnStart = false
    state.postInjectionActivityAfterSuppressedTerminal = false
    return false
  }

  if (
    state.suppressNextTerminalAfterTurnStart &&
    DEFERRED_TERMINAL_EVENTS_DURING_INJECTION.has(eventType)
  ) {
    state.suppressNextTerminalAfterTurnStart = false
    state.suppressedTerminalAfterTurnStart = true
    state.postInjectionActivityAfterSuppressedTerminal = false
    return false
  }

  if (POST_INJECTION_TURN_ACTIVITY_EVENTS.has(eventType)) {
    if (state.suppressedTerminalAfterTurnStart) {
      state.postInjectionActivityAfterSuppressedTerminal = true
    }
    if (state.suppressNextTerminalAfterTurnStart) {
      state.suppressNextTerminalAfterTurnStart = false
    }
  }

  // execution_complete is normally only an async execution backend marker, so
  // raw executions should keep waiting for the conversation terminal owner. In a
  // steering turn where a pre-boundary terminal was already suppressed and real
  // post-boundary activity followed, execution_complete can be the last event on
  // /api/execution/events; close then to avoid a permanent Connecting rail.
  if (eventType === 'execution_complete') {
    if (
      state.suppressedTerminalAfterTurnStart &&
      state.postInjectionActivityAfterSuppressedTerminal
    ) {
      state.suppressNextTerminalAfterTurnStart = false
      state.suppressedTerminalAfterTurnStart = false
      state.postInjectionActivityAfterSuppressedTerminal = false
      state.waitingForInjectedTurn = false
      return true
    }
    return false
  }

  if (isIdlePipelineStatusEvent(eventType, data)) {
    state.waitingForInjectedTurn = false
    state.suppressNextTerminalAfterTurnStart = false
    state.suppressedTerminalAfterTurnStart = false
    state.postInjectionActivityAfterSuppressedTerminal = false
    return true
  }

  if (!shouldStopStreaming(eventType)) {
    return false
  }

  if (state.waitingForInjectedTurn && DEFERRED_TERMINAL_EVENTS_DURING_INJECTION.has(eventType)) {
    return false
  }

  state.waitingForInjectedTurn = false
  state.suppressNextTerminalAfterTurnStart = false
  state.suppressedTerminalAfterTurnStart = false
  state.postInjectionActivityAfterSuppressedTerminal = false
  return true
}

function resolveExecutionEventsEndpoint(eventsUrl: string, requestUrl?: string | null): URL {
  const normalizedEventsUrl = eventsUrl.trim()
  if (!normalizedEventsUrl) {
    throw new Error('events_url is required')
  }

  const normalizedRequestUrl =
    typeof requestUrl === 'string' && requestUrl.trim().length > 0
      ? requestUrl.trim()
      : ''

  if (normalizedRequestUrl) {
    return new URL(normalizedEventsUrl, normalizedRequestUrl)
  }

  if (typeof window !== 'undefined') {
    const href = String(window.location?.href || '').trim()
    if (href && !href.startsWith('file:')) {
      return new URL(normalizedEventsUrl, href)
    }
  }

  return new URL(normalizedEventsUrl)
}

function replaceExecutionEventsPath(pathname: string, executionId: string): string {
  const normalizedExecutionId = encodeURIComponent(executionId.trim())
  const markerIndex = pathname.lastIndexOf('/events/')
  if (markerIndex >= 0) {
    return `${pathname.slice(0, markerIndex)}/ws/${normalizedExecutionId}`
  }
  return `/api/execution/ws/${normalizedExecutionId}`
}

export function resolveExecutionWebSocketUrl(
  executionId: string,
  eventsUrl: string,
  requestUrl?: string | null
): string {
  const normalizedExecutionId = executionId.trim()
  if (!normalizedExecutionId) {
    throw new Error('execution_id is required')
  }

  const resolvedEventsEndpoint = resolveExecutionEventsEndpoint(eventsUrl, requestUrl)
  const wsPath = replaceExecutionEventsPath(resolvedEventsEndpoint.pathname, normalizedExecutionId)
  const originalEventsUrl = eventsUrl.trim()
  const sameOriginResolved = typeof window !== 'undefined'
    && resolvedEventsEndpoint.origin === window.location.origin

  if (sameOriginResolved) {
    return buildRuntimeWebSocketUrl(wsPath)
  }

  if (!isAbsoluteHttpUrl(originalEventsUrl) && !requestUrl) {
    return buildRuntimeWebSocketUrl(wsPath)
  }

  const wsEndpoint = new URL(resolvedEventsEndpoint.toString())
  wsEndpoint.protocol = wsEndpoint.protocol === 'https:' ? 'wss:' : 'ws:'
  wsEndpoint.pathname = wsPath
  wsEndpoint.search = ''
  wsEndpoint.hash = ''
  return wsEndpoint.toString()
}

function notifyExecutionId(
  executionId: string,
  onExecutionId?: (executionId: string) => void
): void {
  if (onExecutionId) {
    onExecutionId(executionId)
  }
}

function isAbortError(error: unknown): boolean {
  if (!error || typeof error !== 'object') return false
  const name = (error as { name?: string }).name
  return name === 'AbortError'
}

function throwIfAborted(signal?: AbortSignal): void {
  if (!signal?.aborted) return
  throw new DOMException('Aborted', 'AbortError')
}

function normalizeReconnectPolicy(policy?: StreamReconnectPolicy): StreamReconnectPolicy {
  const configuredPolicy = policy || getStreamReconnectPolicy()
  const maxAttempts = Number.isFinite(configuredPolicy.maxAttempts) && configuredPolicy.maxAttempts > 0
    ? Math.floor(configuredPolicy.maxAttempts)
    : 1
  const backoffMs = configuredPolicy.backoffMs
    .map((value) => Math.max(0, Math.floor(value)))
    .filter((value) => Number.isFinite(value))
  return {
    maxAttempts,
    backoffMs: backoffMs.length > 0 ? backoffMs : [0],
  }
}

function getReconnectDelayMs(attempt: number, policy: StreamReconnectPolicy): number {
  const index = Math.max(0, Math.min(attempt - 1, policy.backoffMs.length - 1))
  return policy.backoffMs[index] ?? 0
}

function buildExecutionStatusUrl(executionId: string): string {
  const normalized = executionId.trim()
  if (!normalized) {
    throw new Error('execution_id is required')
  }
  return `/api/execution/status/${encodeURIComponent(normalized)}`
}

function buildExecutionResultUrl(executionId: string): string {
  const normalized = executionId.trim()
  if (!normalized) {
    throw new Error('execution_id is required')
  }
  return `/api/execution/result/${encodeURIComponent(normalized)}`
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function normalizeExecutionStatus(status: unknown): string {
  return typeof status === 'string' ? status.trim().toLowerCase() : ''
}

function isExecutionActiveStatus(status: string): boolean {
  return ACTIVE_EXECUTION_STATUSES.has(status)
}

function isExecutionTerminalStatus(status: string): boolean {
  return TERMINAL_EXECUTION_STATUSES.has(status)
}

const RECOVERY_CANCEL_REASONS = new Set([
  'cancelled',
  'canceled',
  'user_cancelled',
  'user_canceled',
  'client_cancelled',
  'client_canceled',
  'client_abort',
  'backend_shutdown',
  'server_shutdown',
  'process_shutdown',
])
const RECOVERY_HITL_REASONS = new Set(['hitl', 'approval', 'await_input', 'await_choice', 'interrupt'])
const RECOVERY_ERROR_REASON_KEYWORDS = [
  'error',
  'timeout',
  'failed',
  'failure',
  'exception',
  'rate_limit',
  'token_limit',
  'token_error',
  'resource_exhausted',
]

function textValue(value: unknown): string | null {
  if (typeof value !== 'string') return null
  const trimmed = value.trim()
  return trimmed ? trimmed : null
}

function normalizeReasonText(value: unknown): string {
  return String(value || '').trim().toLowerCase()
}

function deriveInterruptedReasonFromDiagnosticText(value: unknown): string | null {
  const text = normalizeReasonText(value)
  if (!text) return null
  if (text.includes('timeout') || text.includes('timed out')) return 'error_timeout'
  if (
    text.includes('incomplete chunked read') ||
    text.includes('peer closed connection') ||
    text.includes('remote protocol error') ||
    text.includes('server disconnected without sending a response')
  ) {
    return 'error_transport'
  }
  if (
    text.includes('resource_exhausted') ||
    text.includes('rate_limit') ||
    text.includes('rate limit') ||
    text.includes('too many requests')
  ) {
    return 'error_rate_limit'
  }
  if (text.includes('token') && (text.includes('limit') || text.includes('exceed') || text.includes('length'))) {
    return 'error_token_limit'
  }
  if (
    text.includes('an error occurred while processing your request') ||
    text.includes('help.openai.com') ||
    text.includes('overloaded') ||
    text.includes('try again later')
  ) {
    return 'error_provider'
  }
  return null
}

function streamErrorFromErrorInfo(errorInfo: Record<string, unknown> | null | undefined): Record<string, unknown> | null {
  return isRecord(errorInfo?.stream_error) ? errorInfo.stream_error : null
}

function isStreamSilenceTimeoutError(error: unknown): error is StreamSilenceTimeoutError {
  return error instanceof StreamSilenceTimeoutError
}

function isReconnectProgressEvent(event: SSEEventData): boolean {
  const eventType = String(event.event || event.type || '').trim()
  if (!eventType || SSE_RECONNECT_NON_PROGRESS_EVENTS.has(eventType)) return false

  const data = isRecord(event.data) ? event.data : event
  if (
    eventType === 'processor_start' &&
    (data.bootstrap === true || data.source === 'execution_events_router_snapshot')
  ) {
    return false
  }

  return true
}

function publicErrorInfo(errorInfo: Record<string, unknown> | null | undefined): Record<string, unknown> | null {
  if (!errorInfo) return null
  const output: Record<string, unknown> = {}
  Object.entries(errorInfo).forEach(([key, value]) => {
    if (key === 'stream_error' || key === 'error_traceback') return
    if (value === undefined || value === null || value === '') return
    output[key] = value
  })
  return Object.keys(output).length > 0 ? output : null
}

function deriveInterruptedReason(errorInfo: Record<string, unknown> | null | undefined, status: string): string {
  const diagnosticSources = [errorInfo, streamErrorFromErrorInfo(errorInfo)].filter(isRecord)
  for (const source of diagnosticSources) {
    for (const key of ['reason', 'normalized_reason', 'code', 'error_code']) {
      const value = textValue(source[key])
      if (value) return value
    }
  }
  for (const source of diagnosticSources) {
    for (const key of ['message', 'detail', 'error']) {
      const derived = deriveInterruptedReasonFromDiagnosticText(source[key])
      if (derived) return derived
    }
  }
  if (status === 'timeout') return 'timeout'
  if (status === 'failed') return 'error'
  if (status === 'interrupted') return 'cancelled'
  return 'interrupted'
}

function classifyInterruptedReason(reason: unknown): 'cancel' | 'hitl' | 'error' | 'unknown' {
  const normalized = normalizeReasonText(reason)
  if (!normalized) return 'unknown'
  if (RECOVERY_CANCEL_REASONS.has(normalized)) return 'cancel'
  if (RECOVERY_HITL_REASONS.has(normalized)) return 'hitl'
  if (RECOVERY_ERROR_REASON_KEYWORDS.some((keyword) => normalized.includes(keyword))) return 'error'
  return 'unknown'
}

function buildRecoveredInterruptedEvent(
  executionId: string,
  snapshot: ExecutionStatusSnapshot,
  status: string
): SSEEventData {
  const errorInfo = isRecord(snapshot.error_info) ? snapshot.error_info : null
  const reason = deriveInterruptedReason(errorInfo, status)
  const reasonCategory =
    typeof errorInfo?.reason_category === 'string'
      ? errorInfo.reason_category
      : classifyInterruptedReason(reason)
  const streamError = streamErrorFromErrorInfo(errorInfo)
  const retryProvenance = Array.isArray(errorInfo?.retry_provenance)
    ? errorInfo.retry_provenance
    : Array.isArray(streamError?.retry_provenance)
      ? streamError.retry_provenance
      : undefined
  const data: Record<string, unknown> = {
    execution_id: executionId,
    status,
    final_response: '',
    interrupted: true,
    reason,
    reason_category: reasonCategory,
    should_persist_interrupted: true,
    pipeline_state: {},
    metadata: { source: 'execution_status_recovery' },
  }
  const openaiResponseId = textValue(errorInfo?.openai_response_id) || textValue(streamError?.openai_response_id)
  const responseStatus = textValue(errorInfo?.response_status) || textValue(streamError?.response_status)
  const requestId = textValue(errorInfo?.request_id) || textValue(streamError?.request_id)
  const sanitizedErrorInfo = publicErrorInfo(errorInfo)
  if (openaiResponseId) data.openai_response_id = openaiResponseId
  if (responseStatus) data.response_status = responseStatus
  if (requestId) data.request_id = requestId
  if (retryProvenance) data.retry_provenance = retryProvenance
  if (sanitizedErrorInfo) data.error_info = sanitizedErrorInfo

  return {
    event: 'pipeline_interrupted',
    data,
  }
}

function extractFinalResponse(finalOutput: unknown): unknown {
  return resolveTerminalResponseContent({
    final_response: finalOutput,
  })
}

async function fetchExecutionStatusSnapshot(
  executionId: string,
  token: string | null,
  signal?: AbortSignal
): Promise<ExecutionStatusSnapshot | null> {
  try {
    const response = await authFetch(buildExecutionStatusUrl(executionId), {
      method: 'GET',
      token,
      signal,
    })
    if (!response.ok) {
      console.warn(`[streamChat] Execution status recovery failed: ${response.status}`)
      return null
    }
    return response.json() as Promise<ExecutionStatusSnapshot>
  } catch (error) {
    if (isAbortError(error)) throw error
    console.warn('[streamChat] Execution status recovery error:', error)
    return null
  }
}

async function fetchExecutionResultSnapshot(
  executionId: string,
  token: string | null,
  signal?: AbortSignal
): Promise<ExecutionResultSnapshot | null> {
  try {
    const response = await authFetch(buildExecutionResultUrl(executionId), {
      method: 'GET',
      token,
      signal,
    })
    if (!response.ok) {
      console.warn(`[streamChat] Execution result recovery failed: ${response.status}`)
      return null
    }
    return response.json() as Promise<ExecutionResultSnapshot>
  } catch (error) {
    if (isAbortError(error)) throw error
    console.warn('[streamChat] Execution result recovery error:', error)
    return null
  }
}

function buildExecutionRecoveryFailure(
  failureReason: string,
  recoveryAttempt: number,
  detail: string,
  lastError?: unknown
): Error {
  const detailText = detail.trim()
  const causeText = String(lastError ?? '').trim()
  const suffix = causeText ? `: ${causeText}` : ''
  return new Error(
    `${failureReason} (runtime recovery failed after ${recoveryAttempt} attempts: ${detailText})${suffix}`
  )
}

async function emitRecoveredTerminalEvent(
  options: StreamExecutionEventsSSEOptions,
  executionId: string,
  snapshot: ExecutionStatusSnapshot,
  status: string
): Promise<void> {
  if (status === 'completed') {
    const result = await fetchExecutionResultSnapshot(executionId, options.token, options.signal)
    const finalOutput = result?.final_output
    const recoveredEvent: SSEEventData = {
      event: 'pipeline_status_update',
      data: {
        execution_id: executionId,
        status: 'idle',
        final_response: extractFinalResponse(finalOutput) ?? '',
        metadata: { source: 'execution_status_recovery' },
      },
    }
    routeToEventBus(recoveredEvent, 'sse')
    options.onEvent(recoveredEvent)
    return
  }

  const recoveredEvent = buildRecoveredInterruptedEvent(executionId, snapshot, status)
  routeToEventBus(recoveredEvent, 'sse')
  options.onEvent(recoveredEvent)
}

async function recoverDisconnectedExecutionRuntime(
  options: StreamExecutionEventsSSEOptions,
  failureReason: string,
  recoveryAttempt: number,
  lastError?: unknown,
  params?: { forceRetryIfStatusUnavailable?: boolean }
): Promise<'retry' | 'complete'> {
  const executionId = typeof options.executionId === 'string' ? options.executionId.trim() : ''
  if (!executionId) {
    throw new Error(
      `${failureReason} (runtime recovery unavailable: missing execution_id): ${String(lastError ?? '')}`.trim()
    )
  }

  const snapshot = await fetchExecutionStatusSnapshot(executionId, options.token, options.signal)
  if (!snapshot) {
    const reconnectPolicy = normalizeReconnectPolicy(options.reconnectPolicy)
    if (params?.forceRetryIfStatusUnavailable && recoveryAttempt < reconnectPolicy.maxAttempts) {
      console.info(
        `[streamChat] runtime status unavailable during event stream connect recovery; retrying execution ${executionId}`
      )
      return 'retry'
    }
    if (recoveryAttempt >= reconnectPolicy.maxAttempts) {
      throw buildExecutionRecoveryFailure(
        failureReason,
        recoveryAttempt,
        'status unavailable',
        lastError
      )
    }
    console.info(
      `[streamChat] runtime status unavailable during transport recovery; reconnecting execution ${executionId}`
    )
    return 'retry'
  }

  const status = normalizeExecutionStatus(snapshot.status)
  if (!status) {
    const reconnectPolicy = normalizeReconnectPolicy(options.reconnectPolicy)
    if (recoveryAttempt >= reconnectPolicy.maxAttempts) {
      throw buildExecutionRecoveryFailure(
        failureReason,
        recoveryAttempt,
        'empty execution status',
        lastError
      )
    }
    console.info(
      `[streamChat] runtime status empty during transport recovery; reconnecting execution ${executionId}`
    )
    return 'retry'
  }

  if (isExecutionTerminalStatus(status)) {
    await emitRecoveredTerminalEvent(options, executionId, snapshot, status)
    return 'complete'
  }

  if (!isExecutionActiveStatus(status)) {
    throw buildExecutionRecoveryFailure(
      failureReason,
      recoveryAttempt,
      `runtime is not active: ${status}`,
      lastError
    )
  }

  const reconnectPolicy = normalizeReconnectPolicy(options.reconnectPolicy)
  if (recoveryAttempt >= reconnectPolicy.maxAttempts) {
    throw buildExecutionRecoveryFailure(
      failureReason,
      recoveryAttempt,
      `execution still ${status}`,
      lastError
    )
  }

  console.info(
    `[streamChat] SSE transport disconnected but execution ${executionId} is still ${status}; reconnecting`
  )
  return 'retry'
}

async function waitReconnect(
  attempt: number,
  policy: StreamReconnectPolicy,
  signal?: AbortSignal
): Promise<void> {
  const delayMs = getReconnectDelayMs(attempt, policy)
  if (delayMs <= 0) return
  throwIfAborted(signal)

  await new Promise<void>((resolve, reject) => {
    const timerId = setTimeout(() => {
      signal?.removeEventListener('abort', onAbort)
      resolve()
    }, delayMs)

    const onAbort = () => {
      clearTimeout(timerId)
      signal?.removeEventListener('abort', onAbort)
      reject(new DOMException('Aborted', 'AbortError'))
    }

    signal?.addEventListener('abort', onAbort, { once: true })
  })
}

async function streamExecutionEventsSSE(options: StreamExecutionEventsSSEOptions): Promise<void> {
  let reconnectAttempt = 0
  const reconnectPolicy = normalizeReconnectPolicy(options.reconnectPolicy)
  const silenceTimeoutMs = getStreamSilenceTimeoutMs()

  const waitForNextReconnect = async (reason: string): Promise<void> => {
    const nextDelayMs = getReconnectDelayMs(reconnectAttempt, reconnectPolicy)
    options.onReconnect?.({
      executionId: options.executionId || '',
      attempt: reconnectAttempt,
      maxAttempts: reconnectPolicy.maxAttempts,
      reason,
      nextDelayMs,
    })
    await waitReconnect(reconnectAttempt, reconnectPolicy, options.signal)
  }

  while (true) {
    throwIfAborted(options.signal)

    let terminalEventReceived = false
    let receivedRetryProgress = false
    let resetSilenceTimer: (() => void) | null = null
    const payloadHandler = createSSEPayloadHandler({
      onEvent: (event) => {
        // Every parsed SSE event proves that the transport is alive. Bootstrap,
        // re-entry snapshots, and HITL heartbeats must refresh the silence
        // watchdog even though they intentionally do not reset the reconnect
        // failure budget as semantic progress.
        resetSilenceTimer?.()
        if (isReconnectProgressEvent(event)) {
          receivedRetryProgress = true
        }
        options.onEvent(event)
      },
      transport: 'sse',
      mapEvent: options.mapEvent,
      stopWhen: options.stopWhen,
    })
    const onEventData = (jsonPayload: string, sseEventType: string): boolean => {
      const shouldStop = payloadHandler(jsonPayload, sseEventType) === true
      if (shouldStop) {
        terminalEventReceived = true
      }
      return shouldStop
    }

    let eventsResponse: Response
    try {
      eventsResponse = await authFetch(options.eventsUrl, {
        method: 'GET',
        token: options.token,
        signal: options.signal,
      })
    } catch (error) {
      if (isAbortError(error)) throw error
      const recovery = await recoverDisconnectedExecutionRuntime(
        options,
        'Execution event stream connect failed',
        reconnectAttempt + 1,
        error
      )
      if (recovery === 'complete') return
      reconnectAttempt += 1
      console.info(
        `[streamChat] SSE connect failed (attempt ${reconnectAttempt}), retrying...`,
        error
      )
      await waitForNextReconnect('connect_failed')
      continue
    }

    if (!eventsResponse.ok) {
      const status = eventsResponse.status
      const classification = classifyEventStreamConnectFailureStatus(status)
      if (classification === 'recoverable') {
        const recovery = await recoverDisconnectedExecutionRuntime(
          options,
          `Execution event stream connect failed: ${status}`,
          reconnectAttempt + 1,
          new Error(`Events subscription failed: ${status}`),
          { forceRetryIfStatusUnavailable: true }
        )
        if (recovery === 'complete') return
        reconnectAttempt += 1
        console.info(
          `[streamChat] SSE connect returned ${status} (attempt ${reconnectAttempt}), retrying...`
        )
        await waitForNextReconnect(`connect_http_${status}`)
        continue
      }
      throw new Error(`Events subscription failed: ${status}`)
    }

    const reader = getResponseReader(eventsResponse)
    let silenceTimer: ReturnType<typeof setTimeout> | null = null
    let rejectSilence: ((reason: StreamSilenceTimeoutError) => void) | null = null
    const silencePromise = new Promise<never>((_resolve, reject) => {
      rejectSilence = reject
    })
    const armSilenceTimer = (): void => {
      if (silenceTimer !== null) clearTimeout(silenceTimer)
      silenceTimer = setTimeout(() => {
        rejectSilence?.(new StreamSilenceTimeoutError(silenceTimeoutMs))
      }, silenceTimeoutMs)
    }
    resetSilenceTimer = armSilenceTimer
    armSilenceTimer()
    const consumePromise = consumeSSEReader(reader, {
      onEventData,
      // `: ping` comment frames are the server's SSE keep-alive. They are not
      // events (no reconnect-budget reset, no projection), but they prove the
      // transport is alive during a long-running tool, so they must re-arm
      // the silence watchdog exactly like a parsed event does.
      onComment: () => resetSilenceTimer?.(),
    })

    try {
      await Promise.race([consumePromise, silencePromise])
    } catch (error) {
      if (isAbortError(error)) throw error
      const silenceTimedOut = isStreamSilenceTimeoutError(error)
      if (silenceTimedOut) {
        try {
          await reader.cancel()
        } catch {
          // The status recovery below remains authoritative even if reader cleanup races transport close.
        }
      }
      const nextAttempt = receivedRetryProgress ? 1 : reconnectAttempt + 1
      const recovery = await recoverDisconnectedExecutionRuntime(
        options,
        silenceTimedOut
          ? 'Execution event stream silence recovery failed'
          : 'Execution event stream failed',
        nextAttempt,
        error
      )
      if (recovery === 'complete') return
      reconnectAttempt = nextAttempt
      console.info(
        silenceTimedOut
          ? `[streamChat] SSE stream was silent (attempt ${reconnectAttempt}), reconnecting...`
          : `[streamChat] SSE stream read failed (attempt ${reconnectAttempt}), reconnecting...`,
        error
      )
      await waitForNextReconnect(silenceTimedOut ? 'silence_timeout' : 'read_failed')
      continue
    } finally {
      if (silenceTimer !== null) clearTimeout(silenceTimer)
      resetSilenceTimer = null
    }

    if (terminalEventReceived) {
      return
    }

    const nextAttempt = receivedRetryProgress ? 1 : reconnectAttempt + 1
    const recovery = await recoverDisconnectedExecutionRuntime(
      options,
      'Execution event stream disconnected before terminal event',
      nextAttempt
    )
    if (recovery === 'complete') return
    reconnectAttempt = nextAttempt
    console.info(
      `[streamChat] SSE stream closed before terminal event (attempt ${reconnectAttempt}), reconnecting...`
    )
    await waitForNextReconnect('closed_before_terminal')
  }
}

async function streamExecutionEventsWebSocket(
  options: StreamExecutionEventsWebSocketOptions
): Promise<void> {
  if (options.signal?.aborted) {
    throw new DOMException('Aborted', 'AbortError')
  }

  const wsUrl = resolveExecutionWebSocketUrl(
    options.executionId,
    options.eventsUrl,
    options.requestUrl
  )
  const authPayload = JSON.stringify({ type: 'auth', token: options.token })

  return new Promise((resolve, reject) => {
    let ws: WebSocket | null = null
    let closedByClient = false
    let closeReason: 'client' | 'fallback' | null = null
    let settled = false
    let terminalReceived = false
    let fallbackStarted = false
    let lastTransportActivityAt = Date.now()
    let idleWatchdog: ReturnType<typeof setInterval> | null = null

    const markTransportActivity = (): void => {
      lastTransportActivityAt = Date.now()
    }

    const cleanup = (): void => {
      if (idleWatchdog !== null) {
        clearInterval(idleWatchdog)
        idleWatchdog = null
      }
      options.signal?.removeEventListener('abort', handleAbort)
    }

    const closeSocket = (reason: 'client' | 'fallback' = 'client'): void => {
      if (closedByClient) return
      closedByClient = true
      closeReason = reason
      try {
        ws?.close()
      } catch {
        // Ignore
      }
    }

    const resolveOnce = (): void => {
      if (settled) return
      cleanup()
      settled = true
      resolve()
    }

    const rejectOnce = (reason: unknown): void => {
      if (settled) return
      cleanup()
      settled = true
      reject(reason)
    }

    const fallbackToSSE = (reason = 'socket_error'): void => {
      if (fallbackStarted || settled || options.signal?.aborted) return
      fallbackStarted = true
      cleanup()
      closeSocket('fallback')
      console.info('[streamChat] WebSocket stream failed, fallback to SSE events stream', {
        executionId: options.executionId,
        reason,
        terminalReceived,
      })
      void streamExecutionEventsSSE(options).then(resolveOnce).catch(rejectOnce)
    }

    const handleAbort = (): void => closeSocket('client')

    options.signal?.addEventListener('abort', handleAbort, { once: true })
    idleWatchdog = setInterval(() => {
      if (settled || terminalReceived || fallbackStarted || closedByClient) return
      const idleForMs = Date.now() - lastTransportActivityAt
      if (idleForMs <= WEBSOCKET_IDLE_TIMEOUT_MS) return
      fallbackToSSE('heartbeat_timeout')
    }, WEBSOCKET_IDLE_CHECK_INTERVAL_MS)

    ws = new WebSocket(wsUrl)

    ws.onopen = (): void => {
      markTransportActivity()
      try {
        ws?.send(authPayload)
      } catch (error) {
        fallbackToSSE('auth_send_failed')
        console.info('[streamChat] WebSocket auth send failed, fallback to SSE:', error)
      }
    }

    ws.onerror = (): void => {
      if (closedByClient || terminalReceived || settled) return
      fallbackToSSE('socket_error')
    }

    ws.onmessage = (event: MessageEvent): void => {
      if (settled) return
      const startedAt = globalThis.performance?.now?.() ?? Date.now()
      const receivedWallMs = Date.now()
      const recorder = getActiveStreamingDiagnosticsRecorder()
      let diagnosticSessionKey = typeof options.executionId === 'string'
        ? `execution:${options.executionId}`
        : 'unknown'
      markTransportActivity()

      const data = decodeRealtimeTransportPayload(event.data, 'message')
      if (!data) {
        console.warn('[streamChat] WebSocket message parse error: invalid payload shape')
        recorder?.recordTiming(
          diagnosticSessionKey,
          'receive_parse',
          (globalThis.performance?.now?.() ?? Date.now()) - startedAt
        )
        return
      }

      const scopedData = options.mapEvent ? options.mapEvent(data) : data
      const eventType = scopedData.event || scopedData.type
      diagnosticSessionKey = recorder?.recordEventReceived({
        eventType,
        data: scopedData,
        transport: 'websocket',
        rawPayloadBytes: typeof event.data === 'string' ? event.data.length : 0,
        fallbackSessionKey: diagnosticSessionKey,
        receivedAtMs: startedAt,
        receivedWallMs,
      }) || diagnosticSessionKey
      recorder?.recordTiming(
        diagnosticSessionKey,
        'receive_parse',
        (globalThis.performance?.now?.() ?? Date.now()) - startedAt
      )
      if (eventType === WEBSOCKET_TRANSPORT_HEARTBEAT_EVENT) {
        return
      }

      routeToEventBus(scopedData, 'websocket')
      options.onEvent(scopedData)

      const shouldStop = options.stopWhen
        ? options.stopWhen(scopedData, eventType || '')
        : shouldStopStreaming(eventType)
      if (!shouldStop) return
      terminalReceived = true
      closeSocket()
      resolveOnce()
    }

    ws.onclose = (): void => {
      if (settled || terminalReceived) {
        resolveOnce()
        return
      }
      if (options.signal?.aborted) {
        rejectOnce(new DOMException('Aborted', 'AbortError'))
        return
      }
      if (fallbackStarted || closeReason === 'fallback') {
        return
      }
      if (closedByClient) {
        resolveOnce()
        return
      }
      fallbackToSSE('closed_before_terminal')
    }
  })
}

async function streamChatSSE(
  aiInstanceId: string,
  message: string | Array<Record<string, unknown>>,
  sessionId: string,
  attachments: Attachment[] | undefined,
  metadata: Record<string, unknown> | undefined,
  onEvent: SSEEventCallback,
  signal?: AbortSignal,
  onExecutionId?: (executionId: string) => void,
  interruptMode?: string,
  onReconnect?: StreamReconnectCallback
): Promise<void> {
  const token = getAuthToken()
  const stopState: InputInjectionStopState = { waitingForInjectedTurn: false }
  const mapEvent = (data: SSEEventData): SSEEventData => applyStreamEventScope(data, { aiInstanceId })
  const stopWhen = (data: SSEEventData, eventType: string): boolean =>
    shouldStopStreamingForChatEvent(eventType, data, stopState)
  const { execution_id, events_url } = await startExecutionRequest({
    aiInstanceId,
    message,
    sessionId,
    attachments,
    metadata,
    interruptMode,
    token,
    signal,
  })

  notifyExecutionId(execution_id, onExecutionId)
  await streamExecutionEventsSSE({
    executionId: execution_id,
    eventsUrl: events_url,
    token,
    onEvent,
    signal,
    mapEvent,
    stopWhen,
    onReconnect,
  })
}

async function streamChatWebSocket(
  aiInstanceId: string,
  message: string | Array<Record<string, unknown>>,
  sessionId: string,
  attachments: Attachment[] | undefined,
  metadata: Record<string, unknown> | undefined,
  onEvent: SSEEventCallback,
  signal?: AbortSignal,
  onExecutionId?: (executionId: string) => void,
  interruptMode?: string,
  onReconnect?: StreamReconnectCallback
): Promise<void> {
  const token = getAuthToken()
  const stopState: InputInjectionStopState = { waitingForInjectedTurn: false }
  const mapEvent = (data: SSEEventData): SSEEventData => applyStreamEventScope(data, { aiInstanceId })
  const stopWhen = (data: SSEEventData, eventType: string): boolean =>
    shouldStopStreamingForChatEvent(eventType, data, stopState)
  const { execution_id, events_url, request_url } = await startExecutionRequest({
    aiInstanceId,
    message,
    sessionId,
    attachments,
    metadata,
    interruptMode,
    token,
    signal,
  })

  notifyExecutionId(execution_id, onExecutionId)
  await streamExecutionEventsWebSocket({
    executionId: execution_id,
    eventsUrl: events_url,
    requestUrl: request_url,
    token,
    onEvent,
    signal,
    mapEvent,
    stopWhen,
    onReconnect,
  })
}

export async function streamChat(
  aiInstanceId: string,
  message: string | Array<Record<string, unknown>>,
  sessionId: string,
  attachments: Attachment[] | undefined,
  metadata: Record<string, unknown> | undefined,
  onEvent: SSEEventCallback,
  signal?: AbortSignal,
  onExecutionId?: (executionId: string) => void,
  interruptMode?: string,
  onReconnect?: StreamReconnectCallback
): Promise<void> {
  const mode = getCommunicationMode()
  if (mode === 'websocket') {
    return streamChatWebSocket(
      aiInstanceId,
      message,
      sessionId,
      attachments,
      metadata,
      onEvent,
      signal,
      onExecutionId,
      interruptMode,
      onReconnect
    )
  }

  return streamChatSSE(
    aiInstanceId,
    message,
    sessionId,
    attachments,
    metadata,
    onEvent,
    signal,
    onExecutionId,
    interruptMode,
    onReconnect
  )
}

function buildExecutionEventsUrl(executionId: string): string {
  const normalized = executionId.trim()
  if (!normalized) {
    throw new Error('execution_id is required')
  }
  return `/api/execution/events/${encodeURIComponent(normalized)}`
}

export async function streamExecutionEvents(
  executionId: string,
  onEvent: SSEEventCallback,
  signal?: AbortSignal,
  eventsUrlOverride?: string | null,
  onReconnect?: StreamReconnectCallback
): Promise<void> {
  const token = getAuthToken()
  const stopState: InputInjectionStopState = { waitingForInjectedTurn: false }
  const stopWhen = (data: SSEEventData, eventType: string): boolean =>
    shouldStopStreamingForChatEvent(eventType, data, stopState)
  const normalizedOverride = typeof eventsUrlOverride === 'string'
    ? eventsUrlOverride.trim()
    : ''

  await streamExecutionEventsSSE({
    executionId,
    eventsUrl: normalizedOverride || buildExecutionEventsUrl(executionId),
    token,
    onEvent,
    signal,
    stopWhen,
    onReconnect,
  })
}
