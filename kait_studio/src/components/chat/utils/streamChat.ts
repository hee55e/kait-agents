/**
 * Streaming chat API functions facade.
 *
 * Public contract is preserved at this entrypoint while implementation details
 * are delegated to SRP-focused modules under `utils/streaming/`.
 */

import { routeToEventBus as routeToEventBusCore } from './streaming/eventRouting'
import type { EventTransport, SSEEvent, SSEEventData } from './streaming/contracts'

export type {
  Attachment,
  CommunicationMode,
  ExecuteResponse,
  SSEEvent,
  SSEEventCallback,
  SSEEventData,
  StreamReconnectCallback,
  StreamReconnectEvent,
  StreamReconnectPolicy,
} from './streaming/contracts'

export { getCommunicationMode, getStreamReconnectPolicy, setCommunicationMode } from './streaming/config'
export { streamChat } from './streaming/chatStream'
export { streamExecutionEvents } from './streaming/chatStream'
export { streamChatEphemeral, streamResume } from './streaming/auxiliaryStream'

export type {
  CancelSessionExecutionsResponse,
  CancelExecutionResponse,
  ExecutionStatusResponse,
  ExecutionInputInjectionResponse,
  RequestExecutionInputInjectionPayload,
  SaveInterruptedMessageResponse,
  SessionRuntimeStatusResponse,
} from './streaming/persistence'

export {
  cancelSessionExecutions,
  cancelExecution,
  getExecutionStatus,
  getSessionRuntimeStatus,
  requestExecutionInputInjection,
  saveInterruptedMessage,
} from './streaming/persistence'

export function routeToEventBus(data: SSEEventData, transport: EventTransport = 'sse'): void {
  routeToEventBusCore(data, transport)
}

export function routeEvent(data: SSEEventData, mode: 'sse' | 'websocket') {
  // Legacy routing bridge
  routeToEventBus(data, mode)
}
