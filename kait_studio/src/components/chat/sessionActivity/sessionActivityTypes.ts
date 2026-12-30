export type SessionActivitySurfaceVariant = 'panel' | 'full' | 'mini'

export type SessionActivityPinMode = 'auto' | 'pinned'
export type SessionActivityRevealState = 'hidden' | 'peek' | 'expanded'

export type SessionActivitySectionKind =
  | 'overview'
  | 'workers'
  | 'runtime'
  | 'files'
  | 'corpus'
  | 'generated'
  | 'agents'

export type WorkerActivityStatus =
  | 'running'
  | 'completed'
  | 'failed'
  | 'blocked'
  | 'cancelled'
  | 'terminal_unread'
  | 'delivered'
  | 'seen'


export type WorkerCoordinationKind = 'independent' | 'single_worker_yield' | 'evidence_cohort'

export type WorkerCoordinationStatus =
  | 'waiting_on_worker'
  | 'worker_result_available'
  | 'continuation_deferred'
  | 'continuation_queued'
  | 'continuation_running'
  | 'continuation_retrying'
  | 'result_applied'
  | 'closed'

export type WorkerCoordinationPhase = 'waiting' | 'resuming' | 'takeover' | 'retrying' | 'settled' | 'closed'

export interface SessionActivitySectionSnapshot {
  kind: SessionActivitySectionKind
  label: string
  priority: number
  count?: number
  attention?: boolean
  stale?: boolean
}

export interface WorkerActivityProgress {
  currentStep?: number
  totalSteps?: number
  currentNodeId?: string | null
  summary?: string | null
  elapsedSeconds?: number
  lastUpdateAgeSeconds?: number
}

export interface WorkerSessionActivityItem {
  id: string
  parentSessionId: string | null
  childSessionId: string | null
  childSessionKey: string | null
  ticketId?: string | null
  executionId?: string | null
  workerAiId: string | null

  executionStatus?: string | null
  workerAiName: string
  workerProfileImageUrl?: string | null
  status: WorkerActivityStatus
  unread: boolean
  parentExecutionId?: string | null
  parentDisposition?: 'continue_independent' | 'yield_until_result' | null
  autoWakeExpected?: boolean

  coordinationKind: WorkerCoordinationKind
  coordinationStatus: WorkerCoordinationStatus | null
  coordinationPhase: WorkerCoordinationPhase | null
  coordinationActive: boolean
  coordinationLabel: string | null
  continuationExecutionId?: string | null
  continuationExecutionStatus?: string | null
  continuationAdmissionState?: string | null
  continuationQueueState?: string | null
  continuationErrorCode?: string | null
  continuationRecoverable?: boolean
  trackingLabel?: string | null

  progress?: WorkerActivityProgress | null
  summary?: string | null
  lastEventAt?: string | null
}


const ACTIVE_EXECUTION_STATUSES = new Set([
  'pending',
  'queued',
  'running',
  'streaming',
  'processing',
  'processing_stale',
])

export function isWorkerActivityOngoing(worker: WorkerSessionActivityItem): boolean {
  return (
    worker.coordinationActive
    || worker.status === 'running'
    || worker.status === 'blocked'
  )
}

export function resolveWorkerActivityStopExecutionId(
  worker: WorkerSessionActivityItem,
): string | null {
  const continuationStatus = String(worker.continuationExecutionStatus || '').trim().toLowerCase()
  if (
    worker.continuationExecutionId
    && ACTIVE_EXECUTION_STATUSES.has(continuationStatus)
  ) {
    return worker.continuationExecutionId
  }

  const executionStatus = String(worker.executionStatus || '').trim().toLowerCase()
  if (worker.ticketId && ACTIVE_EXECUTION_STATUSES.has(executionStatus)) {
    return worker.ticketId
  }
  return null
}

export interface ObservedExternalActorSessionActivityItem {
  id: string
  name: string | null
  lastSeenAt: string | null
  lastMessageOrder: number
}

export type SessionActivitySourceState = 'idle' | 'loading' | 'ready' | 'error'

export interface SessionActivitySourceStatus {
  actors: SessionActivitySourceState
  workers: SessionActivitySourceState
}

export interface RuntimeActivitySummary {
  server?: {
    activeCount: number
    activeExecutionIds: string[]
    executionSource?: string | null
    pendingInputCount?: number
    hasPendingHitl?: boolean
  }
  subscription?: {
    status: string
    sourceKind: string
    executionId?: string | null
    notify: boolean
    transcriptOwner: 'chat' | 'activity' | null
    lastUpdatedAt: number
  }
}

export interface FileActivitySummary {
  count: number
  diffAvailable: boolean
}

export interface CorpusActivitySummary {
  count: number
}

export interface GeneratedActivitySummary {
  count: number
  settledTaskIds?: ReadonlySet<string>
}

export interface BackgroundTaskActivitySummary {
  /** Detached tool task ids whose terminal journal fact already settled their ACK. */
  settledTaskIds?: ReadonlySet<string>
  unavailable?: boolean
}

export interface SessionActivityDetailsController {
  open: () => void
}

export interface SessionActivitySnapshot {
  sessionId: string | null
  sessionKey: string
  sessionName?: string | null
  aiInstanceId?: string | null
  aiName?: string | null
  generatedAt: number
  sections: SessionActivitySectionSnapshot[]
  workers: WorkerSessionActivityItem[]

  observedExternalActors: ObservedExternalActorSessionActivityItem[]
  sourceStatus: SessionActivitySourceStatus
  runtime: RuntimeActivitySummary
  files: FileActivitySummary
  corpus: CorpusActivitySummary
  generated: GeneratedActivitySummary
  backgroundTasks?: BackgroundTaskActivitySummary
}
