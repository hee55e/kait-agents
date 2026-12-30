/**
 * EventBus public facade.
 * Path contract: consumers should import from `services/eventBus`.
 *
 * Note:
 * - Runtime implementation stays in `eventBus.runtime.ts`
 * - All contract declarations are owned by `eventBus.contracts.ts`
 */

import { UniversalEventBus as RuntimeUniversalEventBus } from './eventBus.runtime'
import type {
  RealtimeTransport,
  SSEEventPayload,
} from './eventBus.contracts'

export {
  EVENT_TO_TARGET_MAP,
  ROUTED_SSE_EVENT_TYPES,
  SyncAction,
  SyncTarget,
} from './eventBus.contracts'
export type {
  GlobalSyncEvent,
  RealtimeAlert,
  SyncActionType,
  SyncEvent,
  SyncTargetType,
} from './eventBus.contracts'

class UniversalEventBus extends RuntimeUniversalEventBus {
  processRealtimeEvent(event: SSEEventPayload, transport: RealtimeTransport = 'sse'): void {
    super.processRealtimeEvent(event, transport)
  }

  processSSEEvent(event: SSEEventPayload): void {
    super.processSSEEvent(event)
  }

  processWebSocketEvent(event: SSEEventPayload): void {
    super.processWebSocketEvent(event)
  }

  processWebhookEvent(event: SSEEventPayload): void {
    super.processWebhookEvent(event)
  }
}

export const eventBus = new UniversalEventBus()

if (typeof window !== 'undefined' && process.env.NODE_ENV === 'development') {
  (window as unknown as { __KAIT_EVENT_BUS__: UniversalEventBus }).__KAIT_EVENT_BUS__ = eventBus
  console.log(
    '%c[KAIT] Event Bus available. Use window.__KAIT_EVENT_BUS__ for debugging.',
    'color: #2CB67D'
  )
}
