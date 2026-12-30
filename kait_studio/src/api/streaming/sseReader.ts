import type { SSEEvent } from '../conversationCorpus.contract'
import { createSSEChunkParser } from '../../utils/streaming/sseChunkParser'

export interface SSEReaderOptions {
  allowRawJsonLine?: boolean
  defaultEvent?: string
  onParseError?: (rawPayload: string, error: unknown) => void
  stopWhen?: (event: SSEEvent) => boolean
}

function parseSSEPayload(rawPayload: string, currentEvent: string): SSEEvent | null {
  const trimmed = rawPayload.trim()
  if (!trimmed) return null

  const parsed = JSON.parse(trimmed) as unknown
  if (parsed && typeof parsed === 'object') {
    const envelope = parsed as Record<string, unknown>
    const eventName =
      typeof envelope.event === 'string'
        ? envelope.event
        : typeof envelope.type === 'string'
          ? envelope.type
          : currentEvent
    const eventData = envelope.data !== undefined ? envelope.data : envelope
    return { event: eventName, data: eventData }
  }

  return { event: currentEvent, data: parsed }
}

function isSSEFrameLine(line: string): boolean {
  return line === '' || line.startsWith(':') || /^[a-zA-Z-]+:/.test(line)
}

export async function consumeSSEStream(
  response: Response,
  onEvent: (event: SSEEvent) => void,
  options: SSEReaderOptions = {}
): Promise<void> {
  if (!response.body) return

  const defaultEvent = options.defaultEvent || 'message'
  const allowRawJsonLine = Boolean(options.allowRawJsonLine)

  const reader = response.body.getReader()
  const decoder = new TextDecoder()
  let buffer = ''
  let shouldStop = false

  const parseAndEmit = (rawPayload: string, currentEvent: string): void => {
    try {
      const event = parseSSEPayload(rawPayload, currentEvent)
      if (event) {
        onEvent(event)
        if (options.stopWhen?.(event)) {
          shouldStop = true
        }
      }
    } catch (error) {
      options.onParseError?.(rawPayload, error)
    }
  }

  const parser = createSSEChunkParser({
    onEventData: (rawPayload, currentEvent) => {
      parseAndEmit(rawPayload, currentEvent || defaultEvent)
      return shouldStop
    },
  })

  const processLine = (line: string): void => {
    const normalizedLine = line.replace(/\r$/, '')
    if (isSSEFrameLine(normalizedLine)) {
      if (parser.pushLine(normalizedLine)) {
        shouldStop = true
      }
      return
    }

    if (!allowRawJsonLine) {
      return
    }

    if (parser.flush()) {
      shouldStop = true
      return
    }
    parseAndEmit(normalizedLine, defaultEvent)
  }

  try {
    while (true) {
      if (shouldStop) break
      const { done, value } = await reader.read()
      if (done) break

      buffer += decoder.decode(value, { stream: true })
      const lines = buffer.split('\n')
      buffer = lines.pop() || ''

      for (const line of lines) {
        processLine(line)
        if (shouldStop) break
      }

      if (shouldStop) {
        await reader.cancel().catch(() => undefined)
        break
      }
    }

    const tail = decoder.decode()
    if (tail) {
      buffer += tail
    }

    if (buffer && !shouldStop) {
      processLine(buffer)
      buffer = ''
    }

    if (!shouldStop && parser.flush()) {
      shouldStop = true
    }
  } finally {
    reader.releaseLock()
  }
}
