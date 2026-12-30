export interface SSEChunkEventMeta {
  id?: string
}

export interface SSEChunkParserOptions {
  onEventData: (
    jsonPayload: string,
    sseEventType: string,
    meta?: SSEChunkEventMeta
  ) => boolean | void
  /**
   * Called for every SSE comment line (`: ...`). Servers use comment frames as
   * keep-alive pings (WHATWG SSE); they carry no event but prove the transport
   * is alive, so a silence watchdog must count them.
   */
  onComment?: (comment: string) => void
}

export function createSSEChunkParser(options: SSEChunkParserOptions) {
  let buffer = ''
  let currentEventType = 'message'
  let currentEventId: string | null = null
  let dataLines: string[] = []

  const resetEventFrame = (): void => {
    currentEventType = 'message'
    currentEventId = null
  }

  const dispatch = (): boolean => {
    if (dataLines.length === 0) {
      resetEventFrame()
      return false
    }

    const payload = dataLines.join('\n')
    const eventId = currentEventId
    dataLines = []
    const shouldStop = options.onEventData(
      payload,
      currentEventType,
      eventId ? { id: eventId } : undefined
    ) === true
    resetEventFrame()
    return shouldStop
  }

  const processLine = (line: string): boolean => {
    const normalizedLine = line.replace(/\r$/, '')

    if (normalizedLine === '') {
      return dispatch()
    }

    if (normalizedLine.startsWith(':')) {
      options.onComment?.(normalizedLine.slice(1).trim())
      return false
    }

    if (normalizedLine.startsWith('event:')) {
      currentEventType = normalizedLine.slice(6).trim() || 'message'
      return false
    }

    if (normalizedLine.startsWith('id:')) {
      currentEventId = normalizedLine.slice(3).trim() || null
      return false
    }

    if (normalizedLine.startsWith('data:')) {
      dataLines.push(normalizedLine.slice(5).replace(/^\s/, ''))
    }

    return false
  }

  return {
    pushLine(line: string): boolean {
      return processLine(line)
    },

    pushChunk(chunk: string): boolean {
      if (!chunk) return false
      buffer += chunk

      const lines = buffer.split(/\r?\n/)
      buffer = lines.pop() || ''

      for (const line of lines) {
        if (processLine(line)) return true
      }

      return false
    },

    flush(): boolean {
      if (buffer) {
        if (processLine(buffer)) return true
        buffer = ''
      }
      return dispatch()
    },
  }
}
