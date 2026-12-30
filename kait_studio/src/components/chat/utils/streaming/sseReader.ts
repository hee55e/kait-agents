import { createSSEChunkParser, type SSEChunkParserOptions } from '../../../../utils/streaming/sseChunkParser'

export function getResponseReader(
  response: Response
): ReadableStreamDefaultReader<Uint8Array> {
  const reader = response.body?.getReader()
  if (!reader) {
    throw new Error('Failed to get response reader')
  }
  return reader
}

export async function consumeSSEReader(
  reader: ReadableStreamDefaultReader<Uint8Array>,
  options: SSEChunkParserOptions
): Promise<void> {
  const decoder = new TextDecoder()
  const parser = createSSEChunkParser(options)
  let completedNaturally = false
  let shouldCancelReader = false

  try {
    while (true) {
      const { done, value } = await reader.read()
      if (done) {
        completedNaturally = true
        break
      }

      const chunk = decoder.decode(value, { stream: true })
      if (parser.pushChunk(chunk)) {
        shouldCancelReader = true
        return
      }
    }

    const tail = decoder.decode()
    if (tail && parser.pushChunk(tail)) return
    parser.flush()
  } catch (error) {
    shouldCancelReader = true
    throw error
  } finally {
    if (shouldCancelReader && !completedNaturally) {
      await reader.cancel().catch(() => undefined)
    }
    reader.releaseLock()
  }
}
