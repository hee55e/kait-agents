import {
  normalizeContent,
  type ChatBlock,
  type ParallelContainerBlock,
  type ToolCallBlock,
} from '../../utils/messageHelpers'
import type { ChatMessage } from '../types'
import { extractMessageExecutionId } from './sessionMessageExecutionIdentity'
import { hasRenderableRecoveredMessagePayload } from './sessionRecoveredHistoryApplyGate'
import { isLegacyProvisionalAssistantCheckpoint } from './sessionLegacyRoutineCheckpointDecode'
import { preserveOfficialLoginCards } from '../../contracts/browserAuth'
import { extractMessageActor } from '../../utils/actorIdentity'
import { finalizeTerminalBlocks } from '../../utils/toolRuntime'
import { getSteeringAttemptId } from '../streaming/inputInjectionPayload'
import { readClosedSteeringTurns } from '../streaming/currentTurnProjection'

import {
  areComparableUserRecoveryMessagesSameTurn,
  buildComparableUserRecoverySignature,
} from './historyRecoveryIdentity'
function normalizeComparableMessageText(value: string): string {
  return value.replace(/\s+/g, ' ').trim()
}

function collectComparableAssistantBlockText(
  blocks: ChatMessage['blocks'] | null | undefined,
): string {
  if (!Array.isArray(blocks) || blocks.length === 0) return ''
  return blocks
    .filter((block) => block?.type === 'content')
    .map((block) => {
      const content = (block as { content?: unknown }).content
      return typeof content === 'string' ? content : ''
    })
    .join('')
}

function collectComparableMessageText(
  message: Partial<ChatMessage> | null | undefined,
): string {
  if (!message) return ''
  const directText = normalizeComparableMessageText(
    normalizeContent((message.content as ChatMessage['content']) ?? ''),
  )
  if (message.role !== 'assistant') return directText
  const blockText = normalizeComparableMessageText(
    collectComparableAssistantBlockText(message.blocks),
  )
  // Assistant blocks are the live render owner. `content` may remain empty or
  // lag behind the block buffer, so comparing it first can collapse a richer
  // live projection into a truncated persisted prefix.
  return blockText || directText
}

function stripMarkdownImageSyntax(value: string): string {
  return value
    .replace(/!\[[^\]]*\]\((?:[^()]+|\([^()]*\))*\)/g, ' ')
    .replace(/<img\b[^>]*>/gi, ' ')
}

function cleanAlphanumeric(val: string): string {
  return val.replace(/[^a-zA-Z0-9ㄱ-ㅎㅏ-ㅣ가-힣]/g, '')
}

function collectComparableTextVariants(
  message: Partial<ChatMessage> | null | undefined,
): string[] {
  const raw = collectComparableMessageText(message)
  const withoutImages = normalizeComparableMessageText(stripMarkdownImageSyntax(raw))
  return Array.from(new Set([raw, withoutImages].filter((value) => value.length > 0)))
}

function areComparableTextsSameTurn(left: string, right: string): boolean {
  if (!left || !right) return false
  if (left === right) return true

  const leftClean = cleanAlphanumeric(left)
  const rightClean = cleanAlphanumeric(right)
  if (leftClean.length > 0 && leftClean === rightClean) {
    return true
  }

  const shorter = left.length <= right.length ? left : right
  const longer = left.length > right.length ? left : right
  // During live/local vs durable recovery, one side may include rendered media
  // markdown or parse metadata while the other carries only the typed text. Treat
  // a substantial contained text as the same user/assistant turn so merge does
  // not duplicate the bubble while preserving genuinely new pending input.
  return shorter.length >= 24 && longer.includes(shorter)
}


function doesComparableTextCover(ownerText: string, residueText: string): boolean {
  if (!ownerText || !residueText) return false
  if (ownerText === residueText) return true

  const ownerClean = cleanAlphanumeric(ownerText)
  const residueClean = cleanAlphanumeric(residueText)
  if (ownerClean.length > 0 && ownerClean === residueClean) return true

  // This is intentionally directional: a recovered canonical row may replace a
  // local live residue only when it contains the whole visible local text. The
  // inverse path lets a richer local row replace a truncated text-only snapshot.
  // Short generic fragments are not enough evidence of one assistant owner.
  return residueText.length >= 8 && ownerText.includes(residueText)
}

function doesMessageVisibleTextCover(
  owner: Partial<ChatMessage> | null | undefined,
  residue: Partial<ChatMessage> | null | undefined,
): boolean {
  if (!owner || !residue || owner.role !== residue.role) return false
  const ownerVariants = collectComparableTextVariants(owner)
  const residueVariants = collectComparableTextVariants(residue)
  return ownerVariants.some((ownerText) =>
    residueVariants.some((residueText) => doesComparableTextCover(ownerText, residueText)),
  )
}

function comparableTextIdentity(value: string): string {
  return cleanAlphanumeric(normalizeComparableMessageText(stripMarkdownImageSyntax(value)))
}

function sharesSubstantialVisibleText(
  left: Partial<ChatMessage> | null | undefined,
  right: Partial<ChatMessage> | null | undefined,
): boolean {
  if (!left || !right || left.role !== right.role) return false
  const leftVariants = collectComparableTextVariants(left)
  const rightVariants = collectComparableTextVariants(right)
  return leftVariants.some((leftText) => {
    const leftIdentity = comparableTextIdentity(leftText)
    if (leftIdentity.length < 24) return false
    return rightVariants.some((rightText) => {
      const rightIdentity = comparableTextIdentity(rightText)
      if (rightIdentity.length < 24) return false
      const shorter = leftIdentity.length <= rightIdentity.length ? leftIdentity : rightIdentity
      const longer = leftIdentity.length > rightIdentity.length ? leftIdentity : rightIdentity
      if (shorter.length < 24) return false
      let matched = 0
      let rightIndex = 0
      for (const character of shorter) {
        const found = longer.indexOf(character, rightIndex)
        if (found < 0) continue
        matched += 1
        rightIndex = found + 1
      }
      return matched / shorter.length >= 0.9
    })
  })
}

function isTextOnlyRecoveredAssistant(
  message: Partial<ChatMessage> | null | undefined,
): boolean {
  if (!message || message.role !== 'assistant') return false
  const blocks = Array.isArray(message.blocks) ? message.blocks : []
  return blocks.every((block) => block?.type === 'content')
}


function hasNonTextAssistantBlocks(
  message: Partial<ChatMessage> | null | undefined,
): boolean {
  if (!message || message.role !== 'assistant' || !Array.isArray(message.blocks)) return false
  return message.blocks.some((block) => block?.type !== 'content')
}

function isLocalLiveAssistantStructurallyRicher(
  recoveredMessage: Partial<ChatMessage> | null | undefined,
  localLiveMessage: Partial<ChatMessage> | null | undefined,
): boolean {
  return isTextOnlyRecoveredAssistant(recoveredMessage) && hasNonTextAssistantBlocks(localLiveMessage)
}


function mergeCanonicalAssistantIdentityWithRicherLiveBlocks(
  recoveredMessages: ChatMessage[],
  localLiveMessage: ChatMessage,
): ChatMessage | null {
  if (!hasNonTextAssistantBlocks(localLiveMessage)) return null
  const canonicalMessage = recoveredMessages.find((candidate) => (
    hasPersistedMessageId(candidate) &&
    !isSyntheticInterruptedRow(candidate) &&
    isTextOnlyRecoveredAssistant(candidate) &&
    (
      (
        doesMessageVisibleTextCover(candidate, localLiveMessage) &&
        doesMessageVisibleTextCover(localLiveMessage, candidate)
      ) ||
      sharesSubstantialVisibleText(candidate, localLiveMessage)
    )
  ))
  if (!canonicalMessage) return null

  return {
    ...canonicalMessage,
    blocks: finalizeTerminalBlocks(localLiveMessage.blocks ?? []),
    isStreaming: false,
  }
}

function collectUserOccurrenceIdentities(messages: ChatMessage[]): Set<string> {
  const identities = new Set<string>()
  for (const message of messages) {
    if (!message || message.role !== 'user') continue
    const messageId = typeof message.message_id === 'string' ? message.message_id.trim() : ''
    if (messageId) identities.add(`message:${messageId}`)
    const attemptId = getSteeringAttemptId(message.metadata)
    if (attemptId) identities.add(`attempt:${attemptId}`)
  }
  return identities
}

/**
 * True when durable history already contains this owner input occurrence.
 *
 * Comparing only against the LAST recovered user was enough while the local row
 * was always the newest input. A steering input closes a turn and a later owner
 * input may already be durable, so `priorLocalMessage` could be an older row that
 * history already holds while still differing from the last user. Re-appending it
 * there produced the duplicate owner bubble.
 */
function hasRecoveredUserOccurrence(
  identities: Set<string>,
  localUser: ChatMessage,
): boolean {
  const messageId = typeof localUser.message_id === 'string' ? localUser.message_id.trim() : ''
  if (messageId && identities.has(`message:${messageId}`)) return true
  const attemptId = getSteeringAttemptId(localUser.metadata)
  if (attemptId && identities.has(`attempt:${attemptId}`)) return true
  return false
}

function areMessagesSameVisibleTurn(
  left: Partial<ChatMessage> | null | undefined,
  right: Partial<ChatMessage> | null | undefined,
): boolean {
  if (!left || !right) return false
  if (left.role !== right.role) return false
  if (hasPersistedMessageId(left) && hasPersistedMessageId(right)) {
    return String(left.message_id).trim() === String(right.message_id).trim()
  }
  if (left.role === 'user') {
    const leftAttempt = getSteeringAttemptId(left.metadata)
    const rightAttempt = getSteeringAttemptId(right.metadata)
    if (leftAttempt && rightAttempt) return leftAttempt === rightAttempt
    return areComparableUserRecoveryMessagesSameTurn(left, right)
  }
  const leftVariants = collectComparableTextVariants(left)
  const rightVariants = collectComparableTextVariants(right)
  return leftVariants.some((leftText) =>
    rightVariants.some((rightText) => areComparableTextsSameTurn(leftText, rightText)),
  )
}

function hasRecoveredOwnerOfLocalLiveMessage(
  recoveredMessages: ChatMessage[],
  localLiveMessage: ChatMessage,
): boolean {
  return recoveredMessages.some((candidate) => {
    if (!candidate || candidate.role !== localLiveMessage.role) return false
    if (isSyntheticInterruptedRow(candidate)) return false
    if (hasPersistedMessageId(candidate) && hasPersistedMessageId(localLiveMessage)) {
      return hasSamePersistedAssistantOccurrence(candidate, localLiveMessage)
    }
    if (isLocalLiveAssistantStructurallyRicher(candidate, localLiveMessage)) {
      // Equal visible text may still need the richer live tool lane merged into
      // the canonical identity. A strictly more complete canonical answer,
      // however, already owns the live prefix and must suppress that lower
      // streaming snapshot instead of rendering both messages. A small
      // paragraph-break mismatch is still the same turn.
      if (sharesSubstantialVisibleText(candidate, localLiveMessage)) return true
      return doesMessageVisibleTextCover(candidate, localLiveMessage)
        && !doesMessageVisibleTextCover(localLiveMessage, candidate)
    }
    return doesMessageVisibleTextCover(candidate, localLiveMessage)
      || sharesSubstantialVisibleText(candidate, localLiveMessage)
  })
}

function isSyntheticInterruptedRow(
  message: Partial<ChatMessage> | null | undefined,
): boolean {
  const metadata = message?.metadata
  if (!metadata || typeof metadata !== 'object' || Array.isArray(metadata)) return false
  return (metadata as { synthetic_interrupted?: unknown }).synthetic_interrupted === true
}

function hasPersistedMessageId(
  message: Partial<ChatMessage> | null | undefined,
): boolean {
  return typeof message?.message_id === 'string' && message.message_id.trim().length > 0
}

function hasSamePersistedAssistantOccurrence(
  left: ChatMessage,
  right: ChatMessage,
): boolean {
  if (
    !hasPersistedMessageId(left)
    || !hasPersistedMessageId(right)
    || String(left.message_id).trim() !== String(right.message_id).trim()
  ) {
    return false
  }
  const leftExecutionId = extractMessageExecutionId(left)
  const rightExecutionId = extractMessageExecutionId(right)
  // Restart handoffs may reuse a persisted row id for a successor placeholder.
  // Duplicate suppression therefore needs the same explicit execution owner on
  // both surfaces; a missing identity cannot authorize either row to erase the
  // other or fall back to heuristic text ownership.
  return Boolean(
    leftExecutionId
    && rightExecutionId
    && leftExecutionId === rightExecutionId
  )
}

function readMessageMetadataText(
  message: Partial<ChatMessage> | null | undefined,
  key: string,
): string {
  const metadata = message?.metadata
  if (!metadata || typeof metadata !== 'object' || Array.isArray(metadata)) return ''
  const value = (metadata as Record<string, unknown>)[key]
  return typeof value === 'string' ? value.trim() : ''
}

function hasExactAssistantCheckpointIdentity(
  recoveredMessage: ChatMessage,
  localMessage: ChatMessage,
): boolean {
  const recoveredExecutionId = extractMessageExecutionId(recoveredMessage)
  const localExecutionId = extractMessageExecutionId(localMessage)
  if (
    hasPersistedMessageId(recoveredMessage)
    && hasPersistedMessageId(localMessage)
    && String(recoveredMessage.message_id).trim() === String(localMessage.message_id).trim()
  ) {
    return Boolean(
      recoveredExecutionId
      && localExecutionId
      && recoveredExecutionId === localExecutionId
    )
  }

  const recoveredBoundaryId = readMessageMetadataText(
    recoveredMessage,
    'assistant_boundary_id',
  )
  const localBoundaryId = readMessageMetadataText(localMessage, 'assistant_boundary_id')
  return Boolean(
    recoveredBoundaryId
    && localBoundaryId
    && recoveredBoundaryId === localBoundaryId
    && recoveredExecutionId
    && recoveredExecutionId === localExecutionId
  )
}

function isLocalAssistantStrictlyRicherThanCheckpoint(
  localMessage: ChatMessage,
  recoveredMessage: ChatMessage,
): boolean {
  const localText = collectComparableMessageText(localMessage)
  const recoveredText = collectComparableMessageText(recoveredMessage)
  if (
    hasRenderableRecoveredMessagePayload(localMessage)
    && !hasRenderableRecoveredMessagePayload(recoveredMessage)
  ) {
    return true
  }
  if (
    localText.length > recoveredText.length
    && recoveredText.length > 0
    && localText.startsWith(recoveredText)
  ) {
    return true
  }

  return localText === recoveredText
    && isLocalLiveAssistantStructurallyRicher(recoveredMessage, localMessage)
}

function preserveRicherLocalLegacyCheckpointOwners(
  localCompletedMessages: ChatMessage[],
  recoveredMessages: ChatMessage[],
): ChatMessage[] {
  return recoveredMessages.map((recoveredMessage) => {
    if (!isLegacyProvisionalAssistantCheckpoint(recoveredMessage)) {
      return recoveredMessage
    }

    const richerLocalOwner = [...localCompletedMessages].reverse().find((localMessage) => (
      localMessage?.role === 'assistant'
      && hasExactAssistantCheckpointIdentity(recoveredMessage, localMessage)
      && isLocalAssistantStrictlyRicherThanCheckpoint(localMessage, recoveredMessage)
    ))
    if (!richerLocalOwner) return recoveredMessage

    return {
      ...recoveredMessage,
      content: richerLocalOwner.content,
      blocks: Array.isArray(richerLocalOwner.blocks)
        ? [...richerLocalOwner.blocks]
        : recoveredMessage.blocks,
      isStreaming: false,
    }
  })
}

function isRecoveredAssistantSupersededByLocalLiveMessage(
  recoveredMessage: ChatMessage,
  localLiveMessages: ChatMessage[],
): boolean {
  if (!isTextOnlyRecoveredAssistant(recoveredMessage)) return false
  return localLiveMessages.some((localLiveMessage) => (
    doesMessageVisibleTextCover(localLiveMessage, recoveredMessage) &&
    (
      !doesMessageVisibleTextCover(recoveredMessage, localLiveMessage) ||
      isLocalLiveAssistantStructurallyRicher(recoveredMessage, localLiveMessage)
    )
  ))
}

function findLastUserMessage(
  messages: Array<Partial<ChatMessage> | null | undefined>,
): Partial<ChatMessage> | null {
  for (let index = messages.length - 1; index >= 0; index -= 1) {
    const candidate = messages[index]
    if (candidate?.role === 'user') return candidate
  }
  return null
}

function findActiveRecoveredUserBoundaryIndex(
  recoveredMessages: ChatMessage[],
  priorLocalMessage: ChatMessage | null,
): number {
  if (priorLocalMessage?.role === 'user') {
    for (let index = recoveredMessages.length - 1; index >= 0; index -= 1) {
      if (areMessagesSameVisibleTurn(priorLocalMessage, recoveredMessages[index])) {
        return index
      }
    }
    // The current local user has not reached durable history yet. Recovered rows
    // therefore cannot own the current live suffix, even when an older steering
    // segment reused the same execution id.
    return recoveredMessages.length
  }

  for (let index = recoveredMessages.length - 1; index >= 0; index -= 1) {
    if (recoveredMessages[index]?.role === 'user') return index
  }
  return -1
}

function findNextRecoveredUserBoundaryIndex(
  recoveredMessages: ChatMessage[],
  activeUserBoundaryIndex: number,
): number {
  for (let index = activeUserBoundaryIndex + 1; index < recoveredMessages.length; index += 1) {
    if (recoveredMessages[index]?.role === 'user') return index
  }
  return recoveredMessages.length
}

function findWorkerFactBoundaryIndexAfterLocalTurnAnchor(
  messages: ChatMessage[],
  localTurnAnchor: ChatMessage | null,
): number {
  if (localTurnAnchor?.role !== 'user') return -1

  let anchorIndex = -1
  for (let index = messages.length - 1; index >= 0; index -= 1) {
    if (areMessagesSameVisibleTurn(localTurnAnchor, messages[index])) {
      anchorIndex = index
      break
    }
  }
  if (anchorIndex < 0) return -1

  for (let index = anchorIndex + 1; index < messages.length; index += 1) {
    const message = messages[index]
    if (message?.role === 'user' && extractMessageActor(message.metadata)?.kind === 'worker_fact') {
      return index
    }
  }
  return -1
}

function closeLiveTurnMessageAtActorBoundary(message: ChatMessage): ChatMessage {
  return {
    ...message,
    isStreaming: false,
    blocks: Array.isArray(message.blocks)
      ? finalizeTerminalBlocks(message.blocks)
      : message.blocks,
  }
}

type ToolPresentationField =
  | 'outputType'
  | 'hideToolCall'
  | 'savedImages'
  | 'savedVideos'
  | 'savedAudios'
  | 'artifactData'
  | 'preview'
  | 'templateOverride'
  | 'renderSlot'

type ToolPresentationPatch = Partial<Pick<ToolCallBlock, ToolPresentationField>>


interface FinalizingPresentationSource {
  localMessages: ChatMessage[]
  presentationByCallId: Map<string, ToolPresentationPatch>
}

const TOOL_PRESENTATION_FIELDS: readonly ToolPresentationField[] = [
  'outputType',
  'hideToolCall',
  'savedImages',
  'savedVideos',
  'savedAudios',
  'artifactData',
  'preview',
  'templateOverride',
  'renderSlot',
]


const RICH_TOOL_PRESENTATION_FIELDS = new Set<ToolPresentationField>([
  'outputType',
  'hideToolCall',
  'savedImages',
  'savedVideos',
  'savedAudios',
  'artifactData',
  'preview',
  'templateOverride',
])

function readExactToolCallId(value: unknown): string {
  return typeof value === 'string' && value.length > 0 ? value : ''
}


function isToolCallBlock(block: ChatBlock): block is ToolCallBlock {
  return block.type === 'tool_call' && 'toolName' in block
}

function isParallelContainerBlock(block: ChatBlock): block is ParallelContainerBlock {
  return block.type === 'parallel_container' && 'groupId' in block && 'slots' in block
}

function collectToolPresentationByCallId(
  blocks: ChatBlock[] | null | undefined,
  presentationByCallId: Map<string, ToolPresentationPatch>,
): void {
  if (!Array.isArray(blocks)) return

  for (const block of blocks) {
    if (isToolCallBlock(block)) {
      const callId = readExactToolCallId(block.callId)
      if (!callId) continue

      const patch = { ...(presentationByCallId.get(callId) ?? {}) } as ToolPresentationPatch
      const patchRecord = patch as Record<string, unknown>
      const blockRecord = block as unknown as Record<string, unknown>
      let hasRichPresentation = presentationByCallId.has(callId)
      for (const field of TOOL_PRESENTATION_FIELDS) {
        const value = blockRecord[field]
        if (value === undefined || value === null) continue
        patchRecord[field] = value
        if (RICH_TOOL_PRESENTATION_FIELDS.has(field)) hasRichPresentation = true
      }
      if (hasRichPresentation) presentationByCallId.set(callId, patch)
      continue
    }

    if (isParallelContainerBlock(block)) {
      for (const slot of block.slots) {
        collectToolPresentationByCallId(slot.blocks, presentationByCallId)
      }
    }
  }
}

function enrichToolBlocksWithLocalPresentation(
  blocks: ChatBlock[],
  presentationByCallId: Map<string, ToolPresentationPatch>,
): { blocks: ChatBlock[]; changed: boolean } {
  let changed = false
  const enrichedBlocks = blocks.map((block): ChatBlock => {
    if (isToolCallBlock(block)) {
      const callId = readExactToolCallId(block.callId)
      const presentation = callId ? presentationByCallId.get(callId) : undefined
      if (!presentation) return block

      const blockRecord = block as unknown as Record<string, unknown>
      const presentationRecord = presentation as Record<string, unknown>
      let enrichedBlock: ToolCallBlock | null = null
      for (const field of TOOL_PRESENTATION_FIELDS) {
        const canonicalValue = blockRecord[field]
        const localValue = presentationRecord[field]
        if (
          canonicalValue !== undefined && canonicalValue !== null ||
          localValue === undefined || localValue === null
        ) {
          continue
        }
        if (!enrichedBlock) enrichedBlock = { ...block }
        ;(enrichedBlock as unknown as Record<string, unknown>)[field] = localValue
      }
      if (!enrichedBlock) return block
      changed = true
      return enrichedBlock
    }

    if (isParallelContainerBlock(block)) {
      let containerChanged = false
      const slots = block.slots.map((slot) => {
        const enrichedSlotBlocks = enrichToolBlocksWithLocalPresentation(
          slot.blocks,
          presentationByCallId,
        )
        if (!enrichedSlotBlocks.changed) return slot
        containerChanged = true
        return { ...slot, blocks: enrichedSlotBlocks.blocks }
      })
      if (!containerChanged) return block
      changed = true
      return { ...block, slots }
    }

    return block
  })

  return { blocks: enrichedBlocks, changed }
}

function collectTerminalToolCallIds(
  blocks: ChatBlock[] | null | undefined,
  terminalCallIds: Set<string>,
): void {
  if (!Array.isArray(blocks)) return

  for (const block of blocks) {
    if (isToolCallBlock(block)) {
      const callId = readExactToolCallId(block.callId)
      if (
        callId &&
        (
          block.completed === true ||
          block.status === 'completed' ||
          block.status === 'error'
        )
      ) {
        terminalCallIds.add(callId)
      }
      continue
    }

    if (isParallelContainerBlock(block)) {
      for (const slot of block.slots) {
        collectTerminalToolCallIds(slot.blocks, terminalCallIds)
      }
    }
  }
}

function canRecoveredOwnerTakeFinalizingPresentation(
  recoveredMessage: ChatMessage,
  liveTail: ChatMessage[],
  presentationByCallId: Map<string, ToolPresentationPatch>,
): boolean {
  const visibleLocalMessages = liveTail.filter((message) => (
    collectComparableTextVariants(message).length > 0
  ))
  if (visibleLocalMessages.length > 0) {
    return visibleLocalMessages.every((message) => (
      doesMessageVisibleTextCover(recoveredMessage, message)
    ))
  }

  const terminalCallIds = new Set<string>()
  collectTerminalToolCallIds(recoveredMessage.blocks, terminalCallIds)
  return Array.from(presentationByCallId.keys()).every((callId) => (
    terminalCallIds.has(callId)
  ))
}

function enrichRecoveredFinalizingOwnerPresentation(
  recoveredMessages: ChatMessage[],
  currentRecoveredAssistantRows: ChatMessage[],
  liveTail: ChatMessage[],
  finalizingExecutionIds: Set<string>,
): ChatMessage[] | null {
  const sourceByExecutionId = new Map<string, FinalizingPresentationSource>()
  for (const message of liveTail) {
    if (!isUncommittedFinalizingAssistant(message)) continue
    const executionId = extractMessageExecutionId(message)
    if (!executionId || !finalizingExecutionIds.has(executionId)) continue

    const source = sourceByExecutionId.get(executionId) ?? {
      localMessages: [],
      presentationByCallId: new Map<string, ToolPresentationPatch>(),
    }
    source.localMessages.push(message)
    collectToolPresentationByCallId(message.blocks, source.presentationByCallId)
    sourceByExecutionId.set(executionId, source)
  }
  const currentRecoveredAssistantRowSet = new Set(currentRecoveredAssistantRows)
  let changed = false
  const enrichedMessages = recoveredMessages.map((message) => {
    const executionId = extractMessageExecutionId(message)
    const source = sourceByExecutionId.get(executionId)
    if (
      !currentRecoveredAssistantRowSet.has(message) ||
      !hasPersistedMessageId(message) ||
      message.isStreaming === true ||
      !source ||
      !Array.isArray(message.blocks)
    ) {
      return message
    }

    const enrichedBlocks = source.presentationByCallId.size > 0 && canRecoveredOwnerTakeFinalizingPresentation(
      message, source.localMessages, source.presentationByCallId,
    ) ? enrichToolBlocksWithLocalPresentation(message.blocks, source.presentationByCallId)
      : { blocks: message.blocks, changed: false }
    const blocks = preserveOfficialLoginCards(enrichedBlocks.blocks, source.localMessages.flatMap(row => row.blocks ?? []))
    if (!enrichedBlocks.changed && blocks === enrichedBlocks.blocks) return message
    changed = true
    return { ...message, blocks }
  })

  return changed ? enrichedMessages : null
}

function isUncommittedFinalizingAssistant(
  message: Partial<ChatMessage> | null | undefined,
): boolean {
  if (!message || message.role !== 'assistant') return false
  const projection = message.metadata?.current_turn_projection
  return projection?.state === 'finalizing' && projection.committed !== true
}

/**
 * Trailing contiguous local assistant messages owned by the live projection:
 * an actual streaming assistant or an uncommitted finalizing assistant (a refresh
 * placeholder may not carry an execution id yet) plus any preceding assistant
 * fragments explicitly tagged with the active execution id. While that live owner
 * exists, also preserve contiguous renderable completed fragments whose execution
 * identity has not been projected yet; a stale history refresh must not erase them
 * before canonical identity arrives. A completed assistant without a trailing live
 * owner is durable-turn residue and must not block canonical history replacement.
 */
export function collectLocalLiveTurnTail(
  localMessages: ChatMessage[],
  activeExecutionId: string,
): ChatMessage[] {
  if (!Array.isArray(localMessages) || localMessages.length === 0) return []
  const tail: ChatMessage[] = []
  let hasLiveOwner = false
  for (let index = localMessages.length - 1; index >= 0; index -= 1) {
    const message = localMessages[index]
    if (!message || message.role !== 'assistant') break
    const executionId = extractMessageExecutionId(message)
    const conflictsWithActiveExecution = Boolean(
      activeExecutionId && executionId && executionId !== activeExecutionId,
    )
    const belongsToActiveExecution = Boolean(
      activeExecutionId && executionId && executionId === activeExecutionId,
    )
    if (
      (message.isStreaming || isUncommittedFinalizingAssistant(message)) &&
      !conflictsWithActiveExecution
    ) {
      hasLiveOwner = true
      tail.unshift(message)
      continue
    }
    if (belongsToActiveExecution) {
      tail.unshift(message)
      continue
    }
    if (
      hasLiveOwner &&
      !executionId &&
      hasRenderableRecoveredMessagePayload(message)
    ) {
      tail.unshift(message)
      continue
    }
    break
  }

  // A completed assistant with the active execution id is durable-turn residue,
  // not a live owner. Preserve the tail only while a streaming or uncommitted
  // finalizing owner is present; once canonical history commits the turn, history
  // rebuild must replace the local projection.
  return hasLiveOwner ? tail : []
}


function isSessionCompactionContextMessage(
  message: Partial<ChatMessage> | null | undefined,
): boolean {
  if (!message || message.role !== 'user') return false
  const metadata = message.metadata
  if (!metadata || typeof metadata !== 'object' || Array.isArray(metadata)) return false
  return (metadata as { payload_kind?: unknown }).payload_kind === 'summary_context'
}

function isPendingSteering(row: ChatMessage): boolean {
  // `submitting` is still a local-only row: the backend has not admitted it, so
  // recovery must treat it as pending rather than as durable history.
  return row.role === 'user' && Boolean(getSteeringAttemptId(row.metadata))
    && (
      row.pendingInputState === 'accepted'
      || row.pendingInputState === 'queued'
      || row.pendingInputState === 'submitting'
    )
}
function normalizeDurableMessageOrder(value: unknown): number | null {
  return typeof value === 'number' && Number.isFinite(value) && value >= 0 ? value : null
}

/**
 * Order merged rows by the durable `message_order` the backend already sends.
 *
 * Recovered history carries an absolute, gap-free order per session (verified
 * against the live DB: 0..556 with no gaps or duplicates). Local-only rows — an
 * optimistic owner bubble, the live streaming assistant — carry none.
 *
 * Every boundary decision in this module was inferred from turn ids, message ids
 * and text tails because this order was never read. A steering input shares its
 * turn id with the turn it interrupted, so it looked like part of that turn and
 * was re-inserted beside a copied neighbour timestamp. Sorting by the durable
 * order makes the array authoritative instead of reconstructed.
 */
function orderRowsByDurableSequence(rows: ChatMessage[]): ChatMessage[] {
  let anchor = -1
  const keyed = rows.map((row, index) => {
    const order = normalizeDurableMessageOrder(row?.message_order)
    if (order !== null) anchor = order
    return { row, index, order, anchor }
  })
  keyed.sort((a, b) => {
    if (a.anchor !== b.anchor) return a.anchor - b.anchor
    const aLocal = a.order === null ? 1 : 0
    const bLocal = b.order === null ? 1 : 0
    if (aLocal !== bLocal) return aLocal - bLocal
    if (a.order !== null && b.order !== null && a.order !== b.order) return a.order - b.order
    return a.index - b.index
  })
  return keyed.map((entry) => entry.row)
}

function readClosedSteeringBoundaryComparableText(
  turn: { boundary: { user_message?: unknown; text?: string } },
): string {
  const raw = turn.boundary.user_message ?? turn.boundary.text ?? ''
  const text = typeof raw === 'string' ? raw : normalizeContent(raw as ChatMessage['content'])
  return normalizeComparableMessageText(text)
}

/**
 * Find an already-rendered owner row that IS this steering occurrence.
 *
 * Identity matching alone cannot succeed while the optimistic row is still
 * unpersisted: the boundary may carry `message_id` (JournalWriter wrote it) while
 * the local row carries only `input_injection_id`, or neither side carries an
 * identity at all. Treating that as "no such row" inserted a second copy of the
 * same utterance beside a copied neighbour timestamp, which is indistinguishable
 * on screen from a real duplicate send.
 *
 * Adoption is deliberately narrow: the row must carry the same attempt id as the
 * boundary, or — when the boundary names no attempt at all — be an unpersisted
 * optimistic row (accepted/queued) whose text matches exactly one candidate. A
 * different attempt with identical text is a genuinely separate steering input
 * and must keep both rows; an ambiguous match consumes neither.
 */
function findAdoptableClosedSteeringBoundaryRow(
  rows: ChatMessage[],
  turn: {
    boundary: { metadata: Record<string, unknown>; user_message?: unknown; text?: string }
    messageId?: string
  },
  fromIndex: number,
): number {
  const expectedText = readClosedSteeringBoundaryComparableText(turn)
  if (!expectedText) return -1
  const expectedAttempt = getSteeringAttemptId(turn.boundary.metadata)

  const candidates: number[] = []
  for (let index = fromIndex + 1; index < rows.length; index += 1) {
    const row = rows[index]
    if (row?.role !== 'user') continue
    if (turn.messageId && row.message_id && row.message_id !== turn.messageId) continue

    const actualAttempt = getSteeringAttemptId(row.metadata)
    if (expectedAttempt) {
      if (actualAttempt !== expectedAttempt) continue
    } else if (
      hasPersistedMessageId(row) ||
      (actualAttempt && !isPendingSteering(row))
    ) {
      // Without a boundary attempt id, only a not-yet-durable optimistic row can
      // be this occurrence. A persisted row is a different input.
      continue
    }

    const rowText = normalizeComparableMessageText(
      normalizeContent((row.content as ChatMessage['content']) ?? ''),
    )
    if (!areComparableTextsSameTurn(rowText, expectedText)) continue
    candidates.push(index)
    if (candidates.length > 1) return -1
  }
  return candidates[0] ?? -1
}

export function restoreClosedSteeringTurns(
  messages: ChatMessage[],
  snapshot: unknown,
  executionId: string,
): { messages: ChatMessage[]; changed: boolean } | null {
  if (!snapshot || typeof snapshot !== 'object') return null
  const incoming = snapshot as { execution_id?: string; journal_watermark?: number; terminalized?: boolean }
  if (incoming.execution_id !== executionId || typeof incoming.journal_watermark !== 'number') return null
  const turns = readClosedSteeringTurns(snapshot)
  const snapshotWatermark = incoming.journal_watermark
  const latest = turns.at(-1)?.boundary
  if (!latest && !messages.some(isPendingSteering)) return null
  // Never rewind an already-live successor from an older reconnect snapshot.
  for (const row of messages) {
    if (row.role !== 'assistant' || !row.isStreaming) continue
    const projection = row.metadata?.current_turn_projection as Record<string, unknown> | undefined
    if (projection?.execution_id === executionId && typeof projection.journal_watermark === 'number'
      && projection.journal_watermark > snapshotWatermark) return { messages, changed: false }
  }

  const restored = [...messages]
  let changed = false
  let lastBoundaryIndex = -1
  const matchesBoundary = (row: ChatMessage, turn: typeof turns[number]): boolean => {
    if (row.role !== 'user') return false
    const expectedAttempt = getSteeringAttemptId(turn.boundary.metadata)
    const actualAttempt = getSteeringAttemptId(row.metadata)
    if (expectedAttempt && actualAttempt && expectedAttempt !== actualAttempt) return false
    if (turn.messageId && row.message_id) return turn.messageId === row.message_id
    return Boolean(expectedAttempt && expectedAttempt === actualAttempt)
  }
  for (const [turnIndex, turn] of turns.entries()) {
    const matches = restored.flatMap((row, index) => matchesBoundary(row, turn) ? [index] : [])
    if (matches.length > 1 || (matches.length && matches[0] <= lastBoundaryIndex)) return null
    let boundaryIndex = matches[0] ?? -1
    if (boundaryIndex < 0) {
      // The optimistic owner row is still unpersisted, so identity matching
      // cannot succeed: the boundary may carry `message_id` while the local row
      // carries only `input_injection_id`, or neither side carries an identity.
      // Adopt the already-rendered identical utterance instead of inserting a
      // second copy of it beside a copied neighbour timestamp.
      boundaryIndex = findAdoptableClosedSteeringBoundaryRow(restored, turn, lastBoundaryIndex)
    }
    if (boundaryIndex < 0) {
      // Insert before the next identified boundary, pending input or blank current
      // owner. Do not insert into an unrelated completed transcript.
      const nextBoundary = restored.findIndex((row, index) => index > lastBoundaryIndex
        && turns.slice(turnIndex + 1).some((next) => matchesBoundary(row, next)))
      const liveTail = restored.findIndex((row, index) => index > lastBoundaryIndex
        && row.role === 'assistant' && row.isStreaming
        && (!extractMessageExecutionId(row) || extractMessageExecutionId(row) === executionId))
      const pendingTail = restored.findIndex((row, index) => index > lastBoundaryIndex && isPendingSteering(row))
      if (nextBoundary >= 0) {
        // The next boundary's assistant belongs after this missing user; place
        // before that assistant, never treat it as the closing response here.
        boundaryIndex = nextBoundary
        while (boundaryIndex > lastBoundaryIndex + 1 && restored[boundaryIndex - 1]?.role === 'assistant') boundaryIndex--
      } else if (liveTail >= 0) {
        boundaryIndex = hasRenderableRecoveredMessagePayload(restored[liveTail]) ? liveTail + 1 : liveTail
        if (pendingTail >= 0) boundaryIndex = Math.min(boundaryIndex, pendingTail)
      } else if (pendingTail >= 0) {
        boundaryIndex = pendingTail
      } else if (lastBoundaryIndex >= 0 || restored.at(-1)?.role === 'user') {
        boundaryIndex = restored.length
      } else {
        return null
      }
      const content = (turn.boundary.user_message ?? turn.boundary.text) as ChatMessage['content']
      restored.splice(boundaryIndex, 0, {
        role: 'user', content,
        timestamp: restored[boundaryIndex - 1]?.timestamp ?? new Date().toISOString(),
        metadata: turn.boundary.metadata,
        ...(turn.messageId ? { message_id: turn.messageId } : {}),
      })
      changed = true
    }
    const user = restored[boundaryIndex]
    if (user.pendingInputState || (turn.messageId && !user.message_id)) {
      restored[boundaryIndex] = { ...user, pendingInputState: undefined, ...(turn.messageId ? { message_id: turn.messageId } : {}) }
      changed = true
    }

    let previousUser = boundaryIndex - 1
    while (previousUser >= 0 && restored[previousUser]?.role !== 'user') previousUser--
    const interval = restored.slice(previousUser + 1, boundaryIndex)
    const owned = interval.some((row) => row.role === 'assistant' && hasRenderableRecoveredMessagePayload(row))
    if (interval.some((row) => row.role === 'assistant'
      && extractMessageExecutionId(row) && extractMessageExecutionId(row) !== executionId)) return null
    if (!owned && turn.blocks.length > 0) {
      const retained = interval.filter((row) => row.role !== 'assistant' || !row.isStreaming)
      restored.splice(previousUser + 1, interval.length, ...retained, {
        role: 'assistant', content: '', timestamp: user.timestamp,
        isStreaming: false, blocks: finalizeTerminalBlocks(turn.blocks),
        metadata: { execution_id: executionId },
      })
      boundaryIndex = previousUser + 2 + retained.length
      changed = true
    } else {
      for (let index = previousUser + 1; index < boundaryIndex; index++) {
        const row = restored[index]
        if (row.role !== 'assistant' || !row.isStreaming) continue
        const owner = extractMessageExecutionId(row)
        if (owner && owner !== executionId) return null
        restored[index] = closeLiveTurnMessageAtActorBoundary(row)
        changed = true
      }
    }
    lastBoundaryIndex = boundaryIndex
  }
  const activeIndex = restored.findIndex((row, index) => index > lastBoundaryIndex && row.role === 'assistant' && row.isStreaming)
  if (activeIndex >= 0) {
    const active = restored[activeIndex]
    const owner = extractMessageExecutionId(active)
    if (owner && owner !== executionId) return null
    const projection = active.metadata?.current_turn_projection as Record<string, unknown> | undefined
    if (latest && projection?.steering_boundary_identity !== latest.identity) {
      restored[activeIndex] = { ...active, metadata: { ...active.metadata, current_turn_projection: {
        ...projection, execution_id: executionId, steering_boundary_identity: latest.identity,
        steering_boundary_journal_seq: latest.journal_seq,
        ...(latest.actor_boundary ? { actor_boundary: latest.actor_boundary } : {}),
      } } }
      changed = true
    }
  }
  if (!incoming.terminalized) {
    const pendingIndex = restored.findIndex((row, index) => index > lastBoundaryIndex && isPendingSteering(row))
    if (activeIndex < 0 && (latest || pendingIndex >= 0)
      && !restored.slice(lastBoundaryIndex + 1).some((row) => row.role === 'assistant' && hasRenderableRecoveredMessagePayload(row))) {
      const index = pendingIndex >= 0 ? pendingIndex : restored.length
      restored.splice(index, 0, {
        role: 'assistant', content: '', isStreaming: true, blocks: [],
        timestamp: restored[index]?.timestamp ?? restored.at(-1)?.timestamp ?? new Date().toISOString(),
        metadata: {
          execution_id: executionId,
          ...(latest ? { current_turn_projection: {
            execution_id: executionId, steering_boundary_identity: latest.identity,
            steering_boundary_journal_seq: latest.journal_seq,
            ...(latest.actor_boundary ? { actor_boundary: latest.actor_boundary } : {}),
          } } : {}),
        },
      })
      changed = true
    } else if (pendingIndex >= 0 && activeIndex > pendingIndex) {
      const [row] = restored.splice(activeIndex, 1)
      restored.splice(pendingIndex, 0, row)
      changed = true
    }
  }
  const ordered = orderRowsByDurableSequence(restored)
  const orderChanged = ordered.some((row, index) => row !== restored[index])
  return { messages: changed || orderChanged ? ordered : messages, changed: changed || orderChanged }
}

function preserveLocalAssistantGapsBeforeSteering(
  localPrefix: ChatMessage[],
  recovered: ChatMessage[],
  activeExecutionId: string,
): ChatMessage[] {
  if (!activeExecutionId || localPrefix.length < 3) return recovered

  // User steering rows can be visible in history before the assistant slices
  // between them are projected. Those slices are no longer the trailing live
  // owner, but still belong to this execution until durable rows cover them.
  const localUsers = new Map<string, number>()
  const indexUser = (identity: string, index: number) =>
    localUsers.set(identity, localUsers.has(identity) ? -1 : index)
  localPrefix.forEach((row, index) => {
    if (row.role !== 'user') return
    if (hasPersistedMessageId(row)) indexUser(`message:${row.message_id}`, index)
    const attempt = getSteeringAttemptId(row.metadata)
    if (attempt) indexUser(`steering:${attempt}`, index)
  })
  const findLocalUser = (row: ChatMessage): number => {
    const attempt = getSteeringAttemptId(row.metadata)
    const index = localUsers.get(`message:${row.message_id}`)
      ?? (attempt ? localUsers.get(`steering:${attempt}`) : undefined)
      ?? -1
    const local = localPrefix[index]
    if (!local) return -1
    if (hasPersistedMessageId(local) && hasPersistedMessageId(row) && local.message_id !== row.message_id) return -1
    const localAttempt = getSteeringAttemptId(local.metadata)
    return attempt && localAttempt && attempt !== localAttempt ? -1 : index
  }

  let changed = false
  const merged = recovered.flatMap((row, index) => {
    const before = recovered[index - 1]
    const attempt = getSteeringAttemptId(row.metadata)
    if (row.role !== 'user' || !attempt || before?.role !== 'user') return [row]
    const from = findLocalUser(before)
    const to = findLocalUser(row)
    if (from < 0 || to <= from + 1) return [row]
    const gap = localPrefix.slice(from + 1, to)
    if (!gap.every((entry) => entry.role === 'assistant'
      && !entry.isStreaming
      && extractMessageExecutionId(entry) === activeExecutionId
      && hasRenderableRecoveredMessagePayload(entry))) return [row]
    changed = true
    return [...gap, row]
  })
  return changed ? merged : recovered
}
function collectLocalCompactionSuffixMissingFromRecoveredTail(
  localMessages: ChatMessage[],
  recoveredMessages: ChatMessage[],
  liveTailStartIndex: number,
): ChatMessage[] {
  if (liveTailStartIndex <= 0 || recoveredMessages.length === 0) return []
  const recoveredTail = recoveredMessages[recoveredMessages.length - 1]

  for (let index = liveTailStartIndex - 1; index >= 0; index -= 1) {
    if (!areMessagesSameVisibleTurn(localMessages[index], recoveredTail)) continue
    const localSuffix = localMessages.slice(index + 1, liveTailStartIndex)
    return localSuffix.some(isSessionCompactionContextMessage) ? localSuffix : []
  }
  return []
}

/**
 * Merge durable/recovered history with the local live turn projection.
 *
 * Owner split per Studio_LiveTurnProjection_SSOT:
 * - completed turns are owned by recovered durable rows (history rebuild wins);
 * - the active turn is owned by the local live projection; only recovered
 *   assistant rows after the current user boundary may be replaced by (or seed)
 *   the live tail. Reusing one execution id across steering boundaries must not
 *   turn an older durable assistant prefix into active suffix state.
 *
 * Returns null when there is no local live tail to protect — callers should
 * then apply or reject the recovered history through the existing gate paths.
 */
export function mergeRecoveredHistoryWithLiveTurn(
  localMessages: ChatMessage[],
  recoveredMessages: ChatMessage[],
  activeExecutionId: string,
): ChatMessage[] | null {
  const merged = mergeRecoveredHistoryWithLiveTurnRows(
    localMessages,
    recoveredMessages,
    activeExecutionId,
  )
  // Durable order is the single authority for array position. Applying it once
  // here keeps every internal branch free to reason about identity while the
  // rendered sequence stays the one the backend actually committed.
  return merged ? orderRowsByDurableSequence(merged) : null
}

function mergeRecoveredHistoryWithLiveTurnRows(
  localMessages: ChatMessage[],
  recoveredMessages: ChatMessage[],
  activeExecutionId: string,
): ChatMessage[] | null {
  if (!Array.isArray(recoveredMessages) || recoveredMessages.length === 0) return null

  let pendingTailStart = localMessages.length
  while (pendingTailStart > 0 && isPendingSteering(localMessages[pendingTailStart - 1])) pendingTailStart--
  if (pendingTailStart < localMessages.length) {
    const projected = mergeRecoveredHistoryWithLiveTurn(localMessages.slice(0, pendingTailStart), recoveredMessages, activeExecutionId)
    if (!projected) return null
    const appliedIds = new Set(projected.filter((row) => row.role === 'user').map((row) => getSteeringAttemptId(row.metadata)))
    return [...projected, ...localMessages.slice(pendingTailStart).filter((row) => !appliedIds.has(getSteeringAttemptId(row.metadata)))]
  }

  const liveTail = collectLocalLiveTurnTail(localMessages, activeExecutionId)
  if (liveTail.length === 0) return null

  const liveTailStartIndex = localMessages.indexOf(liveTail[0])
  const localCompletedPrefix = liveTailStartIndex > 0
    ? localMessages.slice(0, liveTailStartIndex)
    : []
  const recoveredMessagesForLiveMerge = preserveLocalAssistantGapsBeforeSteering(
    localCompletedPrefix,
    preserveRicherLocalLegacyCheckpointOwners(localCompletedPrefix, recoveredMessages),
    activeExecutionId,
  )

  const localCompactionSuffix = collectLocalCompactionSuffixMissingFromRecoveredTail(
    localMessages,
    recoveredMessagesForLiveMerge,
    liveTailStartIndex,
  )

  const priorLocalMessage = liveTailStartIndex > 0 ? localMessages[liveTailStartIndex - 1] : null
  const activeRecoveredUserBoundaryIndex = findActiveRecoveredUserBoundaryIndex(
    recoveredMessagesForLiveMerge,
    priorLocalMessage,
  )

  const nextRecoveredUserBoundaryIndex = findNextRecoveredUserBoundaryIndex(
    recoveredMessagesForLiveMerge,
    activeRecoveredUserBoundaryIndex,
  )
  const currentRecoveredAssistantRows = recoveredMessagesForLiveMerge.filter((message, index) => (
    index > activeRecoveredUserBoundaryIndex &&
    index < nextRecoveredUserBoundaryIndex &&
    message?.role === 'assistant'
  ))
  const activeRecoveredRows = currentRecoveredAssistantRows.filter((message) => {
    const executionId = extractMessageExecutionId(message)
    if (activeExecutionId && executionId === activeExecutionId) return true
    if (!activeExecutionId) return isSyntheticInterruptedRow(message)
    return false
  })

  const hasUnanchoredIdentitylessStreamingOwner = Boolean(
    priorLocalMessage === null &&
    liveTail.length === 1 &&
    liveTail[0]?.isStreaming === true &&
    !hasPersistedMessageId(liveTail[0]) &&
    !extractMessageExecutionId(liveTail[0]),
  )
  const shouldPromoteRecoveredActiveOwner = Boolean(
    activeExecutionId &&
    hasUnanchoredIdentitylessStreamingOwner &&
    activeRecoveredRows.some((message) => (
      hasPersistedMessageId(message) && !isSyntheticInterruptedRow(message)
    )),
  )

  const finalizingExecutionIds = new Set(
    liveTail
      .filter(isUncommittedFinalizingAssistant)
      .map(extractMessageExecutionId)
      .filter((executionId) => executionId.length > 0),
  )
  // Unapplied inputs are durable rows, not new answer boundaries. Only cross
  // a contiguous run of proven receipts immediately after the local anchor.
  if (activeRecoveredUserBoundaryIndex >= 0 && finalizingExecutionIds.size === 1) {
    const [execution] = finalizingExecutionIds
    const start = activeRecoveredUserBoundaryIndex + 1
    let index = start
    while (index < recoveredMessagesForLiveMerge.length) {
      const row = recoveredMessagesForLiveMerge[index]
      if (row.role !== 'user' || row.pendingInputState !== 'not_applied' || !hasPersistedMessageId(row)
        || !getSteeringAttemptId(row.metadata) || extractMessageExecutionId(row) !== execution) break
      index++
    }
    const answer = recoveredMessagesForLiveMerge[index]
    if (index > start && answer?.role === 'assistant' && hasPersistedMessageId(answer) && !answer.isStreaming
      && !isSyntheticInterruptedRow(answer) && extractMessageExecutionId(answer) === execution
      && liveTail.every((row) => extractMessageExecutionId(row) === execution && doesMessageVisibleTextCover(answer, row))) {
      // The pending-tail caller needs a concrete projection to append newer inputs.
      return enrichRecoveredFinalizingOwnerPresentation(
        recoveredMessagesForLiveMerge, [answer], liveTail, finalizingExecutionIds,
      ) ?? recoveredMessagesForLiveMerge
    }
  }
  const recoveredCurrentTurnOwnsFinalizingTail =
    finalizingExecutionIds.size > 0 &&
    currentRecoveredAssistantRows.some((message) => (
      hasPersistedMessageId(message) &&
      message.isStreaming !== true &&
      finalizingExecutionIds.has(extractMessageExecutionId(message))
    ))
  if (recoveredCurrentTurnOwnsFinalizingTail) {
    // Finalizing is only the pre-canonical owner. Once this current user boundary
    // already contains a persisted assistant for the same execution, canonical
    // identity/result/status take ownership. Preserve only callId-matched local
    // render metadata that the persisted row has not projected yet; otherwise run
    // the ordinary recovered-history completeness gate via the existing null path.
    return enrichRecoveredFinalizingOwnerPresentation(
      recoveredMessagesForLiveMerge,
      currentRecoveredAssistantRows,
      liveTail,
      finalizingExecutionIds,
    )
  }
  const currentRecoveredAssistantRowSet = new Set(currentRecoveredAssistantRows)
  const completedBase = recoveredMessagesForLiveMerge.filter((message) => {
    if (!message) return false
    if (activeRecoveredRows.includes(message)) return false
    if (
      hasPersistedMessageId(message) &&
      liveTail.some((liveMessage) => (
        hasSamePersistedAssistantOccurrence(message, liveMessage)
      ))
    ) {
      return false
    }
    if (
      currentRecoveredAssistantRowSet.has(message) &&
      isRecoveredAssistantSupersededByLocalLiveMessage(message, liveTail)
    ) {
      return false
    }
    return true
  })

  const currentRecoveredOwnerRows = completedBase.filter((message) =>
    currentRecoveredAssistantRowSet.has(message),
  )

  // Keep a just-sent local user bubble that durable history has not caught up to.
  // If history already contains a worker actor boundary, compare against the
  // last user *before* that boundary. Comparing against the worker row itself
  // duplicates the owner prompt and then appends the old live assistant after
  // the worker input.
  const workerFactBoundaryIndex = findWorkerFactBoundaryIndexAfterLocalTurnAnchor(
    completedBase,
    priorLocalMessage,
  )
  const recoveredUserComparisonBase = workerFactBoundaryIndex >= 0
    ? completedBase.slice(0, workerFactBoundaryIndex)
    : completedBase
  const recoveredLastUser = findLastUserMessage(recoveredUserComparisonBase)
  const priorLocalUserSignature = priorLocalMessage?.role === 'user'
    ? buildComparableUserRecoverySignature(priorLocalMessage)
    : ''
  const recoveredUserIdentities = collectUserOccurrenceIdentities(recoveredUserComparisonBase)
  const pendingLocalUserMessages =
    priorLocalMessage?.role === 'user' &&
    priorLocalUserSignature.length > 0 &&
    !hasRecoveredUserOccurrence(recoveredUserIdentities, priorLocalMessage) &&
    !areMessagesSameVisibleTurn(priorLocalMessage, recoveredLastUser)
      ? [priorLocalMessage]
      : []

  // Live turn owner: prefer the local live projection when it has renderable
  // payload; otherwise seed the live turn from the recovered rows so a refresh
  // placeholder does not blank out journal-recovered progress. Non-renderable
  // streaming placeholders are dropped rather than carried over — a live stream
  // recreates its assistant bubble on the next event, while a carried-over
  // empty placeholder can outlive a stream that closed without a terminal
  // event and permanently block runtime finalization.
  const liveTailHasRenderablePayload = liveTail.some((message) =>
    hasRenderableRecoveredMessagePayload(message),
  )
  const liveTurnMessages = shouldPromoteRecoveredActiveOwner
    ? activeRecoveredRows.map((message) => ({ ...message, isStreaming: true }))
    : liveTailHasRenderablePayload
      ? liveTail
        .filter((message) => hasRenderableRecoveredMessagePayload(message))
        .filter((message) => !hasRecoveredOwnerOfLocalLiveMessage(currentRecoveredOwnerRows, message))
        .map((message) => (
          mergeCanonicalAssistantIdentityWithRicherLiveBlocks(
            currentRecoveredAssistantRows,
            message,
          ) ?? message
        ))
      : activeRecoveredRows.map((message) => ({ ...message, isStreaming: true }))

  if (localCompactionSuffix.length > 0) {
    // A fetch started before compaction can return an exact durable prefix after
    // local commentary/tool occurrences and the summary boundary already exist.
    // Preserve that complete local suffix in order; replacing only the final
    // streaming owner would otherwise erase every occurrence before the summary.
    return [...completedBase, ...localCompactionSuffix, ...liveTurnMessages]
  }

  if (workerFactBoundaryIndex >= 0 && liveTurnMessages.length > 0) {
    const completedBeforeWorkerFact = completedBase.slice(0, workerFactBoundaryIndex)
    const completedFromWorkerFact = completedBase.slice(workerFactBoundaryIndex)
    return [
      ...completedBeforeWorkerFact,
      ...pendingLocalUserMessages,
      ...liveTurnMessages.map(closeLiveTurnMessageAtActorBoundary),
      ...completedFromWorkerFact,
    ]
  }

  return [...completedBase, ...pendingLocalUserMessages, ...liveTurnMessages]
}
