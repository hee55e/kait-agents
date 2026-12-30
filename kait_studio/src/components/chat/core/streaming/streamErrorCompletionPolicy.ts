import type { ChatBlock, ContentValue } from '../../utils/messageHelpers'
import {
  hasCompletionSafeAssistantOutput,
  isBenignTransportCloseError,
} from '../helpers/checkpointHydration'
import type { ChatMessage } from '../types'

export interface StreamErrorCompletionPolicyInput {
  error: unknown
  messages?: Array<Partial<ChatMessage> | null | undefined> | null
  streamedContent?: ContentValue | null | undefined
  blocks?: ChatBlock[] | null | undefined
  terminalEventReceived?: boolean
}

export function shouldTreatStreamErrorAsBenignCompletionByPolicy(
  params: StreamErrorCompletionPolicyInput | null | undefined,
): boolean {
  if (!params) return false
  if (!isBenignTransportCloseError(params.error)) return false
  return hasCompletionSafeAssistantOutput({
    messages: params.messages,
    streamedContent: params.streamedContent,
    blocks: params.blocks,
    terminalEventReceived: Boolean(params.terminalEventReceived),
  })
}
