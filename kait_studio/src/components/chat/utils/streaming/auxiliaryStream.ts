import { getAuthToken } from './config'
import type { Attachment, SSEEventCallback } from './contracts'
import { createSSEPayloadHandler } from './eventPipeline'
import { applyStreamEventScope } from './eventScope'
import { authFetchJson, readErrorDetail } from './http'
import { shouldStopStreaming } from './eventRouting'
import { consumeSSEReader, getResponseReader } from './sseReader'

export async function streamChatEphemeral(
  aiInstanceId: string,
  message: string,
  sessionId: string,
  attachments: Attachment[] | undefined,
  onEvent: SSEEventCallback,
  signal?: AbortSignal
): Promise<void> {
  const token = getAuthToken()
  const response = await authFetchJson('/api/v1/ephemeral/run', {
    method: 'POST',
    token,
    jsonBody: {
      ai_instance_id: aiInstanceId,
      session_id: sessionId,
      message,
      attachments: attachments?.length ? attachments : undefined,
      metadata: { source: 'gallery' },
    },
    signal,
  })

  if (!response.ok) {
    const detail = await readErrorDetail(response)
    throw new Error(`Ephemeral query failed: ${response.status}${detail ? ` ${detail}` : ''}`)
  }

  await consumeSSEReader(
    getResponseReader(response),
    {
      onEventData: createSSEPayloadHandler({
        onEvent,
        mapEvent: (data) => applyStreamEventScope(data, { aiInstanceId }),
        stopWhen: (_data, eventType) =>
          shouldStopStreaming(eventType) || eventType === 'ephemeral_complete',
      }),
    }
  )
}

export async function streamResume(
  checkpointId: string,
  approved: boolean,
  userResponse: string | undefined,
  executionId: string,
  onEvent: SSEEventCallback,
  signal?: AbortSignal
): Promise<void> {
  const token = getAuthToken()
  const response = await authFetchJson('/api/v1/conversation/resume', {
    method: 'POST',
    token,
    jsonBody: {
      checkpoint_id: checkpointId,
      execution_id: executionId,
      approved,
      user_response: typeof userResponse === 'string' ? { modified_input: userResponse } : undefined,
    },
    signal,
  })

  if (!response.ok) {
    const detail = await readErrorDetail(response)
    throw new Error(detail || `HTTP ${response.status}: ${response.statusText}`)
  }

  await consumeSSEReader(
    getResponseReader(response),
    { onEventData: createSSEPayloadHandler({ onEvent }) }
  )
}
