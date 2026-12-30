import type { SessionActivitySurfaceVariant, WorkerSessionActivityItem } from '../sessionActivity'

export type QueueWorkbenchVariant = SessionActivitySurfaceVariant

export type QueueWorkbenchStatus = 'queued' | 'launching' | 'running' | 'completed' | 'failed' | 'cancelled' | string

export interface QueueWorkbenchItem {
  queueItemId: string
  status: QueueWorkbenchStatus
  position: number | null
  instruction: string
  workerSessionId: string | null
  workerAiId: string | null
  rootTicketId: string | null
  afterTicketId: string | null
  launchedTicketId: string | null
  createdAt: string | null
  updatedAt: string | null
  launchedAt: string | null
  completedAt: string | null
}

export interface QueueWorkbenchSnapshot {
  sessionId: string | null
  sessionKey: string
  sessionName: string | null
  workers: WorkerSessionActivityItem[]
  selectedTicketId: string | null
  selectedWorker: WorkerSessionActivityItem | null
  items: QueueWorkbenchItem[]
  loading: boolean
  refreshing: boolean
  submitting: boolean
  error: string | null
  lastUpdatedAt: number | null
  canSubmit: boolean
  selectTicket: (ticketId: string | null) => void
  refresh: () => Promise<void>
  submitQueueInstruction: (instruction: string) => Promise<boolean>
}
