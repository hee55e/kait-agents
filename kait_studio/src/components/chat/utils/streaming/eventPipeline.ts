import { parseRealtimeEventPayload } from '../../../../utils/realtimeEventNormalizer'
import type { SSEChunkEventMeta } from '../../../../utils/streaming/sseChunkParser'
import type { EventTransport, SSEEventCallback, SSEEventData } from './contracts'
import { routeToEventBus, shouldStopStreaming } from './eventRouting'
import { getActiveStreamingDiagnosticsRecorder } from './streamDiagnostics'

export interface CreateSSEPayloadHandlerOptions {
  onEvent: SSEEventCallback
  transport?: EventTransport
  mapEvent?: (data: SSEEventData) => SSEEventData
  stopWhen?: (data: SSEEventData, eventType: string) => boolean
}

export function createSSEPayloadHandler(options: CreateSSEPayloadHandlerOptions) {
  const { onEvent, transport = 'sse', mapEvent, stopWhen } = options

  return (
    jsonPayload: string,
    sseEventType: string,
    meta?: SSEChunkEventMeta
  ): boolean => {
    const startedAt = globalThis.performance?.now?.() ?? Date.now()
    const receivedWallMs = Date.now()
    const recorder = getActiveStreamingDiagnosticsRecorder()
    let sessionKey = 'unknown'
    const data = parseRealtimeEventPayload(jsonPayload, sseEventType)
    if (!data) {
      if (recorder) {
        recorder.recordTiming(sessionKey, 'receive_parse', (globalThis.performance?.now?.() ?? Date.now()) - startedAt)
      }
      return false
    }

    const dataWithTransportId = meta?.id && !data.id && !data.event_id
      ? { ...data, id: meta.id, event_id: meta.id }
      : data
    const scopedData = mapEvent ? mapEvent(dataWithTransportId) : dataWithTransportId
    const eventType = scopedData.event || scopedData.type || ''
    sessionKey = recorder?.recordEventReceived({
      eventType,
      data: scopedData,
      transport,
      rawPayloadBytes: jsonPayload.length,
      receivedAtMs: startedAt,
      receivedWallMs,
    }) || sessionKey
    recorder?.recordTiming(
      sessionKey,
      'receive_parse',
      (globalThis.performance?.now?.() ?? Date.now()) - startedAt
    )
    routeToEventBus(scopedData, transport)
    onEvent(scopedData)

    if (stopWhen) {
      return stopWhen(scopedData, eventType)
    }
    return shouldStopStreaming(eventType)
  }
}
