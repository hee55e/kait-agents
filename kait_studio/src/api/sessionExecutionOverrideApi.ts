import { isAxiosError } from 'axios'
import type { AxiosInstance } from 'axios'

import type {
  SessionExecutionOptionsResponse,
  SessionExecutionOverrideConflictDetail,
  SessionExecutionOverrideDocument,
  SessionExecutionOverrideDocumentResponse,
  SessionExecutionOverrideUpdateRequest,
} from './sessionExecutionOverride.contract'

function normalizeSessionId(sessionId: string): string {
  const normalized = sessionId.trim()
  if (!normalized) throw new Error('sessionId is required')
  return normalized
}

function rootForSession(sessionId: string): string {
  return `/conversation/sessions/${encodeURIComponent(normalizeSessionId(sessionId))}/execution-override`
}

export function createSessionExecutionOverrideApi(client: AxiosInstance) {
  return {
    async getSessionExecutionOverride(
      sessionId: string,
      options?: { signal?: AbortSignal },
    ): Promise<SessionExecutionOverrideDocument> {
      const response = await client.get<SessionExecutionOverrideDocumentResponse>(
        rootForSession(sessionId),
        { signal: options?.signal },
      )
      return response.data.document
    },

    async updateSessionExecutionOverride(
      sessionId: string,
      request: SessionExecutionOverrideUpdateRequest,
      options?: { aiInstanceId?: string | null },
    ): Promise<SessionExecutionOverrideDocument> {
      const params = options?.aiInstanceId
        ? { ai_instance_id: options.aiInstanceId }
        : undefined
      const response = await client.put<SessionExecutionOverrideDocumentResponse>(
        rootForSession(sessionId),
        request,
        { params },
      )
      return response.data.document
    },

    async getSessionExecutionOptions(
      aiInstanceId: string,
      options?: { signal?: AbortSignal },
    ): Promise<SessionExecutionOptionsResponse> {
      const normalized = aiInstanceId.trim()
      if (!normalized) throw new Error('aiInstanceId is required')
      const response = await client.get<SessionExecutionOptionsResponse>(
        '/conversation/execution-options',
        { params: { ai_instance_id: normalized }, signal: options?.signal },
      )
      return response.data
    },
  }
}

export type SessionExecutionOverrideApi = ReturnType<typeof createSessionExecutionOverrideApi>

export interface SessionExecutionOverrideConflict {
  code: string
  currentRevision: number | null
  current: SessionExecutionOverrideDocument | null
}

/**
 * A 409 carries the current document so the composer can show the real state
 * instead of asking the Owner to guess. Integrity failures carry no document.
 */
export function readSessionExecutionOverrideConflict(
  error: unknown,
): SessionExecutionOverrideConflict | null {
  if (!isAxiosError(error) || error.response?.status !== 409) return null
  const detail = error.response.data?.detail as SessionExecutionOverrideConflictDetail | string | undefined
  if (!detail || typeof detail === 'string') {
    return { code: 'revision_conflict', currentRevision: null, current: null }
  }
  return {
    code: typeof detail.code === 'string' ? detail.code : 'revision_conflict',
    currentRevision: typeof detail.current_revision === 'number' ? detail.current_revision : null,
    current: detail.current_document ?? null,
  }
}
