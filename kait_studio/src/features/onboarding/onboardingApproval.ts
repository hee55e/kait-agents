import apiClient from '../../api/client'

export interface DirectApprovalRequest {
  request_id: string
  retry_key: string
  tool_name: string
  raw_args: Record<string, unknown>
  prepared_args: Record<string, unknown>
  reason: string
  risk_level: string
  status: 'pending' | 'approved' | 'rejected' | 'cancelled' | 'expired' | 'dispatching' | 'completed' | 'failed' | 'held'
  version: number
  created_at: number
  expires_at: number
  response: ManagerTransportResponse | null
}

export interface ManagerTransportResponse {
  success: boolean
  output?: unknown
  error?: string
}

export class DirectApprovalRequired extends Error {
  constructor(public request: DirectApprovalRequest) {
    super(`Review required: ${request.raw_args.action || request.tool_name}`)
    this.name = 'DirectApprovalRequired'
  }
}

const JOURNEY_PREFIX = 'kait.onboarding.approval-journey:'
export function onboardingJourney(accountKey: string | null): string {
  if (!accountKey) throw new Error('Sign in before onboarding.')
  const key = JOURNEY_PREFIX + accountKey
  const saved = localStorage.getItem(key)
  if (saved) {
    try {
      const value = JSON.parse(saved)
      if (typeof value.id === 'string' && Date.now() - value.created < 24 * 3600 * 1000) return value.id
    } catch { /* Invalid local identity is not approval authority. */ }
  }
  const id = crypto.randomUUID()
  localStorage.setItem(key, JSON.stringify({ id, created: Date.now() }))
  return id
}

export function resetOnboardingJourney(accountKey: string | null): void {
  if (accountKey) localStorage.removeItem(JOURNEY_PREFIX + accountKey)
}

export function unwrapApprovalResponse(response: ManagerTransportResponse): ManagerTransportResponse {
  const output = response.output as { approval?: DirectApprovalRequest } | null
  if (output?.approval?.request_id) throw new DirectApprovalRequired(output.approval)
  return response
}

export async function submitOnboardingRequest(inputs: Record<string, unknown>, retryKey: string): Promise<ManagerTransportResponse> {
  const request = { tool_name: 'ai_manager', inputs }
  if (inputs.action === 'handshake' || inputs.action === 'catalog') {
    // Read-only preflight uses the authenticated executor in every profile.
    // Only a real policy interrupt needs the client-local durable review path.
    // HTTP/tool failures are never retried through an alternate authority path.
    const response = await apiClient.post<ManagerTransportResponse>('/utcp/execute', request)
    const output = response.data.output as { status?: string } | null
    if (response.data.success !== false || output?.status !== 'pending_approval') {
      return unwrapApprovalResponse(response.data)
    }
  }
  // Mutations always retain durable approval/replay semantics from the start.
  const response = await apiClient.post<ManagerTransportResponse>('/utcp/execute', {
    ...request, approval_retry_key: retryKey,
  })
  return unwrapApprovalResponse(response.data)
}

export async function readApprovalRequest(requestId: string, signal?: AbortSignal): Promise<DirectApprovalRequest> {
  return (await apiClient.get<DirectApprovalRequest>(`/utcp/approvals/${encodeURIComponent(requestId)}`, { signal })).data
}

export async function findApprovalRequest(retryKey: string): Promise<DirectApprovalRequest | null> {
  const response = await apiClient.get<{ requests: Pick<DirectApprovalRequest, 'request_id'>[] }>('/utcp/approvals', { params: { retry_key: retryKey } })
  const found = response.data.requests[0]
  return found ? readApprovalRequest(found.request_id) : null
}

export async function changeApprovalRequest(request: DirectApprovalRequest, action: 'approve' | 'reject' | 'cancel' | 'dispatch', signal?: AbortSignal): Promise<DirectApprovalRequest> {
  const endpoint = action === 'approve' || action === 'reject' ? 'decision' : action
  const response = await apiClient.post<DirectApprovalRequest>(`/utcp/approvals/${encodeURIComponent(request.request_id)}/${endpoint}`, {
    expected_version: request.version,
    ...(endpoint === 'decision' ? { decision: action } : {}),
  }, { signal })
  return response.data
}

export function responseFromSavedRequest(request: DirectApprovalRequest): ManagerTransportResponse {
  if (request.status === 'completed' && request.response) return unwrapApprovalResponse(request.response)
  if (request.status === 'failed' && request.response) return unwrapApprovalResponse(request.response)
  throw new DirectApprovalRequired(request)
}
