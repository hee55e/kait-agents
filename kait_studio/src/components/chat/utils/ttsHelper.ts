/**
 * TTS (Text-to-Speech) Streaming Helper
 *
 * Provides utilities for parsing TTS audio chunks with embedded text.
 * Enables accurate playback tracking for interrupt handling.
 *
 * Protocol:
 *   [4 bytes: total_length][2 bytes: text_length][text_bytes (UTF-8)][audio_bytes]
 *
 *   - total_length: 2 + text_length + audio_length (big-endian)
 *   - text_length: length of UTF-8 encoded text (big-endian)
 *   - text_bytes: the sentence text in UTF-8
 *   - audio_bytes: raw audio data
 */

// ============================================================================
// Interfaces
// ============================================================================

export interface TTSChunkData {
  sentence: string
  audioData: Uint8Array
  metadata: TTSChunkMetadata
}

export interface TTSChunkMetadata {
  version?: number
  segmentId?: string
  segmentIndex?: number
  preemptive?: boolean
  chunkIndex?: number
  chunkLast?: boolean
  [key: string]: unknown
}

// ============================================================================
// Functions
// ============================================================================

/**
 * Parse a TTS chunk to extract sentence text and audio data.
 *
 * @param data - Binary chunk (without the 4-byte length prefix)
 * @returns Object containing sentence text and audio data
 */
export function parseTTSChunk(data: Uint8Array): TTSChunkData {
  const view = new DataView(data.buffer, data.byteOffset, data.byteLength)
  const textLen = view.getUint16(0, false) // big-endian

  const textBytes = data.slice(2, 2 + textLen)
  const rawText = new TextDecoder().decode(textBytes)

  const audioData = data.slice(2 + textLen)

  let sentence = rawText
  const metadata: TTSChunkMetadata = {}

  if (rawText.startsWith('{')) {
    try {
      const parsed = JSON.parse(rawText)
      if (parsed && typeof parsed === 'object') {
        sentence = String((parsed as { text?: unknown }).text ?? rawText)
        const v = (parsed as { v?: unknown }).v
        const segmentId = (parsed as { segment_id?: unknown }).segment_id
        const segmentIndex = (parsed as { segment_index?: unknown }).segment_index
        const preemptive = (parsed as { preemptive?: unknown }).preemptive
        const chunkIndex = (parsed as { chunk_index?: unknown }).chunk_index
        const chunkLast = (parsed as { chunk_last?: unknown }).chunk_last

        if (typeof v === 'number') metadata.version = v
        if (typeof segmentId === 'string') metadata.segmentId = segmentId
        if (typeof segmentIndex === 'number') metadata.segmentIndex = segmentIndex
        if (typeof preemptive === 'boolean') metadata.preemptive = preemptive
        if (typeof chunkIndex === 'number') metadata.chunkIndex = chunkIndex
        if (typeof chunkLast === 'boolean') metadata.chunkLast = chunkLast
      }
    } catch {
      // deprecated plain text chunk
    }
  }

  return { sentence, audioData, metadata }
}

/**
 * Create a TTS chunk with embedded sentence text.
 * (For testing or client-to-client scenarios)
 *
 * @param sentence - The sentence text
 * @param audioData - Raw audio data
 * @returns Complete TTS chunk with length prefix
 */
export function createTTSChunk(
  sentence: string,
  audioData: Uint8Array,
  metadata: TTSChunkMetadata | null = null
): Uint8Array {
  const payload = metadata
    ? JSON.stringify({
      text: sentence,
      v: metadata.version,
      segment_id: metadata.segmentId,
      segment_index: metadata.segmentIndex,
      chunk_index: metadata.chunkIndex,
      chunk_last: metadata.chunkLast,
    })
    : sentence

  const textBytes = new TextEncoder().encode(payload)
  const textLen = textBytes.length
  const totalLen = 2 + textLen + audioData.length

  const result = new Uint8Array(4 + totalLen)
  const view = new DataView(result.buffer)

  view.setUint32(0, totalLen, false) // big-endian
  view.setUint16(4, textLen, false) // big-endian

  result.set(textBytes, 6)
  result.set(audioData, 6 + textLen)

  return result
}
