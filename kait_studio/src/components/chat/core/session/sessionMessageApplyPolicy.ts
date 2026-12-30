import { areChatPayloadsEqual } from '../../../../utils/chatComparablePayload'
import type { ChatMessage } from '../types'

export interface SessionMessageApplyPerformanceReport {
  mostCommonBottleneck?: string | null
}

export function shouldDeferSessionPreloadUntilAfterApply(
  report: SessionMessageApplyPerformanceReport | null | undefined
): boolean {
  return report?.mostCommonBottleneck === 'render_commit_wait'
}

export function shouldSkipSessionMessagesApply(params: {
  report: SessionMessageApplyPerformanceReport | null | undefined
  currentMessages: ChatMessage[]
  nextMessages: ChatMessage[]
}): boolean {
  if (params.report?.mostCommonBottleneck !== 'render_commit_wait') return false
  if (params.currentMessages.length === 0) return false
  return areChatPayloadsEqual(params.currentMessages, params.nextMessages)
}
