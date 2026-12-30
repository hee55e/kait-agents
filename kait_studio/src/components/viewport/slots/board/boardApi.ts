import { isAxiosError } from 'axios'
import { isEvidenceId } from './compareEvidence'

import apiClient from '../../../../api/client'
import type { SSEEvent, ViewportSession } from '../../../../api/client'
import type {
  BoardAggregate,
  BoardConflictDetail,
  BoardContextResponse,
  BoardCreateInput,
  BoardListResponse,
  BoardMutationReceipt,
  BoardPatchOperation,
  BoardRevision,
} from './boardTypes'

type ErrorRecord = Record<string, unknown>
type BoardViewportAction = 'open_board' | 'refresh' | 'apply_patch' | 'checkpoint' | 'set_view' | 'select_frame'

export interface BoardViewportStreamEvent {
  event: string
  data: unknown
}

function asRecord(value: unknown): ErrorRecord | null {
  return value && typeof value === 'object' && !Array.isArray(value)
    ? value as ErrorRecord
    : null
}

function nonEmptyString(value: unknown): string | null {
  return typeof value === 'string' && value.trim() ? value.trim() : null
}

function finiteNumber(value: unknown): number | undefined {
  return typeof value === 'number' && Number.isFinite(value) ? value : undefined
}

export function makeBoardIdempotencyKey(action: string): string {
  const cryptoId = typeof globalThis.crypto?.randomUUID === 'function'
    ? globalThis.crypto.randomUUID()
    : `${Date.now()}-${Math.random().toString(36).slice(2)}`
  return `studio-board-${action}-${cryptoId}`
}

export class BoardApiError extends Error {
  readonly status: number | null
  readonly code: string | null
  readonly conflict: BoardConflictDetail | null

  constructor(message: string, options: { status?: number | null; code?: string | null; conflict?: BoardConflictDetail | null } = {}) {
    super(message)
    this.name = 'BoardApiError'
    this.status = options.status ?? null
    this.code = options.code ?? null
    this.conflict = options.conflict ?? null
  }
}

function conflictDetail(source: ErrorRecord | null): BoardConflictDetail | null {
  if (!source) return null
  const nested = asRecord(source.details) ?? source
  return {
    expected_base_revision: finiteNumber(nested.expected_base_revision),
    current_revision: finiteNumber(nested.current_revision),
    changed_entities: Array.isArray(nested.changed_entities)
      ? nested.changed_entities.filter((item): item is string => typeof item === 'string')
      : undefined,
    next_action: nonEmptyString(nested.next_action) ?? nonEmptyString(source.next_action) ?? undefined,
  }
}

function statusForBoardCode(code: string | null): number | null {
  if (code === 'BOARD_NOT_FOUND') return 404
  if (code === 'BOARD_REVISION_CONFLICT' || code === 'BOARD_ENTITY_REVISION_CONFLICT') return 409
  if (code === 'BOARD_ARCHIVED' || code === 'BOARD_VIEWPORT_READONLY') return 409
  return null
}

export function toBoardApiError(error: unknown, fallback: string): BoardApiError {
  if (error instanceof BoardApiError) return error
  if (!isAxiosError(error)) {
    return new BoardApiError(error instanceof Error && error.message ? error.message : fallback)
  }

  const status = error.response?.status ?? null
  const body = asRecord(error.response?.data)
  const detail = asRecord(body?.detail) ?? body
  const code = nonEmptyString(detail?.code) ?? nonEmptyString(body?.code)
  const message = nonEmptyString(detail?.message)
    ?? nonEmptyString(body?.message)
    ?? (typeof body?.detail === 'string' ? body.detail : null)
    ?? error.message
    ?? fallback
  const conflict = status === 409 ? conflictDetail(detail) : null

  return new BoardApiError(message || fallback, { status, code, conflict })
}

function unwrapViewportAction(value: unknown, fallback: string): ErrorRecord {
  const envelope = asRecord(value) ?? {}
  const result = asRecord(envelope.result) ?? envelope
  const failed = envelope.success === false || result.success === false || result.ok === false
  if (!failed) return result

  const code = nonEmptyString(result.error_code) ?? nonEmptyString(result.code)
  const message = nonEmptyString(result.error) ?? nonEmptyString(result.message) ?? nonEmptyString(envelope.error) ?? fallback
  const status = statusForBoardCode(code)
  const conflict = status === 409 ? conflictDetail(result) : null
  throw new BoardApiError(message, { status, code, conflict })
}

function boardFromActionResult(result: ErrorRecord): BoardAggregate | null {
  const board = asRecord(result.board)
  return board ? board as unknown as BoardAggregate : null
}

async function runBoardViewportAction(
  sessionId: string,
  action: BoardViewportAction,
  params: Record<string, unknown>,
  ownerProfileId?: string | null,
  boundAiId?: string | null,
): Promise<ErrorRecord> {
  try {
    const response = await apiClient.viewportAction(sessionId, action, params, ownerProfileId, boundAiId)
    return unwrapViewportAction(response, `Board viewport action ${action} failed`)
  } catch (error) {
    throw toBoardApiError(error, `Board viewport action ${action} failed`)
  }
}

export function toBoardViewportStreamEvent(event: SSEEvent): BoardViewportStreamEvent {
  return { event: event.event, data: event.data }
}


export function subscribeBoardViewportEvents(input: {
  sessionId: string
  onEvent: (event: BoardViewportStreamEvent) => void
  signal?: AbortSignal
  ownerProfileId?: string | null
  boundAiId?: string | null
}): Promise<void> {
  return apiClient.subscribeViewportStream(
    input.sessionId,
    (event) => input.onEvent(toBoardViewportStreamEvent(event)),
    input.signal,
    input.ownerProfileId,
    input.boundAiId,
  )
}

export function createBoardViewport(
  config: Record<string, unknown>,
  options?: { sessionId?: string | null; signal?: AbortSignal | null },
): Promise<ViewportSession> {
  return apiClient.createViewport('board', config, options)
}

export function getBoardViewportSession(
  sessionId: string,
  ownerProfileId?: string | null,
  boundAiId?: string | null,
): Promise<ViewportSession> {
  return apiClient.getSessionInfo(sessionId, ownerProfileId, boundAiId)
}

export async function openBoardViewport(input: {
  sessionId: string
  boardId: string
  ownerProfileId?: string | null
  boundAiId?: string | null
}): Promise<BoardAggregate | null> {
  const result = await runBoardViewportAction(
    input.sessionId,
    'open_board',
    { board_id: input.boardId },
    input.ownerProfileId,
    input.boundAiId,
  )
  return boardFromActionResult(result)
}

export async function refreshBoardViewport(input: {
  sessionId: string
  boardId: string
  ownerProfileId?: string | null
  boundAiId?: string | null
}): Promise<BoardAggregate | null> {
  const result = await runBoardViewportAction(
    input.sessionId,
    'refresh',
    { board_id: input.boardId },
    input.ownerProfileId,
    input.boundAiId,
  )
  return boardFromActionResult(result)
}

export async function createBoard(input: BoardCreateInput): Promise<BoardAggregate> {
  const title = input.title.trim()
  if (!title) throw new BoardApiError('Board title is required')
  if (input.scope === 'session' && !input.sessionId) {
    throw new BoardApiError('Session-scoped Boards require a session ID')
  }
  if (input.scope === 'ai' && !input.aiInstanceId) {
    throw new BoardApiError('AI-scoped Boards require an AI instance ID')
  }

  try {
    const response = await apiClient.post<BoardAggregate>('/boards', {
      idempotency_key: input.idempotencyKey ?? makeBoardIdempotencyKey('create'),
      title,
      description: input.description?.trim() || null,
      profile: input.profile?.trim() || 'general',
      scope: input.scope,
      ...(input.scope === 'session' ? { session_id: input.sessionId } : {}),
      ...(input.scope === 'ai' ? { ai_instance_id: input.aiInstanceId } : {}),
      initial_frames: input.initialFrames ?? [],
      settings: input.settings ?? {},
    })
    return response.data
  } catch (error) {
    throw toBoardApiError(error, 'Failed to create Board')
  }
}

export async function getBoard(boardId: string): Promise<BoardAggregate> {
  try {
    const response = await apiClient.get<BoardAggregate>(
      `/boards/${encodeURIComponent(boardId)}`,
      { params: { view: 'full' } },
    )
    return response.data
  } catch (error) {
    throw toBoardApiError(error, 'Failed to load Board')
  }
}

export async function patchBoard(input: {
  sessionId?: string | null
  boardId: string
  baseRevision: number
  operations: BoardPatchOperation[]
  idempotencyKey?: string
  message?: string
  ownerProfileId?: string | null
  boundAiId?: string | null
}): Promise<BoardMutationReceipt> {
  const idempotencyKey = input.idempotencyKey ?? makeBoardIdempotencyKey('patch')
  if (input.sessionId) {
    const result = await runBoardViewportAction(
      input.sessionId,
      'apply_patch',
      {
        board_id: input.boardId,
        idempotency_key: idempotencyKey,
        base_revision: input.baseRevision,
        operations: input.operations,
        message: input.message,
      },
      input.ownerProfileId,
      input.boundAiId,
    )
    return result as unknown as BoardMutationReceipt
  }

  try {
    const response = await apiClient.patch<BoardMutationReceipt>(
      `/boards/${encodeURIComponent(input.boardId)}`,
      {
        idempotency_key: idempotencyKey,
        base_revision: input.baseRevision,
        operations: input.operations,
        message: input.message,
      },
    )
    return response.data
  } catch (error) {
    throw toBoardApiError(error, 'Failed to patch Board')
  }
}


export async function archiveBoard(input: {
  boardId: string
  baseRevision: number
  idempotencyKey?: string
}): Promise<void> {
  try {
    await apiClient.delete<void>(`/boards/${encodeURIComponent(input.boardId)}`, {
      params: {
        if_revision: input.baseRevision,
        idempotency_key: input.idempotencyKey ?? makeBoardIdempotencyKey('archive'),
      },
    })
  } catch (error) {
    throw toBoardApiError(error, 'Failed to archive Board')
  }
}

export async function setBoardView(input: {
  sessionId: string
  boardId: string
  baseRevision: number
  view: string
  idempotencyKey: string
  ownerProfileId?: string | null
  boundAiId?: string | null
}): Promise<BoardMutationReceipt> {
  const result = await runBoardViewportAction(
    input.sessionId,
    'set_view',
    {
      board_id: input.boardId,
      base_revision: input.baseRevision,
      idempotency_key: input.idempotencyKey,
      view: input.view,
      message: 'Change Native Board perspective from Studio',
    },
    input.ownerProfileId,
    input.boundAiId,
  )
  return result as unknown as BoardMutationReceipt
}

export async function selectBoardFrame(input: {
  sessionId: string
  boardId: string
  baseRevision: number
  frameId: string | null
  idempotencyKey: string
  ownerProfileId?: string | null
  boundAiId?: string | null
}): Promise<BoardMutationReceipt> {
  const result = await runBoardViewportAction(
    input.sessionId,
    'select_frame',
    {
      board_id: input.boardId,
      base_revision: input.baseRevision,
      idempotency_key: input.idempotencyKey,
      frame_id: input.frameId,
      message: 'Change Native Board active Frame from Studio',
    },
    input.ownerProfileId,
    input.boundAiId,
  )
  return result as unknown as BoardMutationReceipt
}

export async function checkpointBoard(input: {
  sessionId?: string | null
  boardId: string
  baseRevision: number
  message: string
  idempotencyKey?: string
  ownerProfileId?: string | null
  boundAiId?: string | null
}): Promise<BoardMutationReceipt> {
  const message = input.message.trim()
  if (!message) throw new BoardApiError('Checkpoint message is required')
  if (message.length > 2_000) throw new BoardApiError('Checkpoint message exceeds 2000 characters')
  const idempotencyKey = input.idempotencyKey ?? makeBoardIdempotencyKey('checkpoint')
  if (input.sessionId) {
    const result = await runBoardViewportAction(
      input.sessionId,
      'checkpoint',
      {
        board_id: input.boardId,
        idempotency_key: idempotencyKey,
        base_revision: input.baseRevision,
        message,
      },
      input.ownerProfileId,
      input.boundAiId,
    )
    return result as unknown as BoardMutationReceipt
  }

  try {
    const response = await apiClient.post<BoardMutationReceipt>(
      `/boards/${encodeURIComponent(input.boardId)}/checkpoint`,
      {
        idempotency_key: idempotencyKey,
        base_revision: input.baseRevision,
        message,
      },
    )
    return response.data
  } catch (error) {
    throw toBoardApiError(error, 'Failed to checkpoint Board')
  }
}


export async function linkBoardSnapshot(input: {
  boardId: string
  baseRevision: number
  assetRef: string
  capturedRevision: number
  mediaType?: string | null
  metadata?: Record<string, unknown>
  idempotencyKey?: string
}): Promise<BoardMutationReceipt> {
  try {
    const response = await apiClient.post<BoardMutationReceipt>(
      `/boards/${encodeURIComponent(input.boardId)}/snapshot-link`,
      {
        idempotency_key: input.idempotencyKey ?? makeBoardIdempotencyKey('snapshot-link'),
        base_revision: input.baseRevision,
        asset_ref: input.assetRef,
        captured_revision: input.capturedRevision,
        media_type: input.mediaType ?? null,
        metadata: input.metadata ?? {},
      },
    )
    return response.data
  } catch (error) {
    throw toBoardApiError(error, 'Failed to link Board snapshot')
  }
}

export async function pinBoardCompare(boardId: string, input: {
  idempotency_key: string
  base_revision: number
  session_id: string
  message_id: string
  block_index: number
  source_refs: [string, string]
}): Promise<BoardMutationReceipt> {
  let receipt: BoardMutationReceipt
  try {
    const response = await apiClient.post<BoardMutationReceipt>(`/boards/${encodeURIComponent(boardId)}/compare-pins`, input)
    receipt = response.data
  } catch (error) {
    throw toBoardApiError(error, 'Failed to pin compare evidence')
  }
  if (!receipt || receipt.ok !== true || receipt.action !== 'pin_chat_compare' || receipt.board_id !== boardId
    || receipt.previous_revision !== input.base_revision || receipt.revision !== input.base_revision + 1
    || !isEvidenceId(receipt.revision_id) || !isEvidenceId(receipt.changed?.pin_id)) {
    throw new BoardApiError('Compare pin receipt could not be confirmed')
  }
  return receipt
}

export async function listBoards(options?: { scope: 'user'; offset: number }): Promise<BoardListResponse> {
  try {
    const response = await apiClient.get<BoardListResponse>('/boards', {
      params: { status: 'active', limit: 100, offset: options?.offset ?? 0, ...(options ? { scope: options.scope } : {}) },
    })
    return response.data
  } catch (error) {
    throw toBoardApiError(error, 'Failed to load Boards')
  }
}

export async function getBoardContext(input: {
  boardId: string
  expectedRevision: number
  detail: 'brief' | 'active' | 'selected'
  frameIds?: string[]
  maxChars?: number
}): Promise<BoardContextResponse> {
  const frameIds = Array.from(new Set(
    (input.frameIds || []).map((value) => value.trim()).filter(Boolean),
  )).sort()
  try {
    const response = await apiClient.get<BoardContextResponse>(
      `/boards/${encodeURIComponent(input.boardId)}/context`,
      {
        params: {
          detail: input.detail,
          expected_revision: input.expectedRevision,
          max_chars: input.maxChars ?? 24_000,
          ...(frameIds.length > 0 ? { frame_ids: frameIds } : {}),
        },
        paramsSerializer: { indexes: null },
      },
    )
    return response.data
  } catch (error) {
    throw toBoardApiError(error, 'Failed to build Board context')
  }
}

export async function listBoardRevisions(boardId: string): Promise<BoardRevision[]> {
  try {
    const response = await apiClient.get<BoardRevision[]>(
      `/boards/${encodeURIComponent(boardId)}/revisions`,
      { params: { limit: 20 } },
    )
    return response.data
  } catch (error) {
    throw toBoardApiError(error, 'Failed to load Board revisions')
  }
}
