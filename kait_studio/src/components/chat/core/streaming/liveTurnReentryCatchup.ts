/**
 * Live-turn re-entry gap catch-up.
 *
 * The execution stream carries durable journal deltas next to the live token
 * lane. When the client's `current_turn_projection` cursor falls behind
 * (`journal_gap`) or the backend asks for a cursor reset
 * (`execution_reentry_reset_required`), the missing `(watermark, tail]` range
 * is re-requested from the durable journal page endpoint and folded in seq
 * order. This is the only gap-recovery mechanism: a snapshot never replaces
 * the blocks of a populated live turn, because the journal does not carry the
 * live token lane and a rebuilt array can only lose already rendered text.
 *
 * Owner boundaries:
 * - durable authority: `(execution_id, execution_event_journal.seq)`;
 * - this module: bounded, idempotent client catch-up policy only;
 * - block ownership: untouched (deltas patch projection metadata).
 */

import type {
  ExecutionReentryJournalDelta,
  ExecutionReentryJournalPage,
} from '../../utils/streaming/execution'

export type LiveTurnReentryCatchupReason =
  | 'journal_gap'
  | 'reset_required'
  | 'journal_delta'

export interface LiveTurnReentryCatchupRequest {
  sessionKey: string
  executionId: string | null | undefined
  reason: LiveTurnReentryCatchupReason
}

export interface LiveTurnReentryProjectionCursor {
  executionId: string | null
  journalWatermark: number
  hasGap: boolean
}

export interface LiveTurnReentryCatchupPolicy {
  /** Retries while the backend page still cannot cover the gap (row visibility lag). */
  maxAttempts: number
  /** First retry delay; grows geometrically per attempt, capped by `maxBackoffMs`. */
  backoffMs: number
  maxBackoffMs: number
  /** Upper bound on pages per run so a runaway tail cannot spin the client. */
  maxPages: number
}

export const DEFAULT_LIVE_TURN_REENTRY_CATCHUP_POLICY: LiveTurnReentryCatchupPolicy = {
  maxAttempts: 6,
  backoffMs: 500,
  maxBackoffMs: 8_000,
  maxPages: 20,
}

export interface LiveTurnReentryCatchupDeps {
  fetchPage: (
    executionId: string,
    afterSeq: number,
    signal: AbortSignal
  ) => Promise<ExecutionReentryJournalPage>
  /** Admit any durable steering boundary before its delta advances the cursor. */
  admitDelta: (sessionKey: string, delta: ExecutionReentryJournalDelta) => void
  applyDelta: (sessionKey: string, delta: ExecutionReentryJournalDelta) => void
  /** Reads the session's current projection cursor; `null` when no live owner exists. */
  readCursor: (sessionKey: string) => LiveTurnReentryProjectionCursor | null
  sleep?: (ms: number, signal: AbortSignal) => Promise<void>
  policy?: Partial<LiveTurnReentryCatchupPolicy>
  onDiagnostic?: (event: LiveTurnReentryCatchupDiagnostic) => void
}

export interface LiveTurnReentryCatchupDiagnostic {
  sessionKey: string
  executionId: string
  stage: 'started' | 'page_applied' | 'retry' | 'closed' | 'exhausted' | 'aborted' | 'failed'
  afterSeq: number
  attempt: number
  detail?: string
}

export interface LiveTurnReentryCatchup {
  /** Requests a run for the session; coalesces into an in-flight run when present. */
  request: (request: LiveTurnReentryCatchupRequest) => void
  cancel: (sessionKey: string) => void
  dispose: () => void
  /** True while a run is in flight for the session (tests / diagnostics). */
  isRunning: (sessionKey: string) => boolean
}

function defaultSleep(ms: number, signal: AbortSignal): Promise<void> {
  return new Promise((resolve, reject) => {
    if (signal.aborted) {
      reject(new DOMException('aborted', 'AbortError'))
      return
    }
    const timer = setTimeout(() => {
      signal.removeEventListener('abort', onAbort)
      resolve()
    }, ms)
    const onAbort = (): void => {
      clearTimeout(timer)
      reject(new DOMException('aborted', 'AbortError'))
    }
    signal.addEventListener('abort', onAbort, { once: true })
  })
}

function isAbortError(error: unknown): boolean {
  return (
    typeof error === 'object'
    && error !== null
    && 'name' in error
    && (error as { name?: unknown }).name === 'AbortError'
  )
}

function normalizeExecutionId(value: unknown): string | null {
  return typeof value === 'string' && value.trim() ? value.trim() : null
}

/**
 * Applies one page in seq order. Returns the cursor after the page, or `null`
 * when the page could not extend the contiguous prefix (a hole is still
 * invisible on the backend read side and the caller should retry).
 */
function applyContiguousPage(
  page: ExecutionReentryJournalPage,
  fromSeq: number,
  apply: (delta: ExecutionReentryJournalDelta) => void
): { cursor: number; advanced: boolean; holeAt: number | null } {
  let cursor = fromSeq
  let advanced = false
  const ordered = [...page.deltas].sort((left, right) => left.seq - right.seq)
  for (const delta of ordered) {
    if (delta.seq <= cursor) continue
    if (delta.seq !== cursor + 1) {
      return { cursor, advanced, holeAt: cursor + 1 }
    }
    apply(delta)
    cursor = delta.seq
    advanced = true
  }
  return { cursor, advanced, holeAt: null }
}

export function createLiveTurnReentryCatchup(deps: LiveTurnReentryCatchupDeps): LiveTurnReentryCatchup {
  const policy: LiveTurnReentryCatchupPolicy = {
    ...DEFAULT_LIVE_TURN_REENTRY_CATCHUP_POLICY,
    ...(deps.policy || {}),
  }
  const sleep = deps.sleep ?? defaultSleep
  const controllers = new Map<string, AbortController>()
  const rerunRequested = new Set<string>()

  const emit = (event: LiveTurnReentryCatchupDiagnostic): void => {
    try {
      deps.onDiagnostic?.(event)
    } catch {
      // Diagnostics must never affect recovery.
    }
  }

  const backoffFor = (attempt: number): number => (
    Math.min(policy.maxBackoffMs, policy.backoffMs * 2 ** Math.max(0, attempt - 1))
  )

  const run = async (sessionKey: string, executionIdHint: string | null, signal: AbortSignal): Promise<void> => {
    let attempt = 0
    let pages = 0
    let startedExecutionId: string | null = null
    while (!signal.aborted) {
      const cursor = deps.readCursor(sessionKey)
      if (!cursor) return
      const executionId = normalizeExecutionId(cursor.executionId) ?? executionIdHint
      if (!executionId) return
      if (startedExecutionId === null) {
        startedExecutionId = executionId
        emit({ sessionKey, executionId, stage: 'started', afterSeq: cursor.journalWatermark, attempt })
      } else if (startedExecutionId !== executionId) {
        // The session moved to another execution; that turn owns its own cursor.
        emit({ sessionKey, executionId, stage: 'aborted', afterSeq: cursor.journalWatermark, attempt, detail: 'execution_changed' })
        return
      }

      let page: ExecutionReentryJournalPage
      try {
        page = await deps.fetchPage(executionId, cursor.journalWatermark, signal)
      } catch (error) {
        if (signal.aborted || isAbortError(error)) {
          emit({ sessionKey, executionId, stage: 'aborted', afterSeq: cursor.journalWatermark, attempt })
          return
        }
        attempt += 1
        if (attempt >= policy.maxAttempts) {
          emit({ sessionKey, executionId, stage: 'failed', afterSeq: cursor.journalWatermark, attempt, detail: String(error) })
          return
        }
        emit({ sessionKey, executionId, stage: 'retry', afterSeq: cursor.journalWatermark, attempt, detail: 'fetch_failed' })
        try {
          await sleep(backoffFor(attempt), signal)
        } catch {
          return
        }
        continue
      }
      if (signal.aborted) return

      const currentCursor = deps.readCursor(sessionKey)
      if (!currentCursor || (normalizeExecutionId(currentCursor.executionId) ?? executionIdHint) !== executionId) {
        emit({ sessionKey, executionId, stage: 'aborted', afterSeq: cursor.journalWatermark, attempt, detail: 'execution_changed' })
        return
      }
      if (page.execution_id !== executionId || page.deltas.some((delta) => delta.execution_id !== executionId)) {
        emit({ sessionKey, executionId, stage: 'failed', afterSeq: currentCursor.journalWatermark, attempt, detail: 'page_execution_mismatch' })
        return
      }
      pages += 1
      const applied = applyContiguousPage(page, currentCursor.journalWatermark, (delta) => {
        deps.admitDelta(sessionKey, delta)
        deps.applyDelta(sessionKey, delta)
      })
      emit({ sessionKey, executionId, stage: 'page_applied', afterSeq: applied.cursor, attempt })

      // The committed tail is the authority when the server reports it; the
      // `has_more` flag only matters when the tail is unknown.
      const tailKnown = Number.isFinite(page.tail_seq) && page.tail_seq > 0
      const caughtUp = applied.holeAt === null
        && (tailKnown ? applied.cursor >= page.tail_seq : !page.has_more)
      if (caughtUp) {
        emit({ sessionKey, executionId, stage: 'closed', afterSeq: applied.cursor, attempt })
        return
      }
      if (applied.advanced && pages < policy.maxPages && applied.holeAt === null) {
        // More committed rows are available right now; keep paging without delay.
        attempt = 0
        continue
      }

      // Either a hole is still invisible or nothing advanced: wait for commit
      // visibility, bounded.
      attempt += 1
      if (attempt >= policy.maxAttempts || pages >= policy.maxPages) {
        emit({
          sessionKey,
          executionId,
          stage: 'exhausted',
          afterSeq: applied.cursor,
          attempt,
          detail: applied.holeAt !== null ? `hole_at_${applied.holeAt}` : 'no_progress',
        })
        return
      }
      emit({ sessionKey, executionId, stage: 'retry', afterSeq: applied.cursor, attempt, detail: applied.holeAt !== null ? `hole_at_${applied.holeAt}` : 'no_progress' })
      try {
        await sleep(backoffFor(attempt), signal)
      } catch {
        return
      }
    }
  }

  const start = (sessionKey: string, executionIdHint: string | null): void => {
    const controller = new AbortController()
    controllers.set(sessionKey, controller)
    void run(sessionKey, executionIdHint, controller.signal)
      .catch(() => undefined)
      .finally(() => {
        if (controllers.get(sessionKey) !== controller) return
        controllers.delete(sessionKey)
        if (rerunRequested.delete(sessionKey)) {
          const cursor = deps.readCursor(sessionKey)
          if (cursor?.hasGap) start(sessionKey, executionIdHint)
        }
      })
  }

  return {
    request(request) {
      const sessionKey = request.sessionKey
      if (!sessionKey) return
      const cursor = deps.readCursor(sessionKey)
      // `journal_delta` is a cheap probe: only a recorded gap starts a run.
      if (!cursor || !cursor.hasGap) return
      if (controllers.has(sessionKey)) {
        rerunRequested.add(sessionKey)
        return
      }
      start(sessionKey, normalizeExecutionId(request.executionId))
    },
    cancel(sessionKey) {
      rerunRequested.delete(sessionKey)
      const controller = controllers.get(sessionKey)
      if (!controller) return
      controllers.delete(sessionKey)
      controller.abort()
    },
    dispose() {
      rerunRequested.clear()
      Array.from(controllers.entries()).forEach(([key, controller]) => {
        controllers.delete(key)
        controller.abort()
      })
    },
    isRunning(sessionKey) {
      return controllers.has(sessionKey)
    },
  }
}
