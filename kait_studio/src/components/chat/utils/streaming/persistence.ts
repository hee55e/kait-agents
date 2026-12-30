import type { CognitiveSegment } from '../messageHelpers'
import { getAuthToken } from './config'
import { authFetch, authFetchJson, readErrorDetail } from './http'

export interface CancelExecutionResponse {
  execution_id: string
  cancelled: boolean
  message: string
}

export interface CancelSessionExecutionsResponse {
  interrupted: boolean
  session_id: string
  active_count: number
  cancelled_count: number
  cancelled_execution_ids: string[]
}

export interface RuntimeActionability {
  kind: 'hitl_approval'
  action_token: string
  checkpoint_id?: string | null
  execution_id?: string | null
  session_id?: string | null
  issuer?: string | null
  status: 'live'
  expires_at?: string | null
  tool_name?: string | null
  risk_level?: string | null
  message?: string | null
  interrupt_type?: string | null
  input_type?: string | null
  choices?: string[]
  questions?: Array<{
    question: string
    header: string
    multi_select?: boolean
    options: Array<{ label: string; description: string }>
  }>
  pending_output?: unknown
  skeleton_args?: Record<string, unknown> | null
  source_node_id?: string | null
  continue_node_id?: string | null
  reject_node_id?: string | null
  timeout_seconds?: number | null
  durable_transition_receipt?: Record<string, unknown> | null
  validation_status?: string | null
  journal_watermark?: number | null
}

export interface RuntimeResidue {
  kind: 'hitl_interrupted_residue'
  execution_id?: string | null
  session_id?: string | null
  checkpoint_id?: string | null
  reason?: string | null
  message?: string | null
  source?: string | null
  recoverable?: boolean
  tool_name?: string | null
  risk_level?: string | null
  interrupt_type?: string | null
  input_type?: string | null
  choices?: string[]
  pending_output?: unknown
  source_node_id?: string | null
  continue_node_id?: string | null
  reject_node_id?: string | null
}

export interface SessionRuntimeStatusResponse {
  session_id: string
  ai_instance_id?: string | null
  owner_profile_id?: string | null
  owner_id?: string | null
  active_count: number
  active_execution_ids: string[]
  active_execution_sources?: Record<string, string>
  execution_source?: string | null
  pending_input_count?: number
  pending_input_revision?: number
  pending_input_injections?: Array<Record<string, unknown>>
  pending_hitl_request?: Record<string, unknown> | null
  runtime_actionability?: RuntimeActionability | null
  runtime_residue?: RuntimeResidue | null
}

export interface ExecutionInputInjectionResponse {
  execution_id: string
  accepted: boolean
  pending_count: number
  message: string
  reason?: 'not_applied_terminal' | 'already_consumed' | 'actor_input_command_conflict' | 'actor_input_command_verification_required' | 'delivery_unconfirmed' | null
}

export interface ExecutionStatusResponse {
  execution_id: string
  session_id?: string | null
  ai_instance_id?: string | null
  status?: string | null
  current_node_id?: string | null
  current_step?: number | null
  total_steps?: number | null
  created_at?: string | null
  updated_at?: string | null
  started_at?: string | null
  completed_at?: string | null
  error_info?: Record<string, unknown> | null
  error_traceback?: string | null
  run_cache?: Record<string, unknown> | null
  pending_input_count?: number | null
  pending_input_revision?: number | null
  pending_input_injections?: Array<Record<string, unknown>> | null
  pending_hitl_request?: Record<string, unknown> | null
  runtime_actionability?: RuntimeActionability | null
  runtime_residue?: RuntimeResidue | null
}

export interface SaveInterruptedMessageResponse {
  message_id: string
  [key: string]: unknown
}

export interface RequestExecutionInputInjectionPayload {
  userMessage: string | Array<Record<string, unknown>>
  attachments?: Array<Record<string, unknown>>
  metadata?: Record<string, unknown>
}

interface SaveInterruptedPayload {
  session_id: string
  user_message?: string
  content: string
  ai_instance_id: string
  cognitive_segments: CognitiveSegment[]
}

function buildSaveInterruptedPayload(
  sessionId: string,
  aiInstanceId: string,
  userMessage: string | null | undefined,
  content: string,
  cognitiveSegments?: CognitiveSegment[]
): SaveInterruptedPayload {
  return {
    session_id: sessionId,
    user_message: userMessage || undefined,
    content,
    ai_instance_id: aiInstanceId,
    cognitive_segments: cognitiveSegments || [],
  }
}

export async function cancelExecution(
  executionId: string
): Promise<CancelExecutionResponse | null> {
  if (!executionId) return null

  const token = getAuthToken()
  try {
    const response = await authFetch(`/api/execution/cancel/${executionId}`, {
      method: 'DELETE',
      token,
    })

    if (!response.ok) {
      if (response.status === 404 || response.status === 400) {
        return null
      }
      console.warn(`Cancel execution failed: ${response.status}`)
      return null
    }

    return response.json()
  } catch (error) {
    console.warn('Cancel execution error:', error)
    return null
  }
}

export async function cancelSessionExecutions(
  sessionId: string
): Promise<CancelSessionExecutionsResponse | null> {
  const normalizedSessionId = typeof sessionId === 'string' ? sessionId.trim() : ''
  if (!normalizedSessionId) return null

  const token = getAuthToken()
  try {
    const response = await authFetch(
      `/api/v1/conversation/sessions/${encodeURIComponent(normalizedSessionId)}/interrupt`,
      {
        method: 'POST',
        token,
      }
    )

    if (!response.ok) {
      if (response.status === 404 || response.status === 400) {
        return null
      }
      console.warn(`Cancel session executions failed: ${response.status}`)
      return null
    }

    return response.json()
  } catch (error) {
    console.warn('Cancel session executions error:', error)
    return null
  }
}

export async function getSessionRuntimeStatus(
  sessionId: string
): Promise<SessionRuntimeStatusResponse | null> {
  const normalizedSessionId = typeof sessionId === 'string' ? sessionId.trim() : ''
  if (!normalizedSessionId) return null

  const token = getAuthToken()
  try {
    const response = await authFetch(
      `/api/v1/conversation/sessions/${encodeURIComponent(normalizedSessionId)}/runtime`,
      {
        method: 'GET',
        token,
      }
    )

    if (!response.ok) {
      if (response.status === 404 || response.status === 400) {
        return null
      }
      console.warn(`Get session runtime status failed: ${response.status}`)
      return null
    }

    return response.json()
  } catch (error) {
    console.warn('Get session runtime status error:', error)
    return null
  }
}

export async function getExecutionStatus(
  executionId: string
): Promise<ExecutionStatusResponse | null> {
  const normalizedExecutionId = typeof executionId === 'string' ? executionId.trim() : ''
  if (!normalizedExecutionId) return null

  const token = getAuthToken()
  try {
    const response = await authFetch(
      `/api/execution/status/${encodeURIComponent(normalizedExecutionId)}`,
      {
        method: 'GET',
        token,
      }
    )

    if (!response.ok) {
      if (response.status === 404 || response.status === 400) {
        return null
      }
      console.warn(`Get execution status failed: ${response.status}`)
      return null
    }

    return response.json()
  } catch (error) {
    console.warn('Get execution status error:', error)
    return null
  }
}

export async function requestExecutionInputInjection(
  executionId: string,
  payload: RequestExecutionInputInjectionPayload
): Promise<ExecutionInputInjectionResponse | null> {
  if (!executionId) return null

  const exactAttempt = Boolean(payload.metadata?.input_injection_id || payload.metadata?.injection_id)
  const unconfirmed = (): ExecutionInputInjectionResponse | null => exactAttempt ? {
    execution_id: executionId, accepted: false, pending_count: 0,
    message: 'Input injection delivery unconfirmed', reason: 'delivery_unconfirmed',
  } : null
  const token = getAuthToken()
  try {
    const response = await authFetchJson(`/api/execution/inject/${encodeURIComponent(executionId)}`, {
      method: 'POST',
      token,
      jsonBody: {
        user_message: payload.userMessage,
        attachments: Array.isArray(payload.attachments) && payload.attachments.length > 0
          ? payload.attachments
          : undefined,
        metadata: payload.metadata && Object.keys(payload.metadata).length > 0
          ? payload.metadata
          : undefined,
      },
    })

    if (!response.ok) {
      const detail = await readErrorDetail(response)
      if (
        (response.status === 409 && (detail === 'not_applied_terminal' || detail === 'actor_input_command_conflict')) ||
        (response.status === 503 && detail === 'actor_input_command_verification_required')
      ) {
        return { execution_id: executionId, accepted: false, pending_count: 0, message: detail, reason: detail }
      }
      console.warn(`Input injection request failed: ${detail || response.statusText}`)
      // Generic conflicts can follow durable admission. Only the typed attachment rejection proves no delivery.
      return response.status === 422 && detail === 'live_input_attachments_unsupported' ? null : unconfirmed()
    }

    const ack = await response.json()
    if (exactAttempt && (
      ack?.execution_id !== executionId || ack.accepted !== true ||
      !Number.isSafeInteger(ack.pending_count) || ack.pending_count < 0 || typeof ack.message !== 'string' ||
      (ack.pending_count === 0 ? ack.reason !== 'already_consumed' : ack.reason != null)
    )) return unconfirmed()
    return ack
  } catch (error) {
    console.warn('Input injection request error:', error)
    return unconfirmed()
  }
}

export async function saveInterruptedMessage(
  sessionId: string,
  aiInstanceId: string,
  userMessage: string,
  content: string,
  cognitiveSegments?: CognitiveSegment[]
): Promise<SaveInterruptedMessageResponse> {
  const token = getAuthToken()
  const response = await authFetchJson('/api/v1/conversation/messages/save-interrupted', {
    method: 'POST',
    token,
    jsonBody: buildSaveInterruptedPayload(sessionId, aiInstanceId, userMessage, content, cognitiveSegments),
  })

  if (!response.ok) {
    const detail = await readErrorDetail(response)
    throw new Error(detail || `Failed to save: ${response.statusText}`)
  }

  return response.json()
}
