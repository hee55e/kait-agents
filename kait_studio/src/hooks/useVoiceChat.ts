/**
 * useVoiceChat - 음성 대화 기능을 제공하는 훅
 *
 * 주요 기능:
 * - 마이크 녹음 (MediaRecorder)
 * - VAD (Voice Activity Detection) - 침묵 감지 자동 종료
 * - 연속 리스닝 모드 - 자동 재시작
 * - AI 인터럽트 - 사용자가 말하거나 Input하면 재생 중단
 * - STT → AI → TTS 파이프라인
 * - 오디오 스트리밍 재생
 */
import { useState, useCallback, useRef, useEffect } from 'react'
import useStore from '../stores/useStore'
import apiClient, { type VoiceSLOSummary } from '../api/client'
import type {
  VoiceAudioRenderNotObservedReason,
  VoiceObservationEvent,
  VoiceObservationFields,
  VoiceObservationTransport,
} from '../api/bindingVoice.contract'
import { buildStudioRequestAnalytics } from '../api/requestAnalytics'
import { parseTTSChunk } from '../components/chat/utils/ttsHelper'
import { decodeRealtimeTransportPayload } from '../utils/realtimeEventNormalizer'
import { buildRuntimeWebSocketUrl } from '../utils/runtimeOrigin'
import { useTranslation } from '../locales'
import {
  VoiceAudioRenderObserver,
  type VoiceAudioRenderObservationTerminal,
} from './voiceAudioRenderObserver'
import { RealtimeVoiceSession } from './realtimeVoiceSession'

// ============================================================
// Types & Interfaces
// ============================================================

/** Voice settings from store */
export interface VoiceSettings {
  continuousMode?: boolean
  /** Session-persistent realtime speech instead of the turn-based pipeline. */
  realtimeMode?: boolean
}

/** STT configuration */
export interface STTConfig {
  provider?: string
  language?: string
  prompt?: string
  task?: string
  [key: string]: unknown
}

/** TTS configuration */
export interface TTSConfig {
  provider?: string
  voice?: string
  [key: string]: unknown
}

/** Attachment type for voice messages */
export interface VoiceAttachment {
  type: string
  content_base64?: string
  mime_type?: string
  filename?: string
  [key: string]: unknown
}

/** Interrupt callback data */
export interface InterruptData {
  playedText: string
  allText: string
  wasInterrupted: boolean
  playedSentences: string[]
  allSentences: string[]
}

interface SegmentPlaybackTiming {
  startAt: number
  endAt: number
  durationMs: number
}

interface ActiveSegmentSnapshot {
  segmentId: string
  elapsedMs: number
  totalMs: number
}

interface VoiceRuntimeCleanupOptions {
  clearVisibleState?: boolean
}

interface QueuedAudioChunk {
  seq: number
  generation: number
  arrayBuffer: ArrayBuffer
  sentence: string | null
  segmentId: string | null
  segmentIsLast: boolean
}

interface DecodedAudioChunk {
  seq: number
  generation: number
  sentence: string | null
  segmentId: string | null
  segmentIsLast: boolean
  audioBuffer: AudioBuffer | null
}

interface VoicePlaybackObservationContext {
  captureId: string | null
  turnId: string | null
  playbackId: string | null
  transport: VoiceObservationTransport
}

type VoiceTransport = 'none' | 'http' | 'websocket'

/** Hook options */
export interface UseVoiceChatOptions {
  aiInstanceId?: string
  sessionId?: string
  onTranscript?: (text: string) => void
  onStreamEvent?: (event: { event?: string; data?: Record<string, unknown> }) => void
  onComplete?: (sessionId: string) => void
  onInterrupt?: (data: InterruptData) => void
}

/** Hook return type */
export interface UseVoiceChatReturn {
  // State
  isVoiceMode: boolean
  isListening: boolean
  isProcessing: boolean
  isSpeaking: boolean
  isSupported: boolean
  error: string | null
  continuousMode: boolean
  transportMode: VoiceTransport
  voiceSLO: VoiceSLOSummary | null
  liveTranscript: string
  realtimeMode: boolean

  // Actions
  toggleVoiceMode: () => void
  exitVoiceMode: () => boolean
  startListening: () => Promise<void>
  stopListening: () => void
  toggleListening: () => void
  sendText: (
    text: string,
    attachments?: VoiceAttachment[] | null,
    sessionIdOverride?: string | null
  ) => Promise<void>
  cancel: () => void
  interrupt: () => void
  stopAudioPlayback: () => void

  // TTS tracking
  getPlayedText: () => string
  getAllText: () => string
}

// ============================================================
// Constants
// ============================================================

// 오디오 청크 최소 바이트 (VAD 기준)
const MIN_AUDIO_BYTES = 5120
const PLAYBACK_LEAD_TIME = 0.08
const LATE_PLAYBACK_LEAD_TIME = 0.015
const PREDECODE_CONCURRENCY = 3
const TRANSCRIPT_TICK_MS = 80

// VAD Settings
const VAD_THRESHOLD = 0.015      // 음성 감지 임계값
const VAD_MS = 150              // 음성으로 인식하는 최소 시간
const SILENCE_MS = 1500         // 침묵으로 판단하는 시간 (1.5초)

const VAD_SAMPLE_INTERVAL_MS = 50 // 20Hz keeps the 150ms speech-onset threshold responsive without frame-rate polling

const SLO_POLL_INTERVAL_MS = 12000
const WS_CONNECT_TIMEOUT_MS = 3000
const WS_TURN_START_TIMEOUT_MS = 7000

// Server events a persistent realtime conversation projects onto the chat
// surface. Transport bookkeeping (started/stopped) and provider-side barge-in
// stay local to the session. `voice_input_transcript` is included because the
// provider opens a response before it finishes transcribing the user's speech,
// so the turn's `user_text` can be empty and the final transcript has to reach
// the surface on its own.
const REALTIME_SURFACE_EVENT_TYPES = new Set<string>([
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

const generateVoiceCorrelationId = (kind: 'capture' | 'turn'): string => {
  if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
    return crypto.randomUUID()
  }
  return `${kind}-${Date.now()}-${Math.random().toString(36).slice(2, 10)}`
}

const getVoiceWsUrl = (): string => buildRuntimeWebSocketUrl('/api/v1/conversation/voice/ws')

const decodeBase64ToBytes = (base64Payload: string): Uint8Array => {
  const binary = atob(base64Payload)
  const bytes = new Uint8Array(binary.length)
  for (let i = 0; i < binary.length; i += 1) {
    bytes[i] = binary.charCodeAt(i)
  }
  return bytes
}

const concatUint8Arrays = (chunks: Uint8Array[]): Uint8Array => {
  if (!chunks.length) return new Uint8Array(0)
  if (chunks.length === 1) return chunks[0]

  const totalLength = chunks.reduce((sum, chunk) => sum + chunk.length, 0)
  const merged = new Uint8Array(totalLength)
  let offset = 0
  for (const chunk of chunks) {
    merged.set(chunk, offset)
    offset += chunk.length
  }
  return merged
}

const concatTranscriptParts = (parts: string[]): string => parts.join('')

const buildTranscriptText = (parts: string[]): string => concatTranscriptParts(parts).trim()

const coerceEventText = (value: unknown): string => {
  if (typeof value === 'string') return value
  if (Array.isArray(value)) {
    const text = value
      .map((part) => {
        if (typeof part === 'string') return part
        if (part && typeof part === 'object' && 'text' in part) {
          const maybeText = (part as { text?: unknown }).text
          return typeof maybeText === 'string' ? maybeText : ''
        }
        return ''
      })
      .join('')
    return text
  }
  if (value && typeof value === 'object' && 'text' in value) {
    const maybeText = (value as { text?: unknown }).text
    return typeof maybeText === 'string' ? maybeText : ''
  }
  return ''
}

const resolveInterruptedAckFromEvent = (
  data: Record<string, unknown>
): { playedText: string; allText: string } => {
  const playedText = String(
    data.partial_text ||
    coerceEventText(data.final_response) ||
    ''
  )
  const allText = String(data.total_text || playedText || '')
  return { playedText, allText }
}

const isInterruptedErrorCategory = (data: Record<string, unknown>): boolean => {
  const reasonCategory = String(data.reason_category || '').trim().toLowerCase()
  if (reasonCategory === 'error') return true

  const reason = String(data.reason || '').trim().toLowerCase()
  if (!reason) return false
  return (
    reason.includes('error') ||
    reason.includes('timeout') ||
    reason.includes('failed') ||
    reason.includes('exception')
  )
}

const readNestedString = (value: unknown, keys: string[]): string => {
  if (!value || typeof value !== 'object') return ''
  const record = value as Record<string, unknown>
  for (const key of keys) {
    const candidate = record[key]
    if (typeof candidate === 'string' && candidate.trim()) return candidate
  }
  return ''
}

const resolveVoiceTerminalErrorMessage = (
  data: Record<string, unknown>,
  fallback: string
): string => {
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

const isMicrophoneDeviceMissingError = (error: { name?: string }): boolean => (
  error.name === 'NotFoundError' || error.name === 'DevicesNotFoundError'
)

const isMicrophonePermissionError = (error: { name?: string }): boolean => (
  error.name === 'NotAllowedError' ||
  error.name === 'PermissionDeniedError' ||
  error.name === 'SecurityError'
)

// ============================================================
// Hook Implementation
// ============================================================

export function useVoiceChat({
  aiInstanceId,
  sessionId,
  onTranscript,
  onStreamEvent,
  onComplete,
  onInterrupt,
}: UseVoiceChatOptions = {}): UseVoiceChatReturn {
  const { t } = useTranslation()

  // Store에서 Settings 가져오기
  const voiceSettings = useStore((state) => state.voiceSettings as VoiceSettings | undefined)
  const getSttConfig = useStore((state) => state.getSttConfig as unknown as (() => STTConfig) | undefined)
  const getTtsConfig = useStore((state) => state.getTtsConfig as unknown as (() => TTSConfig) | undefined)

  // 상태
  const [isVoiceMode, setIsVoiceMode] = useState(false)
  const [isListening, setIsListening] = useState(false)
  const [isProcessing, setIsProcessing] = useState(false)
  const [isSpeaking, setIsSpeaking] = useState(false)
  const [isSupported, setIsSupported] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const [transportMode, setTransportMode] = useState<VoiceTransport>('none')
  const [voiceSLO, setVoiceSLO] = useState<VoiceSLOSummary | null>(null)
  const [liveTranscript, setLiveTranscript] = useState('')

  // Refs
  const mediaRecorderRef = useRef<MediaRecorder | null>(null)
  const mediaStreamRef = useRef<MediaStream | null>(null)
  const audioChunksRef = useRef<Blob[]>([])
  const abortControllerRef = useRef<AbortController | null>(null)
  const continuousModeRef = useRef<boolean>(voiceSettings?.continuousMode ?? true)
  const isVoiceModeRef = useRef<boolean>(false)
  const microphoneUnavailableRef = useRef<boolean>(false)
  const startListeningInFlightRef = useRef<boolean>(false)
  const captureGenerationRef = useRef<number>(0)
  const skipNextRecorderSubmitRef = useRef<boolean>(false)
  const requestSeqRef = useRef<number>(0)
  const textTurnInFlightRef = useRef<boolean>(false)
  const provisionalSessionIdRef = useRef<string | null>(null)
  const voiceModeStartTimerRef = useRef<number | null>(null)
  const restartListeningTimerRef = useRef<number | null>(null)
  const currentCaptureIdRef = useRef<string | null>(null)

  // VAD refs
  const vadContextRef = useRef<AudioContext | null>(null)
  const analyserRef = useRef<AnalyserNode | null>(null)
  const vadTimerRef = useRef<ReturnType<typeof setInterval> | null>(null)
  const speechDetectedRef = useRef<boolean>(false)

  // Playback refs
  const playbackContextRef = useRef<AudioContext | null>(null)
  const playbackQueueRef = useRef<Promise<void>>(Promise.resolve())
  const nextPlaybackTimeRef = useRef<number>(0)
  const activeSourcesRef = useRef<Set<AudioBufferSourceNode>>(new Set())
  const playbackGenerationRef = useRef<number>(0)
  const decodeQueueRef = useRef<QueuedAudioChunk[]>([])
  const decodedChunkMapRef = useRef<Map<number, DecodedAudioChunk>>(new Map())
  const segmentAudioChunkMapRef = useRef<Map<string, Uint8Array[]>>(new Map())
  const decodeInFlightCountRef = useRef<number>(0)
  const decodeSeqRef = useRef<number>(0)
  const scheduleSeqRef = useRef<number>(0)
  const receivedChunkSeqRef = useRef<number>(0)
  const startDecodeWorkersRef = useRef<(() => void) | null>(null)
  const pendingStreamRef = useRef<boolean>(false)
  const isInterruptedRef = useRef<boolean>(false)  // 인터럽트 플래그 - 큐 실행 차단용
  const playbackIdRef = useRef<string | null>(null)
  const playedSegmentIdsRef = useRef<Set<string>>(new Set())
  const seenSentenceSegmentIdsRef = useRef<Set<string>>(new Set())
  const segmentTimingsRef = useRef<Map<string, SegmentPlaybackTiming>>(new Map())
  const framedChunkRemainderRef = useRef<Uint8Array>(new Uint8Array(0))
  const activeVoiceSocketRef = useRef<WebSocket | null>(null)
  const activeVoiceTurnIdRef = useRef<string | null>(null)

  const interruptedVoiceTurnIdRef = useRef<string | null>(null)
  const activeVoiceCaptureIdRef = useRef<string | null>(null)
  const activeVoiceTransportRef = useRef<VoiceTransport>('none')
  const audioRenderObserverRef = useRef<VoiceAudioRenderObserver | null>(null)
  const interruptAckResolverRef = useRef<((value: { playedText: string; allText: string } | null) => void) | null>(
    null
  )

  // TTS 재생 추적 (인터럽트 시 재생된 텍스트 파악용)
  const playedSentencesRef = useRef<string[]>([])
  const allSentencesRef = useRef<string[]>([])  // 수신한 모든 문장
  const segmentTextByIdRef = useRef<Map<string, string>>(new Map())
  const segmentOrderRef = useRef<string[]>([])
  const transcriptTickerRef = useRef<number | null>(null)
  const lastPublishedTranscriptRef = useRef<string>('')
  const missingSegmentMetadataCountRef = useRef<number>(0)

  // 연속 모드 재시작 대기 플래그
  const pendingRestartRef = useRef<boolean>(false)
  // startListening 함수 참조 (effect에서 사용)
  const startListeningRef = useRef<(() => Promise<void>) | null>(null)
  // Session-persistent realtime transport (opt-in through voiceSettings.realtimeMode).
  const realtimeSessionRef = useRef<RealtimeVoiceSession | null>(null)
  const realtimeModeRef = useRef<boolean>(voiceSettings?.realtimeMode ?? false)
  const startRealtimeSessionRef = useRef<(() => Promise<void>) | null>(null)


  const armContinuousListeningRestart = useCallback(() => {
    if (restartListeningTimerRef.current !== null) return

    const attemptRestart = () => {
      restartListeningTimerRef.current = null
      if (!pendingRestartRef.current) return

      if (
        !continuousModeRef.current ||
        !isVoiceModeRef.current ||
        microphoneUnavailableRef.current
      ) {
        pendingRestartRef.current = false
        return
      }

      const socketActive = Boolean(
        activeVoiceSocketRef.current &&
        activeVoiceSocketRef.current.readyState <= WebSocket.OPEN
      )
      const recorderActive = mediaRecorderRef.current?.state === 'recording'
      const playbackActive = pendingStreamRef.current || activeSourcesRef.current.size > 0
      if (abortControllerRef.current || socketActive || recorderActive || playbackActive) {
        // Terminal/playback drain can finish without another React state transition.
        // Keep the explicit handshake armed instead of losing the second-turn restart.
        restartListeningTimerRef.current = window.setTimeout(attemptRestart, 100)
        return
      }

      pendingRestartRef.current = false
      console.log('[useVoiceChat] Continuous mode - restarting listening')
      void startListeningRef.current?.()
    }

    restartListeningTimerRef.current = window.setTimeout(attemptRestart, 300)
  }, [])

  const emitVoiceStreamEvent = useCallback((event: string, data: Record<string, unknown>) => {
    if (!onStreamEvent) return
    try {
      onStreamEvent({ event, data })
    } catch (streamErr) {
      console.warn('[useVoiceChat] onStreamEvent callback failed:', streamErr)
    }
  }, [onStreamEvent])

  const resetRealtimeUiState = useCallback(() => {
    setIsListening(false)
    setIsSpeaking(false)
    setIsProcessing(false)
    setTransportMode('none')
  }, [])

  const stopRealtimeSession = useCallback(() => {
    const session = realtimeSessionRef.current
    if (!session) return
    try {
      session.stop()
    } catch {
      // Ignore teardown errors
    }
    if (realtimeSessionRef.current === session) {
      realtimeSessionRef.current = null
    }
    resetRealtimeUiState()
  }, [resetRealtimeUiState])

  // Session-persistent realtime conversation. One socket and one provider
  // session stay open; the server owns turn boundaries and projects each
  // response as a turn, so the same chat projection receives the events.
  const startRealtimeSession = useCallback(async () => {
    if (!aiInstanceId) {
      const message = t('voiceChat.errors.aiInstanceMissing')
      console.warn('[useVoiceChat] Missing AI instance ID')
      setError(message)
      return
    }
    const token = apiClient.getToken()
    if (!token) {
      setError(t('voiceChat.errors.authTokenMissing'))
      return
    }
    if (realtimeSessionRef.current) return

    setError(null)
    setTransportMode('websocket')

    const session = new RealtimeVoiceSession({
      wsUrl: getVoiceWsUrl(),
      token,
      aiInstanceId,
      sessionId: provisionalSessionIdRef.current || sessionId || null,
      captureId: generateVoiceCorrelationId('capture'),
      onEvent: (event, data) => {
        if (typeof data.session_id === 'string' && data.session_id) {
          provisionalSessionIdRef.current = data.session_id
        }
        if (event === 'voice_turn_started') {
          setIsProcessing(true)
        } else if (
          event === 'voice_turn_completed' ||
          event === 'voice_turn_cancelled' ||
          event === 'voice_turn_interrupted'
        ) {
          setIsProcessing(false)
        }
        if (REALTIME_SURFACE_EVENT_TYPES.has(event)) {
          emitVoiceStreamEvent(event, data)
        }
      },
      onError: (message) => {
        setError(message)
      },
      onListeningChange: (listening) => {
        setIsListening(listening)
      },
      onSpeakingChange: (speaking) => {
        setIsSpeaking(speaking)
      },
      onClosed: () => {
        if (realtimeSessionRef.current === session) {
          realtimeSessionRef.current = null
        }
        resetRealtimeUiState()
      },
    })
    realtimeSessionRef.current = session

    try {
      await session.start()
    } catch (err) {
      if (realtimeSessionRef.current === session) {
        realtimeSessionRef.current = null
      }
      resetRealtimeUiState()
      const message = (err as Error)?.message || t('voiceChat.errors.microphoneAccessError')
      setError(message)
    }
  }, [aiInstanceId, sessionId, emitVoiceStreamEvent, resetRealtimeUiState, t])

  startRealtimeSessionRef.current = startRealtimeSession

  useEffect(() => {
    realtimeModeRef.current = voiceSettings?.realtimeMode ?? false
  }, [voiceSettings?.realtimeMode])

  const emitClientVoiceObservation = useCallback((
    event: VoiceObservationEvent,
    fields?: VoiceObservationFields,
    contextOverride?: VoicePlaybackObservationContext
  ) => {
    const transport = contextOverride?.transport ?? activeVoiceTransportRef.current
    if (transport !== 'http' && transport !== 'websocket') return

    const clientMonotonicMs = typeof performance !== 'undefined' && typeof performance.now === 'function'
      ? performance.now()
      : Date.now()
    const clientTimeOriginMs = typeof performance !== 'undefined' && Number.isFinite(performance.timeOrigin)
      ? performance.timeOrigin
      : Math.max(0, Date.now() - clientMonotonicMs)

    void apiClient.sendVoiceObservation({
      event,
      capture_id: contextOverride ? contextOverride.captureId : activeVoiceCaptureIdRef.current,
      turn_id: contextOverride ? contextOverride.turnId : activeVoiceTurnIdRef.current,
      playback_id: contextOverride ? contextOverride.playbackId : playbackIdRef.current,
      transport,
      client_monotonic_ms: clientMonotonicMs,
      client_time_origin_ms: clientTimeOriginMs,
      fields,
    }).catch((observationError) => {
      console.debug('[useVoiceChat] Voice observation delivery failed:', observationError)
    })
  }, [])

  const emitAudioRenderTerminal = useCallback((
    context: VoicePlaybackObservationContext,
    terminal: VoiceAudioRenderObservationTerminal
  ) => {
    if (terminal.observed) {
      emitClientVoiceObservation('client.audio_render.observed', {
        observer_kind: terminal.observerKind,
        peak: terminal.peak,
        elapsed_ms: terminal.elapsedMs,
      }, context)
      return
    }
    emitClientVoiceObservation('client.audio_render.not_observed', {
      reason: terminal.reason,
      elapsed_ms: terminal.elapsedMs,
    }, context)
  }, [emitClientVoiceObservation])

  const replaceAudioRenderObserver = useCallback((context: VoicePlaybackObservationContext) => {
    audioRenderObserverRef.current?.finalize('context_replaced')
    const observer = new VoiceAudioRenderObserver({
      onTerminal: (terminal) => {
        if (audioRenderObserverRef.current === observer) {
          audioRenderObserverRef.current = null
        }
        emitAudioRenderTerminal(context, terminal)
      },
    })
    audioRenderObserverRef.current = observer
  }, [emitAudioRenderTerminal])

  const finalizeAudioRenderObserver = useCallback((reason?: VoiceAudioRenderNotObservedReason) => {
    audioRenderObserverRef.current?.finalize(reason)
  }, [])

  const publishTranscript = useCallback((text: string) => {
    setLiveTranscript(text)
    onTranscript?.(text)

    const transcript = text.trim()
    const activeTurnId = activeVoiceTurnIdRef.current
    if (!transcript || !activeTurnId) return
    emitVoiceStreamEvent('voice_transcript', {
      turn_id: activeTurnId,
      session_id: provisionalSessionIdRef.current || sessionId || undefined,
      ai_instance_id: aiInstanceId || undefined,
      playback_id: playbackIdRef.current || undefined,
      text: transcript,
    })
  }, [aiInstanceId, emitVoiceStreamEvent, onTranscript, sessionId])

  const publishTranscriptIfChanged = useCallback((text: string) => {
    const normalized = text.trim()
    if (lastPublishedTranscriptRef.current === normalized) return
    lastPublishedTranscriptRef.current = normalized
    publishTranscript(normalized)
  }, [publishTranscript])

  const clearVoiceStartTimers = useCallback(() => {
    if (voiceModeStartTimerRef.current !== null) {
      window.clearTimeout(voiceModeStartTimerRef.current)
      voiceModeStartTimerRef.current = null
    }
    if (restartListeningTimerRef.current !== null) {
      window.clearTimeout(restartListeningTimerRef.current)
      restartListeningTimerRef.current = null
    }
  }, [])

  // 연속 모드 업데이트
  useEffect(() => {
    continuousModeRef.current = voiceSettings?.continuousMode ?? true
  }, [voiceSettings?.continuousMode])

  // Keep provisional voice session aligned with chat session selection.
  useEffect(() => {
    if (!sessionId) return
    provisionalSessionIdRef.current = sessionId
  }, [sessionId])

  // isVoiceMode ref 동기화
  useEffect(() => {
    isVoiceModeRef.current = isVoiceMode
  }, [isVoiceMode])

  // 연속 모드: 성공한 턴이 terminal + playback drain에 도달한 뒤 재청취한다.
  // pending 플래그는 실제 restart timer를 arm하기 전에는 지우지 않는다.
  useEffect(() => {
    if (
      pendingRestartRef.current &&
      !isSpeaking &&
      !isListening &&
      !isProcessing
    ) {
      armContinuousListeningRestart()
    }
  }, [armContinuousListeningRestart, isSpeaking, isListening, isProcessing])

  useEffect(() => {
    const mediaDevices = typeof navigator !== 'undefined' ? navigator.mediaDevices : null
    if (!mediaDevices?.addEventListener) return undefined

    const handleDeviceChange = () => {
      // A missing-device result is environment state, not a permanent capability failure.
      // Clear the fail-closed guard when the OS/browser reports a device topology change.
      microphoneUnavailableRef.current = false
    }

    mediaDevices.addEventListener('devicechange', handleDeviceChange)
    return () => {
      mediaDevices.removeEventListener('devicechange', handleDeviceChange)
    }
  }, [])

  // 브라우저 지원 체크
  useEffect(() => {
    const checkSupport = () => {
      if (typeof window === 'undefined') {
        setIsSupported(false)
        setError(t('voiceChat.errors.browserEnvUnavailable'))
        return
      }

      const isLocalhost = ['localhost', '127.0.0.1'].includes(window.location.hostname)
      const isSecure = window.isSecureContext || isLocalhost

      if (!isSecure) {
        setIsSupported(false)
        setError(t('voiceChat.errors.httpsRequired'))
        return
      }

      const hasGetUserMedia = !!(
        navigator.mediaDevices?.getUserMedia ||
        (navigator as Navigator & { getUserMedia?: unknown }).getUserMedia ||
        (navigator as Navigator & { webkitGetUserMedia?: unknown }).webkitGetUserMedia
      )

      if (!hasGetUserMedia) {
        setIsSupported(false)
        setError(t('voiceChat.errors.microphoneApiUnsupported'))
        return
      }

      if (typeof window.MediaRecorder === 'undefined') {
        setIsSupported(false)
        setError(t('voiceChat.errors.mediaRecorderUnsupported'))
        return
      }

      setIsSupported(true)
      setError(null)
    }

    checkSupport()
  }, [t])

  // Stop recording (내부용)
  const stopListeningInternal = useCallback(() => {
    if (mediaRecorderRef.current?.state === 'recording') {
      try {
        mediaRecorderRef.current.stop()
      } catch {
        // Ignore errors
      }
    }
    setIsListening(false)
  }, [])

  // VAD Settings
  const setupVAD = useCallback(async (stream: MediaStream): Promise<void> => {
    try {
      const AudioCtx = window.AudioContext || (window as Window & { webkitAudioContext?: typeof AudioContext }).webkitAudioContext
      if (!AudioCtx) {
        throw new Error('AudioContext not supported')
      }

      const audioCtx = new AudioCtx()
      vadContextRef.current = audioCtx
      if (audioCtx.state === 'suspended') {
        await audioCtx.resume()
      }
      if (audioCtx.state !== 'running') {
        throw new Error(`AudioContext is ${audioCtx.state}`)
      }

      const source = audioCtx.createMediaStreamSource(stream)
      const analyser = audioCtx.createAnalyser()
      analyser.fftSize = 2048
      analyserRef.current = analyser
      source.connect(analyser)
      speechDetectedRef.current = false

      let aboveSince: number | null = null
      let lastSpeechTime: number | null = null

      vadTimerRef.current = setInterval(() => {
        if (!analyserRef.current) return

        const timeDomain = new Uint8Array(analyserRef.current.fftSize)
        analyserRef.current.getByteTimeDomainData(timeDomain)

        let sum = 0
        for (let i = 0; i < timeDomain.length; i++) {
          const v = (timeDomain[i] - 128) / 128
          sum += v * v
        }
        const rms = Math.sqrt(sum / timeDomain.length)
        const now = Date.now()

        if (rms > VAD_THRESHOLD) {
          if (!aboveSince) aboveSince = now
          if (now - aboveSince > VAD_MS) {
            speechDetectedRef.current = true
            lastSpeechTime = now
          }
        } else {
          aboveSince = null
          // 음성 감지 후 침묵이 일정 시간 지속되면 자동 종료
          if (speechDetectedRef.current && lastSpeechTime && now - lastSpeechTime > SILENCE_MS) {
            console.log('[useVoiceChat] Silence detected - auto stop recording')
            stopListeningInternal()
          }
        }
      }, VAD_SAMPLE_INTERVAL_MS)
    } catch (err) {
      console.warn('[useVoiceChat] VAD setup failed:', err)
      if (vadTimerRef.current) {
        clearInterval(vadTimerRef.current)
        vadTimerRef.current = null
      }
      if (vadContextRef.current?.state !== 'closed') {
        try {
          await vadContextRef.current?.close()
        } catch {
          // Ignore cleanup errors after VAD admission failure.
        }
      }
      vadContextRef.current = null
      analyserRef.current = null
      speechDetectedRef.current = false
      throw err
    }
  }, [stopListeningInternal])

  // VAD 정리
  const teardownVAD = useCallback(() => {
    if (vadTimerRef.current) {
      clearInterval(vadTimerRef.current)
      vadTimerRef.current = null
    }
    speechDetectedRef.current = false

    if (vadContextRef.current?.state !== 'closed') {
      try {
        vadContextRef.current?.close()
      } catch {
        // Ignore errors
      }
    }
    vadContextRef.current = null
    analyserRef.current = null
  }, [])

  // 오디오 재생 컨텍스트 준비
  const ensurePlaybackContext = useCallback(async (): Promise<AudioContext> => {
    const AudioCtx = window.AudioContext || (window as Window & { webkitAudioContext?: typeof AudioContext }).webkitAudioContext
    if (!AudioCtx) {
      throw new Error('AudioContext not supported')
    }

    // Context가 없거나 closed 상태면 새로 Create. A render observer is prepared
    // before the first TTS source is attached, so a stale closed context from an
    // earlier playback lifecycle must not terminalize that source-less observer.
    // Once attached, the observer itself owns context_closed/context_replaced.
    if (!playbackContextRef.current || playbackContextRef.current.state === 'closed') {
      playbackContextRef.current = new AudioCtx()
      nextPlaybackTimeRef.current = playbackContextRef.current.currentTime
    }

    if (playbackContextRef.current.state === 'suspended') {
      await playbackContextRef.current.resume()
    }

    return playbackContextRef.current
  }, [])

  const resetPlaybackSchedulingState = useCallback((invalidateGeneration: boolean = true) => {
    if (invalidateGeneration) {
      playbackGenerationRef.current += 1
    }
    decodeQueueRef.current = []
    decodedChunkMapRef.current.clear()
    segmentAudioChunkMapRef.current.clear()
    decodeInFlightCountRef.current = 0
    decodeSeqRef.current = 0
    scheduleSeqRef.current = 0
    receivedChunkSeqRef.current = 0
    playbackQueueRef.current = Promise.resolve()
    if (playbackContextRef.current) {
      nextPlaybackTimeRef.current = playbackContextRef.current.currentTime
    }
  }, [])

  const flushDecodedChunks = useCallback(async (targetGeneration: number) => {
    playbackQueueRef.current = playbackQueueRef.current
      .catch(() => { })
      .then(async () => {
        if (isInterruptedRef.current || targetGeneration !== playbackGenerationRef.current) {
          return
        }

        const ctx = await ensurePlaybackContext()
        if (isInterruptedRef.current || targetGeneration !== playbackGenerationRef.current) {
          return
        }

        while (!isInterruptedRef.current && targetGeneration === playbackGenerationRef.current) {
          const seq = scheduleSeqRef.current
          const decoded = decodedChunkMapRef.current.get(seq)
          if (!decoded) break

          decodedChunkMapRef.current.delete(seq)
          scheduleSeqRef.current = seq + 1

          if (!decoded.audioBuffer) {
            continue
          }

          const { audioBuffer, sentence, segmentId, segmentIsLast } = decoded
          const now = ctx.currentTime
          const nextStart = nextPlaybackTimeRef.current
          const lateBy = now - nextStart
          // 디코딩이 늦어진 구간에서는 추가 lead time을 최소화해 gap 확장을 막는다.
          const dynamicLead = lateBy > 0.01 ? LATE_PLAYBACK_LEAD_TIME : PLAYBACK_LEAD_TIME
          const startAt = Math.max(nextStart, now + dynamicLead)

          const source = ctx.createBufferSource()
          source.buffer = audioBuffer
          source.connect(ctx.destination)
          audioRenderObserverRef.current?.attachSource(source, ctx, startAt)

          source.onended = () => {
            activeSourcesRef.current.delete(source)
            if (segmentId) {
              if (segmentIsLast) {
                segmentTimingsRef.current.delete(segmentId)
              }
              if (!isInterruptedRef.current && segmentIsLast) {
                playedSegmentIdsRef.current.add(segmentId)
              }
            }
            if (sentence && (!segmentId || segmentIsLast) && !isInterruptedRef.current) {
              playedSentencesRef.current.push(sentence)
              publishTranscriptIfChanged(buildTranscriptText(playedSentencesRef.current))
            }
            if (!pendingStreamRef.current && activeSourcesRef.current.size === 0) {
              setIsSpeaking(false)
            }
          }

          activeSourcesRef.current.add(source)
          source.start(startAt)
          emitClientVoiceObservation('client.audio_segment.scheduled', {
            schedule_seq: seq,
            duration_ms: audioBuffer.duration * 1000,
            start_at_context_s: startAt,
            current_context_s: now,
            lead_ms: Math.max(0, (startAt - now) * 1000),
            segment_is_last: segmentIsLast,
          })
          if (segmentId) {
            const segmentEnd = startAt + audioBuffer.duration
            const existing = segmentTimingsRef.current.get(segmentId)
            if (existing) {
              const mergedStart = Math.min(existing.startAt, startAt)
              const mergedEnd = Math.max(existing.endAt, segmentEnd)
              segmentTimingsRef.current.set(segmentId, {
                startAt: mergedStart,
                endAt: mergedEnd,
                durationMs: (mergedEnd - mergedStart) * 1000,
              })
            } else {
              segmentTimingsRef.current.set(segmentId, {
                startAt,
                endAt: segmentEnd,
                durationMs: audioBuffer.duration * 1000,
              })
            }
          }
          nextPlaybackTimeRef.current = startAt + audioBuffer.duration
        }
      })
      .catch((err) => {
        if (!isInterruptedRef.current) {
          console.error('[useVoiceChat] Audio scheduling error:', err)
        }
      })

    return playbackQueueRef.current
  }, [emitClientVoiceObservation, ensurePlaybackContext, publishTranscriptIfChanged])

  const startDecodeWorkers = useCallback(() => {
    const activeGeneration = playbackGenerationRef.current
    while (
      decodeInFlightCountRef.current < PREDECODE_CONCURRENCY &&
      decodeQueueRef.current.length > 0
    ) {
      const queued = decodeQueueRef.current.shift()
      if (!queued) break
      if (queued.generation !== activeGeneration || isInterruptedRef.current) {
        continue
      }

      decodeInFlightCountRef.current += 1

      void (async () => {
        try {
          if (queued.generation !== playbackGenerationRef.current || isInterruptedRef.current) {
            return
          }
          const ctx = await ensurePlaybackContext()
          const decodedAudioBuffer = await ctx.decodeAudioData(queued.arrayBuffer.slice(0))
          if (queued.generation !== playbackGenerationRef.current || isInterruptedRef.current) {
            return
          }
          emitClientVoiceObservation('client.audio_segment.decoded', {
            decode_seq: queued.seq,
            duration_ms: decodedAudioBuffer.duration * 1000,
            sample_rate: decodedAudioBuffer.sampleRate,
            channel_count: decodedAudioBuffer.numberOfChannels,
            segment_is_last: queued.segmentIsLast,
          })
          decodedChunkMapRef.current.set(queued.seq, {
            seq: queued.seq,
            generation: queued.generation,
            sentence: queued.sentence,
            segmentId: queued.segmentId,
            segmentIsLast: queued.segmentIsLast,
            audioBuffer: decodedAudioBuffer,
          })
        } catch (err) {
          if (queued.generation === playbackGenerationRef.current && !isInterruptedRef.current) {
            console.warn('[useVoiceChat] Audio decode failed, skipping chunk:', err)
            decodedChunkMapRef.current.set(queued.seq, {
              seq: queued.seq,
              generation: queued.generation,
              sentence: queued.sentence,
              segmentId: queued.segmentId,
              segmentIsLast: queued.segmentIsLast,
              audioBuffer: null,
            })
          }
        } finally {
          decodeInFlightCountRef.current = Math.max(0, decodeInFlightCountRef.current - 1)
          void flushDecodedChunks(queued.generation)
          startDecodeWorkersRef.current?.()
        }
      })()
    }
  }, [emitClientVoiceObservation, ensurePlaybackContext, flushDecodedChunks])

  startDecodeWorkersRef.current = startDecodeWorkers

  const enqueueAudioChunk = useCallback((
    arrayBuffer: ArrayBuffer,
    sentence: string | null = null,
    segmentId: string | null = null,
    segmentIsLast: boolean = true
  ) => {
    if (isInterruptedRef.current) return

    const generation = playbackGenerationRef.current
    const seq = decodeSeqRef.current
    decodeSeqRef.current += 1

    decodeQueueRef.current.push({
      seq,
      generation,
      arrayBuffer,
      sentence,
      segmentId,
      segmentIsLast,
    })
    startDecodeWorkersRef.current?.()
  }, [])

  const getActiveSegmentSnapshot = useCallback((): ActiveSegmentSnapshot | null => {
    const ctx = playbackContextRef.current
    if (!ctx) return null

    const now = ctx.currentTime
    for (const segmentId of segmentOrderRef.current) {
      const timing = segmentTimingsRef.current.get(segmentId)
      if (!timing) continue
      if (now >= timing.startAt && now < timing.endAt) {
        return {
          segmentId,
          elapsedMs: Math.max(0, (now - timing.startAt) * 1000),
          totalMs: timing.durationMs,
        }
      }
    }
    return null
  }, [])

  const getPlaybackSyncedTranscript = useCallback((): string => {
    const orderedSegmentIds = segmentOrderRef.current
    if (!orderedSegmentIds.length) {
      return buildTranscriptText(playedSentencesRef.current)
    }

    const active = getActiveSegmentSnapshot()
    const now = playbackContextRef.current?.currentTime ?? 0
    const playedSet = playedSegmentIdsRef.current
    const parts: string[] = []

    for (const segmentId of orderedSegmentIds) {
      const sentence = segmentTextByIdRef.current.get(segmentId) || ''
      if (!sentence) {
        continue
      }

      const timing = segmentTimingsRef.current.get(segmentId)
      const elapsedByClock = Boolean(timing && now >= (timing.endAt - 0.002))

      if (playedSet.has(segmentId) || elapsedByClock) {
        parts.push(sentence)
        continue
      }

      if (active?.segmentId === segmentId) {
        const ratio =
          active.totalMs > 0
            ? Math.max(0, Math.min(1, active.elapsedMs / active.totalMs))
            : 0
        const chars = Math.max(0, Math.min(sentence.length, Math.floor(sentence.length * ratio)))
        if (chars > 0) {
          parts.push(sentence.slice(0, chars))
        }
      }
      break
    }

    return buildTranscriptText(parts)
  }, [getActiveSegmentSnapshot])

  const syncTranscriptToPlayback = useCallback(() => {
    if (isInterruptedRef.current) return
    publishTranscriptIfChanged(getPlaybackSyncedTranscript())
  }, [getPlaybackSyncedTranscript, publishTranscriptIfChanged])

  const stopTranscriptTicker = useCallback(() => {
    if (transcriptTickerRef.current !== null) {
      window.clearInterval(transcriptTickerRef.current)
      transcriptTickerRef.current = null
    }
  }, [])

  const startTranscriptTicker = useCallback(() => {
    stopTranscriptTicker()
    transcriptTickerRef.current = window.setInterval(() => {
      syncTranscriptToPlayback()
    }, TRANSCRIPT_TICK_MS)
  }, [stopTranscriptTicker, syncTranscriptToPlayback])

  const waitForPlaybackDrain = useCallback(async (timeoutMs: number = 15000): Promise<void> => {
    const startedAt = Date.now()
    while (activeSourcesRef.current.size > 0) {
      if (Date.now() - startedAt >= timeoutMs) {
        const ctx = playbackContextRef.current
        const remainingMs = ctx
          ? Math.max(0, (nextPlaybackTimeRef.current - ctx.currentTime) * 1000)
          : null
        console.warn('[useVoiceChat] waitForPlaybackDrain timeout', {
          timeoutMs,
          activeSources: activeSourcesRef.current.size,
          remainingMs,
        })
        break
      }
      await new Promise<void>((resolve) => {
        window.setTimeout(resolve, 20)
      })
    }
  }, [])

  const estimateRemainingPlaybackMs = useCallback((): number => {
    const ctx = playbackContextRef.current
    if (!ctx) return 0
    return Math.max(0, (nextPlaybackTimeRef.current - ctx.currentTime) * 1000)
  }, [])

  const waitForDecodeSchedulingDrain = useCallback(async (
    generation: number,
    timeoutMs: number = 60000
  ): Promise<void> => {
    const startedAt = Date.now()
    while (generation === playbackGenerationRef.current) {
      const hasPendingDecode =
        decodeQueueRef.current.length > 0 ||
        decodeInFlightCountRef.current > 0 ||
        decodedChunkMapRef.current.size > 0 ||
        scheduleSeqRef.current < decodeSeqRef.current
      if (!hasPendingDecode) {
        break
      }
      if (Date.now() - startedAt >= timeoutMs) {
        console.warn('[useVoiceChat] waitForDecodeSchedulingDrain timeout', {
          timeoutMs,
          generation,
          decodeQueueSize: decodeQueueRef.current.length,
          decodeInFlight: decodeInFlightCountRef.current,
          decodedMapSize: decodedChunkMapRef.current.size,
          scheduleSeq: scheduleSeqRef.current,
          decodeSeq: decodeSeqRef.current,
        })
        break
      }
      await new Promise<void>((resolve) => {
        window.setTimeout(resolve, 20)
      })
    }
  }, [])

  const buildPlaybackAckPayload = useCallback(() => {
    const playbackId = playbackIdRef.current
    if (!playbackId) return null

    const active = getActiveSegmentSnapshot()
    return {
      playbackId,
      playedSegmentIds: Array.from(playedSegmentIdsRef.current),
      activeSegmentId: active?.segmentId ?? null,
      activeElapsedMs: active?.elapsedMs ?? null,
      activeTotalMs: active?.totalMs ?? null,
    }
  }, [getActiveSegmentSnapshot])

  const resolveInterruptWithPlaybackAck = useCallback(async (
    payload: {
      playbackId: string
      playedSegmentIds: string[]
      activeSegmentId: string | null
      activeElapsedMs: number | null
      activeTotalMs: number | null
    }
  ): Promise<{ playedText: string; allText: string } | null> => {
    try {
      const ack = await apiClient.resolveVoicePlaybackAck(payload)
      return {
        playedText: ack.partial_text || '',
        allText: ack.total_text || '',
      }
    } catch (err) {
      console.warn('[useVoiceChat] Playback ACK sync failed:', err)
      return null
    }
  }, [])

  const preparePlaybackTracking = useCallback(() => {
    resetPlaybackSchedulingState(true)
    playedSentencesRef.current = []
    allSentencesRef.current = []
    segmentTextByIdRef.current.clear()
    segmentOrderRef.current = []
    playedSegmentIdsRef.current.clear()
    seenSentenceSegmentIdsRef.current.clear()
    segmentTimingsRef.current.clear()
    segmentAudioChunkMapRef.current.clear()
    framedChunkRemainderRef.current = new Uint8Array(0)
    isInterruptedRef.current = false
    pendingStreamRef.current = true
    missingSegmentMetadataCountRef.current = 0
    lastPublishedTranscriptRef.current = ''
    setIsSpeaking(true)
    publishTranscript('')
    startTranscriptTicker()
  }, [publishTranscript, resetPlaybackSchedulingState, startTranscriptTicker])

  const finalizePlaybackTracking = useCallback(async () => {
    const generation = playbackGenerationRef.current
    await waitForDecodeSchedulingDrain(generation, isInterruptedRef.current ? 500 : 60000)
    await playbackQueueRef.current
    pendingStreamRef.current = false
    const remainingMs = estimateRemainingPlaybackMs()
    const drainTimeoutMs = isInterruptedRef.current
      ? 500
      : Math.max(15000, Math.min(180000, Math.ceil(remainingMs + 10000)))
    await waitForPlaybackDrain(drainTimeoutMs)
    if (!isInterruptedRef.current) {
      const finalText = buildTranscriptText(allSentencesRef.current)
      if (finalText) {
        publishTranscriptIfChanged(finalText)
      }
    }
    syncTranscriptToPlayback()
    stopTranscriptTicker()
    setIsSpeaking(false)
    finalizeAudioRenderObserver(isInterruptedRef.current ? 'interrupted' : undefined)
    if (missingSegmentMetadataCountRef.current > 0) {
      console.warn('[useVoiceChat] Missing segment metadata detected during turn', {
        count: missingSegmentMetadataCountRef.current,
      })
    }
  }, [
    publishTranscriptIfChanged,
    stopTranscriptTicker,
    syncTranscriptToPlayback,
    estimateRemainingPlaybackMs,
    waitForDecodeSchedulingDrain,
    waitForPlaybackDrain,
    finalizeAudioRenderObserver,
  ])

  const consumeFramedAudioPayload = useCallback(
    (incoming: Uint8Array) => {
      if (!incoming.length) return

      const previous = framedChunkRemainderRef.current
      const merged = new Uint8Array(previous.length + incoming.length)
      merged.set(previous, 0)
      merged.set(incoming, previous.length)

      let cursor = 0
      while (cursor + 4 <= merged.length) {
        const view = new DataView(merged.buffer, merged.byteOffset + cursor, 4)
        const chunkLength = view.getUint32(0, false)

        if (chunkLength <= 0) {
          cursor += 4
          continue
        }

        if (cursor + 4 + chunkLength > merged.length) {
          break
        }

        const chunkData = merged.slice(cursor + 4, cursor + 4 + chunkLength)
        cursor += 4 + chunkLength

        const { sentence, audioData, metadata } = parseTTSChunk(chunkData)
        const segmentId = typeof metadata.segmentId === 'string' ? metadata.segmentId : null
        const segmentIsLast = metadata.chunkLast === true
        const receivedChunkIndex = receivedChunkSeqRef.current
        receivedChunkSeqRef.current += 1
        emitClientVoiceObservation('client.audio_chunk.received', {
          chunk_bytes: audioData.byteLength,
          chunk_index: receivedChunkIndex,
          segment_is_last: segmentIsLast,
        })
        if (!segmentId) {
          missingSegmentMetadataCountRef.current += 1
        }
        if (sentence) {
          if (segmentId) {
            if (!segmentTextByIdRef.current.has(segmentId)) {
              segmentOrderRef.current.push(segmentId)
            }
            segmentTextByIdRef.current.set(segmentId, sentence)
            if (!seenSentenceSegmentIdsRef.current.has(segmentId)) {
              seenSentenceSegmentIdsRef.current.add(segmentId)
              allSentencesRef.current.push(sentence)
            }
          } else {
            allSentencesRef.current.push(sentence)
          }
        }

        if (segmentId) {
          const queuedChunks = segmentAudioChunkMapRef.current.get(segmentId) || []
          queuedChunks.push(audioData.slice())
          segmentAudioChunkMapRef.current.set(segmentId, queuedChunks)

          if (!segmentIsLast) {
            continue
          }

          const mergedSegmentAudio = concatUint8Arrays(queuedChunks)
          segmentAudioChunkMapRef.current.delete(segmentId)
          const segmentBuffer = mergedSegmentAudio.buffer.slice(
            mergedSegmentAudio.byteOffset,
            mergedSegmentAudio.byteOffset + mergedSegmentAudio.byteLength
          )
          enqueueAudioChunk(segmentBuffer as ArrayBuffer, sentence, segmentId, true)
          continue
        }

        const buffer = audioData.buffer.slice(audioData.byteOffset, audioData.byteOffset + audioData.byteLength)
        enqueueAudioChunk(buffer as ArrayBuffer, sentence, null, segmentIsLast)
      }

      framedChunkRemainderRef.current = merged.slice(cursor)
    },
    [emitClientVoiceObservation, enqueueAudioChunk]
  )

  const streamAudioFromResponse = useCallback(
    async (stream: ReadableStream<Uint8Array>) => {
      if (!stream) return

      const reader = stream.getReader()
      try {
        while (true) {
          const { value, done } = await reader.read()
          if (done) break
          if (!value || value.length === 0) continue
          consumeFramedAudioPayload(value)
        }
      } finally {
        await finalizePlaybackTracking()
      }
    },
    [consumeFramedAudioPayload, finalizePlaybackTracking]
  )

  const blobToDataUrl = useCallback((blob: Blob): Promise<string> => {
    return new Promise((resolve, reject) => {
      const reader = new FileReader()
      reader.onload = () => {
        if (typeof reader.result === 'string') {
          resolve(reader.result)
          return
        }
        reject(new Error('Failed to encode audio blob'))
      }
      reader.onerror = () => reject(reader.error || new Error('FileReader failed'))
      reader.readAsDataURL(blob)
    })
  }, [])

  const refreshVoiceSLO = useCallback(
    async (targetSessionId?: string | null) => {
      try {
        const summary = await apiClient.getVoiceSLO({
          window: 60,
          sessionId: targetSessionId ?? sessionId ?? null,
        })
        setVoiceSLO(summary)
      } catch (err) {
        console.debug('[useVoiceChat] Failed to fetch voice SLO:', err)
      }
    },
    [sessionId]
  )

  const waitForWebSocketInterruptAck = useCallback((timeoutMs = 250): Promise<{ playedText: string; allText: string } | null> => {
    return new Promise((resolve) => {
      let settled = false
      const finish = (value: { playedText: string; allText: string } | null) => {
        if (settled) return
        settled = true
        if (interruptAckResolverRef.current) {
          interruptAckResolverRef.current = null
        }
        resolve(value)
      }
      interruptAckResolverRef.current = finish
      window.setTimeout(() => finish(null), timeoutMs)
    })
  }, [])

  const sendInterruptOverWebSocket = useCallback((payload: {
    playbackId: string
    playedSegmentIds: string[]
    activeSegmentId: string | null
    activeElapsedMs: number | null
    activeTotalMs: number | null
  } | null): boolean => {
    const ws = activeVoiceSocketRef.current
    const turnId = activeVoiceTurnIdRef.current
    if (!ws || ws.readyState !== WebSocket.OPEN) return false
    if (turnId && interruptedVoiceTurnIdRef.current === turnId) return true

    try {
      ws.send(
        JSON.stringify({
          type: 'voice_interrupt',
          data: {
            turn_id: turnId,
            playback_id: payload?.playbackId ?? playbackIdRef.current,
            played_segment_ids: payload?.playedSegmentIds ?? [],
            active_segment_id: payload?.activeSegmentId ?? null,
            active_elapsed_ms: payload?.activeElapsedMs ?? null,
            active_total_ms: payload?.activeTotalMs ?? null,
            client_sent_at_ms: Date.now(),
          },
        })
      )
      interruptedVoiceTurnIdRef.current = turnId
      return true
    } catch (err) {
      console.warn('[useVoiceChat] Failed to send websocket interrupt:', err)
      return false
    }
  }, [])

  // 오디오 재생 중지
  const stopAudioPlayback = useCallback(() => {
    // Realtime playback is owned by the persistent session, not the turn-based
    // decode/schedule pipeline below.
    if (realtimeSessionRef.current) {
      realtimeSessionRef.current.stopPlayback()
      setIsSpeaking(false)
      return
    }

    // 인터럽트 플래그 먼저 Settings (큐에 Waiting인 청크들 차단)
    isInterruptedRef.current = true
    stopTranscriptTicker()
    finalizeAudioRenderObserver('interrupted')

    // 현재 재생 중인 모든 소스 즉시 중단
    activeSourcesRef.current.forEach((source) => {
      try {
        source.stop(0)
      } catch {
        // Ignore errors
      }
    })
    activeSourcesRef.current.clear()

    if (playbackContextRef.current?.state === 'running') {
      try {
        playbackContextRef.current.suspend()
      } catch {
        // Ignore errors
      }
    }

    // 디코드/스케줄 파이프라인 리셋
    resetPlaybackSchedulingState(true)
    segmentTimingsRef.current.clear()
    segmentAudioChunkMapRef.current.clear()
    framedChunkRemainderRef.current = new Uint8Array(0)

    publishTranscriptIfChanged(buildTranscriptText(playedSentencesRef.current))
    setIsSpeaking(false)
  }, [finalizeAudioRenderObserver, publishTranscriptIfChanged, resetPlaybackSchedulingState, stopTranscriptTicker])

  // 재생 Done된 텍스트 가져오기
  const getPlayedText = useCallback((): string => {
    return concatTranscriptParts(playedSentencesRef.current)
  }, [])

  // 모든 수신된 텍스트 가져오기
  const getAllText = useCallback((): string => {
    return concatTranscriptParts(allSentencesRef.current)
  }, [])

  // 인터럽트 (AI 응답 중 사용자가 말하거나 Input할 때)
  const interrupt = useCallback(() => {
    // In a realtime conversation barge-in cancels the response, not the
    // session: the provider is told to stop and local playout is flushed.
    if (realtimeSessionRef.current) {
      realtimeSessionRef.current.interrupt()
      setIsSpeaking(false)
      return
    }

    // 재생 Done된 텍스트와 전체 텍스트 캡처 (fallback)
    const fallbackPlayedText = concatTranscriptParts(playedSentencesRef.current)
    const fallbackAllText = concatTranscriptParts(allSentencesRef.current)
    const fallbackPlayedSentences = [...playedSentencesRef.current]
    const fallbackAllSentences = [...allSentencesRef.current]
    const playbackAckPayload = buildPlaybackAckPayload()
    const wsInterruptSent = sendInterruptOverWebSocket(playbackAckPayload)

    // 재생 중이면 중단
    if (isSpeaking) {
      stopAudioPlayback()

      void (async () => {
        let playedText = fallbackPlayedText
        let allText = fallbackAllText
        if (wsInterruptSent) {
          const wsAck = await waitForWebSocketInterruptAck()
          if (wsAck) {
            playedText = wsAck.playedText || playedText
            allText = wsAck.allText || allText
          }
        } else if (playbackAckPayload) {
          const ack = await resolveInterruptWithPlaybackAck(playbackAckPayload)
          if (ack) {
            playedText = ack.playedText || playedText
            allText = ack.allText || allText
          }
        }

        onInterrupt?.({
          playedText,
          allText,
          wasInterrupted: playedText !== allText,
          playedSentences: fallbackPlayedSentences,
          allSentences: fallbackAllSentences,
        })
        void refreshVoiceSLO()
      })()
    }
    // 요청 중이면 Cancel
    if (abortControllerRef.current) {
      abortControllerRef.current.abort()
      abortControllerRef.current = null
    }
  }, [
    isSpeaking,
    stopAudioPlayback,
    onInterrupt,
    buildPlaybackAckPayload,
    sendInterruptOverWebSocket,
    waitForWebSocketInterruptAck,
    resolveInterruptWithPlaybackAck,
    refreshVoiceSLO,
  ])

  // 서버로 Send
  interface SendToServerParams {
    audioBlob?: Blob
    mimeType?: string
    text?: string
    attachments?: VoiceAttachment[] | null
    sessionIdOverride?: string | null
    captureId?: string | null
  }

  interface SendToServerViaWebSocketParams extends SendToServerParams {
    turnId: string
    signal: AbortSignal
    requestId: number
  }

  const sendToServerViaWebSocket = useCallback(async (
    { audioBlob, mimeType, text, attachments, sessionIdOverride, captureId, turnId, signal, requestId }: SendToServerViaWebSocketParams
  ): Promise<string> => {
    if (typeof WebSocket === 'undefined') {
      throw new Error('WebSocket is not supported')
    }

    const token = apiClient.getToken()
    if (!token) {
      throw new Error(t('voiceChat.errors.authTokenMissing'))
    }

    const wsUrl = getVoiceWsUrl()
    const effectiveSessionSeed = sessionIdOverride || sessionId || provisionalSessionIdRef.current || null
    if (effectiveSessionSeed) {
      provisionalSessionIdRef.current = effectiveSessionSeed
    }
    const ttsConfig = getTtsConfig?.() || {}
    const sttConfig = getSttConfig?.() || {}
    const format = mimeType?.split('/')[1]?.split(';')[0] || 'webm'
    const audioBase64 = audioBlob ? await blobToDataUrl(audioBlob) : null
    const turnPayload: Record<string, unknown> = {
      turn_id: turnId,
      ai_instance_id: aiInstanceId,
      capture_id: captureId ?? undefined,
      attachments: attachments ?? undefined,
      format,
      stt_config: sttConfig,
      tts_config: ttsConfig,
      metadata: buildStudioRequestAnalytics({ surface: 'voice' }),
    }
    if (effectiveSessionSeed) {
      turnPayload.session_id = effectiveSessionSeed
      turnPayload.session_seed = effectiveSessionSeed
    }
    if (text?.trim()) {
      turnPayload.user_message = text.trim()
    } else if (audioBase64) {
      turnPayload.audio_base64 = audioBase64
    } else {
      throw new Error('No voice input payload')
    }

    preparePlaybackTracking()
    activeVoiceTurnIdRef.current = turnId
    activeVoiceCaptureIdRef.current = captureId ?? null
    activeVoiceTransportRef.current = 'websocket'
    setTransportMode('websocket')

    return new Promise<string>((resolve, reject) => {
      const ws = new WebSocket(wsUrl)
      let settled = false
      let finalSessionId: string | null = effectiveSessionSeed
      let turnStarted = false
      let terminalEventReceived = false
      let sawTtsChunk = false
      let localCloseReason: string | null = null
      let connectTimeoutId: number | null = null
      let turnStartTimeoutId: number | null = null
      let renderObserverPrepared = false

      const prepareWebSocketPlayback = (data: Record<string, unknown>) => {
        if (typeof data.playback_id === 'string') {
          playbackIdRef.current = data.playback_id
        }
        if (renderObserverPrepared) return
        replaceAudioRenderObserver({
          captureId: captureId ?? null,
          turnId,
          playbackId: playbackIdRef.current,
          transport: 'websocket',
        })
        renderObserverPrepared = true
      }

      const makeAbortError = (): Error => {
        const error = new Error('Voice request aborted')
        error.name = 'AbortError'
        return error
      }

      const finish = async (err: Error | null): Promise<void> => {
        if (settled) return
        settled = true
        if (connectTimeoutId) {
          window.clearTimeout(connectTimeoutId)
          connectTimeoutId = null
        }
        if (turnStartTimeoutId) {
          window.clearTimeout(turnStartTimeoutId)
          turnStartTimeoutId = null
        }
        interruptAckResolverRef.current = null
        await finalizePlaybackTracking().catch(() => { })
        try {
          if (ws.readyState === WebSocket.OPEN || ws.readyState === WebSocket.CONNECTING) {
            localCloseReason = localCloseReason || (err ? `finish:error:${err.name || 'Error'}` : 'finish:success')
            ws.close()
          }
        } catch {
          // Ignore close errors
        }
        if (activeVoiceSocketRef.current === ws && requestSeqRef.current === requestId) {
          activeVoiceSocketRef.current = null
        }
        if (signal && abortHandler) {
          signal.removeEventListener('abort', abortHandler)
        }
        if (err) {
          const shouldPreventFallback =
            err.name === 'AbortError' ||
            turnStarted ||
            terminalEventReceived ||
            sawTtsChunk
          if (shouldPreventFallback) {
            if (!terminalEventReceived) {
              try {
                onStreamEvent?.({
                  event: 'voice_turn_cancelled',
                  data: {
                    turn_id: turnId,
                    playback_id: playbackIdRef.current || undefined,
                    ai_instance_id: aiInstanceId || undefined,
                    reason: 'socket_closed',
                    had_tts_chunk: sawTtsChunk,
                  },
                })
              } catch {
                // Ignore callback errors
              }
            }
            const typedError = err as Error & { noFallback?: boolean }
            typedError.noFallback = true
          }
          reject(err)
          return
        }
        if (!finalSessionId) {
          reject(new Error('Voice websocket turn completed without session_id'))
          return
        }
        resolve(finalSessionId)
      }

      const abortHandler = () => {
        void sendInterruptOverWebSocket(buildPlaybackAckPayload())
        void finish(makeAbortError())
      }

      if (signal) {
        if (signal.aborted) {
          void finish(makeAbortError())
          return
        }
        signal.addEventListener('abort', abortHandler, { once: true })
      }

      if (requestSeqRef.current !== requestId) {
        void finish(makeAbortError())
        return
      }
      activeVoiceSocketRef.current = ws
      connectTimeoutId = window.setTimeout(() => {
        void finish(new Error(`Voice websocket connect timeout (${WS_CONNECT_TIMEOUT_MS}ms)`))
      }, WS_CONNECT_TIMEOUT_MS)

      ws.onopen = () => {
        if (connectTimeoutId) {
          window.clearTimeout(connectTimeoutId)
          connectTimeoutId = null
        }
        ws.send(JSON.stringify({ type: 'auth', token }))
      }

      ws.onmessage = (event: MessageEvent) => {
        if (settled) return

        const payload = decodeRealtimeTransportPayload(event.data, 'message')
        if (!payload) {
          console.warn('[useVoiceChat] Invalid voice WS payload shape')
          return
        }

        const eventType = payload.event
        const data = payload.data

        const isTerminalLikeVoiceEvent =
          eventType === 'pipeline_interrupted' ||
          eventType === 'voice_turn_completed' ||
          eventType === 'voice_turn_cancelled' ||
          eventType === 'voice_turn_interrupted'
        const shouldForwardEvent =
          typeof eventType === 'string' &&
          eventType !== 'voice_tts_chunk' &&
          !isTerminalLikeVoiceEvent &&
          (eventType !== 'error' || !turnStarted)
        if (shouldForwardEvent) {
          emitVoiceStreamEvent(eventType, data)
        }

        if (eventType === 'authenticated') {
          ws.send(JSON.stringify({ type: 'voice_turn', data: turnPayload }))
          turnStartTimeoutId = window.setTimeout(() => {
            void finish(new Error(`Voice websocket turn start timeout (${WS_TURN_START_TIMEOUT_MS}ms)`))
          }, WS_TURN_START_TIMEOUT_MS)
          return
        }

        if (eventType === 'voice_turn_started') {
          if (turnStartTimeoutId) {
            window.clearTimeout(turnStartTimeoutId)
            turnStartTimeoutId = null
          }
          turnStarted = true
          prepareWebSocketPlayback(data)
          if (typeof data.session_id === 'string') {
            finalSessionId = data.session_id
            provisionalSessionIdRef.current = data.session_id
          }
          return
        }

        if (eventType === 'voice_tts_chunk') {
          sawTtsChunk = true
          prepareWebSocketPlayback(data)
          if (typeof data.payload_base64 === 'string' && data.payload_base64.length > 0) {
            try {
              consumeFramedAudioPayload(decodeBase64ToBytes(data.payload_base64))
            } catch (decodeErr) {
              console.warn('[useVoiceChat] Failed to decode WS TTS payload:', decodeErr)
            }
          }
          return
        }

        if (eventType === 'pipeline_interrupted') {
          terminalEventReceived = true
          const terminalData = { ...data }
          const ack = resolveInterruptedAckFromEvent(terminalData)
          if (interruptAckResolverRef.current) {
            interruptAckResolverRef.current(ack)
            interruptAckResolverRef.current = null
          }
          const shouldFail = isInterruptedErrorCategory(terminalData) && !signal?.aborted
          void (async () => {
            await finish(shouldFail ? new Error(resolveVoiceTerminalErrorMessage(terminalData, 'Voice interrupted')) : (signal?.aborted ? makeAbortError() : null))
            emitVoiceStreamEvent('pipeline_interrupted', terminalData)
          })()
          return
        }

        if (eventType === 'voice_turn_interrupted') {
          const ack = {
            playedText: String(data.partial_text || ''),
            allText: String(data.total_text || ''),
          }
          if (interruptAckResolverRef.current) {
            interruptAckResolverRef.current(ack)
            interruptAckResolverRef.current = null
          }
          emitVoiceStreamEvent('voice_turn_interrupted', data)
          return
        }

        if (eventType === 'voice_turn_completed') {
          terminalEventReceived = true
          const terminalData = { ...data }
          void (async () => {
            await finish(null)
            emitVoiceStreamEvent('voice_turn_completed', terminalData)
          })()
          return
        }

        if (eventType === 'voice_turn_cancelled') {
          terminalEventReceived = true
          const terminalData = { ...data }
          void (async () => {
            await finish(signal?.aborted ? makeAbortError() : null)
            emitVoiceStreamEvent('voice_turn_cancelled', terminalData)
          })()
          return
        }

        if (eventType === 'voice_error') {
          terminalEventReceived = true
          void finish(new Error(resolveVoiceTerminalErrorMessage(data, 'Voice websocket error')))
          return
        }

        if (eventType === 'error') {
          const message = resolveVoiceTerminalErrorMessage(data, 'Voice websocket error')
          // Conversation stream의 일반 error 이벤트는 턴 메타 흐름에서 발생할 수 있으므로
          // 턴 시작 이후에는 즉시 소켓을 끊지 않고 terminal voice 이벤트를 기다린다.
          if (!turnStarted) {
            terminalEventReceived = true
            void finish(new Error(message))
            return
          }
          console.warn('[useVoiceChat] Non-fatal stream error during active turn:', message)
          return
        }
      }

      ws.onerror = () => {
        void finish(new Error(`Voice websocket connection failed: ${wsUrl}`))
      }

      ws.onclose = (closeEvent: CloseEvent) => {
        if (settled) return
        const reason = closeEvent.reason ? ` reason=${closeEvent.reason}` : ''
        const detail = `code=${closeEvent.code}${reason}`
        console.info('[useVoiceChat] WS closed', {
          detail,
          localCloseReason,
          turnId,
        })
        void finish(signal?.aborted ? makeAbortError() : new Error(`Voice websocket closed unexpectedly (${detail})`))
      }
    })
  }, [
    aiInstanceId,
    sessionId,
    t,
    getTtsConfig,
    getSttConfig,
    blobToDataUrl,
    consumeFramedAudioPayload,
    preparePlaybackTracking,
    finalizePlaybackTracking,
    replaceAudioRenderObserver,
    buildPlaybackAckPayload,
    sendInterruptOverWebSocket,
    emitVoiceStreamEvent,
    syncTranscriptToPlayback,
    requestSeqRef,
  ])

  const sendToServer = useCallback(async ({ audioBlob, mimeType, text, attachments, sessionIdOverride, captureId }: SendToServerParams) => {
    if (!aiInstanceId) {
      const message = t('voiceChat.errors.aiInstanceMissing')
      console.warn('[useVoiceChat] Missing AI instance ID')
      setError(message)
      throw new Error(message)
    }

    // Enforce strict single in-flight voice turn.
    // Automatic preemption causes duplicate turns (WS + HTTP replay), so new sends are ignored until current turn settles.
    if (
      abortControllerRef.current ||
      (activeVoiceSocketRef.current && activeVoiceSocketRef.current.readyState <= WebSocket.OPEN)
    ) {
      console.warn('[useVoiceChat] Ignore new send while previous voice turn is in-flight')
      return false
    }

    const requestId = requestSeqRef.current + 1
    requestSeqRef.current = requestId
    const abortController = new AbortController()
    abortControllerRef.current = abortController
    const turnId = generateVoiceCorrelationId('turn')
    const turnCaptureId = audioBlob ? captureId ?? null : null
    activeVoiceTurnIdRef.current = turnId

    interruptedVoiceTurnIdRef.current = null
    activeVoiceCaptureIdRef.current = turnCaptureId
    playbackIdRef.current = null
    setError(null)

    try {
      let finalSessionId = sessionIdOverride || sessionId || provisionalSessionIdRef.current || null
      let usedWebSocket = false

      try {
        finalSessionId = await sendToServerViaWebSocket({
          audioBlob,
          mimeType,
          text,
          attachments,
          sessionIdOverride,
          captureId: turnCaptureId,
          turnId,
          signal: abortController.signal,
          requestId,
        })
        usedWebSocket = true
      } catch (wsErr) {
        const wsError = wsErr as Error
        if (wsError.name === 'AbortError') {
          throw wsError
        }
        if ((wsError as Error & { noFallback?: boolean }).noFallback) {
          throw wsError
        }
        console.warn('[useVoiceChat] Voice websocket failed, fallback to HTTP:', wsError)
      }

      if (!usedWebSocket) {
        activeVoiceTransportRef.current = 'http'
        setTransportMode('http')
        const ttsConfig = getTtsConfig?.() || {}
        const sttConfig = getSttConfig?.() || {}

        const response = await apiClient.sendVoiceMessage({
          aiInstanceId,
          sessionId: sessionIdOverride || sessionId || provisionalSessionIdRef.current || undefined,
          sessionSeed: sessionIdOverride || sessionId || provisionalSessionIdRef.current || undefined,
          captureId: turnCaptureId,
          turnId,
          audioBlob,
          text,
          format: mimeType?.split('/')[1]?.split(';')[0] || 'webm',
          ttsConfig: ttsConfig as any,
          sttConfig: sttConfig as any,
          attachments,
          metadata: buildStudioRequestAnalytics({ surface: 'voice' }),
          signal: abortController.signal,
        })

        const responseSessionId = response.headers.get('X-Session-Id')
        const responsePlaybackId = response.headers.get('X-Voice-Playback-Id')
        const responseCaptureId = response.headers.get('X-Voice-Capture-Id')
        const responseTurnId = response.headers.get('X-Voice-Turn-Id')
        const effectiveCaptureId = responseCaptureId || turnCaptureId
        const effectiveTurnId = responseTurnId || turnId
        playbackIdRef.current = responsePlaybackId
        activeVoiceCaptureIdRef.current = effectiveCaptureId
        activeVoiceTurnIdRef.current = effectiveTurnId
        finalSessionId =
          responseSessionId ||
          sessionIdOverride ||
          sessionId ||
          provisionalSessionIdRef.current ||
          finalSessionId

        preparePlaybackTracking()
        replaceAudioRenderObserver({
          captureId: effectiveCaptureId,
          turnId: effectiveTurnId,
          playbackId: responsePlaybackId,
          transport: 'http',
        })

        if (response.body) {
          await streamAudioFromResponse(response.body)
        } else {
          await finalizePlaybackTracking()
        }
      }

      if (!finalSessionId) {
        throw new Error('Voice turn completed without session_id')
      }
      provisionalSessionIdRef.current = finalSessionId
      onComplete?.(finalSessionId)
      void refreshVoiceSLO(finalSessionId || null)

      return true
    } catch (err) {
      const error = err as Error
      if (error.name !== 'AbortError') {
        console.error('[useVoiceChat] Voice request error:', error)
        setError(error.message)
      }

      return false
    } finally {
      if (abortControllerRef.current === abortController) {
        abortControllerRef.current = null
      }
      if (requestSeqRef.current === requestId) {
        activeVoiceTurnIdRef.current = null
        activeVoiceCaptureIdRef.current = null
        activeVoiceTransportRef.current = 'none'
      }
    }
  }, [
    aiInstanceId,
    sessionId,
    getTtsConfig,
    getSttConfig,
    streamAudioFromResponse,
    preparePlaybackTracking,
    finalizePlaybackTracking,
    replaceAudioRenderObserver,
    onComplete,
    sendToServerViaWebSocket,
    refreshVoiceSLO,
    t,
  ])

  // Capture-only cleanup. Microphone/STT failure must not tear down an active
  // typed voice-mode turn or TTS playback; capture input and playback/transport are
  // separate clocks.
  const cleanupRecordingCapture = useCallback(() => {
    if (mediaRecorderRef.current) {
      try {
        mediaRecorderRef.current.ondataavailable = null
        mediaRecorderRef.current.onstop = null
        if (mediaRecorderRef.current.state !== 'inactive') {
          mediaRecorderRef.current.stop()
        }
      } catch {
        // Ignore errors
      }
      mediaRecorderRef.current = null
    }

    if (mediaStreamRef.current) {
      mediaStreamRef.current.getTracks().forEach((t) => t.stop())
      mediaStreamRef.current = null
    }

    teardownVAD()
    audioChunksRef.current = []
    currentCaptureIdRef.current = null
    speechDetectedRef.current = false
    skipNextRecorderSubmitRef.current = false
    setIsListening(false)
  }, [teardownVAD])

  // 정리
  const cleanup = useCallback((options: VoiceRuntimeCleanupOptions = {}) => {
    pendingRestartRef.current = false
    clearVoiceStartTimers()
    stopTranscriptTicker()
    cleanupRecordingCapture()
    if (realtimeSessionRef.current) {
      const realtimeSession = realtimeSessionRef.current
      realtimeSessionRef.current = null
      try {
        realtimeSession.stop()
      } catch {
        // Ignore teardown errors
      }
    }
    resetPlaybackSchedulingState(true)
    playbackIdRef.current = null
    playedSegmentIdsRef.current.clear()
    seenSentenceSegmentIdsRef.current.clear()
    segmentTimingsRef.current.clear()
    segmentAudioChunkMapRef.current.clear()
    segmentTextByIdRef.current.clear()
    segmentOrderRef.current = []
    framedChunkRemainderRef.current = new Uint8Array(0)
    playedSentencesRef.current = []
    allSentencesRef.current = []
    lastPublishedTranscriptRef.current = ''
    publishTranscript('')
    if (activeVoiceSocketRef.current && activeVoiceSocketRef.current.readyState <= WebSocket.OPEN) {
      try {
        activeVoiceSocketRef.current.close()
      } catch {
        // Ignore errors
      }
    }
    activeVoiceSocketRef.current = null
    activeVoiceTurnIdRef.current = null
    activeVoiceCaptureIdRef.current = null
    activeVoiceTransportRef.current = 'none'
    finalizeAudioRenderObserver('interrupted')
    interruptAckResolverRef.current = null
    provisionalSessionIdRef.current = null
    setTransportMode('none')
    setIsListening(false)
    setIsProcessing(false)
    setIsSpeaking(false)
    if (options.clearVisibleState) {
      setError(null)
      setVoiceSLO(null)
    }
  }, [clearVoiceStartTimers, cleanupRecordingCapture, finalizeAudioRenderObserver, publishTranscript, resetPlaybackSchedulingState, stopTranscriptTicker])

  // Start recording
  const startListening = useCallback(async () => {
    // In realtime mode the microphone is already streaming inside the persistent
    // session; there is no per-turn recorder to start.
    if (realtimeModeRef.current && realtimeSessionRef.current) {
      return
    }
    if (realtimeModeRef.current && !realtimeSessionRef.current) {
      await startRealtimeSessionRef.current?.()
      return
    }

    // 활성 턴 도중에도 마이크 입력을 허용한다. 아래 interrupt가 기존
    // playback/transport를 먼저 정리하므로 mic 버튼이 실제 barge-in 진입점이 된다.
    if (!isSupported || isListening) return

    if (microphoneUnavailableRef.current) {
      pendingRestartRef.current = false
      console.warn('[useVoiceChat] Microphone unavailable; voice mode remains active but recording did not start')
      setError(t('voiceChat.errors.microphoneNotFound'))
      return
    }

    if (startListeningInFlightRef.current) return
    startListeningInFlightRef.current = true
    const captureGeneration = captureGenerationRef.current

    // 응답 생성 또는 재생 중이면 기존 턴을 interrupt한 뒤 새 발화를 캡처한다.
    if (isProcessing || isSpeaking) {
      interrupt()
    }

    setError(null)

    try {
      // 기존 스트림이 없으면 새로 획득. 종료와 permission 응답이 경합하면
      // generation이 지난 stream은 owner ref에 넣지 않고 즉시 해제한다.
      let captureStream = mediaStreamRef.current
      if (!captureStream) {
        const acquiredStream = await navigator.mediaDevices.getUserMedia({
          audio: {
            echoCancellation: true,
            noiseSuppression: true,
            autoGainControl: true,
          },
        })
        if (captureGeneration !== captureGenerationRef.current) {
          acquiredStream.getTracks().forEach((track) => track.stop())
          return
        }
        mediaStreamRef.current = acquiredStream
        captureStream = acquiredStream
        microphoneUnavailableRef.current = false
      }

      try {
        await setupVAD(captureStream)
      } catch {
        if (captureGeneration !== captureGenerationRef.current) {
          if (mediaStreamRef.current !== captureStream) {
            captureStream.getTracks().forEach((track) => track.stop())
          }
          cleanupRecordingCapture()
          return
        }
        pendingRestartRef.current = false
        setError(t('voiceChat.errors.speechDetectionUnavailable'))
        cleanupRecordingCapture()
        return
      }

      if (captureGeneration !== captureGenerationRef.current) {
        if (mediaStreamRef.current !== captureStream) {
          captureStream.getTracks().forEach((track) => track.stop())
        }
        cleanupRecordingCapture()
        return
      }

      // MIME 타입 결정
      let mimeType = ''
      if (window.MediaRecorder.isTypeSupported?.('audio/webm;codecs=opus')) {
        mimeType = 'audio/webm;codecs=opus'
      } else if (window.MediaRecorder.isTypeSupported?.('audio/webm')) {
        mimeType = 'audio/webm'
      }

      const recorder = new MediaRecorder(captureStream, mimeType ? { mimeType } : undefined)
      mediaRecorderRef.current = recorder
      const captureId = generateVoiceCorrelationId('capture')
      currentCaptureIdRef.current = captureId
      audioChunksRef.current = []

      recorder.ondataavailable = (event: BlobEvent) => {
        if (event.data?.size > 0) {
          audioChunksRef.current.push(event.data)
        }
      }

      recorder.onstop = async () => {
        if (captureGeneration !== captureGenerationRef.current) {
          audioChunksRef.current = []
          speechDetectedRef.current = false
          return
        }

        const recordedChunks = audioChunksRef.current.slice()
        const stoppedCaptureId = currentCaptureIdRef.current
        currentCaptureIdRef.current = null
        const totalBytes = recordedChunks.reduce((acc, c) => acc + (c?.size || 0), 0)
        const speechDetected = speechDetectedRef.current
        teardownVAD()

        const hadSpeech = totalBytes > MIN_AUDIO_BYTES && speechDetected
        const skipSubmit = skipNextRecorderSubmitRef.current
        skipNextRecorderSubmitRef.current = false
        const blockedByTextTurn = textTurnInFlightRef.current
        const hasInFlightVoiceTurn = Boolean(abortControllerRef.current)

        let completedVoiceTurn = false
        try {
          if (hadSpeech && !skipSubmit && !blockedByTextTurn && !hasInFlightVoiceTurn) {
            setIsProcessing(true)
            const blob = new Blob(recordedChunks, {
              type: recorder.mimeType || 'audio/webm',
            })
            completedVoiceTurn = await sendToServer({
              audioBlob: blob,
              mimeType: recorder.mimeType,
              captureId: stoppedCaptureId,
            })
          } else if (hadSpeech && !skipSubmit && (blockedByTextTurn || hasInFlightVoiceTurn)) {
            console.info('[useVoiceChat] Skip recorder submit due to in-flight turn', {
              blockedByTextTurn,
              hasInFlightVoiceTurn,
            })
          } else if (!hadSpeech && !skipSubmit && !blockedByTextTurn && !hasInFlightVoiceTurn) {
            pendingRestartRef.current = false
            console.warn('[useVoiceChat] Recorder stopped without admitted speech', {
              totalBytes,
              speechDetected,
            })
            setError(t('voiceChat.errors.noSpeechDetected'))
          }
        } finally {
          setIsProcessing(false)
          audioChunksRef.current = []
          speechDetectedRef.current = false

          // 연속 모드: 성공한 음성 교환의 terminal/playback drain 이후 다시 듣는다.
          // provider/transport 실패는 자동 재시도 루프로 만들지 않는다.
          if (
            completedVoiceTurn &&
            hadSpeech &&
            !skipSubmit &&
            continuousModeRef.current &&
            isVoiceModeRef.current &&
            mediaStreamRef.current
          ) {
            pendingRestartRef.current = true
            console.log('[useVoiceChat] Continuous mode - restart armed')
            armContinuousListeningRestart()
          }
        }
      }

      skipNextRecorderSubmitRef.current = false
      recorder.start()
      setIsListening(true)
    } catch (err) {
      if (captureGeneration !== captureGenerationRef.current) return

      const error = err as Error & { name?: string }

      pendingRestartRef.current = false

      if (isMicrophoneDeviceMissingError(error)) {
        microphoneUnavailableRef.current = true
        console.warn('[useVoiceChat] Microphone input device not found')
        setError(t('voiceChat.errors.microphoneNotFound'))
      } else if (isMicrophonePermissionError(error)) {
        console.warn('[useVoiceChat] Microphone permission denied or blocked:', error)
        setError(t('voiceChat.errors.microphonePermissionDenied'))
      } else {
        console.error('[useVoiceChat] Microphone access error:', error)
        setError(t('voiceChat.errors.microphoneAccessError'))
      }
      cleanupRecordingCapture()
    } finally {
      startListeningInFlightRef.current = false
    }
  }, [isSupported, isListening, isProcessing, isSpeaking, setupVAD, teardownVAD, sendToServer, interrupt, cleanupRecordingCapture, armContinuousListeningRestart, t])

  // startListening ref 업데이트 (연속 모드 effect에서 사용)
  startListeningRef.current = startListening

  // Stop recording (외부용)
  const stopListening = useCallback(() => {
    stopListeningInternal()
  }, [stopListeningInternal])

  // 텍스트로 음성 대화 (Input은 텍스트, 응답은 TTS)
  const sendText = useCallback(async (
    text: string,
    attachments: VoiceAttachment[] | null = null,
    sessionIdOverride: string | null = null
  ) => {
    const normalizedText = text?.trim()
    if (!normalizedText) return
    if (!aiInstanceId) {
      const message = t('voiceChat.errors.aiInstanceMissing')
      console.warn('[useVoiceChat] Missing AI instance ID')
      setError(message)
      throw new Error(message)
    }
    if (!isVoiceModeRef.current) {
      console.info('[useVoiceChat] Ignore sendText because voice mode is inactive')
      return
    }
    // A realtime conversation accepts typed input into the same open session.
    if (realtimeSessionRef.current) {
      realtimeSessionRef.current.sendText(normalizedText)
      return
    }
    if (textTurnInFlightRef.current) {
      console.warn('[useVoiceChat] Ignore duplicate text turn while previous text turn is in-flight')
      return
    }

    textTurnInFlightRef.current = true

    // 재생/녹음 중이면 인터럽트
    interrupt()
    const recorder = mediaRecorderRef.current
    const isRecording = recorder?.state === 'recording'
    if (isListening || isRecording) {
      skipNextRecorderSubmitRef.current = true
      pendingRestartRef.current = false
      stopListeningInternal()
    }

    setIsProcessing(true)

    try {
      await sendToServer({ text: normalizedText, attachments, sessionIdOverride })
    } finally {
      setIsProcessing(false)
      textTurnInFlightRef.current = false
    }
  }, [aiInstanceId, sendToServer, interrupt, isListening, stopListeningInternal, t])

  // Cancel. Cancellation must invalidate capture before MediaRecorder.stop() so
  // an asynchronous onstop cannot submit speech that the user explicitly discarded.
  const cancel = useCallback((options: VoiceRuntimeCleanupOptions = { clearVisibleState: true }) => {
    captureGenerationRef.current += 1
    skipNextRecorderSubmitRef.current = true
    pendingRestartRef.current = false
    abortControllerRef.current?.abort()
    stopListeningInternal()
    stopAudioPlayback()
    cleanup(options)
  }, [stopListeningInternal, stopAudioPlayback, cleanup])

  // 명시적 모드 종료. toggle과 달리 inactive 상태에서 재진입하지 않는다.
  const exitVoiceMode = useCallback((): boolean => {
    if (!isVoiceModeRef.current) return false

    clearVoiceStartTimers()
    isVoiceModeRef.current = false
    setIsVoiceMode(false)
    console.info('[useVoiceChat] Voice mode exited')

    // Preserve the established interruption/ACK path before terminal cleanup.
    interrupt()
    cancel()
    return true
  }, [cancel, clearVoiceStartTimers, interrupt])

  // 음성 모드 토글
  const toggleVoiceMode = useCallback(() => {
    if (isVoiceModeRef.current) {
      exitVoiceMode()
      return
    }

    clearVoiceStartTimers()

    if (!aiInstanceId) {
      const message = t('voiceChat.errors.aiInstanceMissing')
      console.warn('[useVoiceChat] Cannot enter voice mode without AI instance ID')
      setError(message)
      return
    }

    isVoiceModeRef.current = true
    setIsVoiceMode(true)
    console.info('[useVoiceChat] Voice mode toggled', {
      enabled: true,
      continuousMode: continuousModeRef.current,
      microphoneUnavailable: microphoneUnavailableRef.current,
    })

    if (!isSupported) {
      // Voice mode itself can still be entered so the UI exposes why capture is
      // unavailable instead of silently hiding the only control. Do not schedule
      // microphone capture when the browser/runtime lacks the capture contract.
      pendingRestartRef.current = false
      console.warn('[useVoiceChat] Voice capture is unsupported; voice mode entered without recording')
      setError((prev) => prev || t('voicePanel.status.microphoneUnsupported'))
      return
    }

    if (microphoneUnavailableRef.current) {
      // Do not enter a StrictMode/remount-triggered auto-retry loop after the browser
      // has already reported that no microphone input device exists. A devicechange
      // event clears this guard when the environment changes. Voice mode itself stays
      // active so typed voice-mode turns/TTS remain available.
      pendingRestartRef.current = false
      setError(t('voiceChat.errors.microphoneNotFound'))
      return
    }

    setError(null)

    if (realtimeModeRef.current) {
      // Realtime is a persistent conversation: entering voice mode opens the
      // session once instead of starting a per-turn recorder.
      voiceModeStartTimerRef.current = window.setTimeout(() => {
        voiceModeStartTimerRef.current = null
        if (isVoiceModeRef.current && startRealtimeSessionRef.current) {
          void startRealtimeSessionRef.current()
        }
      }, 100)
      return
    }

    if (continuousModeRef.current) {
      // 음성 모드 켜지면서 연속 모드면 자동 시작. Keep this side effect out of
      // the React state updater so StrictMode cannot schedule duplicate starts.
      voiceModeStartTimerRef.current = window.setTimeout(() => {
        voiceModeStartTimerRef.current = null
        if (continuousModeRef.current && isVoiceModeRef.current && startListeningRef.current) {
          void startListeningRef.current()
        }
      }, 100)
    }
  }, [aiInstanceId, clearVoiceStartTimers, exitVoiceMode, isSupported, t])

  // 녹음 토글
  const toggleListening = useCallback(() => {
    if (isListening) {
      stopListening()
    } else {
      startListening()
    }
  }, [isListening, startListening, stopListening])

  useEffect(() => {
    if (!isVoiceMode) return
    void refreshVoiceSLO(sessionId ?? null)
    const timer = window.setInterval(() => {
      void refreshVoiceSLO(sessionId ?? null)
    }, SLO_POLL_INTERVAL_MS)
    return () => {
      window.clearInterval(timer)
    }
  }, [isVoiceMode, refreshVoiceSLO, sessionId])

  // 음성 모드가 꺼지면 정리
  useEffect(() => {
    if (!isVoiceMode) {
      cleanup()
    }
  }, [isVoiceMode, cleanup])

  // Chat event handlers can change during a capture. Their identity is not a
  // lifetime boundary; only unmount should run this teardown.
  const cancelOnUnmountRef = useRef(cancel)
  useEffect(() => {
    cancelOnUnmountRef.current = cancel
  }, [cancel])

  useEffect(() => {
    return () => {
      finalizeAudioRenderObserver('unmounted')
      cancelOnUnmountRef.current()
      if (playbackContextRef.current?.state !== 'closed') {
        try {
          playbackContextRef.current?.close()
        } catch {
          // Ignore errors
        }
      }
    }
  }, [finalizeAudioRenderObserver])

  return {
    // 상태
    isVoiceMode,
    isListening,
    isProcessing,
    isSpeaking,
    isSupported,
    error,
    continuousMode: voiceSettings?.continuousMode ?? true,
    transportMode,
    voiceSLO,
    liveTranscript,
    realtimeMode: voiceSettings?.realtimeMode ?? false,

    // 액션
    toggleVoiceMode,
    exitVoiceMode,
    startListening,
    stopListening,
    toggleListening,
    sendText,
    cancel,
    interrupt,
    stopAudioPlayback,

    // TTS 재생 추적
    getPlayedText,
    getAllText,
  }
}

export default useVoiceChat
