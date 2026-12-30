export type FeedbackStatus = 'submitted' | 'in_progress' | 'deferred' | 'completed' | 'rejected'
export type FeedbackKind = 'bug' | 'usability' | 'efficiency' | 'idea'
export type FeedbackPriority = 'low' | 'normal' | 'high' | 'critical'
export interface FeedbackItem {
  feedback_id: string; title: string; kind: FeedbackKind; area: string; status: FeedbackStatus
  priority: FeedbackPriority; occurrences: number; version: number; created_at: string; updated_at: string
  duplicate_of?: string | null; description?: string
  details?: { expected?: string; actual?: string; impact?: string; suggestion?: string; evidence?: string[] }
  actor?: Record<string, string>
}
export interface FeedbackEvent {
  event_id: string; type: string; created_at: string; actor?: Record<string, string>
  content: { content?: string; reason?: string; verification?: string; evidence?: string[]; before?: Record<string, string>; after?: Record<string, string> }
}
export interface FeedbackList { items: FeedbackItem[]; total: number; has_more: boolean; offset: number; limit: number }
export interface FeedbackDetail { item: FeedbackItem; events: FeedbackEvent[]; has_more: boolean; offset: number }
export interface FeedbackQuery { query?: string; kind?: string; area?: string; statuses?: string; include_closed?: boolean; limit: number; offset: number }
export interface FeedbackSubmit { title: string; description: string; kind: FeedbackKind; area: string; expected?: string; actual?: string; impact?: string; suggestion?: string; evidence?: string[]; idempotency_key?: string }
export interface FeedbackUpdate { status?: FeedbackStatus; priority?: FeedbackPriority; reason?: string; verification?: string; expected_version: number }
export class FeedbackRequestError extends Error {
  constructor(public code: string, message: string, public status: number) { super(message) }
}
export function createFeedbackApi(fetchWithAuth: (url: string, init?: RequestInit) => Promise<Response>) {
  async function request<T>(path: string, init?: RequestInit): Promise<T> {
    const response = await fetchWithAuth(`/api/feedback${path}`, init)
    const data = await response.json()
    if (!response.ok) throw new FeedbackRequestError(data.detail?.code || 'REQUEST_FAILED', data.detail?.message || '요청을 처리하지 못했습니다.', response.status)
    return data as T
  }
  const json = (method: string, body: unknown): RequestInit => ({ method, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) })
  return {
    listFeedback: (query: FeedbackQuery, signal?: AbortSignal) => {
      const params = new URLSearchParams()
      Object.entries(query).forEach(([key, value]) => { if (value !== undefined && value !== '') params.set(key, String(value)) })
      return request<FeedbackList>(`?${params}`, { signal })
    },
    getFeedback: (id: string, offset = 0, signal?: AbortSignal) => request<FeedbackDetail>(`/${encodeURIComponent(id)}?limit=20&offset=${offset}`, { signal }),
    submitFeedback: (payload: FeedbackSubmit) => request<{ item: FeedbackItem }>('', json('POST', payload)),
    updateFeedback: (id: string, payload: FeedbackUpdate) => request<{ item: FeedbackItem }>(`/${encodeURIComponent(id)}`, json('PATCH', payload)),
    commentFeedback: (id: string, content: string, expected_version: number) => request<{ item: FeedbackItem }>(`/${encodeURIComponent(id)}/comments`, json('POST', { content, expected_version })),
  }
}
export type FeedbackApi = ReturnType<typeof createFeedbackApi>
