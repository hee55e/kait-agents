/**
 * Session-persistent realtime voice transport for Studio.
 *
 * One websocket and one provider session stay open for the whole conversation,
 * so the user can just talk. The server owns turn boundaries (server VAD) and
 * emits one projected turn per response; this module owns the audio plumbing
 * the browser has to do itself:
 *
 *   microphone -> resample to 24 kHz -> pcm16 -> `voice_realtime_audio`
 *   `voice_tts_chunk` -> framed pcm16 -> AudioBuffer -> scheduled playback
 *
 * Playback is flushed on `voice_barge_in` and on an explicit interrupt, because
 * the provider stopping generation is not the same as the speakers going quiet.
 */

import { parseTTSChunk } from '../components/chat/utils/ttsHelper'
import { decodeRealtimeTransportPayload } from '../utils/realtimeEventNormalizer'
import {
  REALTIME_PCM_SAMPLE_RATE,
  createPcm16AudioBuffer,
  float32ToPcm16,
  pcm16ToBase64,
  resampleLinear,
} from '../utils/realtimePcm'

export interface RealtimeVoiceSessionOptions {
  wsUrl: string
  token: string
  aiInstanceId: string
  sessionId?: string | null
  captureId?: string | null
  /** Optional transport-level provider/model/voice override. */
  realtime?: Record<string, unknown>
  onEvent: (event: string, data: Record<string, unknown>) => void
  onError: (message: string) => void
  onListeningChange?: (listening: boolean) => void
  onSpeakingChange?: (speaking: boolean) => void
  onClosed?: () => void
}

const WS_CONNECT_TIMEOUT_MS = 5000
const WS_START_TIMEOUT_MS = 15000
const PLAYBACK_LEAD_TIME = 0.06

const decodeBase64ToBytes = (base64Payload: string): Uint8Array => {
  const binary = atob(base64Payload)
  const bytes = new Uint8Array(binary.length)
  for (let i = 0; i < binary.length; i += 1) {
    bytes[i] = binary.charCodeAt(i)
  }
  return bytes
}

export class RealtimeVoiceSession {
  private readonly options: RealtimeVoiceSessionOptions
  private ws: WebSocket | null = null
  private closed = false
  private started = false

  private captureStream: MediaStream | null = null
  private captureContext: AudioContext | null = null
  private captureSource: MediaStreamAudioSourceNode | null = null
  private captureProcessor: ScriptProcessorNode | null = null
  private captureSink: GainNode | null = null

  private playbackContext: AudioContext | null = null
  private nextPlayTime = 0
  private activeSources = new Set<AudioBufferSourceNode>()
  private speaking = false
  private listening = false
  private pcmRemainder = new Uint8Array(0)

  private lastTurnId: string | null = null
  private lastPlaybackId: string | null = null

  private startResolve: (() => void) | null = null
  private startReject: ((error: Error) => void) | null = null
  private startTimer: ReturnType<typeof setTimeout> | null = null
  private connectTimer: ReturnType<typeof setTimeout> | null = null

  constructor(options: RealtimeVoiceSessionOptions) {
    this.options = options
  }

  get isActive(): boolean {
    return !this.closed && this.started
  }

  async start(): Promise<void> {
    if (this.closed) throw new Error('Realtime session already closed')
    if (typeof WebSocket === 'undefined') throw new Error('WebSocket is not supported')

    const startedPromise = new Promise<void>((resolve, reject) => {
      this.startResolve = resolve
      this.startReject = reject
    })

    const ws = new WebSocket(this.options.wsUrl)
    this.ws = ws

    this.connectTimer = setTimeout(() => {
      this.failStart(new Error('Realtime voice connection timed out'))
    }, WS_CONNECT_TIMEOUT_MS)

    ws.onopen = () => {
      if (this.connectTimer) {
        clearTimeout(this.connectTimer)
        this.connectTimer = null
      }
      ws.send(JSON.stringify({ type: 'auth', token: this.options.token }))
    }

    ws.onmessage = (event: MessageEvent) => {
      this.handleMessage(event)
    }

    ws.onerror = () => {
      this.failStart(new Error('Realtime voice connection failed'))
    }

    ws.onclose = (closeEvent: CloseEvent) => {
      const wasStarted = this.started
      this.cleanup()
      if (!wasStarted) {
        this.failStart(new Error(`Realtime voice closed before start (code=${closeEvent.code})`))
        return
      }
      this.options.onClosed?.()
    }

    return startedPromise
  }

  sendText(text: string): boolean {
    return this.send({ type: 'voice_realtime_text', data: { text } })
  }

  interrupt(): void {
    this.flushPlayback()
    this.send({
      type: 'voice_interrupt',
      data: {
        turn_id: this.lastTurnId,
        playback_id: this.lastPlaybackId,
        reason: 'client_barge_in',
        client_sent_at_ms: Date.now(),
      },
    })
  }

  /** Stop what is playing now without ending the conversation. */
  stopPlayback(): void {
    this.flushPlayback()
  }

  stop(): void {
    if (this.closed) return
    this.send({ type: 'voice_realtime_stop', data: {} })
    this.cleanup()
    this.options.onClosed?.()
  }

  private send(payload: Record<string, unknown>): boolean {
    const ws = this.ws
    if (!ws || ws.readyState !== WebSocket.OPEN) return false
    try {
      ws.send(JSON.stringify(payload))
      return true
    } catch {
      return false
    }
  }

  private failStart(error: Error): void {
    const reject = this.startReject
    this.startResolve = null
    this.startReject = null
    if (this.startTimer) {
      clearTimeout(this.startTimer)
      this.startTimer = null
    }
    if (reject) reject(error)
  }

  private handleMessage(event: MessageEvent): void {
    const payload = decodeRealtimeTransportPayload(event.data, 'message')
    if (!payload) return
    const eventType = payload.event
    const data = payload.data

    if (eventType === 'authenticated') {
      this.send({
        type: 'voice_realtime_start',
        data: {
          ai_instance_id: this.options.aiInstanceId,
          session_id: this.options.sessionId ?? undefined,
          session_seed: this.options.sessionId ?? undefined,
          capture_id: this.options.captureId ?? undefined,
          realtime: this.options.realtime,
        },
      })
      this.startTimer = setTimeout(() => {
        this.failStart(new Error('Realtime voice session did not start'))
      }, WS_START_TIMEOUT_MS)
      return
    }

    if (eventType === 'voice_realtime_started') {
      if (this.startTimer) {
        clearTimeout(this.startTimer)
        this.startTimer = null
      }
      this.started = true
      this.options.onEvent(eventType, data)
      const resolve = this.startResolve
      this.startResolve = null
      this.startReject = null
      void this.startCapture()
        .then(() => {
          resolve?.()
        })
        .catch((error: Error) => {
          this.options.onError(error.message)
          this.stop()
        })
      return
    }

    if (eventType === 'voice_turn_started') {
      if (typeof data.turn_id === 'string') this.lastTurnId = data.turn_id
      if (typeof data.playback_id === 'string') this.lastPlaybackId = data.playback_id
      this.options.onEvent(eventType, data)
      return
    }

    if (eventType === 'voice_tts_chunk') {
      if (typeof data.payload_base64 === 'string' && data.payload_base64.length > 0) {
        this.handleAudioChunk(data.payload_base64)
      }
      return
    }

    if (eventType === 'voice_barge_in') {
      this.flushPlayback()
      this.options.onEvent(eventType, data)
      return
    }

    if (eventType === 'voice_realtime_stopped') {
      this.options.onEvent(eventType, data)
      this.cleanup()
      this.options.onClosed?.()
      return
    }

    if (eventType === 'voice_error' || eventType === 'error') {
      const message = typeof data.message === 'string' ? data.message : 'Realtime voice error'
      this.options.onError(message)
      this.options.onEvent(eventType, data)
      return
    }

    this.options.onEvent(eventType, data)
  }

  // ---------------------------------------------------------------- capture

  private async startCapture(): Promise<void> {
    if (this.closed || this.captureStream) return
    const mediaDevices = typeof navigator !== 'undefined' ? navigator.mediaDevices : null
    if (!mediaDevices?.getUserMedia) throw new Error('Microphone API is unavailable')

    const stream = await mediaDevices.getUserMedia({
      audio: {
        echoCancellation: true,
        noiseSuppression: true,
        autoGainControl: true,
      },
    })
    if (this.closed) {
      stream.getTracks().forEach((track) => track.stop())
      return
    }
    this.captureStream = stream

    const AudioCtx = window.AudioContext
      || (window as Window & { webkitAudioContext?: typeof AudioContext }).webkitAudioContext
    if (!AudioCtx) throw new Error('AudioContext is not supported')
    const ctx = new AudioCtx()
    this.captureContext = ctx
    if (ctx.state === 'suspended') {
      await ctx.resume()
    }

    const source = ctx.createMediaStreamSource(stream)
    const processor = ctx.createScriptProcessor(4096, 1, 1)
    // A ScriptProcessor only runs while connected to the destination. Route it
    // through a silent gain so the microphone is not played back to the user.
    const sink = ctx.createGain()
    sink.gain.value = 0

    processor.onaudioprocess = (audioEvent: AudioProcessingEvent) => {
      if (this.closed || !this.ws || this.ws.readyState !== WebSocket.OPEN) return
      const input = audioEvent.inputBuffer.getChannelData(0)
      const resampled = resampleLinear(input, ctx.sampleRate, REALTIME_PCM_SAMPLE_RATE)
      const pcm = float32ToPcm16(resampled)
      if (!pcm.length) return
      this.send({
        type: 'voice_realtime_audio',
        data: { audio_base64: pcm16ToBase64(pcm) },
      })
    }

    source.connect(processor)
    processor.connect(sink)
    sink.connect(ctx.destination)

    this.captureSource = source
    this.captureProcessor = processor
    this.captureSink = sink
    this.setListening(true)
  }

  private stopCapture(): void {
    if (this.captureProcessor) {
      try {
        this.captureProcessor.onaudioprocess = null
        this.captureProcessor.disconnect()
      } catch {
        // Ignore teardown errors
      }
      this.captureProcessor = null
    }
    try {
      this.captureSource?.disconnect()
    } catch {
      // Ignore teardown errors
    }
    this.captureSource = null
    try {
      this.captureSink?.disconnect()
    } catch {
      // Ignore teardown errors
    }
    this.captureSink = null
    if (this.captureContext && this.captureContext.state !== 'closed') {
      void this.captureContext.close().catch(() => undefined)
    }
    this.captureContext = null
    if (this.captureStream) {
      this.captureStream.getTracks().forEach((track) => track.stop())
      this.captureStream = null
    }
    this.setListening(false)
  }

  // --------------------------------------------------------------- playback

  private handleAudioChunk(base64Payload: string): void {
    let bytes: Uint8Array
    try {
      bytes = decodeBase64ToBytes(base64Payload)
    } catch {
      return
    }
    const merged = new Uint8Array(this.pcmRemainder.length + bytes.length)
    merged.set(this.pcmRemainder, 0)
    merged.set(bytes, this.pcmRemainder.length)

    let cursor = 0
    while (cursor + 4 <= merged.length) {
      const view = new DataView(merged.buffer, merged.byteOffset + cursor, 4)
      const totalLength = view.getUint32(0, false)
      if (totalLength <= 0 || cursor + 4 + totalLength > merged.length) break
      const frame = merged.slice(cursor + 4, cursor + 4 + totalLength)
      cursor += 4 + totalLength
      try {
        const { audioData } = parseTTSChunk(frame)
        if (audioData.length >= 2) {
          this.schedulePcm(audioData)
        }
      } catch {
        // A malformed frame must not end the conversation.
      }
    }
    this.pcmRemainder = merged.slice(cursor)
  }

  private schedulePcm(audioData: Uint8Array): void {
    const ctx = this.ensurePlaybackContext()
    if (!ctx) return
    const buffer = createPcm16AudioBuffer(ctx, audioData, REALTIME_PCM_SAMPLE_RATE)
    const source = ctx.createBufferSource()
    source.buffer = buffer
    source.connect(ctx.destination)

    const now = ctx.currentTime
    const startAt = Math.max(this.nextPlayTime, now + PLAYBACK_LEAD_TIME)
    this.nextPlayTime = startAt + buffer.duration

    source.onended = () => {
      this.activeSources.delete(source)
      if (this.activeSources.size === 0) {
        this.setSpeaking(false)
      }
    }
    this.activeSources.add(source)
    source.start(startAt)
    this.setSpeaking(true)
  }

  private ensurePlaybackContext(): AudioContext | null {
    if (this.playbackContext && this.playbackContext.state !== 'closed') {
      if (this.playbackContext.state === 'suspended') {
        void this.playbackContext.resume().catch(() => undefined)
      }
      return this.playbackContext
    }
    const AudioCtx = window.AudioContext
      || (window as Window & { webkitAudioContext?: typeof AudioContext }).webkitAudioContext
    if (!AudioCtx) return null
    const ctx = new AudioCtx()
    this.playbackContext = ctx
    this.nextPlayTime = ctx.currentTime
    return ctx
  }

  private flushPlayback(): void {
    this.activeSources.forEach((source) => {
      try {
        source.stop(0)
      } catch {
        // Ignore stop errors
      }
    })
    this.activeSources.clear()
    this.nextPlayTime = this.playbackContext?.currentTime ?? 0
    this.pcmRemainder = new Uint8Array(0)
    this.setSpeaking(false)
  }

  private setSpeaking(speaking: boolean): void {
    if (this.speaking === speaking) return
    this.speaking = speaking
    this.options.onSpeakingChange?.(speaking)
  }

  private setListening(listening: boolean): void {
    if (this.listening === listening) return
    this.listening = listening
    this.options.onListeningChange?.(listening)
  }

  private cleanup(): void {
    if (this.closed) return
    this.closed = true
    this.started = false
    if (this.connectTimer) {
      clearTimeout(this.connectTimer)
      this.connectTimer = null
    }
    if (this.startTimer) {
      clearTimeout(this.startTimer)
      this.startTimer = null
    }
    this.stopCapture()
    this.flushPlayback()
    if (this.playbackContext && this.playbackContext.state !== 'closed') {
      void this.playbackContext.close().catch(() => undefined)
    }
    this.playbackContext = null
    const ws = this.ws
    this.ws = null
    if (ws && (ws.readyState === WebSocket.OPEN || ws.readyState === WebSocket.CONNECTING)) {
      try {
        ws.close()
      } catch {
        // Ignore close errors
      }
    }
  }
}
