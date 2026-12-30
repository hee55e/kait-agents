import type { PipelineGraph } from '../aiCore.contract'
import type {
  BindingFillRequest,
  BindingFillResponse,
  SendVoiceMessageParams,
  VoiceAudioRenderNotObservedReason,
  VoiceObservationFields,
  VoiceObservationRequest,
} from '../bindingVoice.contract'
import type { GalleryQueryParams, ResumeFromCheckpointRequest, SSEEvent } from '../conversationCorpus.contract'
import { buildStudioRequestAnalytics, mergeRequestAnalyticsMetadata } from '../requestAnalytics'
import { consumeSSEStream } from './sseReader'

export interface StreamingOpsDeps {
  fetchWithAuth: (
    pathOrUrl: string,
    init?: RequestInit,
    options?: { json?: boolean }
  ) => Promise<Response>
  ensureResponseOk: (response: Response, context: string) => Promise<void>
}

export interface BindingFillStreamCallbacks {
  onToken?: (token: string) => void
  onComplete: (data: BindingFillStreamCompleteData) => void
  onError: (error: string) => void
  onEvent?: (event: SSEEvent) => void
}

export type BindingFillStreamCompleteData = BindingFillResponse | Record<string, unknown> | string | null | undefined

const BINDING_TOKEN_EVENTS = new Set(['token', 'llm_token', 'content_chunk', 'intermediate_token'])

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function extractBindingToken(data: unknown): string | null {
  if (typeof data === 'string') return data
  if (!data || typeof data !== 'object') return null

  const record = data as Record<string, unknown>
  if (typeof record.content === 'string') return record.content
  if (typeof record.token === 'string') return record.token

  const delta = record.delta
  if (delta && typeof delta === 'object') {
    const deltaText = (delta as Record<string, unknown>).text
    if (typeof deltaText === 'string') return deltaText
  }

  return null
}

function toBindingFillCompleteData(data: unknown): BindingFillStreamCompleteData {
  if (typeof data === 'string' || data == null) return data
  if (isRecord(data)) return data
  return null
}

function extractBindingErrorMessage(data: unknown): string {
  if (typeof data === 'string') return data
  if (isRecord(data)) {
    if (typeof data.message === 'string') return data.message
    if (typeof data.error === 'string') return data.error
  }
  return 'Unknown error'
}

const VOICE_OBSERVATION_NUMERIC_FIELDS = new Set<keyof VoiceObservationFields>([
  'chunk_bytes',
  'chunk_index',
  'decode_seq',
  'duration_ms',
  'sample_rate',
  'channel_count',
  'schedule_seq',
  'start_at_context_s',
  'current_context_s',
  'lead_ms',
  'peak',
  'elapsed_ms',
])

const VOICE_RENDER_NOT_OBSERVED_REASONS = new Set<VoiceAudioRenderNotObservedReason>([
  'timeout',
  'interrupted',
  'context_closed',
  'context_replaced',
  'observer_unavailable',
  'no_source',
  'playback_ended',
  'unmounted',
])

export function sanitizeVoiceObservationFields(
  fields: VoiceObservationFields | Record<string, unknown> | undefined
): VoiceObservationFields | undefined {
  if (!fields || typeof fields !== 'object') return undefined

  const sanitized: VoiceObservationFields = {}
  for (const [key, value] of Object.entries(fields)) {
    const typedKey = key as keyof VoiceObservationFields
    if (VOICE_OBSERVATION_NUMERIC_FIELDS.has(typedKey)) {
      if (typeof value === 'number' && Number.isFinite(value)) {
        Object.assign(sanitized, { [key]: value })
      }
      continue
    }
    if (key === 'segment_is_last' && typeof value === 'boolean') {
      sanitized.segment_is_last = value
      continue
    }
    if (key === 'observer_kind' && value === 'analyser') {
      sanitized.observer_kind = value
      continue
    }
    if (
      key === 'reason' &&
      typeof value === 'string' &&
      VOICE_RENDER_NOT_OBSERVED_REASONS.has(value as VoiceAudioRenderNotObservedReason)
    ) {
      sanitized.reason = value as VoiceAudioRenderNotObservedReason
    }
  }

  return Object.keys(sanitized).length > 0 ? sanitized : undefined
}

export async function sendVoiceObservationRequest(
  deps: StreamingOpsDeps,
  observation: VoiceObservationRequest
): Promise<void> {
  const fields = sanitizeVoiceObservationFields(observation.fields)
  const response = await deps.fetchWithAuth(
    '/conversation/voice/observation',
    {
      method: 'POST',
      body: JSON.stringify({
        event: observation.event,
        capture_id: observation.capture_id,
        turn_id: observation.turn_id,
        playback_id: observation.playback_id,
        transport: observation.transport,
        client_monotonic_ms: observation.client_monotonic_ms,
        client_time_origin_ms: observation.client_time_origin_ms,
        ...(fields ? { fields } : {}),
      }),
    },
    { json: true }
  )
  await deps.ensureResponseOk(response, 'Voice observation failed')
}

export async function sendVoiceMessageRequest(
  deps: StreamingOpsDeps,
  {
    aiInstanceId,
    sessionId,
    sessionSeed,
    captureId,
    turnId,
    audioBlob,
    text,
    format = 'webm',
    ttsConfig = {},
    sttConfig = {},
    attachments = null,
    metadata = null,
    signal = null,
  }: SendVoiceMessageParams
): Promise<Response> {
  const fd = new FormData()
  fd.append('ai_instance_id', aiInstanceId)

  if (sessionId) {
    fd.append('session_id', sessionId)
  }
  if (sessionSeed) {
    fd.append('session_seed', sessionSeed)
  }
  if (captureId) {
    fd.append('capture_id', captureId)
  }
  fd.append('turn_id', turnId)


  if (audioBlob) {
    fd.append('format', format)
    fd.append('audio', audioBlob, `audio.${format}`)
  } else if (text) {
    fd.append('format', 'text')
    fd.append('user_message', text)
  }

  if (ttsConfig.engine) fd.append('tts_engine_name', ttsConfig.engine)
  if (ttsConfig.voice) fd.append('tts_voice_name', ttsConfig.voice)
  if (ttsConfig.apiKey) fd.append('tts_api_key', ttsConfig.apiKey)
  if (ttsConfig.baseUrl) fd.append('tts_base_url', ttsConfig.baseUrl)
  if (ttsConfig.model) fd.append('tts_model', ttsConfig.model)

  if (sttConfig.engine) fd.append('stt_engine_name', sttConfig.engine)
  if (sttConfig.apiKey) fd.append('stt_api_key', sttConfig.apiKey)
  if (sttConfig.baseUrl) fd.append('stt_base_url', sttConfig.baseUrl)
  if (sttConfig.model) fd.append('stt_model', sttConfig.model)
  if (sttConfig.language) fd.append('stt_language', sttConfig.language)
  if (sttConfig.prompt) fd.append('stt_prompt', sttConfig.prompt)
  if (sttConfig.task) fd.append('stt_task', sttConfig.task)

  if (attachments && attachments.length > 0) {
    fd.append('attachments', JSON.stringify(attachments))
  }

  const analyticsMetadata = mergeRequestAnalyticsMetadata(
    metadata,
    buildStudioRequestAnalytics({ surface: 'voice' })
  )
  if (Object.keys(analyticsMetadata).length > 0) {
    fd.append('metadata', JSON.stringify(analyticsMetadata))
  }

  const response = await deps.fetchWithAuth('/conversation/voice/tts', {
    method: 'POST',
    body: fd,
    signal: signal || undefined,
  })
  await deps.ensureResponseOk(response, 'Voice request failed')
  return response
}

export async function streamGraphTestEvents(
  deps: StreamingOpsDeps,
  graph: PipelineGraph,
  inputData: Record<string, unknown>,
  userInput: string,
  onEvent: (event: SSEEvent) => void,
  sessionId: string | null = null
): Promise<void> {
  const response = await deps.fetchWithAuth(
    '/ephemeral/test-graph',
    {
      method: 'POST',
      body: JSON.stringify({
        graph,
        input_data: inputData,
        user_input: userInput,
        session_id: sessionId,
      }),
    },
    { json: true }
  )
  await deps.ensureResponseOk(response, 'Graph test failed')

  await consumeSSEStream(response, onEvent, {
    onParseError: (line) => {
      console.log('[SSE Parse Error]', line)
    },
  })
}

export async function streamGalleryQueryEvents(
  deps: StreamingOpsDeps,
  {
    aiInstanceId,
    sessionId,
    message,
    attachments,
    metadata,
    onEvent,
    signal,
  }: GalleryQueryParams
): Promise<void> {
  const requestMetadata = mergeRequestAnalyticsMetadata(
    metadata,
    buildStudioRequestAnalytics({ surface: 'gallery' })
  )
  const response = await deps.fetchWithAuth(
    '/ephemeral/run',
    {
      method: 'POST',
      body: JSON.stringify({
        ai_instance_id: aiInstanceId,
        session_id: sessionId,
        message,
        attachments,
        metadata: requestMetadata,
      }),
      signal,
    },
    { json: true }
  )
  await deps.ensureResponseOk(response, 'Gallery query failed')

  await consumeSSEStream(response, onEvent)
}

export async function subscribeViewportSessionEvents(
  deps: StreamingOpsDeps,
  sessionId: string,
  onEvent: (event: SSEEvent) => void,
  signal?: AbortSignal,
  ownerProfileId?: string | null,
  boundAiId?: string | null
): Promise<void> {
  const owner = typeof ownerProfileId === 'string' ? ownerProfileId.trim() : ''
  const boundAi = typeof boundAiId === 'string' ? boundAiId.trim() : ''
  const queryParams = new URLSearchParams()
  if (owner) queryParams.set('owner_id', owner)
  if (boundAi) queryParams.set('bound_ai_id', boundAi)
  const query = queryParams.size > 0 ? `?${queryParams.toString()}` : ''
  const response = await deps.fetchWithAuth(`/api/v1/viewport/sessions/${sessionId}/stream${query}`, {
    signal,
  })
  await deps.ensureResponseOk(response, 'Viewport stream failed')

  await consumeSSEStream(response, onEvent, { allowRawJsonLine: true })
}

export async function streamResumeFromCheckpointEvents(
  deps: StreamingOpsDeps,
  request: ResumeFromCheckpointRequest,
  onEvent: (event: SSEEvent) => void
): Promise<void> {
  const response = await deps.fetchWithAuth(
    '/conversation/resume',
    {
      method: 'POST',
      body: JSON.stringify(request),
    },
    { json: true }
  )
  await deps.ensureResponseOk(response, 'Resume failed')

  await consumeSSEStream(response, onEvent, {
    stopWhen: (event) => {
      const idleStatus =
        event.event === 'pipeline_status_update' &&
        isRecord(event.data) &&
        typeof event.data.status === 'string' &&
        event.data.status.trim().toLowerCase() === 'idle'

      return (
        event.event === 'pipeline_end' ||
        event.event === 'pipeline_complete' ||
        idleStatus ||
        event.event === 'pipeline_error'
      )
    },
  })
}

export async function streamBindingFill(
  deps: StreamingOpsDeps,
  request: BindingFillRequest,
  callbacks: BindingFillStreamCallbacks
): Promise<void> {
  try {
    const response = await deps.fetchWithAuth('/api/v1/binding/fill/stream', {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
      },
      body: JSON.stringify(request),
    })
    await deps.ensureResponseOk(response, 'Binding stream failed')

    await consumeSSEStream(
      response,
      (event) => {
        callbacks.onEvent?.(event)

        if (BINDING_TOKEN_EVENTS.has(event.event)) {
          const token = extractBindingToken(event.data)
          if (token !== null) {
            callbacks.onToken?.(token)
          }
        } else if (event.event === 'complete') {
          callbacks.onComplete(toBindingFillCompleteData(event.data))
        } else if (event.event === 'error') {
          callbacks.onError(extractBindingErrorMessage(event.data))
        }
      },
      {
        onParseError: (_line, error) => {
          console.warn('[BindingClient] SSE Parse error:', error)
        },
      }
    )
  } catch (error) {
    callbacks.onError(String(error))
  }
}
