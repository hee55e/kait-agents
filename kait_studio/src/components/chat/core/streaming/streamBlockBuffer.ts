import type { ChatBlock } from '../../utils/messageHelpers'

type AnimationFrameCommitHandle = {
  delayTimeoutId: ReturnType<typeof setTimeout> | null
  fallbackTimeoutId: ReturnType<typeof setTimeout> | null
  frameId: number | null
  completed: boolean
}

type ScheduledTimeoutId = ReturnType<typeof setTimeout>
type ScheduledFrameId = number | ScheduledTimeoutId | AnimationFrameCommitHandle

const STREAM_BLOCK_BUFFER_FALLBACK_COMMIT_DELAY_MS = 0
export const STREAM_BLOCK_BUFFER_MAX_FRAME_WAIT_MS = 120
// A full chat-row commit can include markdown reconciliation, execution-detail
// projection, and an auto-scroll layout write. Committing every 60 Hz frame can
// therefore keep the browser in continuous style/layout/paint work even after
// token events have already been coalesced within each frame. Keep the first
// snapshot eager, then cap follow-up live projections at roughly 30 Hz. The
// terminal/lifecycle paths call `flush`, so durable final content is never held
// behind this presentation cadence.
export const STREAM_BLOCK_BUFFER_MIN_COMMIT_INTERVAL_MS = 24
// A commit that keeps reporting `false` (no resolvable assistant owner) must
// not retry forever: terminal reconciliation owns the final catch-up, so after
// this many consecutive misses the snapshot is dropped with a self-report
// instead of spinning frames against a session that will never accept it.
export const STREAM_BLOCK_BUFFER_MAX_CONSECUTIVE_FAILED_COMMITS = 25

interface FrameScheduler {
  cancel: (id: ScheduledFrameId) => void
  now: () => number
  schedule: (callback: (timestamp: number) => void, delayMs?: number) => ScheduledFrameId
}

interface ScheduledFrame {
  id: ScheduledFrameId
}

export interface StreamBlockBuffer {
  clear: (sessionKey: string) => void
  dispose: () => void
  flush: (sessionKey: string) => void
  move: (fromKey: string, toKey: string) => void
  stage: (sessionKey: string, blocks: ChatBlock[]) => void
}

function readSchedulerNow(): number {
  if (typeof performance !== 'undefined' && typeof performance.now === 'function') {
    return performance.now()
  }
  return Date.now()
}

function isAnimationFrameCommitHandle(value: ScheduledFrameId): value is AnimationFrameCommitHandle {
  return typeof value === 'object' && value !== null && 'fallbackTimeoutId' in value
}

function createDefaultFrameScheduler(): FrameScheduler {
  const requestAnimationFrame = globalThis.requestAnimationFrame?.bind(globalThis)
  const cancelAnimationFrame = globalThis.cancelAnimationFrame?.bind(globalThis)

  if (requestAnimationFrame && cancelAnimationFrame) {
    return {
      now: readSchedulerNow,
      // Stream tokens can arrive many times inside one browser paint window.
      // Commit only the latest snapshot on the next eligible paint frame. The
      // caller may request a short follow-up cooldown after a successful commit;
      // the bounded timeout still prevents a starved RAF from freezing projection.
      schedule: (callback, delayMs = 0) => {
        const handle: AnimationFrameCommitHandle = {
          delayTimeoutId: null,
          fallbackTimeoutId: null,
          frameId: null,
          completed: false,
        }

        const commitOnce = (timestamp = readSchedulerNow()): void => {
          if (handle.completed) return
          handle.completed = true
          if (handle.delayTimeoutId !== null) {
            globalThis.clearTimeout(handle.delayTimeoutId)
            handle.delayTimeoutId = null
          }
          if (handle.fallbackTimeoutId !== null) {
            globalThis.clearTimeout(handle.fallbackTimeoutId)
            handle.fallbackTimeoutId = null
          }
          if (handle.frameId !== null) {
            cancelAnimationFrame(handle.frameId)
            handle.frameId = null
          }
          callback(timestamp)
        }

        const requestCommitFrame = (): void => {
          if (handle.completed) return
          handle.delayTimeoutId = null
          handle.frameId = requestAnimationFrame((timestamp) => {
            handle.frameId = null
            commitOnce(timestamp)
          })
        }

        if (delayMs <= 0) {
          requestCommitFrame()
        } else {
          handle.delayTimeoutId = globalThis.setTimeout(requestCommitFrame, delayMs)
        }
        handle.fallbackTimeoutId = globalThis.setTimeout(
          () => commitOnce(readSchedulerNow()),
          delayMs + STREAM_BLOCK_BUFFER_MAX_FRAME_WAIT_MS
        )
        return handle
      },
      cancel: (id) => {
        if (isAnimationFrameCommitHandle(id)) {
          id.completed = true
          if (id.delayTimeoutId !== null) globalThis.clearTimeout(id.delayTimeoutId)
          if (id.fallbackTimeoutId !== null) globalThis.clearTimeout(id.fallbackTimeoutId)
          if (id.frameId !== null) cancelAnimationFrame(id.frameId)
          id.delayTimeoutId = null
          id.fallbackTimeoutId = null
          id.frameId = null
          return
        }
        cancelAnimationFrame(id as number)
      },
    }
  }

  return {
    now: readSchedulerNow,
    schedule: (callback, delayMs = STREAM_BLOCK_BUFFER_FALLBACK_COMMIT_DELAY_MS) => (
      globalThis.setTimeout(() => callback(readSchedulerNow()), delayMs)
    ),
    cancel: (id) => {
      if (isAnimationFrameCommitHandle(id)) {
        if (id.delayTimeoutId !== null) globalThis.clearTimeout(id.delayTimeoutId)
        if (id.fallbackTimeoutId !== null) globalThis.clearTimeout(id.fallbackTimeoutId)
        return
      }
      globalThis.clearTimeout(id as ScheduledTimeoutId)
    },
  }
}

export function createStreamBlockBuffer(
  commit: (sessionKey: string, blocks: ChatBlock[]) => void | false,
  scheduler: FrameScheduler = createDefaultFrameScheduler()
): StreamBlockBuffer {
  const pendingBlocksBySession = new Map<string, ChatBlock[]>()
  const scheduledFramesBySession = new Map<string, ScheduledFrame>()
  const consecutiveFailedCommitsBySession = new Map<string, number>()
  const lastSuccessfulCommitAtBySession = new Map<string, number>()

  const cancelScheduledFrame = (sessionKey: string): void => {
    const frame = scheduledFramesBySession.get(sessionKey)
    if (!frame) return
    scheduler.cancel(frame.id)
    scheduledFramesBySession.delete(sessionKey)
  }

  const commitPendingBlocks = (sessionKey: string): void => {
    const blocks = pendingBlocksBySession.get(sessionKey)
    if (!blocks) return
    pendingBlocksBySession.delete(sessionKey)
    const committed = commit(sessionKey, blocks)
    if (committed === false) {
      const failedCommits = (consecutiveFailedCommitsBySession.get(sessionKey) || 0) + 1
      if (failedCommits >= STREAM_BLOCK_BUFFER_MAX_CONSECUTIVE_FAILED_COMMITS) {
        consecutiveFailedCommitsBySession.delete(sessionKey)
        console.warn(
          `[stream-block-buffer] dropping staged snapshot after ${failedCommits} consecutive `
          + `failed commits (session=${sessionKey}); terminal reconciliation owns recovery`
        )
        return
      }
      consecutiveFailedCommitsBySession.set(sessionKey, failedCommits)
      pendingBlocksBySession.set(sessionKey, blocks)
      scheduleFlush(sessionKey)
      return
    }
    consecutiveFailedCommitsBySession.delete(sessionKey)
    lastSuccessfulCommitAtBySession.set(sessionKey, scheduler.now())
  }

  const scheduleFlush = (sessionKey: string): void => {
    if (scheduledFramesBySession.has(sessionKey)) return
    const lastCommittedAt = lastSuccessfulCommitAtBySession.get(sessionKey)
    const delayMs = lastCommittedAt === undefined
      ? 0
      : Math.max(
          0,
          STREAM_BLOCK_BUFFER_MIN_COMMIT_INTERVAL_MS - (scheduler.now() - lastCommittedAt)
        )
    const id = scheduler.schedule(() => {
      scheduledFramesBySession.delete(sessionKey)
      commitPendingBlocks(sessionKey)
    }, delayMs)
    scheduledFramesBySession.set(sessionKey, { id })
  }

  return {
    clear(sessionKey: string): void {
      cancelScheduledFrame(sessionKey)
      pendingBlocksBySession.delete(sessionKey)
      consecutiveFailedCommitsBySession.delete(sessionKey)
      lastSuccessfulCommitAtBySession.delete(sessionKey)
    },

    dispose(): void {
      Array.from(scheduledFramesBySession.keys()).forEach((sessionKey) => {
        cancelScheduledFrame(sessionKey)
      })
      pendingBlocksBySession.clear()
      consecutiveFailedCommitsBySession.clear()
      lastSuccessfulCommitAtBySession.clear()
    },

    flush(sessionKey: string): void {
      cancelScheduledFrame(sessionKey)
      commitPendingBlocks(sessionKey)
      // Explicit flushes are ordering/finality boundaries. The next live burst
      // may paint eagerly, and completed sessions do not retain cadence entries.
      lastSuccessfulCommitAtBySession.delete(sessionKey)
    },

    move(fromKey: string, toKey: string): void {
      if (!fromKey || !toKey || fromKey === toKey) return
      const pendingBlocks = pendingBlocksBySession.get(fromKey)
      const hadScheduledFrame = scheduledFramesBySession.has(fromKey)
      const lastSuccessfulCommitAt = lastSuccessfulCommitAtBySession.get(fromKey)

      cancelScheduledFrame(fromKey)
      pendingBlocksBySession.delete(fromKey)
      consecutiveFailedCommitsBySession.delete(fromKey)
      lastSuccessfulCommitAtBySession.delete(fromKey)

      if (lastSuccessfulCommitAt !== undefined) {
        lastSuccessfulCommitAtBySession.set(toKey, lastSuccessfulCommitAt)
      }
      if (!pendingBlocks) return
      pendingBlocksBySession.set(toKey, pendingBlocks)
      if (hadScheduledFrame) {
        scheduleFlush(toKey)
      }
    },

    stage(sessionKey: string, blocks: ChatBlock[]): void {
      pendingBlocksBySession.set(sessionKey, blocks)
      scheduleFlush(sessionKey)
    },
  }
}
