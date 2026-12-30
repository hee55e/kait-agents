import { useEffect, useMemo, useRef, useState } from 'react'
import { shallow } from 'zustand/shallow'

import apiClient from '../../../api/client'
import { createBackgroundTaskActivityApi } from '../../../api/backgroundTaskActivityApi'
import type {
  DelegatedWorkerActivityItem,
  DelegatedWorkerCoordinationKind,
  DelegatedWorkerCoordinationStatus,
} from '../../../api/delegatedWorkerActivity.contract'
import type {
  SessionObservedExternalActor,
} from '../../../api/conversationCorpus.contract'
import useStore from '../../../stores/useStore'
import type { ChatMessage } from '../core/types'
import { buildBackgroundTaskActivity } from './backgroundTaskProjection'
import {
  getOrderedChatSubscriptions,
  getSessionSubscriptionTone,
  resolveSessionSubscription,
  useSessionSubscriptionIndex,
  type SessionSubscriptionSummary,
} from '../utils/sessionSubscriptions'
import type {
  ObservedExternalActorSessionActivityItem,
  RuntimeActivitySummary,
  SessionActivitySnapshot,
  SessionActivitySourceState,
  WorkerActivityStatus,
  WorkerCoordinationKind,
  WorkerCoordinationPhase,
  WorkerCoordinationStatus,
  WorkerSessionActivityItem,
} from './sessionActivityTypes'

const normalizeText = (value: unknown): string => (typeof value === 'string' ? value.trim() : '')


export const SESSION_COORDINATION_REFRESH_MS = 2_000
export const SESSION_WORKER_ACTIVITY_TIMEOUT_MS = 5_000

const COORDINATION_KIND_SET = new Set<DelegatedWorkerCoordinationKind>([
  'independent',
  'single_worker_yield',
  'evidence_cohort',
])

const COORDINATION_STATUS_SET = new Set<DelegatedWorkerCoordinationStatus>([
  'waiting_on_worker',
  'worker_result_available',
  'continuation_deferred',
  'continuation_queued',
  'continuation_running',
  'continuation_retrying',
  'result_applied',
  'closed',
])

function normalizeCoordinationKind(value: unknown): WorkerCoordinationKind {
  const normalized = normalizeText(value) as DelegatedWorkerCoordinationKind
  return COORDINATION_KIND_SET.has(normalized) ? normalized : 'independent'
}

function normalizeCoordinationStatus(value: unknown): WorkerCoordinationStatus | null {
  const normalized = normalizeText(value) as DelegatedWorkerCoordinationStatus
  return COORDINATION_STATUS_SET.has(normalized) ? normalized : null
}

export function getWorkerCoordinationPresentation(
  status: WorkerCoordinationStatus | null,
): { phase: WorkerCoordinationPhase | null; label: string | null } {
  switch (status) {
    case 'waiting_on_worker':
      return { phase: 'waiting', label: 'Waiting for worker result' }
    case 'worker_result_available':
      return { phase: 'resuming', label: 'Worker result arrived' }
    case 'continuation_deferred':
      return { phase: 'resuming', label: 'Result arrived · resume deferred' }
    case 'continuation_queued':
      return { phase: 'resuming', label: 'Result arrived · resuming' }
    case 'continuation_running':
      return { phase: 'takeover', label: 'Continuation running' }
    case 'continuation_retrying':
      return { phase: 'retrying', label: 'Resume retrying' }
    case 'result_applied':
      return { phase: 'settled', label: 'Result applied' }
    case 'closed':
      return { phase: 'closed', label: 'Coordination closed' }
    default:
      return { phase: null, label: null }
  }
}

function toWorkerStatusFromActivity(status: string): WorkerActivityStatus {
  switch (status) {
    case 'processing':
    case 'processing_stale':
      return 'running'
    case 'completed_unread':
      return 'terminal_unread'
    case 'completed_seen':
      return 'completed'
    case 'completed_delivered':
    case 'failed_delivered':
    case 'cancelled_delivered':
    case 'terminal_delivered':
      return 'delivered'
    case 'failed_unread':
    case 'failed_seen':
      return 'failed'
    case 'cancelled_unread':
    case 'cancelled_seen':
      return 'cancelled'
    case 'terminal_unread':
      return 'terminal_unread'
    case 'terminal_seen':
      return 'seen'
    default:
      return 'blocked'
  }
}

function buildWorkerProgress(
  progress: DelegatedWorkerActivityItem['progress'],
): WorkerSessionActivityItem['progress'] {
  if (!progress || typeof progress !== 'object') return null
  const currentStep = Number.isInteger(progress.current_step) && Number(progress.current_step) > 0
    ? Number(progress.current_step)
    : undefined
  const totalSteps = Number.isInteger(progress.total_steps) && Number(progress.total_steps) > 0
    ? Number(progress.total_steps)
    : undefined
  const elapsedSeconds = Number.isInteger(progress.elapsed_seconds) && Number(progress.elapsed_seconds) >= 0
    ? Number(progress.elapsed_seconds)
    : undefined
  const lastUpdateAgeSeconds = Number.isInteger(progress.last_update_age_seconds) && Number(progress.last_update_age_seconds) >= 0
    ? Number(progress.last_update_age_seconds)
    : undefined
  const currentNodeId = normalizeText(progress.current_node_id) || null
  const summary = normalizeText(progress.summary) || null
  if (
    currentStep === undefined
    && totalSteps === undefined
    && elapsedSeconds === undefined
    && lastUpdateAgeSeconds === undefined
    && !currentNodeId
    && !summary
  ) return null
  return {
    currentStep,
    totalSteps,
    currentNodeId,
    summary,
    elapsedSeconds,
    lastUpdateAgeSeconds,
  }
}

export function buildWorkerItemFromActivity(
  item: DelegatedWorkerActivityItem,
  parentSessionId: string | null,
  aiInstances: unknown[]
): WorkerSessionActivityItem {
  const workerAiId = normalizeText(item.worker_ai_id) || null
  const aiMeta = workerAiId
    ? aiInstances.find((entry) => {
      if (!entry || typeof entry !== 'object') return false
      return normalizeText((entry as Record<string, unknown>).ai_instance_id) === workerAiId
    }) as Record<string, unknown> | undefined
    : undefined
  const workerAiName = normalizeText(item.worker_name) || normalizeText(aiMeta?.name) || 'Worker AI'
  const profileImageUrl = normalizeText(aiMeta?.profile_image_url) || null
  const childSessionId = normalizeText(item.worker_session_id) || null
  const ticketId = normalizeText(item.ticket_id) || null
  const parentExecutionId = normalizeText(item.parent_execution_id) || null
  const executionId = ticketId || parentExecutionId
  const coordinationKind = normalizeCoordinationKind(item.coordination_kind)
  const coordinationStatus = normalizeCoordinationStatus(item.coordination_status)
  const coordinationActive = coordinationKind === 'single_worker_yield' && Boolean(item.coordination_active)
  const coordinationPresentation = getWorkerCoordinationPresentation(coordinationStatus)
  const baseStatus = toWorkerStatusFromActivity(normalizeText(item.status))
  const status = coordinationActive
    ? (coordinationPresentation.phase === 'retrying' || coordinationPresentation.phase === 'resuming' ? 'blocked' : 'running')
    : baseStatus
  return {
    id: ticketId || childSessionId || `${workerAiName}:${item.updated_at || item.created_at || ''}`,
    parentSessionId: normalizeText(item.parent_session_id) || parentSessionId,
    childSessionId,
    childSessionKey: childSessionId,
    ticketId,
    executionId,

    executionStatus: normalizeText(item.execution_status) || null,
    workerAiId,
    workerAiName,
    workerProfileImageUrl: profileImageUrl,
    status,
    unread: Boolean(item.unread),
    parentExecutionId,
    parentDisposition: item.parent_disposition || null,
    autoWakeExpected: Boolean(item.auto_wake_expected),
    coordinationKind,
    coordinationStatus,
    coordinationPhase: coordinationPresentation.phase,
    coordinationActive,
    coordinationLabel: coordinationPresentation.label,
    continuationExecutionId: normalizeText(item.continuation_execution_id) || null,
    continuationExecutionStatus: normalizeText(item.continuation_execution_status) || null,
    continuationAdmissionState: normalizeText(item.continuation_admission_state) || null,
    continuationQueueState: normalizeText(item.continuation_queue_state) || null,
    continuationErrorCode: normalizeText(item.continuation_error_code) || null,
    continuationRecoverable: Boolean(item.continuation_recoverable),

    progress: buildWorkerProgress(item.progress),
    trackingLabel: normalizeText(item.task_summary) || null,
    summary: normalizeText(item.result_notification?.result_summary) || normalizeText(item.task_summary) || null,
    lastEventAt: normalizeText(item.updated_at) || normalizeText(item.created_at) || null,
  }
}

function buildObservedExternalActorItem(
  actor: SessionObservedExternalActor,
): ObservedExternalActorSessionActivityItem | null {
  const id = normalizeText(actor.id)
  if (!id || !Number.isInteger(actor.last_message_order) || actor.last_message_order < 0) return null
  return {
    id,
    name: normalizeText(actor.name) || null,
    lastSeenAt: normalizeText(actor.last_seen_at) || null,
    lastMessageOrder: actor.last_message_order,
  }
}

function buildRuntimeSummary(subscription: SessionSubscriptionSummary | null): RuntimeActivitySummary {
  if (!subscription) return {}
  return {
    subscription: {
      status: subscription.status,
      sourceKind: subscription.sourceKind,
      executionId: subscription.executionId || subscription.delegationExecutionId || null,
      notify: Boolean(subscription.notify),
      transcriptOwner: subscription.transcriptOwner ?? null,
      lastUpdatedAt: subscription.lastUpdatedAt || 0,
    },
  }
}

const GENERATE_ID = /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i
const TASK_REFRESH_MS = 30_000

// Visible ACKs can outlive hidden wakes. Parse the transcript once, and keep
// request keys stable across streaming renders. Only Generate requires UUIDs.
function taskLookupKeys(messages: UseSessionActivityInput['messages']) {
  const generated: string[] = []
  const journal: string[] = []
  for (const { toolName, taskId } of buildBackgroundTaskActivity(messages ?? [])) {
    if (toolName === 'generate') {
      if (GENERATE_ID.test(taskId)) generated.push(taskId.toLowerCase())
    } else if (taskId.length <= 128) {
      journal.push(taskId)
    }
  }
  return { generated: JSON.stringify(generated), journal: JSON.stringify(journal) }
}

function useTaskSettlements(
  sessionId: string | null, ids: string, source: 'generate' | 'journal', poll: boolean,
) {
  const [snapshot, setSnapshot] = useState<{ sessionId: string; settled: Set<string> }>()
  const [failed, setFailed] = useState<string | null>(null)

  useEffect(() => {
    if (!sessionId || ids === '[]') return
    const journal = source === 'journal' && apiClient.client
      ? createBackgroundTaskActivityApi(apiClient.client) : null
    if (source === 'journal' && !journal) {
      setFailed(sessionId)
      return
    }
    const controller = new AbortController()
    const { signal } = controller
    let timer: ReturnType<typeof setTimeout> | undefined
    const refresh = async (pending: string[], retries = 2) => {
      const active: string[] = []
      const settled = new Set<string>()
      try {
        for (let i = 0; i < pending.length; i += 50) {
          const batch = pending.slice(i, i + 50)
          const states: Record<string, 'active' | 'terminal'> = journal
            ? await journal.getSessionBackgroundTaskActivity(sessionId, batch, signal)
            : await apiClient.getSessionGenerateActivity(sessionId, batch, signal)
          if (signal.aborted) return
          for (const id of batch) {
            if (states[id] === 'terminal') settled.add(id)
            // The journal only proves completion. Keep unresolved ACKs for a later lookup.
            else if (journal || states[id] === 'active') active.push(id)
          }
        }
      } catch {
        // Retain known settlements on transient errors or an older API.
        if (signal.aborted) return
        setFailed(sessionId)
        if (poll && retries > 0) {
          timer = setTimeout(() => void refresh(pending, retries - 1), TASK_REFRESH_MS)
        }
        return
      }
      setFailed(null)
      if (settled.size) {
        setSnapshot(previous => ({
          sessionId,
          settled: new Set([...(previous?.sessionId === sessionId ? previous.settled : []), ...settled]),
        }))
      }
      if (poll && active.length) timer = setTimeout(() => void refresh(active), TASK_REFRESH_MS)
    }
    void refresh(JSON.parse(ids) as string[])
    return () => {
      controller.abort()
      clearTimeout(timer)
    }
  }, [ids, sessionId, source, poll])
  return {
    settled: snapshot?.sessionId === sessionId ? snapshot.settled : undefined,
    unavailable: !!sessionId && failed === sessionId && ids !== '[]',
  }
}

export interface UseSessionActivityInput {
  messages?: Array<Partial<ChatMessage> | null | undefined>
  sessionId?: string | null
  sessionKey: string
  sessionName?: string | null
  currentAIId?: string | null
  currentAIName?: string | null
  enabled?: boolean
  refreshKey?: string | number
  pollActiveCoordination?: boolean
}

export function useSessionActivity({
  messages,
  sessionId = null,
  sessionKey,
  sessionName = null,
  currentAIId = null,
  currentAIName = null,
  enabled = true,
  refreshKey = 0,
  pollActiveCoordination = false,
}: UseSessionActivityInput): SessionActivitySnapshot {
  const { chatSubscriptions, chatSubscriptionOrder, aiInstances } = useStore((state) => ({
    chatSubscriptions: ((state as any).chatSubscriptions || {}) as Record<string, unknown>,
    chatSubscriptionOrder: ((state as any).chatSubscriptionOrder || []) as string[],
    aiInstances: ((state as any).aiInstances || []) as unknown[],
  }), shallow)
  const subscriptionIndex = useSessionSubscriptionIndex()
  const [backendWorkers, setBackendWorkers] = useState<DelegatedWorkerActivityItem[]>([])
  const [observedExternalActors, setObservedExternalActors] = useState<ObservedExternalActorSessionActivityItem[]>([])
  const [actorSourceState, setActorSourceState] = useState<SessionActivitySourceState>('idle')
  const [workerSourceState, setWorkerSourceState] = useState<SessionActivitySourceState>('idle')
  const [actorSnapshotKey, setActorSnapshotKey] = useState<string | null>(null)
  const [workerSnapshotKey, setWorkerSnapshotKey] = useState<string | null>(null)

  const [workerRefreshTick, setWorkerRefreshTick] = useState(0)
  const [workerRequestSettledTick, setWorkerRequestSettledTick] = useState(0)
  const workerRequestInFlightRef = useRef(false)

  const normalizedSessionId = normalizeText(sessionId) || null
  const lookupSession = enabled ? normalizedSessionId : null
  const keys = useMemo(() => taskLookupKeys(lookupSession ? messages : undefined), [lookupSession, messages])
  const { settled: settledTaskIds } = useTaskSettlements(lookupSession, keys.generated, 'generate', pollActiveCoordination)
  const { settled: settledBackgroundTaskIds, unavailable } = useTaskSettlements(
    lookupSession, keys.journal, 'journal', pollActiveCoordination,
  )
  const normalizedSessionKey = normalizeText(sessionKey) || normalizedSessionId || 'default'
  const normalizedCurrentAIId = normalizeText(currentAIId) || null
  const sourceRequestKey = `${normalizedSessionId || 'none'}:${String(refreshKey)}`

  // The first activity read often completes before an in-turn delegation is created.
  // The parent chat subscription is the existing live execution lifecycle signal;
  // refetch when that execution transitions so a late-created yield worker is discovered.
  const currentSubscription = useMemo(() => resolveSessionSubscription(
    subscriptionIndex,
    normalizedSessionId,
    normalizedSessionKey,
    normalizedCurrentAIId,
  ), [
    normalizedCurrentAIId,
    normalizedSessionId,
    normalizedSessionKey,
    subscriptionIndex,
  ])
  const sessionRuntimeRefreshKey = [
    currentSubscription?.sessionId || currentSubscription?.sessionKey || normalizedSessionId || normalizedSessionKey,
    currentSubscription?.executionId || '',
    currentSubscription?.status || 'idle',
    currentSubscription?.notify ? 'notify' : 'seen',
  ].join(':')

  const delegatedWorkerRefreshKey = useMemo(() => {
    return getOrderedChatSubscriptions(chatSubscriptionOrder, chatSubscriptions)
      .filter((subscription) => subscription.sourceKind === 'delegation')
      .map((subscription) => [
        subscription.sessionId || subscription.sessionKey,
        subscription.executionId || subscription.delegationExecutionId || '',
        subscription.status,
        subscription.notify ? 'notify' : 'seen',
        String(subscription.lastUpdatedAt || 0),
      ].join(':'))
      .join('|')
  }, [chatSubscriptionOrder, chatSubscriptions])

  // Observed external actors and delegated workers are separate bounded read-models.
  // Neither source defines durable membership or online presence.
  useEffect(() => {
    if (!enabled || !normalizedSessionId) return
    const controller = new AbortController()
    apiClient.getSessionObservedActors(normalizedSessionId, { scanLimit: 500, signal: controller.signal })
      .then((response) => {
        if (controller.signal.aborted) return
        setObservedExternalActors((Array.isArray(response.observed_external_actors)
          ? response.observed_external_actors
          : [])
          .map(buildObservedExternalActorItem)
          .filter((actor): actor is ObservedExternalActorSessionActivityItem => actor !== null))
        setActorSnapshotKey(sourceRequestKey)
        setActorSourceState('ready')
      })
      .catch((error: unknown) => {
        if (controller.signal.aborted) return
        console.warn('[SessionActivity] Failed to load observed external actors:', error)
        setObservedExternalActors([])
        setActorSnapshotKey(sourceRequestKey)
        setActorSourceState('error')
      })
    return () => controller.abort()
  }, [enabled, normalizedSessionId, sourceRequestKey])

  // Worker topology belongs to the session-scoped backend activity endpoint.
  // Frontend delegation subscriptions intentionally do not carry the parent-session
  // relation needed to render a worker inside this parent session's activity panel.
  useEffect(() => {
    if (!enabled || !normalizedSessionId) return
    const controller = new AbortController()
    workerRequestInFlightRef.current = true
    // Keep an already-visible refresh error stable while its scheduled retry is
    // in flight. Toggling error -> loading every two seconds unmounts and
    // remounts the warning chip, which presents as a persistent UI flicker.
    setWorkerSourceState((current) => current === 'error' ? current : 'loading')
    apiClient.getSessionWorkerActivity(normalizedSessionId, {
      limit: 20,
      signal: controller.signal,
      timeout: SESSION_WORKER_ACTIVITY_TIMEOUT_MS,
    })
      .then((response) => {
        if (!controller.signal.aborted) {
          setBackendWorkers(Array.isArray(response.workers) ? response.workers : [])
          setWorkerSnapshotKey(sourceRequestKey)
          setWorkerSourceState('ready')
        }
      })
      .catch((error: unknown) => {
        if (!controller.signal.aborted) {
          console.warn('[SessionActivity] Failed to load delegated worker activity:', error)
          // Preserve the last-good durable snapshot for this session. A transient
          // refresh failure must not falsely project every coordination as finished.
          setWorkerSourceState('error')
        }
      })
      .finally(() => {
        if (!controller.signal.aborted) {
          workerRequestInFlightRef.current = false
          setWorkerRequestSettledTick((value) => value + 1)
        }
      })
    return () => {
      controller.abort()
      workerRequestInFlightRef.current = false
    }
  }, [
    delegatedWorkerRefreshKey,
    enabled,
    normalizedSessionId,
    sessionRuntimeRefreshKey,
    sourceRequestKey,
    workerRefreshTick,
  ])

  const hasActiveCoordinationSnapshot = workerSnapshotKey === sourceRequestKey
    && backendWorkers.some((worker) => (
      worker.coordination_active === true
      || worker.status === 'processing'
      || worker.status === 'processing_stale'
    ))

  const hasActiveParentExecution = Boolean(currentSubscription && (
    currentSubscription.status === 'pending'
    || currentSubscription.status === 'streaming'
    || currentSubscription.status === 'hitl'
    || currentSubscription.executionStatus === 'queued'
    || currentSubscription.executionStatus === 'streaming'
    || currentSubscription.executionStatus === 'hitl'
  ))
  const shouldPollWorkerActivity = hasActiveCoordinationSnapshot || (
    workerSnapshotKey === sourceRequestKey
    && workerSourceState === 'ready'
    && hasActiveParentExecution
  )

  useEffect(() => {
    if (
      !pollActiveCoordination
      || !enabled
      || !normalizedSessionId
      || !shouldPollWorkerActivity
      || workerRequestInFlightRef.current
      || workerSourceState === 'loading'
    ) return
    const timer = window.setTimeout(() => {
      setWorkerRefreshTick((value) => value + 1)
    }, SESSION_COORDINATION_REFRESH_MS)
    return () => window.clearTimeout(timer)
  }, [
    enabled,
    shouldPollWorkerActivity,
    normalizedSessionId,
    pollActiveCoordination,
    workerRefreshTick,
    workerRequestSettledTick,
    workerSourceState,
  ])

  return useMemo(() => {
    const hasCurrentActorSnapshot = actorSnapshotKey === sourceRequestKey
    const hasCurrentWorkerSnapshot = workerSnapshotKey === sourceRequestKey
    const currentObservedExternalActors = hasCurrentActorSnapshot ? observedExternalActors : []
    const workers = (hasCurrentWorkerSnapshot ? backendWorkers : [])
      .map((item) => buildWorkerItemFromActivity(item, normalizedSessionId, aiInstances))
      .filter((worker) => !normalizedSessionId || worker.parentSessionId === normalizedSessionId)

    const generatedAt = Math.max(
      currentSubscription?.lastUpdatedAt || 0,
      ...workers.map((worker) => Date.parse(worker.lastEventAt || '') || 0),
      ...currentObservedExternalActors.map((actor) => Date.parse(actor.lastSeenAt || '') || 0),
    )

    const sections = [
      {
        kind: 'overview' as const,
        label: 'Overview',
        priority: 100,
        count: currentSubscription ? 1 : 0,
        attention: Boolean(currentSubscription?.notify),
      },
      {
        kind: 'workers' as const,
        label: 'Workers',
        priority: 90,
        count: workers.length,
        attention: workers.some((worker) => worker.coordinationActive || worker.unread || worker.status === 'running' || worker.status === 'blocked' || worker.status === 'terminal_unread'),
      },
      {
        kind: 'runtime' as const,
        label: 'Runtime',
        priority: 80,
        count: currentSubscription ? 1 : 0,
        attention: Boolean(currentSubscription && getSessionSubscriptionTone(currentSubscription.status) !== 'muted'),
      },
      { kind: 'files' as const, label: 'Files', priority: 70, count: 0 },
      { kind: 'corpus' as const, label: 'Corpus', priority: 60, count: 0 },
      { kind: 'generated' as const, label: 'Generated', priority: 50, count: 0 },
    ]

    return {
      sessionId: normalizedSessionId,
      sessionKey: normalizedSessionKey,
      sessionName,
      aiInstanceId: normalizedCurrentAIId,
      aiName: normalizeText(currentAIName) || currentSubscription?.aiName || null,
      generatedAt,
      sections,
      workers,
      observedExternalActors: currentObservedExternalActors,
      sourceStatus: {
        actors: !enabled || !normalizedSessionId
          ? 'idle'
          : (hasCurrentActorSnapshot ? actorSourceState : 'loading'),
        workers: !enabled || !normalizedSessionId
          ? 'idle'
          : (workerSourceState === 'error' ? 'error' : (hasCurrentWorkerSnapshot ? workerSourceState : 'loading')),
      },
      runtime: buildRuntimeSummary(currentSubscription),
      files: { count: 0, diffAvailable: false },
      corpus: { count: 0 },
      generated: { count: 0, settledTaskIds },
      backgroundTasks: { settledTaskIds: settledBackgroundTaskIds, unavailable },
    }
  }, [
    actorSnapshotKey,
    actorSourceState,
    aiInstances,
    backendWorkers,
    currentAIName,
    settledTaskIds,
    settledBackgroundTaskIds,
    unavailable,
    currentSubscription,
    enabled,
    normalizedCurrentAIId,
    normalizedSessionId,
    normalizedSessionKey,
    observedExternalActors,

    pollActiveCoordination,
    sourceRequestKey,
    sessionName,
    workerSnapshotKey,
    workerSourceState,
  ])
}
