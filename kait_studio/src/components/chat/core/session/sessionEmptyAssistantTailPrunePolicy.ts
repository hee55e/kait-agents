import type { ChatMessage } from '../types'
import { isEmptyAssistantMessageBubble } from '../helpers/checkpointHydration'

export function shouldPruneEmptyAssistantTail(
  tail: ChatMessage | null | undefined,
  streamedContent: unknown,
): boolean {
  const hasStreamedContent =
    typeof streamedContent === 'string' && streamedContent.trim().length > 0
  const hasPersistedIdentity =
    typeof tail?.message_id === 'string' && tail.message_id.trim().length > 0
  const isTransientPlaceholder = Boolean(tail?.isStreaming) || !hasPersistedIdentity
  if (hasStreamedContent && !hasPersistedIdentity) return false
  return isTransientPlaceholder && isEmptyAssistantMessageBubble(tail)
}
