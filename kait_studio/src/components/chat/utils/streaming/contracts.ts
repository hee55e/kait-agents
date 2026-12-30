import type { SSEEvent, SSEEventData } from '../../contracts/sse'

export type CommunicationMode = 'sse' | 'websocket'
export type EventTransport = CommunicationMode

export type { SSEEvent, SSEEventData }

export interface ExecuteResponse {
  execution_id: string
  events_url: string
}

export interface Attachment {
  type: string
  data: string
  mime_type?: string
  filename?: string
  [key: string]: unknown
}

export type SSEEventCallback = (data: SSEEventData) => void

export interface StreamReconnectPolicy {
  maxAttempts: number
  backoffMs: number[]
}

export interface StreamReconnectEvent {
  executionId: string
  attempt: number
  maxAttempts: number
  reason: string
  nextDelayMs: number
}

export type StreamReconnectCallback = (event: StreamReconnectEvent) => void
