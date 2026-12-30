import type { ChatMessage } from '../core/types'
import type {
  SessionActivitySnapshot,
  WorkerCoordinationStatus,
  WorkerSessionActivityItem,
} from './sessionActivityTypes'
import { isWorkerActivityOngoing } from './sessionActivityTypes'
import {
  backgroundTaskToolNames,
  buildBackgroundTaskActivity,
  type BackgroundTaskActivityItem,
} from './backgroundTaskProjection'

export type TurnBackgroundActivityStatus =
  | WorkerCoordinationStatus
  | 'background_running'
  | 'background_task_running'

export interface TurnContinuationProjection {
  id: string
  messageIndex: number
  parentExecutionId: string
  status: TurnBackgroundActivityStatus
  /** Primary AI-network worker, or null when only detached tool work is pending. */
  worker: WorkerSessionActivityItem | null
  workers: WorkerSessionActivityItem[]
  /** Detached tool work awaiting an auto-wake, independent of AI-network workers. */
  backgroundTasks: BackgroundTaskActivityItem[]
  sourceUnavailable: boolean
}

const COORDINATION_PRIORITY: Record<TurnBackgroundActivityStatus, number> = {
  continuation_running: 80,
  background_running: 70,
  background_task_running: 65,
  continuation_retrying: 60,
  continuation_queued: 50,
  continuation_deferred: 45,
  worker_result_available: 40,
  waiting_on_worker: 30,
  result_applied: 20,
  closed: 0,
}

function findLatestAssistantIndex(
  messages: Array<Partial<ChatMessage> | null | undefined>,
): number {
  for (let index = messages.length - 1; index >= 0; index -= 1) {
    if (String(messages[index]?.role || '').trim().toLowerCase() === 'assistant') {
      return index
    }
  }
  return -1
}

function workerProjectionStatus(worker: WorkerSessionActivityItem): TurnBackgroundActivityStatus {
  return worker.coordinationStatus || 'background_running'
}

function compareWorkerPriority(
  current: WorkerSessionActivityItem,
  candidate: WorkerSessionActivityItem,
): WorkerSessionActivityItem {
  const currentPriority = COORDINATION_PRIORITY[workerProjectionStatus(current)]
  const candidatePriority = COORDINATION_PRIORITY[workerProjectionStatus(candidate)]
  if (candidatePriority !== currentPriority) {
    return candidatePriority > currentPriority ? candidate : current
  }

  const currentUpdatedAt = Date.parse(current.lastEventAt || '') || 0
  const candidateUpdatedAt = Date.parse(candidate.lastEventAt || '') || 0
  return candidateUpdatedAt > currentUpdatedAt ? candidate : current
}

export function buildTurnContinuationProjections(
  messages: Array<Partial<ChatMessage> | null | undefined>,
  activity: SessionActivitySnapshot | null | undefined,
): Map<number, TurnContinuationProjection> {
  const projections = new Map<number, TurnContinuationProjection>()
  const messageIndex = findLatestAssistantIndex(messages)
  if (messageIndex < 0) return projections

  // Detached tool work is read from the conversation itself, so it is shown even
  // when the worker ledger is empty or unavailable.
  const backgroundTasks = buildBackgroundTaskActivity(messages).filter((task) => {
    if (task.toolName === 'generate') return !activity?.generated?.settledTaskIds?.has(task.taskId.toLowerCase())
    return !activity?.backgroundTasks?.settledTaskIds?.has(task.taskId)
  })
  const workers = (activity?.workers ?? []).filter(isWorkerActivityOngoing)

  if (workers.length === 0) {
    if (backgroundTasks.length === 0) return projections
    projections.set(messageIndex, {
      id: backgroundTasks
        .map((task) => `${task.id}:pending`)
        .sort()
        .join('|'),
      messageIndex,
      parentExecutionId: '',
      status: 'background_task_running',
      worker: null,
      workers: [],
      backgroundTasks,
      sourceUnavailable: !!activity?.backgroundTasks?.unavailable && backgroundTasks.some(t => t.toolName !== 'generate'),
    })
    return projections
  }

  const primaryWorker = workers.reduce(compareWorkerPriority)
  const status = workerProjectionStatus(primaryWorker)
  const parentExecutionId = primaryWorker.parentExecutionId || ''
  projections.set(messageIndex, {
    id: workers
      .map((worker) => `${worker.id}:${workerProjectionStatus(worker)}`)
      .concat(backgroundTasks.map((task) => `${task.id}:pending`))
      .sort()
      .join('|'),
    messageIndex,
    parentExecutionId,
    status,
    worker: primaryWorker,
    workers,
    backgroundTasks,
    sourceUnavailable: activity?.sourceStatus.workers === 'error',
  })

  return projections
}

export function hasTurnContinuationProjection(
  messages: Array<Partial<ChatMessage> | null | undefined>,
  activity: SessionActivitySnapshot | null | undefined,
): boolean {
  return buildTurnContinuationProjections(messages, activity).size > 0
}

export { backgroundTaskToolNames }
