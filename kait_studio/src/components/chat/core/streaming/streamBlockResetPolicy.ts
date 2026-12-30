import type { ChatBlock } from '../../utils/messageHelpers'

interface StreamBlockResetMessageLike {
  role?: unknown
  isStreaming?: unknown
  blocks?: unknown
}

export interface ResolveInitialStreamBlocksForResetParams {
  blocks?: ChatBlock[] | null
  preserveExistingStreamingBlocks?: boolean
  storeMessages?: ReadonlyArray<StreamBlockResetMessageLike | null | undefined> | null
}

export function resolveInitialStreamBlocksForReset(
  params: ResolveInitialStreamBlocksForResetParams,
): ChatBlock[] {
  const explicitBlocks = Array.isArray(params.blocks) && params.blocks.length > 0
    ? params.blocks
    : []
  if (explicitBlocks.length > 0) return explicitBlocks
  if (params.preserveExistingStreamingBlocks === false) return []

  const storeMessages = Array.isArray(params.storeMessages) ? params.storeMessages : []
  for (let index = storeMessages.length - 1; index >= 0; index -= 1) {
    const message = storeMessages[index]
    if (message?.role === 'assistant' && Boolean(message.isStreaming)) {
      const existingBlocks = message.blocks
      return Array.isArray(existingBlocks) && existingBlocks.length > 0
        ? (existingBlocks as ChatBlock[])
        : []
    }
  }
  return []
}
