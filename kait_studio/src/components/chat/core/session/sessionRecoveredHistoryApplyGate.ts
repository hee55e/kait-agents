import type { ChatBlock, ParallelContainerBlock } from '../../utils/messageHelpers'
import { normalizeContent } from '../../utils/messageHelpers'
import { isEmptyAssistantMessageBubble } from '../helpers/checkpointHydration'
import { collectConversationResults } from '../conversationResults'
import type { ChatMessage } from '../types'
import { extractMessageExecutionId } from './sessionMessageExecutionIdentity'

import { areComparableUserRecoveryMessagesSameTurn } from './historyRecoveryIdentity'
export interface RecoveredHistoryApplyGateOptions {
  allowStreamingLocalAssistant?: boolean
  allowActiveHistoryConvergence?: boolean
}

function normalizeComparableMessageText(value: string): string {
  return value.replace(/\s+/g, ' ').trim()
}

function collectContentTextFragmentsFromBlocks(
  blocks: ChatBlock[] | null | undefined,
): string[] {
  if (!Array.isArray(blocks) || blocks.length === 0) return []
  const fragments: string[] = []
  blocks.forEach((block) => {
    if (!block) return
    if (block.type === 'content') {
      const content = (block as { content?: unknown }).content
      if (typeof content === 'string' && content.length > 0) fragments.push(content)
      return
    }
    if (block.type === 'parallel_container') {
      const slots = (block as ParallelContainerBlock).slots || []
      slots.forEach((slot) => {
        fragments.push(...collectContentTextFragmentsFromBlocks(slot.blocks as ChatBlock[]))
      })
    }
  })
  return fragments
}

function collectNormalizedContentTextFragments(
  blocks: ChatBlock[] | null | undefined,
): string[] {
  return collectContentTextFragmentsFromBlocks(blocks)
    .map(normalizeComparableMessageText)
    .filter((value) => value.length > 0)
}

function hasDuplicateCumulativeAssistantText(
  value: string,
  blocks?: ChatBlock[] | null,
  baselineText?: string,
): boolean {
  const comparable = normalizeComparableMessageText(value)
  if (!comparable) return false

  const baselineComparable = normalizeComparableMessageText(baselineText || '')
  if (baselineComparable) {
    if (comparable === `${baselineComparable} ${baselineComparable}`) return true
    if (comparable.startsWith(`${baselineComparable} ${baselineComparable}`)) return true
  }

  const blockAggregate = normalizeComparableMessageText(
    collectContentTextFragmentsFromBlocks(blocks).join(''),
  )
  if (blockAggregate && comparable !== blockAggregate && comparable.includes(blockAggregate)) {
    return true
  }

  const fragments = collectNormalizedContentTextFragments(blocks)
  if (fragments.length < 2) return false

  const seen = new Set<string>()
  return fragments.some((fragment) => {
    if (!fragment) return false
    if (seen.has(fragment)) return true
    seen.add(fragment)
    return false
  })
}

function collectMessageContentText(
  message: Partial<ChatMessage> | null | undefined,
): string {
  if (!message) return ''
  const blocks = Array.isArray(message.blocks) ? message.blocks : []
  const blockText = collectContentTextFragmentsFromBlocks(blocks).join('')
  // Assistant blocks are the live render owner and can be ahead of the legacy
  // message.content field while recursive commentary continues after tools.
  if (message.role === 'assistant' && blockText.trim().length > 0) return blockText

  const normalizedMessageContent = normalizeContent(
    (message.content as ChatMessage['content']) ?? '',
  )
  if (normalizedMessageContent.trim().length > 0) return normalizedMessageContent
  return blockText
}

function findLastMessageByRole(
  messages: Array<Partial<ChatMessage> | null | undefined>,
  role: ChatMessage['role'],
): Partial<ChatMessage> | null {
  for (let i = messages.length - 1; i >= 0; i -= 1) {
    const candidate = messages[i]
    if (candidate?.role === role) return candidate
  }
  return null
}

function hasPersistedMessageId(
  message: Partial<ChatMessage> | null | undefined,
): boolean {
  return typeof message?.message_id === 'string' && message.message_id.trim().length > 0
}

export function countRenderableAssistantBlocks(
  message: Partial<ChatMessage> | null | undefined,
): number {
  const blocks = Array.isArray(message?.blocks) ? message.blocks : []
  return blocks.filter((block) => {
    if (!block || typeof block !== 'object') return false
    if (block.type === 'content') {
      const content = (block as { content?: unknown }).content
      return typeof content === 'string' && content.trim().length > 0
    }
    return true
  }).length
}

export function isSummaryContextMessage(
  message: Partial<ChatMessage> | null | undefined,
): boolean {
  if (!message?.metadata || typeof message.metadata !== 'object' || Array.isArray(message.metadata)) {
    return false
  }
  const payloadKind = (message.metadata as { payload_kind?: unknown; payloadKind?: unknown }).payload_kind
    ?? (message.metadata as { payload_kind?: unknown; payloadKind?: unknown }).payloadKind
  return typeof payloadKind === 'string' && payloadKind.trim().toLowerCase() === 'summary_context'
}

export function hasRenderableRecoveredMessagePayload(
  message: Partial<ChatMessage> | null | undefined,
): boolean {
  if (!message) return false
  if (isSummaryContextMessage(message)) return true
  if (message.role !== 'assistant') return false
  if (message.result || message.results?.length) return true
  const comparableText = normalizeComparableMessageText(collectMessageContentText(message))
  if (comparableText.length > 0) return true
  return countRenderableAssistantBlocks(message) > 0
}

export function countSummaryContextMessages(
  messages: Array<Partial<ChatMessage> | null | undefined>,
): number {
  return messages.reduce((count, message) => (
    isSummaryContextMessage(message) ? count + 1 : count
  ), 0)
}

export function countStableSessionMessages(
  messages: Array<Partial<ChatMessage> | null | undefined>,
): number {
  return messages.reduce((count, message) => {
    if (!message) return count
    if (message.role === 'assistant' && isEmptyAssistantMessageBubble(message as ChatMessage)) {
      return count
    }
    return count + 1
  }, 0)
}

export function shouldApplyRecoveredHistory(
  localMessages: ChatMessage[],
  recoveredMessages: ChatMessage[],
  options?: RecoveredHistoryApplyGateOptions,
): boolean {
  if (!Array.isArray(recoveredMessages) || recoveredMessages.length === 0) return false

  const localSummaryCount = countSummaryContextMessages(localMessages)
  const recoveredSummaryCount = countSummaryContextMessages(recoveredMessages)
  if (localSummaryCount > recoveredSummaryCount) {
    return false
  }

  const localStableMessageCount = countStableSessionMessages(localMessages)
  const recoveredStableMessageCount = countStableSessionMessages(recoveredMessages)
  if (localSummaryCount > 0 && recoveredStableMessageCount < localStableMessageCount) {
    return false
  }

  const localLastUser = findLastMessageByRole(localMessages, 'user')
  const recoveredLastUser = findLastMessageByRole(recoveredMessages, 'user')
  if (localLastUser && !areComparableUserRecoveryMessagesSameTurn(localLastUser, recoveredLastUser)) {
    return false
  }

  const localLastAssistant = findLastMessageByRole(localMessages, 'assistant')
  const recoveredLastAssistant = findLastMessageByRole(recoveredMessages, 'assistant')
  const localAssistantText = normalizeComparableMessageText(
    collectMessageContentText(localLastAssistant),
  )
  const recoveredAssistantText = normalizeComparableMessageText(
    collectMessageContentText(recoveredLastAssistant),
  )
  const localExecutionId = extractMessageExecutionId(localLastAssistant)
  const recoveredExecutionId = extractMessageExecutionId(recoveredLastAssistant)
  const sameExecutionIdentity =
    localExecutionId.length > 0 &&
    recoveredExecutionId.length > 0 &&
    localExecutionId === recoveredExecutionId
  const localAssistantBlockCount = countRenderableAssistantBlocks(localLastAssistant)
  const recoveredAssistantBlockCount = countRenderableAssistantBlocks(recoveredLastAssistant)
  const recoveredHasRenderablePayload = recoveredMessages.some((message) =>
    hasRenderableRecoveredMessagePayload(message),
  )
  if (!recoveredHasRenderablePayload) return false

  const localLastUserIndex = localLastUser ? localMessages.indexOf(localLastUser as ChatMessage) : -1
  const localLastAssistantIndex = localLastAssistant ? localMessages.indexOf(localLastAssistant as ChatMessage) : -1
  const recoveredLastUserIndex = recoveredLastUser ? recoveredMessages.indexOf(recoveredLastUser as ChatMessage) : -1
  const recoveredLastAssistantIndex = recoveredLastAssistant ? recoveredMessages.indexOf(recoveredLastAssistant as ChatMessage) : -1

  if (
    localLastUserIndex >= 0 &&
    localLastAssistantIndex < localLastUserIndex &&
    recoveredLastUserIndex >= 0 &&
    recoveredLastAssistantIndex > recoveredLastUserIndex
  ) {
    return true
  }

  if (localLastAssistant?.isStreaming && !options?.allowStreamingLocalAssistant) return false
  if (!localAssistantText) {
    // A text-less live turn is NOT necessarily empty: tool-only streaming
    // phases carry their step array as renderable blocks. Wholesale-applying
    // a likewise text-less recovered row here (e.g. on an AI/session switch
    // mid-stream, where journal recovery returns a boundary-subset synthetic
    // row) would replace the live step blocks and drop the streaming owner.
    // A recovered row WITH answer text is a completed-turn convergence and
    // stays accepted; otherwise accept only when the recovered same-execution
    // row is at least as complete, and let callers fall through to the
    // live-turn merge in the remaining cases.
    const localStreamingStepsNeedProtection =
      Boolean(localLastAssistant?.isStreaming) &&
      localAssistantBlockCount > 0 &&
      !recoveredAssistantText &&
      !(sameExecutionIdentity && recoveredAssistantBlockCount >= localAssistantBlockCount)
    return !localStreamingStepsNeedProtection
  }
  const recoveredTextCoversLocalText =
    recoveredAssistantText === localAssistantText ||
    (
      recoveredAssistantText.length > localAssistantText.length &&
      recoveredAssistantText.startsWith(localAssistantText)
    )
  // Block count proves only structural/tool progress. It cannot authorize a
  // recovered journal row to erase already-visible assistant prose merely
  // because that row contains more tool blocks. Text completeness is an
  // independent lane and must be non-regressive whenever local prose exists.
  const recoveredTextDoesNotRegressLocal =
    localAssistantText.length === 0 || recoveredTextCoversLocalText
  const sameExecutionRecoveredBlocksAreNotRegressive =
    sameExecutionIdentity && recoveredAssistantBlockCount >= localAssistantBlockCount
  if (
    sameExecutionIdentity &&
    recoveredAssistantText &&
    recoveredAssistantText.length > localAssistantText.length &&
    recoveredAssistantText.startsWith(localAssistantText) &&
    hasDuplicateCumulativeAssistantText(
      recoveredAssistantText,
      recoveredLastAssistant?.blocks as ChatBlock[] | null | undefined,
      localAssistantText,
    )
  ) {
    return false
  }
  if (options?.allowActiveHistoryConvergence && !recoveredLastAssistant?.isStreaming) {
    // Active history convergence is allowed only when the durable row proves it is
    // at least as complete as the local live transcript. A missing/different
    // execution identity is not proof of authority during the save window: early
    // terminal refresh can temporarily return tool-only or partial snapshot rows,
    // and applying those rows collapses the live transcript before persistence
    // catches up.
    if (sameExecutionRecoveredBlocksAreNotRegressive && recoveredTextCoversLocalText) {
      return true
    }
    if (
      sameExecutionIdentity &&
      hasPersistedMessageId(recoveredLastAssistant) &&
      !hasPersistedMessageId(localLastAssistant) &&
      recoveredTextCoversLocalText
    ) {
      return true
    }
  }
  if (
    sameExecutionIdentity &&
    !recoveredLastAssistant?.isStreaming &&
    hasPersistedMessageId(recoveredLastAssistant) &&
    hasPersistedMessageId(localLastAssistant) &&
    String(recoveredLastAssistant?.message_id).trim() !== String(localLastAssistant?.message_id).trim() &&
    (
      recoveredTextCoversLocalText ||
      (
        sameExecutionRecoveredBlocksAreNotRegressive &&
        recoveredTextDoesNotRegressLocal
      )
    )
  ) {
    // Terminal local projections may carry a client-side message id distinct
    // from the durable assistant row. Once the canonical row is available for
    // the same execution, history is the sole owner of the completed turn.
    return true
  }
  if (
    hasPersistedMessageId(recoveredLastAssistant) &&
    !hasPersistedMessageId(localLastAssistant) &&
    (
      recoveredTextCoversLocalText ||
      (
        sameExecutionRecoveredBlocksAreNotRegressive &&
        recoveredTextDoesNotRegressLocal
      )
    )
  ) {
    return true
  }
  if (
    sameExecutionIdentity &&
    !recoveredLastAssistant?.isStreaming &&
    recoveredAssistantBlockCount > localAssistantBlockCount &&
    recoveredTextDoesNotRegressLocal
  ) {
    return true
  }
  if (recoveredAssistantText === localAssistantText) {
    const localResultIds = new Set(collectConversationResults(...localMessages).map(card => card.descriptor.id))
    const recoveredAddsResults = recoveredMessages.some(message =>
      collectConversationResults(message).some(card => !localResultIds.has(card.descriptor.id)),
    )
    return (
      !recoveredLastAssistant?.isStreaming &&
      (
        recoveredAddsResults ||
        Boolean(localLastAssistant?.isStreaming) ||
        recoveredAssistantBlockCount !== localAssistantBlockCount ||
        (
          hasPersistedMessageId(recoveredLastAssistant) &&
          !hasPersistedMessageId(localLastAssistant)
        )
      )
    )
  }
  return recoveredTextCoversLocalText
}
