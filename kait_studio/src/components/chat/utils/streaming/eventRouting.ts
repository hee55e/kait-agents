import { eventBus } from '../../../../services/eventBus'
import {
  isRoutedEventType,
  isTerminalEventType,
} from '../../contracts/realtimeEvents'
import {
  type EventTransport,
  type SSEEventData,
} from './contracts'

export function routeToEventBus(data: SSEEventData, transport: EventTransport = 'sse'): void {
  const eventType = data?.event || data?.type
  if (!isRoutedEventType(eventType)) return

  if (transport === 'websocket') {
    eventBus.processWebSocketEvent(data)
    return
  }
  eventBus.processSSEEvent(data)
}

export function shouldStopStreaming(eventType: string | undefined): boolean {
  return isTerminalEventType(eventType)
}
