import type { AxiosInstance } from 'axios'

import type {
  SessionToolAuthorizationDocumentResponse,
  SessionToolAuthorizationEffectiveRequest,
  SessionToolAuthorizationEffectiveResponse,
  SessionToolAuthorizationUpdateRequest,
} from './sessionToolAuthorization.contract'

function normalizeSessionId(sessionId: string): string {
  const normalized = sessionId.trim()
  if (!normalized) throw new Error('sessionId is required')
  return normalized
}

function rootForSession(sessionId: string): string {
  return `/conversation/sessions/${encodeURIComponent(normalizeSessionId(sessionId))}/tool-authorization`
}

export function createSessionToolAuthorizationApi(client: AxiosInstance) {
  return {
    async getSessionToolAuthorization(
      sessionId: string,
      options?: { signal?: AbortSignal },
    ): Promise<SessionToolAuthorizationDocumentResponse> {
      const response = await client.get<SessionToolAuthorizationDocumentResponse>(
        rootForSession(sessionId),
        { signal: options?.signal },
      )
      return response.data
    },

    async updateSessionToolAuthorization(
      sessionId: string,
      request: SessionToolAuthorizationUpdateRequest,
    ): Promise<SessionToolAuthorizationDocumentResponse> {
      const response = await client.put<SessionToolAuthorizationDocumentResponse>(
        rootForSession(sessionId),
        request,
      )
      return response.data
    },

    async getEffectiveSessionToolAuthorization(
      sessionId: string,
      request: SessionToolAuthorizationEffectiveRequest,
      options?: { signal?: AbortSignal },
    ): Promise<SessionToolAuthorizationEffectiveResponse> {
      const response = await client.post<SessionToolAuthorizationEffectiveResponse>(
        `${rootForSession(sessionId)}/effective`,
        request,
        { signal: options?.signal },
      )
      return response.data
    },
  }
}

export type SessionToolAuthorizationApi = ReturnType<typeof createSessionToolAuthorizationApi>
