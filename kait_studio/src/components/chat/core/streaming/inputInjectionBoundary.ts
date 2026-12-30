import type { SSEEvent, SSEEventData } from '../types'

const USER_INPUT_INJECTION_SOURCE_TOOL = 'user_input_injection'

export const INPUT_INJECTION_TERMINAL_EVENTS = new Set([
  'pipeline_end',
  'pipeline_complete',
  'pipeline_status_update',
  'pipeline_interrupted',
])

export const INPUT_INJECTION_BOUNDARY_IGNORE_EVENTS = new Set([
  'connected',
  'session_initialized',
  'session_updated',
  'execution_start',
  'execution_complete',
  'execution_interrupted',
  'execution_paused',
  'execution_timeout',
])

// Input injection turn-start is driven only by explicit typed runtime signals.
// Persistence/recovery snapshots never participate in this live boundary policy.
export const INPUT_INJECTION_TEXT_DELTA_EVENTS = new Set([
  'llm_token',
  'intermediate_token',
  'content_chunk',
  'final_chunk',
])

export const INPUT_INJECTION_NEW_TURN_SIGNAL_EVENTS = new Set([
  'pipeline_start',
  'node_start',
  'processor_start',
  'parallel_group_start',
  ...INPUT_INJECTION_TEXT_DELTA_EVENTS,
  'thinking',
  'reasoning_start',
  'tool_call_start',
  'tool_call_partial',
  'tool_call',
  'native_tool_call',
])

export interface InputInjectionBoundaryRuntimeState {
  pendingInputInjectionBySession: Record<string, SSEEventData | null>
  pendingInputInjectionAwaitTerminalBySession: Record<string, boolean>
  pendingInputInjectionDeferredTurnStartBySession: Record<string, SSEEventData | null>
  pendingInputInjectionBoundaryAppliedBySession: Record<string, boolean>
  pendingInputInjectionBufferedSignalEventsBySession: Record<string, SSEEvent[]>
  pendingInputInjectionSuppressTerminalBySession: Record<string, boolean>
  handledInputInjectionBySession: Record<string, string[]>
}

export function isInternalToolInputInjectionData(data: SSEEventData | undefined): boolean {
  const sourceTool = typeof data?.source_tool === 'string' ? data.source_tool.trim() : ''
  if (sourceTool && sourceTool !== USER_INPUT_INJECTION_SOURCE_TOOL) return true

  const metadata = data?.metadata
  if (metadata && typeof metadata === 'object' && !Array.isArray(metadata)) {
    const metadataRecord = metadata as Record<string, unknown>
    if (metadataRecord.canonical_turn_transcript_hint === 'skill_input_injection') return true
    if (metadataRecord.skill_invocation) return true
    // A model-context-only injection (for example a background task terminal
    // fact persisted for replay) is durable but is not owner input: it must
    // not be staged as a synthetic user bubble in the live stream.
    if (metadataRecord.user_visible_projection === false
      && metadataRecord.durable_owner_input_boundary !== true) return true
  }

  return false
}

export function clearInputInjectionBoundarySessionState(
  state: InputInjectionBoundaryRuntimeState,
  sessionKey: string,
  options: { preserveHandled?: boolean; preserveSuppressTerminal?: boolean } = {}
): void {
  delete state.pendingInputInjectionBySession[sessionKey]
  delete state.pendingInputInjectionAwaitTerminalBySession[sessionKey]
  delete state.pendingInputInjectionDeferredTurnStartBySession[sessionKey]
  delete state.pendingInputInjectionBoundaryAppliedBySession[sessionKey]
  delete state.pendingInputInjectionBufferedSignalEventsBySession[sessionKey]
  if (!options.preserveSuppressTerminal) {
    delete state.pendingInputInjectionSuppressTerminalBySession[sessionKey]
  }
  if (!options.preserveHandled) {
    delete state.handledInputInjectionBySession[sessionKey]
  }
}

export function moveInputInjectionBoundarySessionState(
  state: InputInjectionBoundaryRuntimeState,
  fromKey: string,
  toKey: string
): void {
  if (!fromKey || !toKey || fromKey === toKey) return

  if (state.pendingInputInjectionBySession[fromKey] !== undefined) {
    state.pendingInputInjectionBySession[toKey] = state.pendingInputInjectionBySession[fromKey]
    delete state.pendingInputInjectionBySession[fromKey]
  }
  if (state.pendingInputInjectionAwaitTerminalBySession[fromKey] !== undefined) {
    state.pendingInputInjectionAwaitTerminalBySession[toKey] =
      state.pendingInputInjectionAwaitTerminalBySession[fromKey]
    delete state.pendingInputInjectionAwaitTerminalBySession[fromKey]
  }
  if (state.pendingInputInjectionDeferredTurnStartBySession[fromKey] !== undefined) {
    state.pendingInputInjectionDeferredTurnStartBySession[toKey] =
      state.pendingInputInjectionDeferredTurnStartBySession[fromKey]
    delete state.pendingInputInjectionDeferredTurnStartBySession[fromKey]
  }
  if (state.pendingInputInjectionBoundaryAppliedBySession[fromKey] !== undefined) {
    state.pendingInputInjectionBoundaryAppliedBySession[toKey] =
      state.pendingInputInjectionBoundaryAppliedBySession[fromKey]
    delete state.pendingInputInjectionBoundaryAppliedBySession[fromKey]
  }
  if (state.pendingInputInjectionBufferedSignalEventsBySession[fromKey]) {
    state.pendingInputInjectionBufferedSignalEventsBySession[toKey] = [
      ...(state.pendingInputInjectionBufferedSignalEventsBySession[toKey] || []),
      ...state.pendingInputInjectionBufferedSignalEventsBySession[fromKey],
    ]
    delete state.pendingInputInjectionBufferedSignalEventsBySession[fromKey]
  }
  if (state.pendingInputInjectionSuppressTerminalBySession[fromKey] !== undefined) {
    state.pendingInputInjectionSuppressTerminalBySession[toKey] =
      state.pendingInputInjectionSuppressTerminalBySession[fromKey]
    delete state.pendingInputInjectionSuppressTerminalBySession[fromKey]
  }
  if (state.handledInputInjectionBySession[fromKey]) {
    const fromHandled = state.handledInputInjectionBySession[fromKey] || []
    const toHandled = state.handledInputInjectionBySession[toKey] || []
    state.handledInputInjectionBySession[toKey] = Array.from(
      new Set([...toHandled, ...fromHandled].filter((item) => typeof item === 'string' && item.length > 0))
    )
    delete state.handledInputInjectionBySession[fromKey]
  }
}

export function queueBufferedInputInjectionSignalEvent(
  state: InputInjectionBoundaryRuntimeState,
  sessionKey: string,
  event: SSEEvent
): void {
  const existingBufferedEvents = state.pendingInputInjectionBufferedSignalEventsBySession[sessionKey] || []
  state.pendingInputInjectionBufferedSignalEventsBySession[sessionKey] = [
    ...existingBufferedEvents,
    event,
  ]
}

export function consumeBufferedInputInjectionSignalEvents(
  state: InputInjectionBoundaryRuntimeState,
  sessionKey: string
): SSEEvent[] {
  return [...(state.pendingInputInjectionBufferedSignalEventsBySession[sessionKey] || [])]
}

export function hasPendingInputInjection(
  state: InputInjectionBoundaryRuntimeState,
  sessionKey: string
): boolean {
  return Object.prototype.hasOwnProperty.call(state.pendingInputInjectionBySession, sessionKey)
}

export function isInputInjectionBoundaryApplied(
  state: InputInjectionBoundaryRuntimeState,
  sessionKey: string
): boolean {
  return Boolean(state.pendingInputInjectionBoundaryAppliedBySession[sessionKey])
}

export function isAwaitingInputInjectionTerminal(
  state: InputInjectionBoundaryRuntimeState,
  sessionKey: string
): boolean {
  return Boolean(state.pendingInputInjectionAwaitTerminalBySession[sessionKey])
}

export function setInputInjectionAwaitingTerminal(
  state: InputInjectionBoundaryRuntimeState,
  sessionKey: string,
  awaiting: boolean
): void {
  state.pendingInputInjectionAwaitTerminalBySession[sessionKey] = awaiting
}

export function setInputInjectionSuppressTerminal(
  state: InputInjectionBoundaryRuntimeState,
  sessionKey: string
): void {
  state.pendingInputInjectionSuppressTerminalBySession[sessionKey] = true
}

export function clearInputInjectionSuppressTerminal(
  state: InputInjectionBoundaryRuntimeState,
  sessionKey: string
): void {
  delete state.pendingInputInjectionSuppressTerminalBySession[sessionKey]
}

export function peekDeferredInputInjectionTurnStartData(
  state: InputInjectionBoundaryRuntimeState,
  sessionKey: string
): SSEEventData | undefined {
  return state.pendingInputInjectionDeferredTurnStartBySession[sessionKey] || undefined
}

export function stagePendingInputInjectionBridgeState(
  state: InputInjectionBoundaryRuntimeState,
  sessionKey: string,
  userMessage: unknown,
  userMetadata: unknown,
  shouldApplyImmediateBoundary: boolean
): boolean {
  state.pendingInputInjectionBySession[sessionKey] = {
    user_message: userMessage,
    metadata: userMetadata,
  } as SSEEventData
  clearInputInjectionPendingBridgeState(state, sessionKey)
  state.pendingInputInjectionAwaitTerminalBySession[sessionKey] = !shouldApplyImmediateBoundary

  if (!shouldApplyImmediateBoundary) {
    delete state.pendingInputInjectionBoundaryAppliedBySession[sessionKey]
    return false
  }

  state.pendingInputInjectionBoundaryAppliedBySession[sessionKey] = true
  return true
}

export function stagePendingInputInjectionEventState(
  state: InputInjectionBoundaryRuntimeState,
  sessionKey: string,
  data: SSEEventData | undefined
): void {
  state.pendingInputInjectionBySession[sessionKey] =
    data && typeof data === 'object' && !Array.isArray(data) ? data : null
  state.pendingInputInjectionAwaitTerminalBySession[sessionKey] =
    !state.pendingInputInjectionBoundaryAppliedBySession[sessionKey]
  clearInputInjectionPendingEventState(state, sessionKey)
}

export function markHandledInputInjectionContent(
  state: InputInjectionBoundaryRuntimeState,
  sessionKey: string,
  comparableContent: string | null | undefined
): void {
  if (!comparableContent) return
  const existingHandled = state.handledInputInjectionBySession[sessionKey] || []
  if (existingHandled.includes(comparableContent)) return
  state.handledInputInjectionBySession[sessionKey] = [
    ...existingHandled,
    comparableContent,
  ]
}

export function mergeHandledInputInjectionContents(
  state: InputInjectionBoundaryRuntimeState,
  sessionKey: string,
  comparableContents: Iterable<string | null | undefined>
): string[] {
  const nextHandledComparableContents = [
    ...(state.handledInputInjectionBySession[sessionKey] || []),
  ]
  for (const comparableContent of comparableContents) {
    if (!comparableContent || nextHandledComparableContents.includes(comparableContent)) continue
    nextHandledComparableContents.push(comparableContent)
  }
  state.handledInputInjectionBySession[sessionKey] = nextHandledComparableContents
  return nextHandledComparableContents
}

export function consumeHandledInputInjectionContents(
  state: InputInjectionBoundaryRuntimeState,
  sessionKeys: string[]
): string[] {
  const handledComparableContents = new Set<string>()
  for (const sessionKey of sessionKeys) {
    const handledForSession = state.handledInputInjectionBySession[sessionKey] || []
    handledForSession.forEach((content) => {
      if (typeof content === 'string' && content.length > 0) {
        handledComparableContents.add(content)
      }
    })
    delete state.handledInputInjectionBySession[sessionKey]
  }
  return [...handledComparableContents]
}

export function hasDeferredInputInjectionTurnStart(
  state: InputInjectionBoundaryRuntimeState,
  sessionKey: string
): boolean {
  return Object.prototype.hasOwnProperty.call(
    state.pendingInputInjectionDeferredTurnStartBySession,
    sessionKey
  )
}

export function shouldBufferPendingInputInjectionSignalEvent(params: {
  eventType: string | null | undefined
  hasPendingInputInjection: boolean
  awaitingInputInjectionTerminal: boolean
  hasDeferredInputInjectionTurnStart: boolean
}): boolean {
  const eventType = params.eventType || ''
  return params.hasPendingInputInjection &&
      params.awaitingInputInjectionTerminal &&
      params.hasDeferredInputInjectionTurnStart &&
      !INPUT_INJECTION_TERMINAL_EVENTS.has(eventType) &&
      !INPUT_INJECTION_BOUNDARY_IGNORE_EVENTS.has(eventType) &&
      INPUT_INJECTION_NEW_TURN_SIGNAL_EVENTS.has(eventType) &&
      !INPUT_INJECTION_TEXT_DELTA_EVENTS.has(eventType) &&
      eventType !== 'pipeline_start' &&
      eventType !== 'input_injection_turn_start'
}

export function shouldSuppressPreBoundaryInputInjectionSignalEvent(params: {
  eventType: string | null | undefined
  hasPendingInputInjection: boolean
  awaitingInputInjectionTerminal: boolean
  hasDeferredInputInjectionTurnStart: boolean
}): boolean {
  const eventType = params.eventType || ''
  return params.hasPendingInputInjection &&
    params.awaitingInputInjectionTerminal &&
    !INPUT_INJECTION_TERMINAL_EVENTS.has(eventType) &&
    !INPUT_INJECTION_BOUNDARY_IGNORE_EVENTS.has(eventType) &&
    (
      INPUT_INJECTION_TEXT_DELTA_EVENTS.has(eventType) ||
      (!params.hasDeferredInputInjectionTurnStart &&
        INPUT_INJECTION_NEW_TURN_SIGNAL_EVENTS.has(eventType))
    )
}

export function shouldSuppressDeferredPreSteeringTerminal(
  state: InputInjectionBoundaryRuntimeState,
  sessionKey: string,
  eventType: string | null | undefined
): boolean {
  return Boolean(state.pendingInputInjectionSuppressTerminalBySession[sessionKey]) &&
    INPUT_INJECTION_TERMINAL_EVENTS.has(eventType || '')
}

export function shouldClearDeferredPreSteeringTerminalSuppression(
  state: InputInjectionBoundaryRuntimeState,
  sessionKey: string,
  eventType: string | null | undefined
): boolean {
  const normalizedEventType = eventType || ''
  return Boolean(state.pendingInputInjectionSuppressTerminalBySession[sessionKey]) &&
    (
      INPUT_INJECTION_NEW_TURN_SIGNAL_EVENTS.has(normalizedEventType) ||
      normalizedEventType === 'recursion_step_update'
    )
}

export function shouldForceInputInjectionBoundaryBeforeDispatch(params: {
  eventType: string | null | undefined
  hasPendingInputInjection: boolean
  inputInjectionBoundaryApplied: boolean
  awaitingInputInjectionTerminalAfterEvent: boolean
}): boolean {
  const eventType = params.eventType || ''
  return params.hasPendingInputInjection &&
    !params.inputInjectionBoundaryApplied &&
    !params.awaitingInputInjectionTerminalAfterEvent &&
    !INPUT_INJECTION_TERMINAL_EVENTS.has(eventType) &&
    !INPUT_INJECTION_BOUNDARY_IGNORE_EVENTS.has(eventType) &&
    INPUT_INJECTION_NEW_TURN_SIGNAL_EVENTS.has(eventType)
}

export function clearAcceptedInputInjectionTurnStartState(
  state: InputInjectionBoundaryRuntimeState,
  sessionKey: string
): void {
  delete state.pendingInputInjectionBySession[sessionKey]
  delete state.pendingInputInjectionAwaitTerminalBySession[sessionKey]
  delete state.pendingInputInjectionDeferredTurnStartBySession[sessionKey]
  delete state.pendingInputInjectionBoundaryAppliedBySession[sessionKey]
  delete state.pendingInputInjectionBufferedSignalEventsBySession[sessionKey]
}

export function clearInputInjectionPendingBridgeState(
  state: InputInjectionBoundaryRuntimeState,
  sessionKey: string
): void {
  delete state.pendingInputInjectionDeferredTurnStartBySession[sessionKey]
  delete state.pendingInputInjectionBufferedSignalEventsBySession[sessionKey]
}

export function clearInputInjectionPendingEventState(
  state: InputInjectionBoundaryRuntimeState,
  sessionKey: string
): void {
  delete state.pendingInputInjectionDeferredTurnStartBySession[sessionKey]
  delete state.pendingInputInjectionBufferedSignalEventsBySession[sessionKey]
  delete state.pendingInputInjectionSuppressTerminalBySession[sessionKey]
}

export function consumeDeferredInputInjectionTurnStartData(
  state: InputInjectionBoundaryRuntimeState,
  sessionKey: string
): SSEEventData | undefined {
  const deferredTurnStartData = state.pendingInputInjectionDeferredTurnStartBySession[sessionKey] || undefined
  delete state.pendingInputInjectionDeferredTurnStartBySession[sessionKey]
  return deferredTurnStartData
}
