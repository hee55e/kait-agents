/**
 * PCM16 helpers for the session-persistent realtime voice transport.
 *
 * The realtime provider speaks raw mono pcm16 at 24 kHz in both directions.
 * That is not a container format, so `decodeAudioData` cannot read it: the
 * microphone side must encode samples and the playback side must build an
 * AudioBuffer straight from the bytes.
 */

/** Wire sample rate the realtime provider accepts and emits. */
export const REALTIME_PCM_SAMPLE_RATE = 24000

/** Convert normalized float samples to signed 16-bit PCM. */
export function float32ToPcm16(input: Float32Array): Int16Array {
  const out = new Int16Array(input.length)
  for (let i = 0; i < input.length; i += 1) {
    const sample = Math.max(-1, Math.min(1, input[i]))
    out[i] = sample < 0 ? sample * 0x8000 : sample * 0x7fff
  }
  return out
}

/**
 * Resample by linear interpolation.
 *
 * The capture context runs at the device rate (usually 48 kHz) while the
 * provider expects 24 kHz. Sending the device rate unlabelled would make the
 * model hear chipmunk speech, so the rate is converted here rather than
 * relabelled.
 */
export function resampleLinear(
  input: Float32Array,
  fromRate: number,
  toRate: number
): Float32Array {
  if (fromRate === toRate || input.length === 0) return input
  const ratio = fromRate / toRate
  const outLength = Math.max(1, Math.floor(input.length / ratio))
  const out = new Float32Array(outLength)
  for (let i = 0; i < outLength; i += 1) {
    const position = i * ratio
    const index = Math.floor(position)
    const fraction = position - index
    const first = input[index] ?? 0
    const second = input[Math.min(index + 1, input.length - 1)] ?? first
    out[i] = first + (second - first) * fraction
  }
  return out
}

/** Base64-encode little-endian pcm16 bytes for the websocket payload. */
export function pcm16ToBase64(samples: Int16Array): string {
  const bytes = new Uint8Array(samples.buffer, samples.byteOffset, samples.byteLength)
  let binary = ''
  const chunkSize = 0x2000
  for (let offset = 0; offset < bytes.length; offset += chunkSize) {
    binary += String.fromCharCode(...bytes.subarray(offset, offset + chunkSize))
  }
  return btoa(binary)
}

/** Build a playable AudioBuffer from raw pcm16 bytes. */
export function createPcm16AudioBuffer(
  ctx: BaseAudioContext,
  bytes: Uint8Array,
  sampleRate: number = REALTIME_PCM_SAMPLE_RATE
): AudioBuffer {
  const sampleCount = Math.floor(bytes.byteLength / 2)
  const buffer = ctx.createBuffer(1, Math.max(1, sampleCount), sampleRate)
  const channel = buffer.getChannelData(0)
  const view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength)
  for (let i = 0; i < sampleCount; i += 1) {
    channel[i] = view.getInt16(i * 2, true) / 0x8000
  }
  return buffer
}
