import type { VoiceAudioRenderNotObservedReason } from '../api/bindingVoice.contract'

export const VOICE_AUDIO_RENDER_OBSERVATION_TIMEOUT_MS = 5000
export const VOICE_AUDIO_RENDER_SIGNAL_THRESHOLD = 0.005

export type VoiceAudioRenderObservationTerminal =
  | {
    observed: true
    observerKind: 'analyser'
    peak: number
    elapsedMs: number
  }
  | {
    observed: false
    reason: VoiceAudioRenderNotObservedReason
    elapsedMs: number
  }

interface VoiceAudioRenderObserverOptions {
  onTerminal: (terminal: VoiceAudioRenderObservationTerminal) => void
  timeoutMs?: number
  threshold?: number
}

const readPerformanceNow = (): number => (
  typeof performance !== 'undefined' && typeof performance.now === 'function'
    ? performance.now()
    : Date.now()
)

const scheduleTimeout = (callback: () => void, delayMs: number): number => (
  window.setTimeout(callback, Math.max(0, delayMs))
)

export class VoiceAudioRenderObserver {
  private readonly onTerminal: (terminal: VoiceAudioRenderObservationTerminal) => void
  private readonly timeoutMs: number
  private readonly threshold: number
  private context: AudioContext | null = null
  private analyser: AnalyserNode | null = null
  private silentGain: GainNode | null = null
  private sources = new Set<AudioNode>()
  private sampleBuffer: Float32Array<ArrayBuffer> | Uint8Array<ArrayBuffer> | null = null
  private scheduledPerformanceNow: number | null = null
  private startTimer: number | null = null
  private timeoutTimer: number | null = null
  private animationFrame: number | null = null
  private terminal = false

  constructor({
    onTerminal,
    timeoutMs = VOICE_AUDIO_RENDER_OBSERVATION_TIMEOUT_MS,
    threshold = VOICE_AUDIO_RENDER_SIGNAL_THRESHOLD,
  }: VoiceAudioRenderObserverOptions) {
    this.onTerminal = onTerminal
    this.timeoutMs = timeoutMs
    this.threshold = threshold
  }

  attachSource(source: AudioNode, context: AudioContext, scheduledStartAt: number): void {
    if (this.terminal) return

    try {
      if (this.context && this.context !== context) {
        this.finishNotObserved('context_replaced')
        return
      }

      if (!this.context) {
        this.context = context
        const analyser = context.createAnalyser()
        analyser.fftSize = 2048
        analyser.smoothingTimeConstant = 0
        const silentGain = context.createGain()
        silentGain.gain.value = 0
        analyser.connect(silentGain)
        silentGain.connect(context.destination)
        this.analyser = analyser
        this.silentGain = silentGain
      }

      if (!this.analyser) {
        this.finishNotObserved('observer_unavailable')
        return
      }

      source.connect(this.analyser)
      this.sources.add(source)

      if (this.scheduledPerformanceNow === null) {
        const delayMs = Math.max(0, (scheduledStartAt - context.currentTime) * 1000)
        this.scheduledPerformanceNow = readPerformanceNow() + delayMs
        this.startTimer = scheduleTimeout(() => {
          this.startTimer = null
          this.beginObservation()
        }, delayMs)
      }
    } catch {
      this.finishNotObserved('observer_unavailable')
    }
  }

  finalize(reason?: VoiceAudioRenderNotObservedReason): void {
    if (this.terminal) return
    if (this.sources.size === 0) {
      this.finishNotObserved(reason || 'no_source')
      return
    }
    this.finishNotObserved(reason || 'playback_ended')
  }

  private beginObservation(): void {
    if (this.terminal) return
    if (!this.context || !this.analyser) {
      this.finishNotObserved('observer_unavailable')
      return
    }
    if (this.context.state === 'closed') {
      this.finishNotObserved('context_closed')
      return
    }

    this.timeoutTimer = scheduleTimeout(() => {
      this.timeoutTimer = null
      this.finishNotObserved('timeout')
    }, this.timeoutMs)
    this.poll()
  }

  private poll = (): void => {
    if (this.terminal) return
    const context = this.context
    const analyser = this.analyser
    if (!context || !analyser) {
      this.finishNotObserved('observer_unavailable')
      return
    }
    if (context.state === 'closed') {
      this.finishNotObserved('context_closed')
      return
    }

    try {
      const peak = this.readPeak(analyser)
      if (peak >= this.threshold) {
        this.finishObserved(peak)
        return
      }
      if (typeof window.requestAnimationFrame !== 'function') {
        this.finishNotObserved('observer_unavailable')
        return
      }
      this.animationFrame = window.requestAnimationFrame(this.poll)
    } catch {
      this.finishNotObserved('observer_unavailable')
    }
  }

  private readPeak(analyser: AnalyserNode): number {
    let peak = 0
    if (typeof analyser.getFloatTimeDomainData === 'function') {
      const buffer = this.sampleBuffer instanceof Float32Array && this.sampleBuffer.length === analyser.fftSize
        ? this.sampleBuffer
        : new Float32Array(analyser.fftSize)
      this.sampleBuffer = buffer
      analyser.getFloatTimeDomainData(buffer)
      for (let index = 0; index < buffer.length; index += 1) {
        peak = Math.max(peak, Math.abs(buffer[index]))
      }
      return peak
    }

    const buffer = this.sampleBuffer instanceof Uint8Array && this.sampleBuffer.length === analyser.fftSize
      ? this.sampleBuffer
      : new Uint8Array(analyser.fftSize)
    this.sampleBuffer = buffer
    analyser.getByteTimeDomainData(buffer)
    for (let index = 0; index < buffer.length; index += 1) {
      peak = Math.max(peak, Math.abs(buffer[index] - 128) / 128)
    }
    return peak
  }

  private elapsedMs(): number {
    if (this.scheduledPerformanceNow === null) return 0
    return Math.max(0, readPerformanceNow() - this.scheduledPerformanceNow)
  }

  private finishObserved(peak: number): void {
    this.finish({
      observed: true,
      observerKind: 'analyser',
      peak,
      elapsedMs: this.elapsedMs(),
    })
  }

  private finishNotObserved(reason: VoiceAudioRenderNotObservedReason): void {
    this.finish({
      observed: false,
      reason,
      elapsedMs: this.elapsedMs(),
    })
  }

  private finish(terminal: VoiceAudioRenderObservationTerminal): void {
    if (this.terminal) return
    this.terminal = true
    this.disposeGraph()
    try {
      this.onTerminal(terminal)
    } catch {
      // Observation callbacks must never affect audio playback.
    }
  }

  private disposeGraph(): void {
    if (this.startTimer !== null) {
      window.clearTimeout(this.startTimer)
      this.startTimer = null
    }
    if (this.timeoutTimer !== null) {
      window.clearTimeout(this.timeoutTimer)
      this.timeoutTimer = null
    }
    if (this.animationFrame !== null && typeof window.cancelAnimationFrame === 'function') {
      window.cancelAnimationFrame(this.animationFrame)
      this.animationFrame = null
    }

    if (this.analyser) {
      for (const source of this.sources) {
        try {
          source.disconnect(this.analyser)
        } catch {
          // Source may already be ended/disconnected.
        }
      }
    }
    this.sources.clear()
    try {
      this.analyser?.disconnect()
    } catch {
      // Ignore observer teardown errors.
    }
    try {
      this.silentGain?.disconnect()
    } catch {
      // Ignore observer teardown errors.
    }
    this.analyser = null
    this.silentGain = null
    this.sampleBuffer = null
  }
}
