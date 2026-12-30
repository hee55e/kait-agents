// ==================== Binding AI Types ====================
/**
 * Focus element information from viewport
 */
export interface BindingFocusElement {
  element_id?: string | null
  element_type?: string | null
  current_value?: string | null
  placeholder?: string | null
  attributes?: Record<string, unknown>
}

export interface ViewportContextViewport {
  session_id: string
  slot_type: string
  viewport_id?: string | null
}

interface ViewportContextMeta {
  generated_at?: string
  truncated?: boolean
  budget?: Record<string, unknown>
}

interface ViewportAttachmentManifestRow {
  attachment_id: string
  source_kind: string
  label?: string | null
  enabled?: boolean
}

export interface ViewportAttachmentManifest {
  frozen_at?: string
  rows?: ViewportAttachmentManifestRow[]
}

export interface ViewportContextEnvelope {
  context_version?: string
  profile?: string
  viewport: ViewportContextViewport
  focus_element?: Record<string, unknown> | null
  state?: Record<string, unknown>
  attachments?: Array<Record<string, unknown>>
  attachment_manifest?: ViewportAttachmentManifest | null
  screenshot_base64?: string | null
  meta?: ViewportContextMeta
}

/**
 * Binding fill API request (for /api/v1/binding/fill)
 */
export interface BindingFillRequest {
  intent: string
  viewport_context: ViewportContextEnvelope
  binding_ai_id?: string | null
  mode?: 'fill'
  max_tokens?: number
  timeout_seconds?: number
}

/**
 * Binding fill API response
 */
export interface BindingFillResponse {
  success: boolean
  payload?: string | null
  payload_type?: string | null
  is_conversational: boolean
  error?: string | null
  execution_time_ms?: number | null
}

// ==================== Voice Types ====================
export interface STTProvider {
  name: string
  models?: string[]
}

export interface TTSProvider {
  name: string
  voices?: string[]
}

export interface VoiceProviderSummary {
  provider: string
  display_name?: string
  description?: string
  icon?: string
  color?: string
  [key: string]: unknown
}

export interface TTSConfig {
  engine?: string
  voice?: string
  apiKey?: string
  baseUrl?: string
  model?: string
}

export interface STTConfig {
  engine?: string
  apiKey?: string
  baseUrl?: string
  model?: string
  language?: string
  prompt?: string
  task?: string
}

export interface SendVoiceMessageParams {
  aiInstanceId: string
  sessionId?: string | null
  sessionSeed?: string | null
  captureId?: string | null
  turnId: string
  audioBlob?: Blob | null
  text?: string | null
  format?: string
  ttsConfig?: TTSConfig
  sttConfig?: STTConfig
  attachments?: unknown[] | null
  metadata?: Record<string, unknown> | null
  signal?: AbortSignal | null
}

export type VoiceObservationEvent =
  | 'client.audio_chunk.received'
  | 'client.audio_segment.decoded'
  | 'client.audio_segment.scheduled'
  | 'client.audio_render.observed'
  | 'client.audio_render.not_observed'

export type VoiceObservationTransport = 'http' | 'websocket'

export type VoiceAudioRenderNotObservedReason =
  | 'timeout'
  | 'interrupted'
  | 'context_closed'
  | 'context_replaced'
  | 'observer_unavailable'
  | 'no_source'
  | 'playback_ended'
  | 'unmounted'

export interface VoiceObservationFields {
  chunk_bytes?: number
  chunk_index?: number
  decode_seq?: number
  duration_ms?: number
  sample_rate?: number
  channel_count?: number
  segment_is_last?: boolean
  schedule_seq?: number
  start_at_context_s?: number
  current_context_s?: number
  lead_ms?: number
  observer_kind?: 'analyser'
  peak?: number
  elapsed_ms?: number
  reason?: VoiceAudioRenderNotObservedReason
}

export interface VoiceObservationRequest {
  event: VoiceObservationEvent
  capture_id: string | null
  turn_id: string | null
  playback_id: string | null
  transport: VoiceObservationTransport
  client_monotonic_ms: number
  client_time_origin_ms: number
  fields?: VoiceObservationFields
}

export interface VoicePlaybackAckRequest {
  playbackId: string
  playedSegmentIds: string[]
  activeSegmentId?: string | null
  activeElapsedMs?: number | null
  activeTotalMs?: number | null
}

export interface VoicePlaybackAckResponse {
  partial_text: string
  total_text: string
  completion_ratio: number
  session_id?: string | null
  ai_instance_id?: string | null
}

export interface ConversationSessionSeedResponse {
  session_seed: string
  expires_at: string
  ttl_seconds: number
}

export interface VoiceLatencyStats {
  count: number
  avg_ms: number | null
  p95_ms: number | null
  target_ms: number | null
  within_target_ratio: number | null
}

export interface VoiceSLOSummary {
  generated_at: number
  window: number
  targets: Record<string, number>
  summary: {
    turn_count: number
    interrupt_count: number
    first_audio: VoiceLatencyStats
    stt_latency: VoiceLatencyStats
    tts_latency: VoiceLatencyStats
    turn_total: VoiceLatencyStats
    interrupt_reflect: VoiceLatencyStats
    cancelled_turns: number
    failed_turns: number
    preemptive_ratio: number
  }
  recent_turns: Record<string, unknown>[]
  recent_interrupts: Record<string, unknown>[]
}
