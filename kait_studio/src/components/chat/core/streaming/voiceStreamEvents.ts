import {
  normalizeContent,
  type ChatBlock,
  type ContentValue,
} from '../../utils/messageHelpers'
import { resolveTerminalResponseContent } from '../../utils/streaming/terminalPayload'
import type { ChatMessage, SSEEvent, StreamingPhase } from '../types'
import type { CurrentTurnProjectionAction, CurrentTurnProjectionMessageUpdater } from './currentTurnProjection'

type RefValue<T> = { current: T }

interface VoiceStreamEventContext {
  event: SSEEvent
  enableVoice: boolean
  currentAiId?: string
  sessionId: string | null
  activeSessionKey: string | null
  resolveSessionKey: (seed?: string | null) => string
  sessionAliasRef: RefValue<Map<string, string>>
  voiceTurnSessionByIdRef: RefValue<Map<string, string>>
  voiceTurnStartedRef: RefValue<Set<string>>
  voiceTurnLastTranscriptRef: RefValue<Map<string, string>>
  activeVoiceTurnIdRef: RefValue<string | null>
  voiceSessionSeedRef: RefValue<string | null>
  voiceRealtimeSyncedRef: RefValue<boolean>
  streamingContentBySessionRef: RefValue<Record<string, string>>
  nodeTerminalBySessionRef: RefValue<Record<string, boolean>>
  migrateSessionKey: (from: string, to: string) => void
  migrateChatSubscriptionKey: (from: string, to: string) => void
  moveStreamSessionRefs: (from: string, to: string) => void
  activateSession: (params: {
    sessionKey: string
    sessionId: string | null
    source: 'reconcile'
  }) => void
  syncSessionDataId: (sessionId: string | null) => void
  setStreamingPhaseForSession: (sessionKey: string, phase: StreamingPhase) => void
  setChatLoading: (loading: boolean, sessionKey?: string | null) => void
  subscribeStreamingSession: (sessionKey: string, sessionId?: string) => void
  updateStreamingStatus: (
    sessionKey: string,
    status: 'streaming' | 'completed' | 'error'
  ) => void
  resetStreamBlocks: (sessionKey: string) => void
  resetStreamingUrlDetector: () => void
  closeVoiceStreamingAssistantMessages: (sessionKey: string) => void
  ensureVoiceUserMessage: (text: string, sessionKey: string) => void
  ensureVoiceStreamingAssistantMessage: (sessionKey: string) => void
  applyVoiceTranscriptToAssistant: (text: string, sessionKey: string) => void
  updateLastChatMessage: (updater: unknown, sessionKey?: string | null) => void
  applyCurrentTurnProjectionAction?: CurrentTurnProjectionMessageUpdater
  pruneEmptyAssistantTail: (sessionKey: string) => void
  forwardStreamEvent: (event: SSEEvent, sessionKey: string) => boolean
  forwardStreamError: (message: string, sessionKey: string) => boolean
}

interface ParsedVoiceEvent {
  eventType: string
  data: Record<string, unknown>
  eventSessionId?: string
  eventTurnId: string | null
}

const VOICE_MANAGED_EVENT_TYPES = new Set<string>([
  'voice_turn_started',
  'voice_turn_completed',
  'voice_turn_cancelled',
  'voice_turn_interrupted',
  'voice_transcript',
  'voice_input_transcript',
  'voice_error',
  'pipeline_interrupted',
  'error',
])

const VOICE_TRANSCRIPT_EXCLUSIVE_TEXT_EVENTS = new Set<string>([
  'llm_token',
  'intermediate_token',
  'final_chunk',
  'content_chunk',
  'content',
])


const VOICE_PLAYBACK_DEFERRED_TERMINAL_EVENTS = new Set<string>([
  'pipeline_end',
  'pipeline_complete',
])

function isVoicePlaybackDeferredTerminalEvent(parsed: ParsedVoiceEvent): boolean {
  if (VOICE_PLAYBACK_DEFERRED_TERMINAL_EVENTS.has(parsed.eventType)) return true
  if (parsed.eventType !== 'pipeline_status_update') return false
  return String(parsed.data.status || '').trim().toLowerCase() === 'idle'
}

function readNestedString(value: unknown, keys: string[]): string {
  if (!value || typeof value !== 'object') return ''
  const record = value as Record<string, unknown>
  for (const key of keys) {
    const candidate = record[key]
    if (typeof candidate === 'string' && candidate.trim()) return candidate
  }
  return ''
}

function resolveVoiceTerminalErrorMessage(
  data: Record<string, unknown>,
  fallback: string
): string {
  for (const candidate of [data.message, data.error_message, data.interrupted_message]) {
    if (typeof candidate === 'string' && candidate.trim()) return candidate
  }

  const errorInfoMessage = readNestedString(data.error_info, [
    'message',
    'detail',
    'error',
    'code',
    'error_code',
    'reason',
  ])
  if (errorInfoMessage) return errorInfoMessage

  const metadata = data.metadata
  if (metadata && typeof metadata === 'object') {
    const streamError = (metadata as Record<string, unknown>).stream_error
    const streamErrorMessage = readNestedString(streamError, [
      'message',
      'error',
      'detail',
      'code',
      'error_code',
      'reason',
    ])
    if (streamErrorMessage) return streamErrorMessage
  }

  if (typeof data.reason === 'string' && data.reason.trim()) return data.reason
  return fallback
}

function parseVoiceEvent(
  context: VoiceStreamEventContext
): ParsedVoiceEvent | null {
  if (!context.enableVoice || !context.event) return null
  const eventType = context.event.event || context.event.type
  if (!eventType) return null

  const data = (context.event.data || {}) as Record<string, unknown>
  const eventAiId = typeof data.ai_instance_id === 'string' ? data.ai_instance_id : undefined
  if (eventAiId && context.currentAiId && eventAiId !== context.currentAiId) {
    return null
  }

  const eventTurnId = typeof data.turn_id === 'string' ? data.turn_id : null
  if (
    eventType === 'voice_turn_started' &&
    eventTurnId &&
    context.voiceTurnStartedRef.current.has(eventTurnId)
  ) {
    return null
  }
  const activeTurnId = context.activeVoiceTurnIdRef.current
  if (eventType === 'voice_transcript') {
    // Browser follow-along is derived from assistant TTS playback, not a new
    // conversation turn. Playback can outlive the terminal event, so accept the
    // projection only while this exact voice turn still owns the live lane.
    if (
      !eventTurnId ||
      !activeTurnId ||
      eventTurnId !== activeTurnId ||
      !context.voiceTurnStartedRef.current.has(eventTurnId) ||
      !context.voiceTurnSessionByIdRef.current.has(eventTurnId)
    ) {
      return null
    }
  }
  if (
    eventTurnId &&
    activeTurnId &&
    eventTurnId !== activeTurnId &&
    eventType !== 'voice_turn_started'
  ) {
    return null
  }

  const eventSessionId =
    typeof data.session_id === 'string' ? data.session_id : undefined
  return {
    eventType,
    data,
    eventSessionId,
    eventTurnId,
  }
}

function syncDraftSessionAliasOnVoiceStart(
  parsed: ParsedVoiceEvent,
  context: VoiceStreamEventContext
): void {
  if (parsed.eventType !== 'voice_turn_started' || !parsed.eventSessionId) return
  const fallbackSeed = context.sessionId || context.activeSessionKey || null
  if (!fallbackSeed) return
  const fallbackSessionKey = context.resolveSessionKey(fallbackSeed)
  if (
    fallbackSessionKey === parsed.eventSessionId ||
    !fallbackSessionKey.startsWith('draft-')
  ) {
    return
  }
  context.sessionAliasRef.current.set(fallbackSessionKey, parsed.eventSessionId)
  context.migrateSessionKey(fallbackSessionKey, parsed.eventSessionId)
  context.migrateChatSubscriptionKey(fallbackSessionKey, parsed.eventSessionId)
  context.moveStreamSessionRefs(fallbackSessionKey, parsed.eventSessionId)
  if (context.activeSessionKey === fallbackSessionKey) {
    context.activateSession({
      sessionKey: parsed.eventSessionId,
      sessionId: parsed.eventSessionId,
      source: 'reconcile',
    })
  }
}

function resolveTargetSessionKey(
  parsed: ParsedVoiceEvent,
  context: VoiceStreamEventContext
): string | null {
  if (parsed.eventSessionId) {
    return context.resolveSessionKey(parsed.eventSessionId)
  }
  if (parsed.eventTurnId) {
    const fromTurn =
      context.voiceTurnSessionByIdRef.current.get(parsed.eventTurnId) || null
    return fromTurn ? context.resolveSessionKey(fromTurn) : null
  }
  if (parsed.eventType === 'voice_turn_started') {
    const fallbackSeed = context.sessionId || context.activeSessionKey || null
    return fallbackSeed ? context.resolveSessionKey(fallbackSeed) : null
  }
  return null
}

function clearTurnBinding(
  eventTurnId: string | null,
  context: VoiceStreamEventContext
): void {
  if (!eventTurnId) return
  context.voiceTurnSessionByIdRef.current.delete(eventTurnId)
  context.voiceTurnStartedRef.current.delete(eventTurnId)
  context.voiceTurnLastTranscriptRef.current.delete(eventTurnId)
  if (context.activeVoiceTurnIdRef.current === eventTurnId) {
    context.activeVoiceTurnIdRef.current = null
  }
}

function setIdlePhase(
  sessionKey: string,
  context: VoiceStreamEventContext
): void {
  context.setStreamingPhaseForSession(sessionKey, {
    phase: 'idle',
    toolName: null,
    processorName: null,
    step: null,
    startTime: null,
  })
}

function shouldSyncSessionId(
  parsed: ParsedVoiceEvent,
  context: VoiceStreamEventContext
): boolean {
  if (!parsed.eventSessionId || context.sessionId === parsed.eventSessionId) {
    return false
  }
  return (
    parsed.eventType === 'voice_turn_started' ||
    parsed.eventType === 'voice_turn_completed' ||
    parsed.eventType === 'voice_turn_cancelled' ||
    parsed.eventType === 'voice_turn_interrupted' ||
    parsed.eventType === 'pipeline_interrupted' ||
    parsed.eventType === 'voice_error'
  )
}

function handleVoiceTurnStarted(
  parsed: ParsedVoiceEvent,
  targetSessionKey: string,
  context: VoiceStreamEventContext
): void {
  if (parsed.eventTurnId) {
    context.activeVoiceTurnIdRef.current = parsed.eventTurnId
    context.voiceTurnSessionByIdRef.current.set(parsed.eventTurnId, targetSessionKey)
    context.voiceTurnStartedRef.current.add(parsed.eventTurnId)
    context.voiceTurnLastTranscriptRef.current.delete(parsed.eventTurnId)
  }

  context.voiceRealtimeSyncedRef.current = false
  context.streamingContentBySessionRef.current[targetSessionKey] = ''
  delete context.nodeTerminalBySessionRef.current[targetSessionKey]
  context.resetStreamBlocks(targetSessionKey)
  context.resetStreamingUrlDetector()
  context.closeVoiceStreamingAssistantMessages(targetSessionKey)

  const userText = typeof parsed.data.user_text === 'string' ? parsed.data.user_text : ''
  if (userText.trim()) {
    context.ensureVoiceUserMessage(userText, targetSessionKey)
  }

  context.subscribeStreamingSession(targetSessionKey, parsed.eventSessionId)
  context.updateStreamingStatus(targetSessionKey, 'streaming')
  context.ensureVoiceStreamingAssistantMessage(targetSessionKey)
  context.setChatLoading(true, targetSessionKey)
  context.setStreamingPhaseForSession(targetSessionKey, {
    phase: 'connecting',
    toolName: null,
    processorName: null,
    step: null,
    startTime: Date.now(),
  })
}

function patchVoiceProjection(
  context: Pick<VoiceStreamEventContext, 'updateLastChatMessage' | 'applyCurrentTurnProjectionAction'>,
  action: CurrentTurnProjectionAction,
  updater: unknown,
  targetSessionKey: string,
  eventType: string,
  source = 'voice_stream_events'
): void {
  if (context.applyCurrentTurnProjectionAction) {
    context.applyCurrentTurnProjectionAction(action, updater, targetSessionKey, {
      eventType,
      source,
    })
    return
  }
  context.updateLastChatMessage(updater, targetSessionKey)
}

function handleVoiceTurnClosed(
  targetSessionKey: string,
  eventTurnId: string | null,
  context: VoiceStreamEventContext,
  terminalEventType = 'voice_turn_completed'
): void {
  context.setChatLoading(false, targetSessionKey)
  patchVoiceProjection(context, 'sealTerminal', { isStreaming: false }, targetSessionKey, terminalEventType)
  context.pruneEmptyAssistantTail(targetSessionKey)
  setIdlePhase(targetSessionKey, context)
  clearTurnBinding(eventTurnId, context)
  context.updateStreamingStatus(targetSessionKey, 'completed')
}

function resolvePipelineInterruptedStatus(
  data: Record<string, unknown>
): 'completed' | 'error' {
  const reasonCategory = String(data.reason_category || '').trim().toLowerCase()
  if (reasonCategory === 'error') return 'error'

  const rawReason = String(data.reason || '').trim().toLowerCase()
  if (
    rawReason.includes('error') ||
    rawReason.includes('timeout') ||
    rawReason.includes('failed') ||
    rawReason.includes('exception')
  ) {
    return 'error'
  }
  return 'completed'
}

function extractPipelineInterruptedText(data: Record<string, unknown>): string {
  const partial = typeof data.partial_text === 'string' ? data.partial_text.trim() : ''
  if (partial) return partial

  return normalizeContent(
    resolveTerminalResponseContent(data) as ContentValue
  ).trim()
}

function handleVoiceTranscript(
  parsed: ParsedVoiceEvent,
  targetSessionKey: string,
  context: VoiceStreamEventContext
): void {
  const transcript =
    typeof parsed.data.text === 'string' ? parsed.data.text.trim() : ''
  if (!transcript) return

  if (parsed.eventTurnId) {
    const lastTranscript =
      context.voiceTurnLastTranscriptRef.current.get(parsed.eventTurnId) || ''
    if (lastTranscript === transcript) return
    if (lastTranscript && transcript.length < lastTranscript.length) return
    context.voiceTurnLastTranscriptRef.current.set(parsed.eventTurnId, transcript)
  }

  context.voiceRealtimeSyncedRef.current = true
  context.applyVoiceTranscriptToAssistant(transcript, targetSessionKey)
}

function appendVoiceErrorBlock(
  message: string,
  targetSessionKey: string,
  context: VoiceStreamEventContext
): void {
  patchVoiceProjection(
    context,
    'patchVoiceLane',
    (prev: Partial<ChatMessage>) => ({
      blocks: [
        ...((prev.blocks as unknown as ChatBlock[]) || []),
        {
          type: 'error',
          content: message,
          timestamp: new Date().toISOString(),
        } as unknown as ChatBlock,
      ],
    }),
    targetSessionKey,
    'voice_error'
  )
}

function handleVoiceError(
  parsed: ParsedVoiceEvent,
  targetSessionKey: string,
  context: VoiceStreamEventContext
): void {
  const message = resolveVoiceTerminalErrorMessage(parsed.data, 'Voice websocket error')
  context.ensureVoiceStreamingAssistantMessage(targetSessionKey)
  const forwarded = context.forwardStreamError(message, targetSessionKey)
  if (!forwarded) {
    appendVoiceErrorBlock(message, targetSessionKey, context)
  }

  context.setChatLoading(false, targetSessionKey)
  patchVoiceProjection(context, 'sealTerminal', { isStreaming: false }, targetSessionKey, 'voice_error')
  context.pruneEmptyAssistantTail(targetSessionKey)
  setIdlePhase(targetSessionKey, context)
  clearTurnBinding(parsed.eventTurnId, context)
  context.updateStreamingStatus(targetSessionKey, 'error')
}

function handlePipelineInterrupted(
  parsed: ParsedVoiceEvent,
  targetSessionKey: string,
  context: VoiceStreamEventContext
): void {
  const finalText = extractPipelineInterruptedText(parsed.data)
  if (finalText) {
    context.voiceRealtimeSyncedRef.current = true
    context.applyVoiceTranscriptToAssistant(finalText, targetSessionKey)
  }

  const status = resolvePipelineInterruptedStatus(parsed.data)
  if (status === 'error') {
    const message = resolveVoiceTerminalErrorMessage(parsed.data, 'Voice interrupted')
    context.ensureVoiceStreamingAssistantMessage(targetSessionKey)
    const forwarded = context.forwardStreamError(message, targetSessionKey)
    if (!forwarded) {
      appendVoiceErrorBlock(message, targetSessionKey, context)
    }
  }

  context.setChatLoading(false, targetSessionKey)
  patchVoiceProjection(context, 'sealTerminal', { isStreaming: false }, targetSessionKey, 'pipeline_interrupted')
  context.pruneEmptyAssistantTail(targetSessionKey)
  setIdlePhase(targetSessionKey, context)
  clearTurnBinding(parsed.eventTurnId, context)
  context.updateStreamingStatus(targetSessionKey, status)
}

function handleVoiceInputTranscript(
  parsed: ParsedVoiceEvent,
  targetSessionKey: string,
  context: VoiceStreamEventContext
): void {
  // Only the settled transcript is what the user said; interim hypotheses are
  // dropped because they are not the words the reply answers.
  if (parsed.data.is_final !== true) return
  const transcript =
    typeof parsed.data.text === 'string' ? parsed.data.text.trim() : ''
  if (!transcript) return

  // A realtime provider can open its response before it finishes
  // transcribing, so the turn's `user_text` was empty and the user's words
  // have to be placed on the projection here.
  context.ensureVoiceUserMessage(transcript, targetSessionKey)
}

export function handleVoiceStreamEvent(
  context: VoiceStreamEventContext
): void {
  const parsed = parseVoiceEvent(context)
  if (!parsed) return

  syncDraftSessionAliasOnVoiceStart(parsed, context)
  const targetSessionKey = resolveTargetSessionKey(parsed, context)
  if (!targetSessionKey) return

  if (!VOICE_MANAGED_EVENT_TYPES.has(parsed.eventType)) {
    if (
      VOICE_TRANSCRIPT_EXCLUSIVE_TEXT_EVENTS.has(parsed.eventType) ||
      isVoicePlaybackDeferredTerminalEvent(parsed)
    ) {
      // Voice playback owns visible assistant prose until its audio queue drains.
      // Forwarding a clean pipeline terminal here lets the generic chat runtime
      // seal/reconcile completed history before the first playback transcript,
      // producing a full-answer flash followed by a shorter follow-along patch.
      // `voice_turn_completed` is emitted after playback drain and owns the close.
      return
    }
    context.forwardStreamEvent(context.event, targetSessionKey)
    return
  }

  if (shouldSyncSessionId(parsed, context) && parsed.eventSessionId) {
    context.syncSessionDataId(parsed.eventSessionId)
    context.voiceSessionSeedRef.current = parsed.eventSessionId
  }

  if (parsed.eventType === 'voice_turn_started') {
    handleVoiceTurnStarted(parsed, targetSessionKey, context)
    return
  }

  if (parsed.eventType === 'pipeline_interrupted') {
    handlePipelineInterrupted(parsed, targetSessionKey, context)
    return
  }

  if (
    parsed.eventType === 'voice_turn_completed' ||
    parsed.eventType === 'voice_turn_cancelled' ||
    parsed.eventType === 'voice_turn_interrupted'
  ) {
    handleVoiceTurnClosed(targetSessionKey, parsed.eventTurnId, context, parsed.eventType)
    return
  }

  if (parsed.eventType === 'voice_transcript') {
    handleVoiceTranscript(parsed, targetSessionKey, context)
    return
  }

  if (parsed.eventType === 'voice_input_transcript') {
    handleVoiceInputTranscript(parsed, targetSessionKey, context)
    return
  }

  if (parsed.eventType === 'voice_error' || parsed.eventType === 'error') {
    handleVoiceError(parsed, targetSessionKey, context)
    return
  }
}
