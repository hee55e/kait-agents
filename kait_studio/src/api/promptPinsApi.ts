import { isAxiosError } from 'axios'
import type { AxiosInstance } from 'axios'

import type {
  SessionPromptPinsConflictDetail,
  SessionPromptPinsDocument,
  SessionPromptPinsUpdateRequest,
} from './promptPins.contract'

function normalizeSessionId(sessionId: string): string {
  const normalized = sessionId.trim()
  if (!normalized) throw new Error('sessionId is required')
  return normalized
}

function rootForSession(sessionId: string): string {
  return `/conversation/sessions/${encodeURIComponent(normalizeSessionId(sessionId))}/prompt-pins`
}

export function createPromptPinsApi(client: AxiosInstance) {
  return {
    async getSessionPromptPins(
      sessionId: string,
      options?: { signal?: AbortSignal },
    ): Promise<SessionPromptPinsDocument> {
      const response = await client.get<SessionPromptPinsDocument>(
        rootForSession(sessionId),
        { signal: options?.signal },
      )
      return response.data
    },

    async updateSessionPromptPins(
      sessionId: string,
      request: SessionPromptPinsUpdateRequest,
    ): Promise<SessionPromptPinsDocument> {
      const response = await client.put<SessionPromptPinsDocument>(
        rootForSession(sessionId),
        request,
      )
      return response.data
    },
  }
}

export type PromptPinsApi = ReturnType<typeof createPromptPinsApi>

export interface PromptPinsConflict {
  code: string
  current: SessionPromptPinsDocument | null
}

/**
 * A 409 carries the current document so the panel can show the real state
 * instead of asking the Owner to guess. Integrity failures carry no document.
 */
export function readPromptPinsConflict(error: unknown): PromptPinsConflict | null {
  if (!isAxiosError(error) || error.response?.status !== 409) return null
  const detail = error.response.data?.detail as SessionPromptPinsConflictDetail | string | undefined
  if (!detail || typeof detail === 'string') {
    return { code: 'revision_conflict', current: null }
  }
  return {
    code: typeof detail.code === 'string' ? detail.code : 'revision_conflict',
    current: detail.current_document ?? null,
  }
}
