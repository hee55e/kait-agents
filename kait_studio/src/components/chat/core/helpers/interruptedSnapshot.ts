import {
  blocksToCognitiveSegments,
  normalizeContent,
  type ChatBlock,
  type CognitiveSegment,
  type ContentValue,
} from '../../utils/messageHelpers'
import type { ChatMessage } from '../types'

interface InterruptedSnapshotOptions {
  allowContentFallback?: boolean
}

export interface InterruptedSnapshot {
  interruptedContent: string
  cognitiveSegments: CognitiveSegment[]
}

function toChatBlocks(value: unknown): ChatBlock[] {
  return Array.isArray(value) ? ([...value] as ChatBlock[]) : []
}

export function extractInterruptedSnapshot(
  message: Partial<ChatMessage> | null | undefined,
  options: InterruptedSnapshotOptions = {}
): InterruptedSnapshot {
  const allowContentFallback = options.allowContentFallback !== false
  const blocks = toChatBlocks(message?.blocks)

  let interruptedContent = ''
  let cognitiveSegments: CognitiveSegment[] = []

  if (blocks.length > 0) {
    interruptedContent = blocks
      .filter((block) => block.type === 'content')
      .map((block) => String((block as { content?: unknown }).content || ''))
      .join('')
    cognitiveSegments = blocksToCognitiveSegments(blocks)
  }

  if (allowContentFallback && !interruptedContent && message?.content) {
    interruptedContent = normalizeContent(message.content as ContentValue)
  }

  return {
    interruptedContent,
    cognitiveSegments,
  }
}

export function hasInterruptedSnapshot(snapshot: InterruptedSnapshot): boolean {
  return Boolean(snapshot.interruptedContent.trim()) || snapshot.cognitiveSegments.length > 0
}

export function findLatestMessageByRole<T extends { role?: unknown }>(
  messages: readonly T[],
  role: string,
  fromIndex: number = messages.length - 1
): T | null {
  for (let i = Math.min(fromIndex, messages.length - 1); i >= 0; i -= 1) {
    if (messages[i]?.role === role) {
      return messages[i]
    }
  }
  return null
}
