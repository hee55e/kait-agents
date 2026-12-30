import type { Attachment, ExecuteResponse } from './contracts'
import { authFetch, authFetchJson, readErrorDetail } from './http'

export interface StartExecutionRequestOptions {
  aiInstanceId: string
  message: string | Array<Record<string, unknown>>
  sessionId: string
  attachments?: Attachment[]
  metadata?: Record<string, unknown>
  interruptMode?: string
  token: string | null
  signal?: AbortSignal
}

export interface ExecutionRequestPayload {
  ai_instance_id: string
  user_message: string | Array<Record<string, unknown>>
  session_id: string
  session_seed: string
  attachments?: Attachment[]
  metadata?: Record<string, unknown>
  input_type: 'text'
  interrupt_mode?: string
}

export interface StartedExecutionResponse extends ExecuteResponse {
  request_url: string | null
}

export function buildExecutionRequestPayload(
  options: Omit<StartExecutionRequestOptions, 'token' | 'signal'>
): ExecutionRequestPayload {
  return {
    ai_instance_id: options.aiInstanceId,
    user_message: options.message,
    session_id: options.sessionId,
    session_seed: options.sessionId,
    attachments: options.attachments?.length ? options.attachments : undefined,
    metadata: options.metadata && Object.keys(options.metadata).length > 0 ? options.metadata : undefined,
    input_type: 'text',
    interrupt_mode: options.interruptMode,
  }
}

export async function startExecutionRequest(
  options: StartExecutionRequestOptions
): Promise<StartedExecutionResponse> {
  const response = await authFetchJson('/api/execution/execute', {
    method: 'POST',
    token: options.token,
    jsonBody: buildExecutionRequestPayload({
      aiInstanceId: options.aiInstanceId,
      message: options.message,
      sessionId: options.sessionId,
      attachments: options.attachments,
      metadata: options.metadata,
      interruptMode: options.interruptMode,
    }),
    signal: options.signal,
  })

  if (!response.ok) {
    const detail = await readErrorDetail(response)
    throw new Error(detail || `HTTP ${response.status}: ${response.statusText}`)
  }

  const payload = await (response.json() as Promise<ExecuteResponse>)
  const requestUrl =
    typeof response.url === 'string' && response.url.trim().length > 0
      ? response.url.trim()
      : null

  return {
    ...payload,
    request_url: requestUrl,
  }
}

export interface ExecutionReentryJournalDelta {
  execution_id: string
  seq: number
  event_type: string | null
  source: string | null
  payload: Record<string, unknown>
  created_at: string | null
}

export interface ExecutionReentryJournalPage {
  execution_id: string
  after_seq: number
  deltas: ExecutionReentryJournalDelta[]
  next_after_seq: number
  tail_seq: number
  has_more: boolean
}

export interface FetchExecutionReentryJournalPageOptions {
  executionId: string
  afterSeq: number
  limit?: number
  token: string | null
  signal?: AbortSignal
}

export function buildExecutionReentryJournalPageUrl(
  executionId: string,
  afterSeq: number,
  limit?: number
): string {
  const normalized = executionId.trim()
  if (!normalized) {
    throw new Error('execution_id is required')
  }
  const query = new URLSearchParams({ after_seq: String(Math.max(0, Math.floor(afterSeq))) })
  if (typeof limit === 'number' && Number.isFinite(limit) && limit > 0) {
    query.set('limit', String(Math.floor(limit)))
  }
  return `/api/execution/reentry/${encodeURIComponent(normalized)}/journal?${query.toString()}`
}

/**
 * Durable journal catch-up page for a live-turn `journal_gap`
 * (`Live_Turn_Reentry_Snapshot_Catchup_SSOT.md` §7.3/§7.5). Returns seq-ordered
 * deltas after `afterSeq`; it never returns a snapshot, so callers cannot use it
 * to replace rendered live blocks.
 */
export async function fetchExecutionReentryJournalPage(
  options: FetchExecutionReentryJournalPageOptions
): Promise<ExecutionReentryJournalPage> {
  const response = await authFetch(
    buildExecutionReentryJournalPageUrl(options.executionId, options.afterSeq, options.limit),
    { method: 'GET', token: options.token, signal: options.signal }
  )
  if (!response.ok) {
    const detail = await readErrorDetail(response)
    throw new Error(detail || `HTTP ${response.status}: ${response.statusText}`)
  }
  const payload = (await response.json()) as Partial<ExecutionReentryJournalPage>
  const deltas = Array.isArray(payload.deltas)
    ? payload.deltas.filter(
        (delta): delta is ExecutionReentryJournalDelta =>
          Boolean(delta) && typeof delta === 'object' && Number.isFinite((delta as { seq?: unknown }).seq)
      )
    : []
  return {
    execution_id: String(payload.execution_id ?? options.executionId),
    after_seq: Number.isFinite(payload.after_seq) ? Number(payload.after_seq) : options.afterSeq,
    deltas,
    next_after_seq: Number.isFinite(payload.next_after_seq)
      ? Number(payload.next_after_seq)
      : (deltas.length ? deltas[deltas.length - 1].seq : options.afterSeq),
    tail_seq: Number.isFinite(payload.tail_seq) ? Number(payload.tail_seq) : 0,
    has_more: Boolean(payload.has_more),
  }
}
