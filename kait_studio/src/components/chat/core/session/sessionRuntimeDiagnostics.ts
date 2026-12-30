import type { ChatMessage } from '../types'
import { resolveTraceIdentityFromUnknown } from '../../contracts/traceIdentity'
import {
  normalizeContent,
  type ChatBlock,
  type ParallelContainerBlock,
} from '../../utils/messageHelpers'

export type RuntimeErrorBlockSource =
  | 'hitl_resume'
  | 'external_execution_stream'
  | 'primary_chat_stream'
  | 'handle_send'

export function normalizeRuntimeErrorMessage(error: unknown): string {
  if (error instanceof Error && typeof error.message === 'string' && error.message.trim()) {
    return error.message.trim()
  }
  if (typeof error === 'string' && error.trim()) return error.trim()
  return String(error || 'Unknown runtime error')
}

export function buildRuntimeErrorBlock(
  error: unknown,
  source: RuntimeErrorBlockSource,
): ChatBlock {
  const timestamp = new Date().toISOString()
  const errorRecord = error instanceof Error
    ? {
        name: error.name,
        message: error.message,
        stack: error.stack,
      }
    : { value: error }

  return {
    type: 'error',
    content: normalizeRuntimeErrorMessage(error),
    errorType: error instanceof Error && error.name ? error.name : 'RuntimeError',
    source,
    timestamp,
    traceback: error instanceof Error && error.stack ? error.stack : undefined,
    details: errorRecord,
  } as unknown as ChatBlock
}

export function appendRuntimeErrorBlock(
  blocks: ChatBlock[] | null | undefined,
  error: unknown,
  source: RuntimeErrorBlockSource,
): ChatBlock[] {
  return [
    ...(Array.isArray(blocks) ? blocks : []),
    buildRuntimeErrorBlock(error, source),
  ]
}

export function hasRenderableAssistantProseInBlocks(
  blocks: ChatBlock[] | null | undefined,
): boolean {
  if (!Array.isArray(blocks) || blocks.length === 0) return false
  return blocks.some((block) => {
    if (!block) return false
    if (block.type === 'content') {
      const content = (block as { content?: unknown }).content
      return typeof content === 'string' && content.trim().length > 0
    }
    if (block.type === 'parallel_container') {
      const container = block as ParallelContainerBlock
      return (container.slots || []).some((slot) => (
        hasRenderableAssistantProseInBlocks(slot.blocks as ChatBlock[])
      ))
    }
    return false
  })
}

export function hasRenderableAssistantProse(
  message: ChatMessage | null | undefined,
): boolean {
  if (!message || message.role !== 'assistant') return false
  if (normalizeContent(message.content ?? '').trim().length > 0) return true
  return hasRenderableAssistantProseInBlocks(message.blocks as ChatBlock[] | null | undefined)
}

export function isLatestAssistantProseMissing(messages: ChatMessage[]): boolean {
  for (let index = messages.length - 1; index >= 0; index -= 1) {
    const message = messages[index]
    if (message?.role === 'assistant') return !hasRenderableAssistantProse(message)
    if (message?.role === 'user') return true
  }
  return false
}

export function isCleanConversationTerminalEventType(
  eventType: string | null | undefined,
): boolean {
  return eventType === 'pipeline_end'
    || eventType === 'pipeline_complete'
    || eventType === 'pipeline_status_update'
}

export function collectComparableAssistantText(
  message: ChatMessage | null | undefined,
): string {
  if (!message || message.role !== 'assistant') return ''
  const blockText = (Array.isArray(message.blocks) ? message.blocks : [])
    .filter((block) => block?.type === 'content')
    .map((block) => {
      const content = (block as { content?: unknown }).content
      return typeof content === 'string' ? content : ''
    })
    .join('')
  const visibleText = blockText || normalizeContent(message.content ?? '')
  return visibleText.replace(/\s+/g, ' ').trim()
}

export function findLastAssistantMessage(messages: ChatMessage[]): ChatMessage | null {
  for (let index = messages.length - 1; index >= 0; index -= 1) {
    if (messages[index]?.role === 'assistant') return messages[index]
  }
  return null
}

export function hasIncompleteTerminalProjectionWithEqualRecoveredText(
  localMessages: ChatMessage[],
  recoveredMessages: ChatMessage[],
): boolean {
  const localAssistant = findLastAssistantMessage(localMessages)
  const recoveredAssistant = findLastAssistantMessage(recoveredMessages)
  if (!localAssistant || !recoveredAssistant || recoveredAssistant.isStreaming === true) return false

  const projection = localAssistant.metadata?.current_turn_projection
  const isUncommittedFinalizingProjection =
    projection?.state === 'finalizing' && projection.committed !== true
  if (!isUncommittedFinalizingProjection) return false

  const localText = collectComparableAssistantText(localAssistant)
  const recoveredText = collectComparableAssistantText(recoveredAssistant)
  return localText.length > 0 && recoveredText === localText
}

export function hasUncommittedFinalizingProjection(messages: ChatMessage[]): boolean {
  return messages.some((message) => {
    if (message?.role !== 'assistant') return false
    const projection = message.metadata?.current_turn_projection
    return projection?.state === 'finalizing' && projection.committed !== true
  })
}

export function hasUnstableLocalHistoryProjection(messages: ChatMessage[]): boolean {
  return messages.some((message) => {
    if (message?.role !== 'assistant') return false
    if (message.isStreaming === true) return true

    const metadata = message.metadata && typeof message.metadata === 'object'
      ? message.metadata as Record<string, unknown>
      : {}
    const finality = metadata.assistant_response_finality
    if (finality && typeof finality === 'object' && !Array.isArray(finality)) {
      const finalityState = String((finality as Record<string, unknown>).state || '').trim().toLowerCase()
      if (finalityState === 'provisional') return true
    }

    const projection = metadata.current_turn_projection
    if (projection && typeof projection === 'object' && !Array.isArray(projection)) {
      const projectionRecord = projection as Record<string, unknown>
      const projectionState = String(projectionRecord.state || '').trim().toLowerCase()
      if (
        projectionRecord.committed !== true
        && ['streaming', 'steering_applied', 'finalizing', 'recovering', 'hitl'].includes(projectionState)
      ) {
        return true
      }
    }
    return false
  })
}

function normalizeRuntimeDiagnosticText(value: unknown): string {
  return typeof value === 'string' ? value.trim() : ''
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === 'object' && !Array.isArray(value)
}

function stableSerialize(value: unknown): string {
  if (value === null || value === undefined) return ''
  if (typeof value !== 'object') return String(value)
  if (Array.isArray(value)) return `[${value.map(stableSerialize).join(',')}]`
  return `{${Object.entries(value as Record<string, unknown>)
    .sort(([left], [right]) => left.localeCompare(right))
    .map(([key, entry]) => `${key}:${stableSerialize(entry)}`)
    .join(',')}}`
}

function isPipelineInterruptedBlock(block: ChatBlock | null | undefined): boolean {
  return Boolean(
    block &&
    block.type === 'api_response' &&
    (block as unknown as { variant?: unknown }).variant === 'pipeline_interrupted'
  )
}

const RESTART_TRANSIENT_MESSAGE = 'System restart is in progress. Please retry shortly.'

function isPrimaryChatRestartTransientError(block: ChatBlock | null | undefined): boolean {
  if (!block || block.type !== 'error') return false
  const value = block as unknown as Record<string, unknown>
  return value.source === 'primary_chat_stream'
    && value.content === RESTART_TRANSIENT_MESSAGE
}

function isAuthoritativeCompletedRestartSuccessor(
  message: ChatMessage | null | undefined,
): boolean {
  if (!message || message.role !== 'assistant' || !isRecord(message.metadata)) return false
  const metadata = message.metadata as Record<string, unknown>
  if (
    metadata.request_source !== 'restart_continuation'
    || !resolveTraceIdentityFromUnknown({ metadata: message.metadata })?.executionId
  ) {
    return false
  }

  const finality = isRecord(metadata.assistant_response_finality)
    ? metadata.assistant_response_finality
    : null
  if (
    !finality
    || finality.state !== 'final'
    || finality.terminal !== true
    || finality.semantic_final !== true
    || finality.durable_checkpoint !== true
  ) {
    return false
  }

  const projection = isRecord(metadata.current_turn_projection)
    ? metadata.current_turn_projection
    : null
  return Boolean(
    projection
    && projection.state === 'committed'
    && projection.committed === true
    && projection.durable_authority === 'canonical_turn_transcript'
  )
}

export function resolveRuntimeErrorBlockFingerprint(
  block: ChatBlock | null | undefined,
): string | null {
  if (!block || block.type !== 'error') return null
  const content = normalizeRuntimeDiagnosticText((block as { content?: unknown }).content)
  if (!content) return null
  const errorType = normalizeRuntimeDiagnosticText((block as { errorType?: unknown }).errorType)
  const traceback = normalizeRuntimeDiagnosticText((block as { traceback?: unknown }).traceback)
  return ['error', content, errorType, traceback].join('\u241f')
}

export function resolveRuntimeInterruptionBlockFingerprint(
  block: ChatBlock | null | undefined,
): string | null {
  if (!isPipelineInterruptedBlock(block)) return null
  const value = block as unknown as Record<string, unknown>
  return [
    'pipeline_interrupted',
    normalizeRuntimeDiagnosticText(value.reason_category),
    normalizeRuntimeDiagnosticText(value.reason),
    normalizeRuntimeDiagnosticText(value.title),
    normalizeRuntimeDiagnosticText(value.interrupted_message),
    stableSerialize(value.error_info),
    stableSerialize(value.result),
  ].join('\u241f')
}

export function resolveRuntimeDiagnosticBlockFingerprint(
  block: ChatBlock | null | undefined,
): string | null {
  return resolveRuntimeErrorBlockFingerprint(block) || resolveRuntimeInterruptionBlockFingerprint(block)
}

function resolveRuntimeDiagnosticBlockTimestamp(block: ChatBlock | null | undefined): string {
  if (!block) return new Date().toISOString()
  const timestamp = normalizeRuntimeDiagnosticText((block as { timestamp?: unknown }).timestamp)
  return timestamp || new Date().toISOString()
}

export function collectAssistantRuntimeDiagnosticBlocks(
  messages: Array<Partial<ChatMessage> | null | undefined>,
): ChatBlock[] {
  const seen = new Set<string>()
  const diagnosticBlocks: ChatBlock[] = []

  messages.forEach((message) => {
    if (message?.role !== 'assistant') return
    const blocks = Array.isArray(message.blocks) ? message.blocks : []
    blocks.forEach((block) => {
      const fingerprint = resolveRuntimeDiagnosticBlockFingerprint(block)
      if (!fingerprint || seen.has(fingerprint)) return
      seen.add(fingerprint)
      diagnosticBlocks.push(block)
    })
  })

  return diagnosticBlocks
}

export function collectAssistantRuntimeErrorBlocks(
  messages: Array<Partial<ChatMessage> | null | undefined>,
): ChatBlock[] {
  return collectAssistantRuntimeDiagnosticBlocks(messages).filter(
    (block) => block.type === 'error'
  )
}

interface AssistantRuntimeDiagnosticEntry {
  message: ChatMessage
  messageIndex: number
  blocks: ChatBlock[]
}

function collectAssistantRuntimeDiagnosticEntries(
  messages: ChatMessage[],
): AssistantRuntimeDiagnosticEntry[] {
  return messages.flatMap((message, messageIndex) => {
    if (message?.role !== 'assistant') return []
    const blocks = Array.isArray(message.blocks) ? message.blocks : []
    const seen = new Set<string>()
    const diagnostics = blocks.filter((block) => {
      const fingerprint = resolveRuntimeDiagnosticBlockFingerprint(block)
      if (!fingerprint || seen.has(fingerprint)) return false
      seen.add(fingerprint)
      return true
    })
    return diagnostics.length > 0 ? [{ message, messageIndex, blocks: diagnostics }] : []
  })
}

function resolveMessageIdentityKeys(message: ChatMessage | null | undefined): string[] {
  if (!message) return []
  const keys = new Set<string>()
  const messageId = normalizeRuntimeDiagnosticText(message.message_id)
  if (messageId) keys.add(`message:${messageId}`)

  const traceIdentity = resolveTraceIdentityFromUnknown({ metadata: message.metadata })
  if (traceIdentity?.executionId) keys.add(`execution:${traceIdentity.executionId}`)
  if (traceIdentity?.turnId) keys.add(`turn:${traceIdentity.turnId}`)
  if (traceIdentity?.key) keys.add(`trace:${traceIdentity.key}`)

  return [...keys]
}

function normalizeComparableMessageContent(value: unknown): string {
  if (typeof value === 'string') return value.trim().replace(/\s+/g, ' ')
  if (Array.isArray(value)) {
    return value
      .map((entry) => {
        if (!isRecord(entry)) return ''
        return normalizeRuntimeDiagnosticText(entry.text || entry.content)
      })
      .filter(Boolean)
      .join(' ')
      .trim()
      .replace(/\s+/g, ' ')
  }
  if (isRecord(value)) {
    return normalizeRuntimeDiagnosticText(value.text || value.content).replace(/\s+/g, ' ')
  }
  return ''
}

function findPreviousUserMessage(
  messages: ChatMessage[],
  beforeIndex: number,
): ChatMessage | null {
  for (let index = beforeIndex - 1; index >= 0; index -= 1) {
    if (messages[index]?.role === 'user') return messages[index]
  }
  return null
}

function hasSameDurableUserTurnIdentity(
  localMessages: ChatMessage[],
  localMessageIndex: number,
  recoveredMessages: ChatMessage[],
  recoveredMessageIndex: number,
): boolean {
  const localUser = findPreviousUserMessage(localMessages, localMessageIndex)
  const recoveredUser = findPreviousUserMessage(recoveredMessages, recoveredMessageIndex)
  if (!localUser || !recoveredUser) return false

  const localUserId = normalizeRuntimeDiagnosticText(localUser.message_id)
  const recoveredUserId = normalizeRuntimeDiagnosticText(recoveredUser.message_id)
  if (localUserId && recoveredUserId && localUserId === recoveredUserId) return true

  const localTurnId = resolveTraceIdentityFromUnknown({ metadata: localUser.metadata })?.turnId
  const recoveredTurnId = resolveTraceIdentityFromUnknown({ metadata: recoveredUser.metadata })?.turnId
  return Boolean(localTurnId && recoveredTurnId && localTurnId === recoveredTurnId)
}

function findAuthoritativeCompletedRestartSuccessorIndex(
  entry: AssistantRuntimeDiagnosticEntry,
  localMessages: ChatMessage[],
  recoveredMessages: ChatMessage[],
): number | null {
  const localExecutionId = resolveTraceIdentityFromUnknown({
    metadata: entry.message.metadata,
  })?.executionId

  for (let index = recoveredMessages.length - 1; index >= 0; index -= 1) {
    const candidate = recoveredMessages[index]
    if (!isAuthoritativeCompletedRestartSuccessor(candidate)) continue

    const metadata = candidate.metadata as Record<string, unknown>
    if (
      localExecutionId
      && normalizeRuntimeDiagnosticText(metadata.recovery_source_execution_id)
        === localExecutionId
    ) {
      return index
    }

    if (
      hasSameDurableUserTurnIdentity(
        localMessages,
        entry.messageIndex,
        recoveredMessages,
        index,
      )
    ) {
      return index
    }
  }

  return null
}

function findRecoveredAssistantByUserAnchor(
  localMessages: ChatMessage[],
  localMessageIndex: number,
  recoveredMessages: ChatMessage[],
): number | null {
  const localUser = findPreviousUserMessage(localMessages, localMessageIndex)
  if (!localUser) return null
  const localUserId = normalizeRuntimeDiagnosticText(localUser.message_id)
  const localUserContent = normalizeComparableMessageContent(localUser.content)

  let recoveredUserIndex = -1
  for (let index = recoveredMessages.length - 1; index >= 0; index -= 1) {
    const candidate = recoveredMessages[index]
    if (candidate?.role !== 'user') continue
    const candidateId = normalizeRuntimeDiagnosticText(candidate.message_id)
    const candidateContent = normalizeComparableMessageContent(candidate.content)
    if (
      (localUserId && candidateId === localUserId) ||
      (localUserContent && candidateContent === localUserContent)
    ) {
      recoveredUserIndex = index
      break
    }
  }
  if (recoveredUserIndex < 0) return null

  let targetIndex: number | null = null
  for (let index = recoveredUserIndex + 1; index < recoveredMessages.length; index += 1) {
    const candidate = recoveredMessages[index]
    if (candidate?.role === 'user') break
    if (candidate?.role === 'assistant') targetIndex = index
  }
  return targetIndex
}

function findRecoveredUserByDurableIdentity(
  localMessages: ChatMessage[],
  localMessageIndex: number,
  recoveredMessages: ChatMessage[],
): number | null {
  const localUser = findPreviousUserMessage(localMessages, localMessageIndex)
  if (!localUser) return null

  const localUserId = normalizeRuntimeDiagnosticText(localUser.message_id)
  const localTurnId = resolveTraceIdentityFromUnknown({ metadata: localUser.metadata })?.turnId
  if (!localUserId && !localTurnId) return null

  for (let index = recoveredMessages.length - 1; index >= 0; index -= 1) {
    const candidate = recoveredMessages[index]
    if (candidate?.role !== 'user') continue
    const candidateUserId = normalizeRuntimeDiagnosticText(candidate.message_id)
    const candidateTurnId = resolveTraceIdentityFromUnknown({ metadata: candidate.metadata })?.turnId
    if (
      (localUserId && candidateUserId === localUserId)
      || (localTurnId && candidateTurnId === localTurnId)
    ) {
      return index
    }
  }

  return null
}

function resolveTimestampMillis(value: unknown): number | null {
  const normalized = normalizeRuntimeDiagnosticText(value)
  if (!normalized) return null
  const parsed = Date.parse(normalized)
  return Number.isFinite(parsed) ? parsed : null
}

function findRecoveredDiagnosticInsertionIndex(
  entry: AssistantRuntimeDiagnosticEntry,
  localMessages: ChatMessage[],
  recoveredMessages: ChatMessage[],
  blocks: ChatBlock[],
): number {
  const durableUserIndex = findRecoveredUserByDurableIdentity(
    localMessages,
    entry.messageIndex,
    recoveredMessages,
  )
  if (durableUserIndex !== null) {
    return durableUserIndex + 1
  }

  const diagnosticTimestamp = resolveTimestampMillis(
    (blocks[0] as unknown as { timestamp?: unknown } | undefined)?.timestamp
      || entry.message.timestamp,
  )
  if (diagnosticTimestamp === null) return recoveredMessages.length

  const laterMessageIndex = recoveredMessages.findIndex((message) => {
    const messageTimestamp = resolveTimestampMillis(message?.timestamp)
    return messageTimestamp !== null && messageTimestamp > diagnosticTimestamp
  })
  return laterMessageIndex >= 0 ? laterMessageIndex : recoveredMessages.length
}

function findRecoveredDiagnosticTargetIndex(
  entry: AssistantRuntimeDiagnosticEntry,
  localMessages: ChatMessage[],
  recoveredMessages: ChatMessage[],
): number | null {
  const localTraceIdentity = resolveTraceIdentityFromUnknown({ metadata: entry.message.metadata })
  const localExecutionId = localTraceIdentity?.executionId
  if (localExecutionId) {
    for (let index = recoveredMessages.length - 1; index >= 0; index -= 1) {
      const candidate = recoveredMessages[index]
      if (candidate?.role !== 'assistant') continue
      const candidateTraceIdentity = resolveTraceIdentityFromUnknown({ metadata: candidate.metadata })
      if (candidateTraceIdentity?.executionId === localExecutionId) return index
    }
    return null
  }

  const localIdentityKeys = new Set(resolveMessageIdentityKeys(entry.message))
  if (localIdentityKeys.size > 0) {
    for (let index = recoveredMessages.length - 1; index >= 0; index -= 1) {
      const candidate = recoveredMessages[index]
      if (candidate?.role !== 'assistant') continue
      if (resolveMessageIdentityKeys(candidate).some((key) => localIdentityKeys.has(key))) {
        return index
      }
    }
  }

  const anchoredTarget = findRecoveredAssistantByUserAnchor(
    localMessages,
    entry.messageIndex,
    recoveredMessages,
  )
  if (anchoredTarget !== null) return anchoredTarget

  const localAssistantCount = localMessages.filter((message) => message?.role === 'assistant').length
  const recoveredAssistantIndexes = recoveredMessages.flatMap((message, index) => (
    message?.role === 'assistant' ? [index] : []
  ))
  if (localAssistantCount === 1 && recoveredAssistantIndexes.length === 1) {
    return recoveredAssistantIndexes[0]
  }

  return null
}

function mergeDiagnosticBlocks(
  existingBlocks: ChatBlock[],
  incomingBlocks: ChatBlock[],
): ChatBlock[] {
  const existingFingerprints = new Set(
    existingBlocks
      .map(resolveRuntimeDiagnosticBlockFingerprint)
      .filter((fingerprint): fingerprint is string => Boolean(fingerprint))
  )
  const missingBlocks = incomingBlocks.filter((block) => {
    const fingerprint = resolveRuntimeDiagnosticBlockFingerprint(block)
    if (!fingerprint || existingFingerprints.has(fingerprint)) return false
    existingFingerprints.add(fingerprint)
    return true
  })
  if (missingBlocks.length === 0) return existingBlocks

  const missingErrors = missingBlocks.filter((block) => block.type === 'error')
  const missingInterruptions = missingBlocks.filter(isPipelineInterruptedBlock)
  const firstInterruptionIndex = existingBlocks.findIndex(isPipelineInterruptedBlock)
  const blocksWithErrors = firstInterruptionIndex >= 0 && missingErrors.length > 0
    ? [
        ...existingBlocks.slice(0, firstInterruptionIndex),
        ...missingErrors,
        ...existingBlocks.slice(firstInterruptionIndex),
      ]
    : [...existingBlocks, ...missingErrors]

  return [...blocksWithErrors, ...missingInterruptions]
}

// Recovered server history remains the transcript authority, while local runtime
// errors and interruption receipts are diagnostic evidence. Reconcile only those
// diagnostics back onto their identity-matched assistant turn so refresh/recovery
// cannot replace a specific failure with a generic interrupted presentation.
export function mergeLocalRuntimeDiagnosticsIntoRecoveredHistory(
  localMessages: ChatMessage[],
  recoveredMessages: ChatMessage[],
): ChatMessage[] {
  const localDiagnosticEntries = collectAssistantRuntimeDiagnosticEntries(localMessages)
  if (localDiagnosticEntries.length === 0 || recoveredMessages.length === 0) {
    return recoveredMessages
  }

  let nextMessages = recoveredMessages
  let changed = false

  localDiagnosticEntries.forEach((entry) => {
    const restartSuccessorIndex = entry.blocks.some(isPrimaryChatRestartTransientError)
      ? findAuthoritativeCompletedRestartSuccessorIndex(
          entry,
          localMessages,
          nextMessages,
        )
      : null
    const incomingBlocks = restartSuccessorIndex === null
      ? entry.blocks
      : entry.blocks.filter((block) => !isPrimaryChatRestartTransientError(block))
    if (incomingBlocks.length === 0) return

    const targetIndex = findRecoveredDiagnosticTargetIndex(entry, localMessages, nextMessages)
    if (targetIndex === null) {
      const existingFingerprints = new Set(
        collectAssistantRuntimeDiagnosticBlocks(nextMessages)
          .map(resolveRuntimeDiagnosticBlockFingerprint)
          .filter((fingerprint): fingerprint is string => Boolean(fingerprint))
      )
      const missingBlocks = incomingBlocks.filter((block) => {
        const fingerprint = resolveRuntimeDiagnosticBlockFingerprint(block)
        return Boolean(fingerprint && !existingFingerprints.has(fingerprint))
      })
      if (missingBlocks.length === 0) return
      const diagnosticMessage: ChatMessage = {
        role: 'assistant',
        content: '',
        timestamp: resolveRuntimeDiagnosticBlockTimestamp(missingBlocks[0]),
        metadata: entry.message.metadata,
        blocks: mergeDiagnosticBlocks([], missingBlocks),
      }
      const insertionIndex = findRecoveredDiagnosticInsertionIndex(
        entry,
        localMessages,
        nextMessages,
        missingBlocks,
      )
      nextMessages = [
        ...nextMessages.slice(0, insertionIndex),
        diagnosticMessage,
        ...nextMessages.slice(insertionIndex),
      ]
      changed = true
      return
    }

    const targetMessage = nextMessages[targetIndex]
    const existingBlocks = Array.isArray(targetMessage.blocks) ? targetMessage.blocks : []
    const mergedBlocks = mergeDiagnosticBlocks(existingBlocks, incomingBlocks)
    if (mergedBlocks === existingBlocks) return

    nextMessages = [
      ...nextMessages.slice(0, targetIndex),
      {
        ...targetMessage,
        blocks: mergedBlocks,
      },
      ...nextMessages.slice(targetIndex + 1),
    ]
    changed = true
  })

  return changed ? nextMessages : recoveredMessages
}

export function mergeLocalRuntimeErrorsIntoRecoveredHistory(
  localMessages: ChatMessage[],
  recoveredMessages: ChatMessage[],
): ChatMessage[] {
  return mergeLocalRuntimeDiagnosticsIntoRecoveredHistory(localMessages, recoveredMessages)
}
