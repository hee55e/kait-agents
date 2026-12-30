import type { ChatBlock } from '../../utils/messageHelpers'

export type HitlRequestBlockStatus =
  | 'pending'
  | 'approved'
  | 'rejected'
  | 'timeout'
  | 'cancelled'
  | 'not_accepted'

function readHitlRequestBlockResumeToken(block: ChatBlock): unknown {
  const record = block as unknown as Record<string, unknown>
  return record.resume_token || record.resumeToken
}

export function updateHitlRequestBlockStatusByResumeToken(
  blocks: readonly ChatBlock[] | null | undefined,
  resumeToken: string,
  status: HitlRequestBlockStatus,
  statusMessage?: string,
): ChatBlock[] {
  const nextBlocks = Array.isArray(blocks) ? [...blocks] : []
  for (let index = nextBlocks.length - 1; index >= 0; index -= 1) {
    const block = nextBlocks[index]
    if (
      (block as { type?: string }).type === 'hitl_request' &&
      readHitlRequestBlockResumeToken(block) === resumeToken
    ) {
      const nextBlock = {
        ...block,
        status,
      } as ChatBlock & { status_message?: string }
      if (statusMessage) {
        nextBlock.status_message = statusMessage
      } else if ('status_message' in nextBlock) {
        delete nextBlock.status_message
      }
      nextBlocks[index] = nextBlock
      break
    }
  }
  return nextBlocks
}
