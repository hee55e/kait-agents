import type { TranslationKey } from '../../../locales'
import type {
  ObservedExternalActorSessionActivityItem,
  RuntimeActivitySummary,
  WorkerActivityStatus,
  WorkerSessionActivityItem,
} from '../../chat/sessionActivity'

export type CollaborationEntityKind = 'owner_user' | 'external_user' | 'resident_ai'
export type CollaborationRelation = 'account_owner' | 'session_ai' | 'called_worker' | 'observed_sender'
export type CollaborationProjectionAuthority =
  | 'auth_account'
  | 'session_context'
  | 'session_activity'
  | 'session_history_actor_projection'

export interface CollaborationIdentityInput {
  id: string
  name: string
  profileImageUrl?: string | null
}

export interface SessionCollaborationEntity {
  aiInstanceId: string | null
  id: string
  sourceId: string
  kind: CollaborationEntityKind
  relation: CollaborationRelation
  authority: CollaborationProjectionAuthority
  name: string
  profileImageUrl: string | null
  sessionId: string | null
  sessionKey: string | null
  status: WorkerActivityStatus | null
  ticketId: string | null
  executionId: string | null
}

export type SessionObservationState = 'not_observing' | 'observing' | 'attention'

export interface SessionObservationPresentation {
  state: SessionObservationState
  canStart: boolean
  canStop: boolean
  canMarkSeen: boolean
}

export const COLLABORATION_RELATION_LABEL_KEYS: Record<CollaborationRelation, TranslationKey> = {
  account_owner: 'aiSessions.collaboration.relations.accountOwner',
  session_ai: 'aiSessions.collaboration.relations.sessionAI',
  called_worker: 'aiSessions.collaboration.relations.calledWorker',
  observed_sender: 'aiSessions.collaboration.relations.observedSender',
}

export const WORKER_STATUS_LABEL_KEYS: Record<WorkerActivityStatus, TranslationKey> = {
  running: 'aiSessions.collaboration.workerStatus.running',
  completed: 'aiSessions.collaboration.workerStatus.completed',
  failed: 'aiSessions.collaboration.workerStatus.failed',
  blocked: 'aiSessions.collaboration.workerStatus.blocked',
  cancelled: 'aiSessions.collaboration.workerStatus.cancelled',
  terminal_unread: 'aiSessions.collaboration.workerStatus.terminalUnread',
  delivered: 'aiSessions.collaboration.workerStatus.delivered',
  seen: 'aiSessions.collaboration.workerStatus.seen',
}

function normalizeText(value: unknown): string {
  return typeof value === 'string' ? value.trim() : ''
}

function toWorkerEntity(
  worker: WorkerSessionActivityItem,
  workerFallbackName: string,
): SessionCollaborationEntity {
  const workerName = normalizeText(worker.workerAiName)
  return {
    id: `worker:${worker.id}`,
    aiInstanceId: normalizeText(worker.workerAiId) || null,
    sourceId: worker.id,
    kind: 'resident_ai',
    relation: 'called_worker',
    authority: 'session_activity',
    name: workerName && workerName !== 'Worker AI' ? workerName : workerFallbackName,
    profileImageUrl: normalizeText(worker.workerProfileImageUrl) || null,
    sessionId: normalizeText(worker.childSessionId) || null,
    sessionKey: normalizeText(worker.childSessionKey) || null,
    status: worker.status,
    ticketId: normalizeText(worker.ticketId) || null,
    executionId: normalizeText(worker.executionId) || null,
  }
}

export function buildSessionCollaborationEntities(input: {
  owner?: CollaborationIdentityInput | null
  sessionAI?: CollaborationIdentityInput | null
  observedExternalActors?: ObservedExternalActorSessionActivityItem[]
  workers?: WorkerSessionActivityItem[]
  workerFallbackName: string
}): SessionCollaborationEntity[] {
  const entities: SessionCollaborationEntity[] = []

  if (input.owner && normalizeText(input.owner.name)) {
    entities.push({
      id: `owner:${normalizeText(input.owner.id) || 'current'}`,
      aiInstanceId: null,
      sourceId: normalizeText(input.owner.id) || 'current',
      kind: 'owner_user',
      relation: 'account_owner',
      authority: 'auth_account',
      name: normalizeText(input.owner.name),
      profileImageUrl: normalizeText(input.owner.profileImageUrl) || null,
      sessionId: null,
      sessionKey: null,
      status: null,
      ticketId: null,
      executionId: null,
    })
  }

  if (input.sessionAI && normalizeText(input.sessionAI.name)) {
    entities.push({
      id: `ai:${normalizeText(input.sessionAI.id) || 'current'}`,
      aiInstanceId: normalizeText(input.sessionAI.id) || null,
      sourceId: normalizeText(input.sessionAI.id) || 'current',
      kind: 'resident_ai',
      relation: 'session_ai',
      authority: 'session_context',
      name: normalizeText(input.sessionAI.name),
      profileImageUrl: normalizeText(input.sessionAI.profileImageUrl) || null,
      sessionId: null,
      sessionKey: null,
      status: null,
      ticketId: null,
      executionId: null,
    })
  }

  ;(input.observedExternalActors || []).forEach((actor) => {
    const sourceId = normalizeText(actor.id)
    const name = normalizeText(actor.name) || sourceId
    if (!sourceId || !name) return
    entities.push({
      id: `observed-sender:${sourceId}`,
      aiInstanceId: null,
      sourceId,
      kind: 'external_user',
      relation: 'observed_sender',
      authority: 'session_history_actor_projection',
      name,
      profileImageUrl: null,
      sessionId: null,
      sessionKey: null,
      status: null,
      ticketId: null,
      executionId: null,
    })
  })

  const workerFallbackName = normalizeText(input.workerFallbackName)
  ;(input.workers || []).forEach((worker) => {
    entities.push(toWorkerEntity(worker, workerFallbackName))
  })

  return entities
}

export function resolveSessionObservationPresentation(
  runtime: RuntimeActivitySummary,
): SessionObservationPresentation {
  const subscription = runtime.subscription
  if (!subscription) {
    return {
      state: 'not_observing',
      canStart: true,
      canStop: false,
      canMarkSeen: false,
    }
  }

  if (subscription.notify) {
    return {
      state: 'attention',
      canStart: false,
      canStop: false,
      canMarkSeen: true,
    }
  }

  const canStop = (
    subscription.status === 'idle'
    && subscription.transcriptOwner === 'activity'
    && !normalizeText(subscription.executionId)
  )

  return {
    state: 'observing',
    canStart: false,
    canStop,
    canMarkSeen: false,
  }
}
