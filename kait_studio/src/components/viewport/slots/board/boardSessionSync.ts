import type { BoardAggregate } from './boardTypes'

export interface BoardViewportEventLike {
  event: string
  data: unknown
}

export interface BoardStreamCursor {
  boardId: string
  currentRevision: number
  pendingRevision: number | null
}

export interface BoardStreamReduction {
  cursor: BoardStreamCursor
  action: 'ignore' | 'await_state' | 'replace' | 'refresh'
  board: BoardAggregate | null
  reason: 'wrong_board' | 'stale' | 'invalid' | 'delta' | 'revision_gap' | 'refetch_required' | 'board_state'
}

interface BoardInvalidationEventLike {
  resource_id?: string
  data?: Record<string, unknown>
}

export interface BoardRefreshCoalescer {
  schedule: (revision?: number | null) => void
  cancel: () => void
}

function asRecord(value: unknown): Record<string, unknown> | null {
  return value && typeof value === 'object' && !Array.isArray(value)
    ? value as Record<string, unknown>
    : null
}

function nonEmptyString(value: unknown): string | null {
  return typeof value === 'string' && value.trim() ? value.trim() : null
}

function finiteRevision(value: unknown): number | null {
  return typeof value === 'number' && Number.isFinite(value) && value >= 0
    ? value
    : null
}

function boardAggregate(value: unknown): BoardAggregate | null {
  const candidate = asRecord(value)
  if (!candidate) return null
  if (!nonEmptyString(candidate.board_id) || finiteRevision(candidate.current_revision) === null) return null
  if (!Array.isArray(candidate.frames) || !Array.isArray(candidate.relations) || !Array.isArray(candidate.attachments)) return null
  return candidate as unknown as BoardAggregate
}

function ignored(cursor: BoardStreamCursor, reason: BoardStreamReduction['reason']): BoardStreamReduction {
  return { cursor, action: 'ignore', board: null, reason }
}

export function createBoardStreamCursor(boardId: string, currentRevision = 0): BoardStreamCursor {
  return {
    boardId,
    currentRevision: Math.max(0, currentRevision),
    pendingRevision: null,
  }
}

export function reduceBoardViewportEvent(
  cursor: BoardStreamCursor,
  event: BoardViewportEventLike,
): BoardStreamReduction {
  const data = asRecord(event.data)
  if (!data) return ignored(cursor, 'invalid')

  if (event.event === 'board_state') {
    const board = boardAggregate(data.board)
    if (!board) return ignored(cursor, 'invalid')
    if (board.board_id !== cursor.boardId) return ignored(cursor, 'wrong_board')
    if (board.current_revision < cursor.currentRevision) return ignored(cursor, 'stale')
    if (cursor.pendingRevision !== null && board.current_revision < cursor.pendingRevision) return ignored(cursor, 'stale')
    return {
      cursor: {
        boardId: cursor.boardId,
        currentRevision: board.current_revision,
        pendingRevision: null,
      },
      action: 'replace',
      board,
      reason: 'board_state',
    }
  }

  if (event.event !== 'board_delta') return ignored(cursor, 'invalid')

  const eventBoardId = nonEmptyString(data.board_id)
  if (!eventBoardId || eventBoardId !== cursor.boardId) return ignored(cursor, 'wrong_board')
  const revision = finiteRevision(data.revision)
  if (revision === null) return ignored(cursor, 'invalid')
  if (revision <= cursor.currentRevision) return ignored(cursor, 'stale')

  const previousRevision = finiteRevision(data.previous_revision)
  const changed = asRecord(data.changed)
  const refetchRequired = data.refetch_required === true || changed?.refetch_required === true
  const revisionGap = previousRevision !== null
    ? previousRevision !== cursor.currentRevision
    : revision > cursor.currentRevision + 1
  const nextCursor = {
    boardId: cursor.boardId,
    currentRevision: cursor.currentRevision,
    pendingRevision: Math.max(cursor.pendingRevision ?? 0, revision),
  }

  if (revisionGap || refetchRequired) {
    return {
      cursor: nextCursor,
      action: 'refresh',
      board: null,
      reason: revisionGap ? 'revision_gap' : 'refetch_required',
    }
  }

  return {
    cursor: nextCursor,
    action: 'await_state',
    board: null,
    reason: 'delta',
  }
}

export function boardInvalidationRevision(event: BoardInvalidationEventLike): number | null {
  return finiteRevision(event.data?.revision) ?? finiteRevision(event.data?.current_revision)
}

export function shouldRefreshBoardFromInvalidation(
  event: BoardInvalidationEventLike,
  boardId: string,
  currentRevision: number,
): boolean {
  const eventBoardId = nonEmptyString(event.resource_id) ?? nonEmptyString(event.data?.board_id)
  const revision = boardInvalidationRevision(event)
  return eventBoardId === boardId && revision !== null && revision > currentRevision
}

export function createBoardRefreshCoalescer(
  refresh: (revision: number | null) => void | Promise<void>,
  delayMs = 120,
): BoardRefreshCoalescer {
  let timer: ReturnType<typeof setTimeout> | null = null
  let latestRevision: number | null = null

  return {
    schedule(revision) {
      if (typeof revision === 'number' && Number.isFinite(revision)) {
        latestRevision = Math.max(latestRevision ?? 0, revision)
      }
      if (timer !== null) return
      timer = setTimeout(() => {
        timer = null
        const requestedRevision = latestRevision
        latestRevision = null
        void refresh(requestedRevision)
      }, Math.max(0, delayMs))
    },
    cancel() {
      if (timer !== null) clearTimeout(timer)
      timer = null
      latestRevision = null
    },
  }
}
