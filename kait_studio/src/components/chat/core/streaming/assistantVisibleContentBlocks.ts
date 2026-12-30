import type { ChatBlock } from '../../utils/messageHelpers'
import { normalizeContent } from '../../utils/messageHelpers'
import type { ChatMessage } from '../types'

function normalizeComparableMessageText(value: string): string {
  return value.replace(/\s+/g, ' ').trim()
}

export function assistantMessageBlocksWithVisibleContent(message: ChatMessage): ChatBlock[] {
  const blocks = Array.isArray(message.blocks) ? ([...(message.blocks as ChatBlock[])]) : []
  const visibleContent = normalizeContent((message.content as ChatMessage['content']) ?? '')
  if (!visibleContent.trim()) return blocks

  const existingContentText = blocks
    .filter((block) => block?.type === 'content')
    .map((block) => {
      const content = (block as { content?: unknown }).content
      return typeof content === 'string' ? content : ''
    })
    .join('')
  const comparableExisting = normalizeComparableMessageText(existingContentText)
  const comparableVisible = normalizeComparableMessageText(visibleContent)
  if (
    comparableExisting &&
    (comparableExisting === comparableVisible ||
      comparableExisting.includes(comparableVisible) ||
      comparableVisible.includes(comparableExisting))
  ) {
    return blocks
  }

  return [
    ...blocks,
    {
      type: 'content',
      content: visibleContent,
      timestamp: new Date().toISOString(),
    } as ChatBlock,
  ]
}
