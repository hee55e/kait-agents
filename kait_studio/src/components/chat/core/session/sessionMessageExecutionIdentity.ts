import type { ChatMessage } from '../types'
import {
  hasAssistantTranscriptEvidence,
  isCompletedProcessorStatusOnlyAssistantMessage,
} from '../helpers/checkpointHydration'
import { resolveTraceIdentityFromUnknown } from '../../contracts/traceIdentity'

export function extractMessageExecutionId(
  message: { metadata?: unknown } | null | undefined,
): string {
  if (!message?.metadata || typeof message.metadata !== 'object' || Array.isArray(message.metadata)) {
    return ''
  }
  const directExecutionId = (message.metadata as { execution_id?: unknown }).execution_id
  if (typeof directExecutionId === 'string' && directExecutionId.trim()) {
    return directExecutionId.trim()
  }
  const responseMetadata = (message.metadata as { response_metadata?: unknown }).response_metadata
  if (responseMetadata && typeof responseMetadata === 'object' && !Array.isArray(responseMetadata)) {
    const nestedExecutionId = (responseMetadata as { execution_id?: unknown }).execution_id
    if (typeof nestedExecutionId === 'string' && nestedExecutionId.trim()) {
      return nestedExecutionId.trim()
    }
  }
  const traceIdentity = resolveTraceIdentityFromUnknown(message.metadata)
  return typeof traceIdentity?.executionId === 'string' && traceIdentity.executionId.trim()
    ? traceIdentity.executionId.trim()
    : ''
}

export function findLatestCompletedAssistantIndexForExecution(
  messages: Array<Partial<ChatMessage> | null | undefined>,
  executionId: string,
): number {
  if (!executionId) return -1

  for (let index = messages.length - 1; index >= 0; index -= 1) {
    const candidate = messages[index]
    if (!candidate || candidate.role !== 'assistant') continue
    if (candidate.isStreaming) continue
    if (extractMessageExecutionId(candidate) !== executionId) continue
    if (isCompletedProcessorStatusOnlyAssistantMessage(candidate)) continue
    if (!hasAssistantTranscriptEvidence({ messages: [candidate] })) continue
    return index
  }

  return -1
}

export function hasCompletedAssistantForExecution(
  messages: Array<Partial<ChatMessage> | null | undefined>,
  executionId: string,
): boolean {
  return findLatestCompletedAssistantIndexForExecution(messages, executionId) >= 0
}
