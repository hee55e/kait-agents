import type { ChatBlock, ContentBlock } from '../../utils/messageHelpers'
import type { ChatMessage } from '../types'

type VoiceMessageLike = Pick<ChatMessage, 'content' | 'blocks'> | null | undefined

function toChatBlocks(value: unknown): ChatBlock[] {
  return Array.isArray(value) ? ([...value] as ChatBlock[]) : []
}

export function extractLatestMessageText(message: VoiceMessageLike): string {
  if (!message) return ''
  if (typeof message.content === 'string') {
    return message.content
  }

  const blocks = toChatBlocks(message.blocks)
  for (let i = blocks.length - 1; i >= 0; i -= 1) {
    const block = blocks[i]
    if (block?.type !== 'content') continue
    if (!('content' in block)) continue
    if (typeof block.content === 'string') {
      return block.content
    }
  }
  return ''
}

export function upsertContentBlock(
  blocks: unknown,
  content: string,
  timestamp: string
): ChatBlock[] {
  const nextBlocks = toChatBlocks(blocks)
  for (let i = nextBlocks.length - 1; i >= 0; i -= 1) {
    if (nextBlocks[i]?.type !== 'content') continue
    nextBlocks[i] = {
      ...(nextBlocks[i] as ContentBlock),
      content,
      timestamp,
    }
    return nextBlocks
  }

  nextBlocks.push({
    type: 'content',
    content,
    timestamp,
  })
  return nextBlocks
}

export function buildVoiceAssistantPatch(
  previous: Partial<ChatMessage>,
  content: string,
  isStreaming: boolean,
  timestamp: string
): Partial<ChatMessage> {
  return {
    content,
    blocks: upsertContentBlock(previous.blocks, content, timestamp),
    isStreaming,
  }
}
