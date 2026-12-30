import type { AIInstance } from '../../api/aiCore.contract'
import type {
  Session,
  SessionCollaborationActivityItem,
  SessionCollaborationParticipant,
  SessionCollaborationResponse,
  SessionCollaborationUnavailableSource,
} from '../../api/conversationCorpus.contract'
import type {
  DelegatedWorkerActivityItem,
  DelegatedWorkerActivityStatus,
} from '../../api/delegatedWorkerActivity.contract'
import type { WorkerActivityStatus } from '../../components/chat/sessionActivity/sessionActivityTypes'
import { toRenderableProfileImageUrl } from '../../utils/profileImageGuard'

export interface WorkHubAIIdentity {
  aiInstanceId: string
  name: string
  profileImageUrl: string | null
}

export interface WorkHubWorkerIdentity {
  id: string
  ticketId: string
  executionId: string
  parentExecutionId: string | null
  childSessionId: string | null
  childSessionKey: string | null
  childSessionName: string | null
  aiInstanceId: string | null
  name: string
  profileImageUrl: string | null
  status: WorkerActivityStatus
  taskSummary: string | null
  lastEventAt: string | null
  unread: boolean
}

export interface WorkHubParticipant {
  key: string
  kind: SessionCollaborationParticipant['kind']
  id: string | null
  name: string | null
}

export interface WorkHubActivityItem {
  key: string
  actorKind: SessionCollaborationActivityItem['actor_kind']
  actorId: string | null
  actorName: string | null
  content: string
  timestamp: string | null
  messageOrder: number | null
}

export interface WorkHubSessionGroup {
  sessionId: string
  name: string | null
  preview: string | null
  updatedAt: string | null
  executionStatus: Session['execution_status']
  messageCount: number
  sessionAI: WorkHubAIIdentity
  participants: WorkHubParticipant[]
  workers: WorkHubWorkerIdentity[]
  activity: WorkHubActivityItem[]
  unavailableSources: SessionCollaborationUnavailableSource[]
}

function asNonEmptyString(value: unknown): string | null {
  if (typeof value !== 'string') return null
  const trimmed = value.trim()
  return trimmed.length > 0 ? trimmed : null
}

function asMessageOrder(value: unknown): number | null {
  return typeof value === 'number' && Number.isInteger(value) && value >= 0 ? value : null
}

function readAIInstanceId(ai: AIInstance): string | null {
  return asNonEmptyString(ai.ai_instance_id) ?? asNonEmptyString(ai.id)
}

function toWorkerStatus(status: DelegatedWorkerActivityStatus): WorkerActivityStatus {
  switch (status) {
    case 'processing':
    case 'processing_stale':
      return 'running'
    case 'completed_unread':
    case 'terminal_unread':
      return 'terminal_unread'
    case 'completed_delivered':
    case 'failed_delivered':
    case 'cancelled_delivered':
    case 'terminal_delivered':
      return 'delivered'
    case 'completed_seen':
      return 'completed'
    case 'failed_unread':
    case 'failed_seen':
      return 'failed'
    case 'cancelled_unread':
    case 'cancelled_seen':
      return 'cancelled'
    case 'terminal_seen':
      return 'seen'
    default:
      return 'blocked'
  }
}

function projectWorker(
  worker: DelegatedWorkerActivityItem,
  aiInstances: AIInstance[],
): WorkHubWorkerIdentity | null {
  const ticketId = asNonEmptyString(worker.ticket_id)
  if (!ticketId) return null

  const aiInstanceId = asNonEmptyString(worker.worker_ai_id)
  const aiMetadata = aiInstanceId
    ? aiInstances.find((candidate) => readAIInstanceId(candidate) === aiInstanceId)
    : undefined
  const childSessionId = asNonEmptyString(worker.worker_session_id)

  return {
    id: ticketId,
    ticketId,
    executionId: ticketId,
    parentExecutionId: asNonEmptyString(worker.parent_execution_id),
    childSessionId,
    childSessionKey: childSessionId,
    childSessionName: asNonEmptyString(worker.worker_session_name),
    aiInstanceId,
    name: asNonEmptyString(worker.worker_name) ?? asNonEmptyString(aiMetadata?.name) ?? '',
    profileImageUrl: toRenderableProfileImageUrl(aiMetadata?.profile_image_url),
    status: toWorkerStatus(worker.status),
    taskSummary: asNonEmptyString(worker.task_summary),
    lastEventAt: asNonEmptyString(worker.updated_at) ?? asNonEmptyString(worker.created_at),
    unread: Boolean(worker.unread),
  }
}

function projectParticipant(
  participant: SessionCollaborationParticipant,
): WorkHubParticipant | null {
  const key = asNonEmptyString(participant.key)
  if (!key) return null
  return {
    key,
    kind: participant.kind,
    id: asNonEmptyString(participant.id),
    name: asNonEmptyString(participant.name),
  }
}

function projectActivityItem(
  item: SessionCollaborationActivityItem,
): WorkHubActivityItem | null {
  const key = asNonEmptyString(item.key)
  const content = asNonEmptyString(item.content)
  if (!key || !content) return null
  return {
    key,
    actorKind: item.actor_kind,
    actorId: asNonEmptyString(item.actor_id),
    actorName: asNonEmptyString(item.actor_name),
    content,
    timestamp: asNonEmptyString(item.timestamp),
    messageOrder: asMessageOrder(item.message_order),
  }
}

export function createWorkHubSessionGroup(params: {
  ai: AIInstance
  aiInstances?: AIInstance[]
  session: Session
  collaboration: SessionCollaborationResponse
}): WorkHubSessionGroup | null {
  const { ai, aiInstances = [], session, collaboration } = params
  const sessionId = asNonEmptyString(session.session_id) ?? asNonEmptyString(session.id)
  const collaborationSessionId = asNonEmptyString(collaboration.session_id)
  const aiInstanceId = asNonEmptyString(session.ai_instance_id)
    ?? asNonEmptyString(collaboration.lead_ai_instance_id)
    ?? readAIInstanceId(ai)
  if (!sessionId || !collaborationSessionId || sessionId !== collaborationSessionId || !aiInstanceId) return null

  const sessionAI: WorkHubAIIdentity = {
    aiInstanceId,
    name: asNonEmptyString(ai.name) ?? 'KAIT AI',
    profileImageUrl: toRenderableProfileImageUrl(ai.profile_image_url),
  }
  const workers = (Array.isArray(collaboration.workers) ? collaboration.workers : [])
    .map((worker) => projectWorker(worker, aiInstances))
    .filter((worker): worker is WorkHubWorkerIdentity => worker !== null)
  const participants = (Array.isArray(collaboration.participants) ? collaboration.participants : [])
    .map(projectParticipant)
    .filter((participant): participant is WorkHubParticipant => participant !== null)
  const activity = (Array.isArray(collaboration.activity) ? collaboration.activity : [])
    .map(projectActivityItem)
    .filter((item): item is WorkHubActivityItem => item !== null)

  return {
    sessionId,
    name: asNonEmptyString(session.name),
    preview: asNonEmptyString(session.preview),
    updatedAt: asNonEmptyString(session.last_message_time)
      ?? asNonEmptyString(session.updated_at)
      ?? asNonEmptyString(session.created_at),
    executionStatus: session.execution_status ?? null,
    messageCount: typeof session.display_message_count === 'number'
      ? session.display_message_count
      : (typeof session.message_count === 'number' ? session.message_count : activity.length),
    sessionAI,
    participants,
    workers,
    activity,
    unavailableSources: Array.isArray(collaboration.unavailable_sources)
      ? collaboration.unavailable_sources
      : [],
  }
}

export function canWorkHubStopSessionObservation(subscription: {
  status?: string | null
  sourceKind?: string | null
  transcriptOwner?: string | null
  executionId?: string | null
} | null | undefined): boolean {
  return Boolean(
    subscription
    && subscription.status === 'idle'
    && subscription.sourceKind === 'activity'
    && subscription.transcriptOwner === 'activity'
    && !subscription.executionId
  )
}

export function isWorkHubSessionActive(group: WorkHubSessionGroup): boolean {
  return group.executionStatus === 'queued'
    || group.executionStatus === 'streaming'
    || group.executionStatus === 'hitl'
    || group.workers.some((worker) => worker.status === 'running')
}
