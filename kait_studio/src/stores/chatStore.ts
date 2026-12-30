/**
 * Chat Store - AI Copilot 채팅 상태 관리
 *
 * sessionId: 현재 Active 세션 ID (모든 채팅 모드에서 공유)
 * - ChatPanel, ChatMini, ChatFull 간 전환 시 세션 유지
 *
 * pendingMessages: AI 응답 중 사용자가 보낸 메시지 큐
 * - 세션 히스토리에는 즉시 Save되지만, AI 호출은 현재 응답 Done 후
 * - AI 응답 Done 시 큐에 메시지가 있으면 마지막 메시지 기준으로 자동 응답
 */
import type { StateCreator } from 'zustand'
import type { SessionPlanningProjection } from '../api/conversationCorpus.contract'
import type {
  ChatSubscriptionStatus,
  TriggerDeliveryStatus,
  TriggerExecutionStatus,
} from '../types/subscriptions'
import { isCorpusToolName } from '../utils/corpusTool'
import { areChatPayloadsEqual, stableComparablePayloadSignature } from '../utils/chatComparablePayload'
import { reconcileChatBlockReferences } from '../utils/chatBlockIdentity'
import { resolveTraceIdentityFromUnknown } from '../components/chat/contracts/traceIdentity'
import { isSessionCompactionBoundaryMessage } from '../components/chat/utils/sessionCompaction'

import { selectFresherSessionPlanningProjection } from '../components/chat/core/session/sessionPlanningProjectionFreshness'

// ============================================
// Types
// ============================================

export interface ChatMessage {
  role: 'user' | 'assistant' | 'system'
  content?: unknown
  isStreaming?: boolean
  [key: string]: unknown
}

export type ChatSubscriptionSource = 'chat' | 'voice' | 'trigger' | (string & {})
export type ChatSubscriptionTranscriptOwner = 'chat' | 'activity'

export interface ChatSubscription {
  sessionKey: string
  sessionId: string | null
  sessionName?: string | null
  aiInstanceId: string
  aiName?: string
  profileImageUrl?: string | null
  source?: ChatSubscriptionSource
  triggerId?: string
  executionId?: string
  eventsUrl?: string | null
  statusUrl?: string | null
  transcriptOwner?: ChatSubscriptionTranscriptOwner
  status: ChatSubscriptionStatus
  executionStatus?: TriggerExecutionStatus
  deliveryStatus?: TriggerDeliveryStatus
  messageCount?: number
  notify: boolean
  lastUpdatedAt: number
}

export interface PendingMessagePayload {
  content?: string
  aiId?: string
  sessionId?: string | null
  sessionKey?: string
  messagePayload?: string | unknown[]
  nonMediaAttachments?: unknown[]
  [key: string]: unknown
}

export interface ChatSessionOpenRequest {
  requestId: number
  sessionKey: string
  sessionId: string | null
  aiInstanceId?: string
  aiName?: string | null
  profileImageUrl?: string | null
}

export interface ChatState {
  sessionId: string | null
  activeSessionKey: string
  sessionSyncVersion: number
  lastSessionSyncEventType: string | null
  lastSessionSyncEventData: unknown | null
  chatMessages: ChatMessage[]
  chatLoading: boolean
  pendingMessages: PendingMessagePayload[]
  chatInputDraft: string
  chatMessagesBySession: Record<string, ChatMessage[]>
  chatLoadingBySession: Record<string, boolean>
  pendingMessagesBySession: Record<string, PendingMessagePayload[]>
  chatInputDraftBySession: Record<string, string>
  sessionPlanningProjections: Record<string, SessionPlanningProjection>
  chatSubscriptions: Record<string, ChatSubscription>
  chatSubscriptionOrder: string[]
  chatSessionOpenRequest: ChatSessionOpenRequest | null
  sessionBucketRecency: string[]
}

export interface ChatActions {
  setSessionId: (id: string | null) => void
  setActiveSessionKey: (sessionKey: string) => void
  requestChatSessionOpen: (payload: {
    sessionKey: string
    sessionId?: string | null
    aiInstanceId?: string | null
    aiName?: string | null
    profileImageUrl?: string | null
  }) => void
  clearSessionId: () => void
  markSessionSync: (eventType?: string, _data?: unknown) => void
  setSessionPlanningProjection: (sessionId: string | null | undefined, projection: SessionPlanningProjection | null | undefined) => void
  clearSessionPlanningProjection: (sessionId: string | null | undefined) => void
  migrateSessionKey: (fromKey: string, toKey: string) => void
  setChatInputDraft: (draft: string, sessionKey?: string | null) => void
  clearChatInputDraft: (sessionKey?: string | null) => void
  setChatMessages: (messages: ChatMessage[], sessionKey?: string | null) => void
  addChatMessage: (message: ChatMessage, sessionKey?: string | null) => void
  updateLastChatMessage: (updater: Partial<ChatMessage> | ((msg: ChatMessage) => Partial<ChatMessage>), sessionKey?: string | null) => void
  setChatLoading: (loading: boolean, sessionKey?: string | null) => void
  popChatMessages: (count?: number, sessionKey?: string | null) => void
  clearChat: (sessionKey?: string | null) => void
  updateChatMessage: (index: number, updater: Partial<ChatMessage> | ((msg: ChatMessage) => Partial<ChatMessage>), sessionKey?: string | null) => void
  removeChatMessage: (index: number, sessionKey?: string | null) => void
  addPendingMessage: (payload: PendingMessagePayload, sessionKey?: string | null) => void
  consumePendingMessages: (
    sessionKey?: string | null,
    retain?: (payload: PendingMessagePayload) => boolean
  ) => PendingMessagePayload[]

  consumePendingMessagesThrough: (
    payload: PendingMessagePayload,
    sessionKey?: string | null,
    mode?: 'exact'
  ) => PendingMessagePayload[]
  clearPendingMessages: (sessionKey?: string | null) => void
  hasPendingMessages: (sessionKey?: string | null) => boolean
  subscribeChatSession: (
    payload: Omit<ChatSubscription, 'status' | 'notify' | 'lastUpdatedAt'> & {
      status?: ChatSubscriptionStatus
      notify?: boolean
    }
  ) => void
  unsubscribeChatSession: (sessionKey: string) => void
  updateChatSubscriptionStatus: (
    sessionKey: string,
    status: ChatSubscriptionStatus,
    options?: { notify?: boolean }
  ) => void
  markChatSubscriptionSeen: (sessionKey: string) => void
  migrateChatSubscriptionKey: (fromKey: string, toKey: string) => void
}

export type ChatStore = ChatState & ChatActions

// ============================================
// Slice Creator
// ============================================

const DEFAULT_SESSION_KEY = 'default'

const STYLED_ASSISTANT_BLOCK_TYPES = new Set([
  'content',
  'visual_block',
  'hitl_request',
  'error',
])

const TOOL_CALL_RENDERABLE_OUTPUT_TYPES = new Set([
  'artifact',
  'image',
  'video',
  'audio',
  'terminal',
  'command',
  'filesystem',
  'corpus',
  'fetch',
])

const TOOL_CALL_RENDERABLE_NAMES = new Set([
  'edit_file',
  'write_file',
  'delete_file',
  'move_file',
  'copy_file',
  'terminal',
  'shell',
  'create_artifact',
  'update_artifact',
  'ai_profile',
])

const ACTIVE_CHAT_SUBSCRIPTION_STATUSES = new Set<TriggerExecutionStatus>([
  'streaming',
  'hitl',
  'completed',
  'error',
])

function resolveNextExecutionStatus(
  status: ChatSubscriptionStatus,
  explicitExecutionStatus?: TriggerExecutionStatus
): TriggerExecutionStatus | undefined {
  if (explicitExecutionStatus !== undefined) {
    return explicitExecutionStatus
  }
  if (status === 'idle') {
    return undefined
  }
  return ACTIVE_CHAT_SUBSCRIPTION_STATUSES.has(status as TriggerExecutionStatus)
    ? status as TriggerExecutionStatus
    : undefined
}

function isDeliveryStatusCompatibleWithRuntime(
  status: ChatSubscriptionStatus,
  executionStatus: TriggerExecutionStatus | undefined,
  deliveryStatus: TriggerDeliveryStatus | undefined
): boolean {
  if (!deliveryStatus) return true
  if (status === 'idle') return false

  if (deliveryStatus === 'pending') {
    return (
      status === 'streaming' ||
      status === 'hitl' ||
      status === 'completed' ||
      executionStatus === 'queued' ||
      executionStatus === 'streaming' ||
      executionStatus === 'hitl' ||
      executionStatus === 'completed'
    )
  }
  if (deliveryStatus === 'persisted') {
    return status === 'completed' || executionStatus === 'completed'
  }
  return status === 'error' || executionStatus === 'error'
}

const normalizeOptionalText = (value: unknown): string => (
  typeof value === 'string' ? value.trim() : ''
)

const pickNonEmptyText = (...values: unknown[]): string | null => {
  for (const value of values) {
    const normalized = normalizeOptionalText(value)
    if (normalized) return normalized
  }
  return null
}

const hasOwn = (record: object, key: PropertyKey): boolean => (
  Object.prototype.hasOwnProperty.call(record, key)
)

const resolvePayloadText = (value: unknown): string | undefined => (
  normalizeOptionalText(value) || undefined
)

const resolvePayloadNullableText = (value: unknown): string | null => (
  normalizeOptionalText(value) || null
)

const hasMeaningfulContent = (content: unknown): boolean => {
  if (typeof content === 'string') return content.trim().length > 0
  if (Array.isArray(content)) {
    return content.some((part) => {
      if (typeof part === 'string') return part.trim().length > 0
      if (!part || typeof part !== 'object') return false
      const type = String((part as { type?: unknown }).type || '')
      if (type && type !== 'text') return true
      const text = (part as { text?: unknown }).text
      return typeof text === 'string' && text.trim().length > 0
    })
  }
  return Boolean(content)
}

const hasMeaningfulBlocks = (blocks: unknown): boolean => {
  if (!Array.isArray(blocks) || blocks.length === 0) return false
  return blocks.some((block) => {
    if (!block || typeof block !== 'object') return false
    const type = String((block as { type?: unknown }).type || '')
    if (!type) return false

    if (type === 'content') {
      const content = (block as { content?: unknown }).content
      return typeof content === 'string' ? content.trim().length > 0 : Boolean(content)
    }

    if (STYLED_ASSISTANT_BLOCK_TYPES.has(type)) return true

    if (type === 'tool_call') {
      const outputType = String((block as { outputType?: unknown }).outputType || '')
      const toolName = String((block as { toolName?: unknown }).toolName || '').toLowerCase()
      if (TOOL_CALL_RENDERABLE_OUTPUT_TYPES.has(outputType)) return true
      if (isCorpusToolName(toolName)) return true
      if (
        toolName &&
        (TOOL_CALL_RENDERABLE_NAMES.has(toolName) ||
          toolName.includes('search') ||
          toolName.includes('fetch'))
      ) {
        return true
      }
      return false
    }

    if (type === 'native_tool_call') {
      const toolName = String((block as { toolName?: unknown }).toolName || '')
      return toolName === 'google_search' || toolName === 'code_execution'
    }

    const content = (block as { content?: unknown }).content
    if (typeof content === 'string' && content.trim().length > 0) return true
    return false
  })
}

const isEmptyAssistantPlaceholder = (message: ChatMessage): boolean => {
  if (!message || message.role !== 'assistant') return false
  const messageId = typeof (message as { message_id?: unknown }).message_id === 'string'
    ? String((message as { message_id?: unknown }).message_id).trim()
    : ''
  const hasPersistedIdentity = messageId.length > 0
  if (hasPersistedIdentity && !message.isStreaming) return false
  if (hasMeaningfulContent(message.content)) return false
  if (hasMeaningfulBlocks((message as { blocks?: unknown }).blocks)) return false
  return true
}

const trimTrailingAssistantPlaceholders = (messages: ChatMessage[]): ChatMessage[] => {
  if (!Array.isArray(messages) || messages.length === 0) return []
  let end = messages.length
  while (end > 0) {
    const tail = messages[end - 1]
    if (!isEmptyAssistantPlaceholder(tail)) break
    end -= 1
  }
  return end === messages.length ? messages : messages.slice(0, end)
}

const resolveSessionKey = (
  get: () => ChatStore,
  sessionKey?: string | null
): string => {
  if (sessionKey) return sessionKey
  return get().activeSessionKey || get().sessionId || DEFAULT_SESSION_KEY
}

const hasSessionBucketState = (
  state: Pick<
    ChatStore,
    | 'chatMessagesBySession'
    | 'chatLoadingBySession'
    | 'pendingMessagesBySession'
    | 'chatInputDraftBySession'
    | 'chatSubscriptions'
  >,
  sessionKey: string | null | undefined
): boolean => {
  if (!sessionKey) return false
  if ((state.chatMessagesBySession[sessionKey] || []).length > 0) return true
  if (state.chatLoadingBySession[sessionKey]) return true
  if ((state.pendingMessagesBySession[sessionKey] || []).length > 0) return true
  if ((state.chatInputDraftBySession[sessionKey] || '').length > 0) return true
  if (state.chatSubscriptions[sessionKey]) return true
  return false
}

// Session message buckets are heavy (full history pages incl. tool payloads), so only
// the most recently activated sessions keep a resident bucket. Evicted sessions
// re-hydrate from the server on the next visit: hydrateSessionMessagesIfNeeded only
// skips the fetch when a non-empty local bucket exists.
export const MAX_RETAINED_SESSION_MESSAGE_BUCKETS = 8

type SessionBucketEvictionState = Pick<
  ChatStore,
  'sessionId' | 'sessionBucketRecency' | 'pendingMessagesBySession' | 'chatSubscriptions'
>

const applySessionBucketEviction = (
  state: SessionBucketEvictionState,
  activatedKey: string,
  messagesBySession: Record<string, ChatMessage[]>,
  loadingBySession: Record<string, boolean>,
  extraProtectedKeys: readonly (string | null | undefined)[] = []
): {
  sessionBucketRecency: string[]
  chatMessagesBySession: Record<string, ChatMessage[]>
  chatLoadingBySession: Record<string, boolean>
  evicted: boolean
} => {
  const orderedKeys = [activatedKey, ...state.sessionBucketRecency.filter((key) => key !== activatedKey)]
  const knownKeys = new Set(orderedKeys)
  // Buckets written without an activation (e.g. background subscription deliveries)
  // are appended as oldest so they still age out once unprotected.
  for (const key of Object.keys(messagesBySession)) {
    if (!knownKeys.has(key)) orderedKeys.push(key)
  }

  const protectedKeys = new Set<string>([activatedKey])
  if (state.sessionId) protectedKeys.add(state.sessionId)
  for (const key of extraProtectedKeys) {
    if (key) protectedKeys.add(key)
  }
  const isProtectedKey = (key: string): boolean =>
    protectedKeys.has(key) ||
    Boolean(state.chatSubscriptions[key]) ||
    (state.pendingMessagesBySession[key] || []).length > 0 ||
    Boolean(loadingBySession[key])

  let nextMessagesBySession = messagesBySession
  let nextLoadingBySession = loadingBySession
  let retainedBucketCount = 0
  let evicted = false

  for (const key of orderedKeys) {
    if (!Object.prototype.hasOwnProperty.call(messagesBySession, key)) continue
    if (isProtectedKey(key) || retainedBucketCount < MAX_RETAINED_SESSION_MESSAGE_BUCKETS) {
      retainedBucketCount += 1
      continue
    }
    if (!evicted) {
      nextMessagesBySession = { ...messagesBySession }
      nextLoadingBySession = { ...loadingBySession }
      evicted = true
    }
    delete nextMessagesBySession[key]
    delete nextLoadingBySession[key]
  }

  const nextRecency = orderedKeys.filter(
    (key) => key === activatedKey || Object.prototype.hasOwnProperty.call(nextMessagesBySession, key)
  )
  const recencyUnchanged =
    nextRecency.length === state.sessionBucketRecency.length &&
    nextRecency.every((key, index) => state.sessionBucketRecency[index] === key)

  return {
    sessionBucketRecency: recencyUnchanged ? state.sessionBucketRecency : nextRecency,
    chatMessagesBySession: nextMessagesBySession,
    chatLoadingBySession: nextLoadingBySession,
    evicted,
  }
}

const resolveVisibleSessionKeyForSessionId = (
  state: Pick<
    ChatStore,
    | 'activeSessionKey'
    | 'chatMessagesBySession'
    | 'chatLoadingBySession'
    | 'pendingMessagesBySession'
    | 'chatInputDraftBySession'
    | 'chatSubscriptions'
  >,
  sessionId: string
): string => {
  const currentActiveKey = typeof state.activeSessionKey === 'string'
    ? state.activeSessionKey.trim()
    : ''
  if (
    currentActiveKey &&
    currentActiveKey !== sessionId &&
    hasSessionBucketState(state, currentActiveKey)
  ) {
    return currentActiveKey
  }
  return sessionId
}

const isRecord = (value: unknown): value is Record<string, unknown> =>
  typeof value === 'object' && value !== null && !Array.isArray(value)

const stableSignature = (value: unknown): string => {
  return stableComparablePayloadSignature(value)
}

const stripVolatileCurrentTurnProjectionMetadata = (metadata: unknown): unknown => {
  if (!isRecord(metadata)) return metadata
  const projection = metadata.current_turn_projection
  if (!isRecord(projection)) return metadata
  if (!hasOwn(projection, 'updated_at')) return metadata

  const stableProjection = { ...projection }
  delete stableProjection.updated_at
  return {
    ...metadata,
    current_turn_projection: stableProjection,
  }
}

const areMessageUpdateFieldValuesEquivalent = (
  field: string,
  previousValue: unknown,
  nextValue: unknown
): boolean => {
  if (Object.is(previousValue, nextValue)) return true
  if (field === 'metadata') {
    return stableSignature(stripVolatileCurrentTurnProjectionMetadata(previousValue)) ===
      stableSignature(stripVolatileCurrentTurnProjectionMetadata(nextValue))
  }
  return false
}

const pickMessageId = (message: ChatMessage): string | null => {
  const raw = (message as { message_id?: unknown }).message_id
  if (typeof raw !== 'string') return null
  const trimmed = raw.trim()
  return trimmed || null
}

const pickCheckpointId = (message: ChatMessage): string | null => {
  const rawMetadata = (message as { metadata?: unknown }).metadata
  if (!isRecord(rawMetadata)) return null
  const rawCheckpointId = rawMetadata.checkpoint_id
  if (typeof rawCheckpointId !== 'string') return null
  const trimmed = rawCheckpointId.trim()
  return trimmed || null
}

const hasPersistedMessageIdentity = (message: ChatMessage): boolean => {
  if (pickMessageId(message)) return true
  if (message.role === 'assistant' && pickCheckpointId(message)) return true
  return false
}

const normalizeComparableText = (value: string): string =>
  value.replace(/\s+/g, ' ').trim()

const buildComparableUserSignature = (message: ChatMessage): string => {
  const metadata = (message as { metadata?: unknown }).metadata
  const userInputSegments =
    isRecord(metadata) && Array.isArray(metadata.user_input_segments)
      ? metadata.user_input_segments
      : null
  return stableSignature({
    content: normalizeComparableText(
      typeof message.content === 'string' ? message.content : ''
    ),
    user_input_segments: userInputSegments,
  })
}

function findLatestUserTurn(
  messages: ChatMessage[]
): { index: number; signature: string } | null {
  for (let index = messages.length - 1; index >= 0; index -= 1) {
    const message = messages[index]
    if (message?.role !== 'user') continue
    return {
      index,
      signature: buildComparableUserSignature(message),
    }
  }
  return null
}

const collectComparableMessageText = (message: ChatMessage | null | undefined): string => {
  if (!message) return ''
  if (typeof message.content === 'string') {
    const normalized = normalizeComparableText(message.content)
    if (normalized) return normalized
  }
  const blocks = Array.isArray((message as { blocks?: unknown }).blocks)
    ? ((message as { blocks?: unknown }).blocks as Array<Record<string, unknown>>)
    : []
  return normalizeComparableText(
    blocks
      .filter((block) => block?.type === 'content')
      .map((block) => (typeof block.content === 'string' ? block.content : ''))
      .join(' ')
  )
}

const isMeaningfulCompletedAssistant = (message: ChatMessage | null | undefined): boolean => (
  Boolean(message) &&
  message?.role === 'assistant' &&
  !message.isStreaming &&
  !isEmptyAssistantPlaceholder(message)
)

const findLastMeaningfulAssistantAfter = (
  messages: ChatMessage[],
  userIndex: number
): ChatMessage | null => {
  for (let index = messages.length - 1; index > userIndex; index -= 1) {
    const message = messages[index]
    if (isMeaningfulCompletedAssistant(message)) {
      return message
    }
  }
  return null
}

const findOnlyMeaningfulAssistant = (
  messages: ChatMessage[]
): ChatMessage | null => {
  const meaningfulAssistants = messages.filter(isMeaningfulCompletedAssistant)
  return meaningfulAssistants.length === 1 ? meaningfulAssistants[0] : null
}

const pickMessageTraceKey = (message: ChatMessage | null | undefined): string | null => {
  if (!message) return null
  const metadata = (message as { metadata?: unknown }).metadata
  return resolveTraceIdentityFromUnknown(metadata)?.key || null
}

const reconcileCompactionContinuationProjectionResidue = (
  toMessages: ChatMessage[],
  candidateTail: ChatMessage[]
): ChatMessage[] | null => {
  const compactionBoundaryIndex = candidateTail.findIndex(
    (message) => message?.role === 'user' && isSessionCompactionBoundaryMessage(message)
  )
  if (compactionBoundaryIndex < 0) return null
  if (
    candidateTail.some(
      (message, index) =>
        index > compactionBoundaryIndex
        && message?.role === 'user'
        && !isSessionCompactionBoundaryMessage(message)
    )
  ) {
    return null
  }

  const postBoundaryAssistants = candidateTail
    .map((message, index) => ({ message, index }))
    .filter(
      ({ message, index }) =>
        index > compactionBoundaryIndex && isMeaningfulCompletedAssistant(message)
    )
  if (postBoundaryAssistants.length !== 1) return null

  const projectionResidue = postBoundaryAssistants[0]
  if (
    pickMessageId(projectionResidue.message) ||
    !pickCheckpointId(projectionResidue.message)
  ) {
    return null
  }

  const traceKey = pickMessageTraceKey(projectionResidue.message)
  if (!traceKey) return null

  let canonicalAssistantIndex = -1
  for (let index = toMessages.length - 1; index >= 0; index -= 1) {
    const candidate = toMessages[index]
    if (!isMeaningfulCompletedAssistant(candidate)) continue
    if (!pickMessageId(candidate)) continue
    if (pickMessageTraceKey(candidate) !== traceKey) continue
    canonicalAssistantIndex = index
    break
  }
  if (canonicalAssistantIndex < 0) return null
  if (
    toMessages.slice(canonicalAssistantIndex + 1).some(
      (message) => message?.role === 'user' || isMeaningfulCompletedAssistant(message)
    )
  ) {
    return null
  }

  const continuationTail = candidateTail.filter(
    (_message, index) => index !== projectionResidue.index
  )
  const messagesBeforeCanonical = mergeMessagesWithoutDuplicates(
    toMessages.slice(0, canonicalAssistantIndex),
    continuationTail
  )
  return mergeMessagesWithoutDuplicates(
    messagesBeforeCanonical,
    toMessages.slice(canonicalAssistantIndex)
  )
}

const extractMigrationCandidateTail = (
  fromMessages: ChatMessage[],
  toMessages: ChatMessage[]
): ChatMessage[] => {
  if (fromMessages.length === 0) return []

  let tailStart = fromMessages.length
  while (tailStart > 0) {
    const candidate = fromMessages[tailStart - 1]
    const isEphemeralTailMessage =
      Boolean(candidate?.isStreaming) || !hasPersistedMessageIdentity(candidate)
    if (!isEphemeralTailMessage) break
    tailStart -= 1
  }

  if (tailStart < fromMessages.length) {
    return fromMessages.slice(tailStart)
  }

  if (toMessages.length > 0) {
    const latestUserTurn = findLatestUserTurn(fromMessages)
    if (latestUserTurn) {
      return fromMessages.slice(latestUserTurn.index)
    }
  }

  return fromMessages
}

const buildMigrationComparableSignature = (message: ChatMessage): string => {
  const role = typeof message.role === 'string' ? message.role : ''
  if (role === 'user') {
    return stableSignature({
      role,
      comparable_user: buildComparableUserSignature(message),
      isStreaming: Boolean(message.isStreaming),
    })
  }

  const comparableText = collectComparableMessageText(message)
  return stableSignature({
    role,
    content:
      comparableText ||
      normalizeComparableText(typeof message.content === 'string' ? message.content : ''),
    blocks: comparableText ? undefined : (message as { blocks?: unknown }).blocks,
    isStreaming: Boolean(message.isStreaming),
    isEmptyPlaceholder: role === 'assistant' ? isEmptyAssistantPlaceholder(message) : false,
  })
}

const areMessagesEquivalentForMigration = (
  left: ChatMessage | null | undefined,
  right: ChatMessage | null | undefined
): boolean => {
  if (!left || !right) return false
  if (left.role !== right.role) return false

  const leftMessageId = pickMessageId(left)
  const rightMessageId = pickMessageId(right)
  if (leftMessageId && rightMessageId) {
    return leftMessageId === rightMessageId
  }

  if (left.role === 'assistant' && right.role === 'assistant') {
    const leftCheckpointId = pickCheckpointId(left)
    const rightCheckpointId = pickCheckpointId(right)
    if (leftCheckpointId && rightCheckpointId) {
      return leftCheckpointId === rightCheckpointId
    }
  }

  return buildMigrationComparableSignature(left) === buildMigrationComparableSignature(right)
}

const trimSharedMigrationPrefix = (
  toMessages: ChatMessage[],
  candidateTail: ChatMessage[]
): ChatMessage[] => {
  let sharedPrefixLength = 0

  while (
    sharedPrefixLength < toMessages.length &&
    sharedPrefixLength < candidateTail.length &&
    areMessagesEquivalentForMigration(
      toMessages[sharedPrefixLength],
      candidateTail[sharedPrefixLength]
    )
  ) {
    sharedPrefixLength += 1
  }

  return sharedPrefixLength > 0 ? candidateTail.slice(sharedPrefixLength) : candidateTail
}

const reconcileAssistantOnlyMigrationTailForLatestTurn = (
  toMessages: ChatMessage[],
  candidateTail: ChatMessage[]
): ChatMessage[] | null => {
  if (toMessages.length === 0 || candidateTail.length === 0) return null
  if (candidateTail.some((message) => message?.role === 'user')) return null

  const targetLatestUserTurn = findLatestUserTurn(toMessages)
  if (!targetLatestUserTurn) return null

  const targetAssistant = findOnlyMeaningfulAssistant(
    toMessages.slice(targetLatestUserTurn.index + 1)
  )
  const targetAssistantText = collectComparableMessageText(targetAssistant)
  if (!targetAssistant || !targetAssistantText) return null

  const candidateAssistant = findOnlyMeaningfulAssistant(candidateTail)
  const candidateAssistantText = collectComparableMessageText(candidateAssistant)
  if (!candidateAssistant || !candidateAssistantText) return null

  if (
    candidateAssistantText === targetAssistantText ||
    targetAssistantText.startsWith(candidateAssistantText)
  ) {
    return toMessages
  }

  if (candidateAssistantText.startsWith(targetAssistantText)) {
    return mergeMessagesWithoutDuplicates(
      toMessages.slice(0, targetLatestUserTurn.index + 1),
      candidateTail
    )
  }

  return null
}

const isUnidentifiedEmptyStreamingAssistantPlaceholder = (
  message: ChatMessage | null | undefined
): boolean => (
  Boolean(message) &&
  message?.role === 'assistant' &&
  Boolean(message.isStreaming) &&
  isEmptyAssistantPlaceholder(message) &&
  !pickMessageId(message) &&
  !pickCheckpointId(message)
)

const convergeLatestUserTurnEmptyStreamingPlaceholders = (
  messages: ChatMessage[],
  latestUserIndex: number
): ChatMessage[] => {
  const assistantTailStart = latestUserIndex + 1
  let hasEmptyStreamingPlaceholder = false
  let removedDuplicatePlaceholder = false

  const reconciledAssistantTail = messages
    .slice(assistantTailStart)
    .filter((message) => {
      if (!isUnidentifiedEmptyStreamingAssistantPlaceholder(message)) return true
      if (hasEmptyStreamingPlaceholder) {
        removedDuplicatePlaceholder = true
        return false
      }
      hasEmptyStreamingPlaceholder = true
      return true
    })

  if (!removedDuplicatePlaceholder) return messages
  return [
    ...messages.slice(0, assistantTailStart),
    ...reconciledAssistantTail,
  ]
}

const mergeMessagesForSessionMigration = (
  toMessages: ChatMessage[],
  fromMessages: ChatMessage[]
): ChatMessage[] => {
  if (toMessages.length === 0) {
    return mergeMessagesWithoutDuplicates(toMessages, fromMessages)
  }

  const candidateTail = extractMigrationCandidateTail(fromMessages, toMessages)
  if (candidateTail.length === 0) return toMessages

  const compactionContinuationReconciliation =
    reconcileCompactionContinuationProjectionResidue(toMessages, candidateTail)
  if (compactionContinuationReconciliation) {
    return compactionContinuationReconciliation
  }

  const assistantOnlyTailReconciliation = reconcileAssistantOnlyMigrationTailForLatestTurn(
    toMessages,
    candidateTail
  )
  if (assistantOnlyTailReconciliation) {
    return assistantOnlyTailReconciliation
  }

  const targetLatestUserTurn = findLatestUserTurn(toMessages)
  const sourceLatestUserTurn = findLatestUserTurn(fromMessages)
  const candidateLatestUserTurn = findLatestUserTurn(candidateTail)
  const sameLatestUserTurn =
    Boolean(targetLatestUserTurn?.signature) &&
    targetLatestUserTurn?.signature === candidateLatestUserTurn?.signature

  if (sameLatestUserTurn && targetLatestUserTurn && candidateLatestUserTurn) {
    const tailWithoutDuplicateUser = candidateTail.slice(candidateLatestUserTurn.index + 1)

    const targetAssistant = findLastMeaningfulAssistantAfter(
      toMessages,
      targetLatestUserTurn.index
    )
    const targetAssistantText = collectComparableMessageText(targetAssistant)
    const candidateAssistant = findLastMeaningfulAssistantAfter(
      candidateTail,
      candidateLatestUserTurn.index
    )
    const candidateAssistantText = collectComparableMessageText(candidateAssistant)

    if (targetAssistant && targetAssistantText) {
      if (
        candidateAssistantText &&
        candidateAssistantText !== targetAssistantText &&
        candidateAssistantText.startsWith(targetAssistantText)
      ) {
        return convergeLatestUserTurnEmptyStreamingPlaceholders(
          mergeMessagesWithoutDuplicates(
            toMessages.slice(0, targetLatestUserTurn.index + 1),
            tailWithoutDuplicateUser
          ),
          targetLatestUserTurn.index
        )
      }
      return convergeLatestUserTurnEmptyStreamingPlaceholders(
        toMessages,
        targetLatestUserTurn.index
      )
    }

    return convergeLatestUserTurnEmptyStreamingPlaceholders(
      mergeMessagesWithoutDuplicates(toMessages, tailWithoutDuplicateUser),
      targetLatestUserTurn.index
    )
  }

  const sameSourceLatestUserTurn =
    Boolean(targetLatestUserTurn?.signature) &&
    targetLatestUserTurn?.signature === sourceLatestUserTurn?.signature
  const hasAssistantOnlyEmptyStreamingPlaceholder =
    !candidateLatestUserTurn &&
    candidateTail.some(isUnidentifiedEmptyStreamingAssistantPlaceholder)

  if (
    sameSourceLatestUserTurn &&
    targetLatestUserTurn &&
    hasAssistantOnlyEmptyStreamingPlaceholder
  ) {
    return convergeLatestUserTurnEmptyStreamingPlaceholders(
      mergeMessagesWithoutDuplicates(toMessages, candidateTail),
      targetLatestUserTurn.index
    )
  }

  const candidateTailWithoutSharedPrefix = trimSharedMigrationPrefix(toMessages, candidateTail)
  if (candidateTailWithoutSharedPrefix.length === 0) return toMessages

  return mergeMessagesWithoutDuplicates(toMessages, candidateTailWithoutSharedPrefix)
}

const getMessageDedupePayload = (message: ChatMessage) => {
  const role = typeof message.role === 'string' ? message.role : ''
  const timestamp =
    typeof (message as { timestamp?: unknown }).timestamp === 'string'
      ? (message as { timestamp?: string }).timestamp || ''
      : ''
  const checkpointId = pickCheckpointId(message) || ''
  return {
    role,
    timestamp,
    checkpoint_id: checkpointId,
    content: message.content,
    blocks: (message as { blocks?: unknown }).blocks,
    isStreaming: Boolean(message.isStreaming),
  }
}

const buildMessageSignature = (message: ChatMessage): string => stableSignature(getMessageDedupePayload(message))

const getPersistedMessageReuseKey = (message: ChatMessage): string | null => {
  const messageId = pickMessageId(message)
  if (messageId) return `message:${messageId}`
  if (message.role === 'assistant') {
    const checkpointId = pickCheckpointId(message)
    if (checkpointId) return `checkpoint:${checkpointId}`
  }
  return null
}

const areMessagesDuplicate = (left: ChatMessage, right: ChatMessage): boolean => {
  const leftKey = getPersistedMessageReuseKey(left)
  const rightKey = getPersistedMessageReuseKey(right)
  // Authoritative occurrence identity outranks similar text or a shared checkpoint.
  if (leftKey && rightKey) return leftKey === rightKey
  return areChatPayloadsEqual(getMessageDedupePayload(left), getMessageDedupePayload(right))
}

const areMessagesRenderEquivalent = (
  left: ChatMessage | null | undefined,
  right: ChatMessage | null | undefined
): boolean => {
  if (!left || !right) return false
  if (left === right) return true
  if (left.role !== right.role) return false

  const leftKey = getPersistedMessageReuseKey(left)
  const rightKey = getPersistedMessageReuseKey(right)
  if (leftKey && rightKey && leftKey !== rightKey) return false

  return areChatPayloadsEqual(left, right)
}

const reconcileMessageBlockReferences = (
  existingMessage: ChatMessage | null | undefined,
  incomingMessage: ChatMessage
): ChatMessage => {
  const incomingBlocks = (incomingMessage as { blocks?: unknown }).blocks
  if (!Array.isArray(incomingBlocks)) return incomingMessage

  const existingRawBlocks = (existingMessage as { blocks?: unknown } | undefined)?.blocks
  const existingBlocks = Array.isArray(existingRawBlocks) ? existingRawBlocks : []
  const nextBlocks = reconcileChatBlockReferences(existingBlocks as any[], incomingBlocks as any[])
  if (nextBlocks === incomingBlocks) return incomingMessage
  return {
    ...incomingMessage,
    blocks: nextBlocks,
  }
}

const reconcileMessageUpdatePayload = (
  targetMessage: ChatMessage,
  updates: Partial<ChatMessage>
): Partial<ChatMessage> => {
  const incomingBlocks = (updates as { blocks?: unknown }).blocks
  if (!Array.isArray(incomingBlocks)) return updates

  const existingRawBlocks = (targetMessage as { blocks?: unknown }).blocks
  const existingBlocks = Array.isArray(existingRawBlocks) ? existingRawBlocks : []
  const nextBlocks = reconcileChatBlockReferences(existingBlocks as any[], incomingBlocks as any[])
  if (nextBlocks === incomingBlocks) return updates
  return {
    ...updates,
    blocks: nextBlocks,
  }
}

const reconcileMessageReferences = (
  existing: ChatMessage[],
  incoming: ChatMessage[]
): ChatMessage[] => {
  if (existing === incoming) return existing
  if (incoming.length === 0) return existing.length === 0 ? existing : []
  if (existing.length === 0) return incoming

  const existingByKey = new Map<string, ChatMessage>()
  existing.forEach((message) => {
    const key = getPersistedMessageReuseKey(message)
    if (key && !existingByKey.has(key)) {
      existingByKey.set(key, message)
    }
  })

  let changed = incoming.length !== existing.length
  const usedExisting = new Set<ChatMessage>()
  const nextMessages = incoming.map((message, index) => {
    const sameIndexMessage = existing[index]
    if (sameIndexMessage && areMessagesRenderEquivalent(sameIndexMessage, message)) {
      usedExisting.add(sameIndexMessage)
      return sameIndexMessage
    }

    const key = getPersistedMessageReuseKey(message)
    const keyedMessage = key ? existingByKey.get(key) : null
    if (
      keyedMessage &&
      !usedExisting.has(keyedMessage) &&
      areMessagesRenderEquivalent(keyedMessage, message)
    ) {
      usedExisting.add(keyedMessage)
      changed = true
      return keyedMessage
    }

    const blockReferenceSource = sameIndexMessage || keyedMessage || null
    const messageWithStableBlocks = reconcileMessageBlockReferences(blockReferenceSource, message)
    if (sameIndexMessage !== messageWithStableBlocks) {
      changed = true
    }
    return messageWithStableBlocks
  })

  if (!changed) return existing
  return nextMessages
}

const mergeMessagesWithoutDuplicates = (
  base: ChatMessage[],
  incoming: ChatMessage[]
): ChatMessage[] => {
  const next = [...base]
  const seenKeys = new Set<string>()
  const candidatesBySignature = new Map<string, ChatMessage[]>()

  const track = (message: ChatMessage): void => {
    const key = getPersistedMessageReuseKey(message)
    if (key) seenKeys.add(key)
    const signature = buildMessageSignature(message)
    const candidates = candidatesBySignature.get(signature)
    if (candidates) candidates.push(message)
    else candidatesBySignature.set(signature, [message])
  }

  next.forEach(track)

  incoming.forEach((message) => {
    const key = getPersistedMessageReuseKey(message)
    if (key && seenKeys.has(key)) return
    const candidates = candidatesBySignature.get(buildMessageSignature(message))
    // A bounded signature is only an index, never proof of duplicate content.
    if (candidates?.some((candidate) => areMessagesDuplicate(candidate, message))) return
    next.push(message)
    track(message)
  })

  return next
}

const RECENT_APPEND_SIGNATURE_SCAN_LIMIT = 6

const appendChatMessageWithRecentDedupe = (
  existing: ChatMessage[],
  message: ChatMessage
): ChatMessage[] => {
  if (!Array.isArray(existing) || existing.length === 0) {
    return [message]
  }

  const incomingMessageId = pickMessageId(message)
  const incomingCheckpointId = message.role === 'assistant' ? pickCheckpointId(message) : null
  const recentStart = Math.max(0, existing.length - RECENT_APPEND_SIGNATURE_SCAN_LIMIT)
  const isFastAppendCandidate =
    !incomingMessageId &&
    !incomingCheckpointId &&
    message.role === 'assistant' &&
    Boolean(message.isStreaming) &&
    isEmptyAssistantPlaceholder(message)
  if (isFastAppendCandidate) {
    const latestUserTurn = findLatestUserTurn(existing)
    const tailStart = latestUserTurn ? latestUserTurn.index + 1 : 0
    const hasDuplicateEmptyStreamingPlaceholder = existing.some((candidate, index) => (
      index >= tailStart
      && candidate?.role === 'assistant'
      && Boolean(candidate.isStreaming)
      && isEmptyAssistantPlaceholder(candidate)
      && !pickMessageId(candidate)
      && !pickCheckpointId(candidate)
    ))
    if (hasDuplicateEmptyStreamingPlaceholder) {
      return existing
    }
    return [...existing, message]
  }

  for (let index = existing.length - 1; index >= recentStart; index -= 1) {
    if (areMessagesDuplicate(existing[index], message)) return existing
  }

  if (!incomingMessageId && !incomingCheckpointId) {
    return [...existing, message]
  }

  const incomingKey = getPersistedMessageReuseKey(message)
  for (let index = recentStart - 1; index >= 0; index -= 1) {
    if (getPersistedMessageReuseKey(existing[index]) === incomingKey) return existing
  }

  return [...existing, message]
}

const mergePendingWithoutDuplicates = (
  base: PendingMessagePayload[],
  incoming: PendingMessagePayload[]
): PendingMessagePayload[] => {
  const next = [...base]
  const seen = new Set(next.map((item) => stableSignature(item)))
  incoming.forEach((item) => {
    const signature = stableSignature(item)
    if (seen.has(signature)) return
    next.push(item)
    seen.add(signature)
  })
  return next
}

const resolveSessionDraft = (
  state: Pick<ChatStore, 'chatInputDraft' | 'chatInputDraftBySession'>,
  sessionKey: string | null | undefined
): string => {
  if (!sessionKey) {
    return typeof state.chatInputDraft === 'string' ? state.chatInputDraft : ''
  }
  const scopedDraft = state.chatInputDraftBySession[sessionKey]
  return typeof scopedDraft === 'string' ? scopedDraft : ''
}

const resolveMergedSessionDraft = (params: {
  fromDraft: string
  toDraft: string
  preferFrom: boolean
}): string => {
  const { fromDraft, toDraft, preferFrom } = params
  if (!fromDraft) return toDraft
  if (!toDraft) return fromDraft
  if (fromDraft === toDraft) return toDraft
  return preferFrom ? fromDraft : toDraft
}

export const createChatSlice: StateCreator<ChatStore, [], [], ChatStore> = (set, get) => ({
  // 현재 Active 세션 ID (글로벌 - 모든 채팅 모드에서 공유)
  sessionId: null,
  activeSessionKey: DEFAULT_SESSION_KEY,
  sessionSyncVersion: 0,
  lastSessionSyncEventType: null,
  lastSessionSyncEventData: null,
  setSessionId: (id) => {
    const state = get()
    if (!id) {
      if (state.sessionId === null) return
      set({ sessionId: null })
      return
    }

    const visibleSessionKey = resolveVisibleSessionKeyForSessionId(state, id)
    const nextLoading = state.chatLoadingBySession[visibleSessionKey] || false
    const rawMessages = state.chatMessagesBySession[visibleSessionKey] || []
    const nextMessages = nextLoading ? rawMessages : trimTrailingAssistantPlaceholders(rawMessages)
    const nextPending = state.pendingMessagesBySession[visibleSessionKey] || []
    const nextDraft = resolveSessionDraft(state, visibleSessionKey)
    const shouldTrim = nextMessages !== rawMessages

    const isNoop =
      state.sessionId === id &&
      state.activeSessionKey === visibleSessionKey &&
      state.chatMessages === nextMessages &&
      state.chatLoading === nextLoading &&
      state.pendingMessages === nextPending &&
      state.chatInputDraft === nextDraft &&
      !shouldTrim
    if (isNoop) return

    const baseMessagesBySession = shouldTrim
      ? { ...state.chatMessagesBySession, [visibleSessionKey]: nextMessages }
      : state.chatMessagesBySession
    const eviction = applySessionBucketEviction(
      state,
      visibleSessionKey,
      baseMessagesBySession,
      state.chatLoadingBySession,
      [id]
    )

    const updates: Partial<ChatStore> = {
      sessionId: id,
      activeSessionKey: visibleSessionKey,
      chatMessages: nextMessages,
      chatLoading: nextLoading,
      pendingMessages: nextPending,
      chatInputDraft: nextDraft,
    }

    if (eviction.sessionBucketRecency !== state.sessionBucketRecency) {
      updates.sessionBucketRecency = eviction.sessionBucketRecency
    }
    if (shouldTrim || eviction.evicted) {
      updates.chatMessagesBySession = eviction.chatMessagesBySession
    }
    if (eviction.evicted) {
      updates.chatLoadingBySession = eviction.chatLoadingBySession
    }

    set(updates as ChatStore)
  },
  setActiveSessionKey: (sessionKey) => {
    const state = get()
    const key = sessionKey || state.sessionId || DEFAULT_SESSION_KEY
    const nextLoading = state.chatLoadingBySession[key] || false
    const rawMessages = state.chatMessagesBySession[key] || []
    const nextMessages = nextLoading ? rawMessages : trimTrailingAssistantPlaceholders(rawMessages)
    const nextPending = state.pendingMessagesBySession[key] || []
    const nextDraft = resolveSessionDraft(state, key)
    const shouldTrim = nextMessages !== rawMessages

    const isNoop =
      state.activeSessionKey === key &&
      state.chatMessages === nextMessages &&
      state.chatLoading === nextLoading &&
      state.pendingMessages === nextPending &&
      state.chatInputDraft === nextDraft &&
      !shouldTrim
    if (isNoop) return

    const baseMessagesBySession = shouldTrim
      ? { ...state.chatMessagesBySession, [key]: nextMessages }
      : state.chatMessagesBySession
    const eviction = applySessionBucketEviction(
      state,
      key,
      baseMessagesBySession,
      state.chatLoadingBySession
    )

    const updates: Partial<ChatStore> = {
      activeSessionKey: key,
      chatMessages: nextMessages,
      chatLoading: nextLoading,
      pendingMessages: nextPending,
      chatInputDraft: nextDraft,
    }

    if (eviction.sessionBucketRecency !== state.sessionBucketRecency) {
      updates.sessionBucketRecency = eviction.sessionBucketRecency
    }
    if (shouldTrim || eviction.evicted) {
      updates.chatMessagesBySession = eviction.chatMessagesBySession
    }
    if (eviction.evicted) {
      updates.chatLoadingBySession = eviction.chatLoadingBySession
    }

    set(updates as ChatStore)
  },
  clearSessionId: () => set({ sessionId: null }),
  markSessionSync: (eventType, _data) =>
    set({
      sessionSyncVersion: get().sessionSyncVersion + 1,
      lastSessionSyncEventType: eventType || null,
      lastSessionSyncEventData: _data ?? null,
    }),
  setSessionPlanningProjection: (sessionId, projection) => {
    const normalizedSessionId = typeof sessionId === 'string' ? sessionId.trim() : ''
    if (!normalizedSessionId) return
    const state = get()
    const incomingProjection = projection && typeof projection === 'object'
      ? { ...projection, session_id: normalizedSessionId }
      : null
    const existingProjection = state.sessionPlanningProjections[normalizedSessionId] || null
    const nextProjection = selectFresherSessionPlanningProjection(existingProjection, incomingProjection)
    const hasExisting = Object.prototype.hasOwnProperty.call(state.sessionPlanningProjections, normalizedSessionId)
    if (!incomingProjection) {
      if (!hasExisting) return
      const nextSessionPlanningProjections = { ...state.sessionPlanningProjections }
      delete nextSessionPlanningProjections[normalizedSessionId]
      set({ sessionPlanningProjections: nextSessionPlanningProjections })
      return
    }
    if (nextProjection === existingProjection) return

    if (!nextProjection) return
    set({
      sessionPlanningProjections: {
        ...state.sessionPlanningProjections,
        [normalizedSessionId]: nextProjection,
      },
    })
  },
  clearSessionPlanningProjection: (sessionId) => {
    const normalizedSessionId = typeof sessionId === 'string' ? sessionId.trim() : ''
    if (!normalizedSessionId) return
    get().setSessionPlanningProjection(normalizedSessionId, null)
  },

  chatMessages: [],
  chatLoading: false,
  pendingMessages: [],
  chatInputDraft: '',
  chatMessagesBySession: {},
  chatLoadingBySession: {},
  pendingMessagesBySession: {},
  chatInputDraftBySession: {},
  sessionPlanningProjections: {},
  chatSubscriptions: {},
  chatSubscriptionOrder: [],
  chatSessionOpenRequest: null,
  sessionBucketRecency: [],

  requestChatSessionOpen: (payload) => {
    const sessionKey = typeof payload?.sessionKey === 'string' ? payload.sessionKey.trim() : ''
    if (!sessionKey) return
    const sessionId = typeof payload?.sessionId === 'string'
      ? payload.sessionId.trim() || null
      : payload?.sessionId ?? null
    const aiInstanceId = typeof payload?.aiInstanceId === 'string'
      ? payload.aiInstanceId.trim() || undefined
      : undefined
    const aiName = typeof payload?.aiName === 'string'
      ? payload.aiName.trim() || null
      : null
    const profileImageUrl = typeof payload?.profileImageUrl === 'string'
      ? payload.profileImageUrl.trim() || null
      : null

    set((state) => ({
      chatSessionOpenRequest: {
        requestId: (state.chatSessionOpenRequest?.requestId || 0) + 1,
        sessionKey,
        sessionId,
        aiInstanceId,
        aiName,
        profileImageUrl,
      },
    }))
  },

  migrateSessionKey: (fromKey, toKey) => {
    if (!fromKey || !toKey || fromKey === toKey) return
    const state = get()
    const fromMessages = state.chatMessagesBySession[fromKey] || []
    const toMessages = state.chatMessagesBySession[toKey] || []
    const fromLoading = state.chatLoadingBySession[fromKey] || false
    const toLoading = state.chatLoadingBySession[toKey] || false
    const fromPending = state.pendingMessagesBySession[fromKey] || []
    const toPending = state.pendingMessagesBySession[toKey] || []
    const fromDraft = resolveSessionDraft(state, fromKey)
    const toDraft = resolveSessionDraft(state, toKey)

    const nextMessages = mergeMessagesForSessionMigration(toMessages, fromMessages)
    const nextPending = mergePendingWithoutDuplicates(toPending, fromPending)
    const nextLoading = toLoading || fromLoading

    const nextMessagesBySession = { ...state.chatMessagesBySession, [toKey]: nextMessages }
    const nextLoadingBySession = { ...state.chatLoadingBySession, [toKey]: nextLoading }
    const nextPendingBySession = { ...state.pendingMessagesBySession, [toKey]: nextPending }
    const nextDraftBySession = { ...state.chatInputDraftBySession }
    const nextSessionPlanningProjections = { ...state.sessionPlanningProjections }
    const nextDraft = resolveMergedSessionDraft({
      fromDraft,
      toDraft,
      preferFrom: state.activeSessionKey === fromKey,
    })
    if (nextDraft) {
      nextDraftBySession[toKey] = nextDraft
    } else {
      delete nextDraftBySession[toKey]
    }
    delete nextMessagesBySession[fromKey]
    delete nextLoadingBySession[fromKey]
    delete nextPendingBySession[fromKey]
    delete nextDraftBySession[fromKey]
    if (!nextSessionPlanningProjections[toKey] && nextSessionPlanningProjections[fromKey]) {
      nextSessionPlanningProjections[toKey] = { ...nextSessionPlanningProjections[fromKey], session_id: toKey }
    }
    delete nextSessionPlanningProjections[fromKey]
    const isActive = state.activeSessionKey === fromKey
    const nextActiveDraft = isActive
      ? (nextDraftBySession[toKey] || '')
      : state.chatInputDraft
    let nextSessionBucketRecency = state.sessionBucketRecency
    if (state.sessionBucketRecency.includes(fromKey)) {
      const migrated = state.sessionBucketRecency.map((key) => (key === fromKey ? toKey : key))
      nextSessionBucketRecency = migrated.filter((key, index) => migrated.indexOf(key) === index)
    }
    set({
      chatMessagesBySession: nextMessagesBySession,
      chatLoadingBySession: nextLoadingBySession,
      pendingMessagesBySession: nextPendingBySession,
      chatInputDraftBySession: nextDraftBySession,
      sessionPlanningProjections: nextSessionPlanningProjections,
      sessionBucketRecency: nextSessionBucketRecency,
      ...(isActive
        ? {
          activeSessionKey: toKey,
          chatMessages: nextMessages,
          chatLoading: nextLoading,
          pendingMessages: nextPending,
          chatInputDraft: nextActiveDraft,
        }
        : {}),
    })
  },

  setChatInputDraft: (draft, sessionKey) => {
    const key = resolveSessionKey(get, sessionKey)
    const nextDraft = typeof draft === 'string' ? draft : ''
    const state = get()
    const previousDraft = resolveSessionDraft(state, key)
    const hasScopedDraft = Object.prototype.hasOwnProperty.call(state.chatInputDraftBySession, key)
    if (
      previousDraft === nextDraft &&
      (key !== state.activeSessionKey || state.chatInputDraft === nextDraft) &&
      (nextDraft !== '' || !hasScopedDraft)
    ) {
      return
    }

    const updates: Partial<ChatStore> = {}
    if (nextDraft === '') {
      if (hasScopedDraft) {
        const nextDraftBySession = { ...state.chatInputDraftBySession }
        delete nextDraftBySession[key]
        updates.chatInputDraftBySession = nextDraftBySession
      }
    } else {
      updates.chatInputDraftBySession = {
        ...state.chatInputDraftBySession,
        [key]: nextDraft,
      }
    }
    if (key === state.activeSessionKey) {
      updates.chatInputDraft = nextDraft
    }
    set(updates as ChatStore)
  },

  clearChatInputDraft: (sessionKey) => {
    const key = resolveSessionKey(get, sessionKey)
    const state = get()
    const existingDraft = resolveSessionDraft(state, key)
    if (!existingDraft && (key !== state.activeSessionKey || state.chatInputDraft === '')) {
      return
    }

    const nextDraftBySession = { ...state.chatInputDraftBySession }
    delete nextDraftBySession[key]

    const updates: Partial<ChatStore> = {
      chatInputDraftBySession: nextDraftBySession,
    }
    if (key === state.activeSessionKey) {
      updates.chatInputDraft = ''
    }
    set(updates as ChatStore)
  },

  setChatMessages: (messages, sessionKey) => {
    const key = resolveSessionKey(get, sessionKey)
    const state = get()
    const existingMessages = state.chatMessagesBySession[key] || []
    const dedupedMessages = mergeMessagesWithoutDuplicates([], Array.isArray(messages) ? messages : [])
    const nextMessages = reconcileMessageReferences(existingMessages, dedupedMessages)
    const activeAlreadySynced = key !== state.activeSessionKey || state.chatMessages === nextMessages
    if (nextMessages === existingMessages && activeAlreadySynced) {
      return
    }

    const updates: Partial<ChatStore> = {
      chatMessagesBySession: {
        ...state.chatMessagesBySession,
        [key]: nextMessages,
      },
    }
    if (key === state.activeSessionKey) {
      updates.chatMessages = nextMessages
    }
    set(updates as ChatStore)
  },

  addChatMessage: (message, sessionKey) => {
    const key = resolveSessionKey(get, sessionKey)
    const existing = get().chatMessagesBySession[key] || []
    const messages = appendChatMessageWithRecentDedupe(existing, message)
    if (messages.length === existing.length) return
    const updates: Partial<ChatStore> = {
      chatMessagesBySession: {
        ...get().chatMessagesBySession,
        [key]: messages,
      },
    }
    if (key === get().activeSessionKey) {
      updates.chatMessages = messages
    }
    set(updates as ChatStore)
  },

  // 마지막 메시지 업데이트 (스트리밍용)
  updateLastChatMessage: (updater, sessionKey) => {
    const key = resolveSessionKey(get, sessionKey)
    const messages = get().chatMessagesBySession[key] || []
    if (messages.length === 0) return

    // 스트리밍 중이면 가장 최근의 스트리밍 assistant 메시지를 우선 업데이트
    let targetIndex = messages.length - 1
    for (let i = messages.length - 1; i >= 0; i--) {
      const msg = messages[i]
      if (msg?.role === 'assistant' && msg?.isStreaming) {
        targetIndex = i
        break
      }
    }

    const targetMessage = messages[targetIndex]
    const rawUpdates = typeof updater === 'function' ? updater(targetMessage) : updater
    if (!rawUpdates || typeof rawUpdates !== 'object') return
    const updates = reconcileMessageUpdatePayload(targetMessage, rawUpdates)

    const updateEntries = Object.entries(updates)
    if (updateEntries.length === 0) return

    const hasAnyChange = updateEntries.some(
      ([field, nextValue]) => !areMessageUpdateFieldValuesEquivalent(
        field,
        (targetMessage as Record<string, unknown>)[field],
        nextValue
      )
    )
    if (!hasAnyChange) return

    const newMessages = [...messages]
    newMessages[targetIndex] = { ...targetMessage, ...updates }

    const updatesState: Partial<ChatStore> = {
      chatMessagesBySession: {
        ...get().chatMessagesBySession,
        [key]: newMessages,
      },
    }
    if (key === get().activeSessionKey) {
      updatesState.chatMessages = newMessages
    }
    set(updatesState as ChatStore)
  },

  setChatLoading: (loading, sessionKey) => {
    const key = resolveSessionKey(get, sessionKey)
    const state = get()
    const previous = state.chatLoadingBySession[key] || false
    const activeAlreadySynced = key !== state.activeSessionKey || state.chatLoading === loading
    if (previous === loading && activeAlreadySynced) return
    const updatesState: Partial<ChatStore> = {
      chatLoadingBySession: {
        ...state.chatLoadingBySession,
        [key]: loading,
      },
    }
    if (key === state.activeSessionKey) {
      updatesState.chatLoading = loading
    }
    set(updatesState as ChatStore)
  },

  // 마지막 N messages 제거 (Cancel용)
  popChatMessages: (count = 1, sessionKey) => {
    const key = resolveSessionKey(get, sessionKey)
    const messages = get().chatMessagesBySession[key] || []
    const nextMessages = messages.slice(0, -count)
    const updatesState: Partial<ChatStore> = {
      chatMessagesBySession: {
        ...get().chatMessagesBySession,
        [key]: nextMessages,
      },
    }
    if (key === get().activeSessionKey) {
      updatesState.chatMessages = nextMessages
    }
    set(updatesState as ChatStore)
  },

  clearChat: (sessionKey) => {
    const key = resolveSessionKey(get, sessionKey)
    const state = get()
    const nextDraftBySession = { ...state.chatInputDraftBySession }
    delete nextDraftBySession[key]
    const updatesState: Partial<ChatStore> = {
      chatMessagesBySession: {
        ...state.chatMessagesBySession,
        [key]: [],
      },
      chatInputDraftBySession: nextDraftBySession,
    }
    if (key === state.activeSessionKey) {
      updatesState.chatMessages = []
      updatesState.chatInputDraft = ''
    }
    set(updatesState as ChatStore)
  },

  // 특정 인덱스 메시지 업데이트
  updateChatMessage: (index, updater, sessionKey) => {
    const key = resolveSessionKey(get, sessionKey)
    const messages = get().chatMessagesBySession[key] || []
    if (index < 0 || index >= messages.length) return

    const targetMessage = messages[index]
    const rawUpdates = typeof updater === 'function' ? updater(targetMessage) : updater
    if (!rawUpdates || typeof rawUpdates !== 'object') return
    const updates = reconcileMessageUpdatePayload(targetMessage, rawUpdates)

    const updateEntries = Object.entries(updates)
    if (updateEntries.length === 0) return

    const hasAnyChange = updateEntries.some(
      ([field, nextValue]) => !areMessageUpdateFieldValuesEquivalent(
        field,
        (targetMessage as Record<string, unknown>)[field],
        nextValue
      )
    )
    if (!hasAnyChange) return

    const newMessages = [...messages]
    newMessages[index] = { ...targetMessage, ...updates }
    const updatesState: Partial<ChatStore> = {
      chatMessagesBySession: {
        ...get().chatMessagesBySession,
        [key]: newMessages,
      },
    }
    if (key === get().activeSessionKey) {
      updatesState.chatMessages = newMessages
    }
    set(updatesState as ChatStore)
  },

  // 특정 인덱스 Delete message
  removeChatMessage: (index, sessionKey) => {
    const key = resolveSessionKey(get, sessionKey)
    const messages = get().chatMessagesBySession[key] || []
    const newMessages = messages.filter((_, i) => i !== index)
    const updatesState: Partial<ChatStore> = {
      chatMessagesBySession: {
        ...get().chatMessagesBySession,
        [key]: newMessages,
      },
    }
    if (key === get().activeSessionKey) {
      updatesState.chatMessages = newMessages
    }
    set(updatesState as ChatStore)
  },

  // 대기 메시지 큐 관리
  addPendingMessage: (payload, sessionKey) => {
    const key = resolveSessionKey(get, sessionKey)
    const pending = mergePendingWithoutDuplicates(
      get().pendingMessagesBySession[key] || [],
      [payload]
    )
    const updatesState: Partial<ChatStore> = {
      pendingMessagesBySession: {
        ...get().pendingMessagesBySession,
        [key]: pending,
      },
    }
    if (key === get().activeSessionKey) {
      updatesState.pendingMessages = pending
    }
    set(updatesState as ChatStore)
  },

  // 큐의 모든 메시지 가져오고 큐 비우기
  consumePendingMessages: (sessionKey, retain) => {
    const key = resolveSessionKey(get, sessionKey)
    const pending = get().pendingMessagesBySession[key] || []
    const remaining: PendingMessagePayload[] = []
    const consumed: PendingMessagePayload[] = []
    for (const payload of pending) (retain?.(payload) ? remaining : consumed).push(payload)
    if (consumed.length === 0) return consumed
    const updatesState: Partial<ChatStore> = {
      pendingMessagesBySession: {
        ...get().pendingMessagesBySession,
        [key]: remaining,
      },
    }
    if (key === get().activeSessionKey) {
      updatesState.pendingMessages = remaining
    }
    set(updatesState as ChatStore)
    return consumed
  },


  // Remove the accepted queue prefix without deleting messages appended while
  // the injection request was in flight.
  consumePendingMessagesThrough: (payload, sessionKey, mode) => {
    const key = resolveSessionKey(get, sessionKey)
    const pending = get().pendingMessagesBySession[key] || []
    const targetSignature = stableSignature(payload)
    let targetIndex = -1
    for (let index = pending.length - 1; index >= 0; index -= 1) {
      if (stableSignature(pending[index]) !== targetSignature) continue
      targetIndex = index
      break
    }
    if (targetIndex < 0) return []

    const consumed = mode === 'exact' ? [pending[targetIndex]] : pending.slice(0, targetIndex + 1)
    const remaining = mode === 'exact'
      ? pending.filter((_, index) => index !== targetIndex)
      : pending.slice(targetIndex + 1)
    const updatesState: Partial<ChatStore> = {
      pendingMessagesBySession: {
        ...get().pendingMessagesBySession,
        [key]: remaining,
      },
    }
    if (key === get().activeSessionKey) {
      updatesState.pendingMessages = remaining
    }
    set(updatesState as ChatStore)
    return consumed
  },

  // 큐 비우기
  clearPendingMessages: (sessionKey) => {
    const key = resolveSessionKey(get, sessionKey)
    const updatesState: Partial<ChatStore> = {
      pendingMessagesBySession: {
        ...get().pendingMessagesBySession,
        [key]: [],
      },
    }
    if (key === get().activeSessionKey) {
      updatesState.pendingMessages = []
    }
    set(updatesState as ChatStore)
  },

  // 큐에 메시지 있는지 Confirm
  hasPendingMessages: (sessionKey) => {
    const key = resolveSessionKey(get, sessionKey)
    return (get().pendingMessagesBySession[key] || []).length > 0
  },

  subscribeChatSession: (payload) => set((state) => {
    const sessionKey = payload.sessionKey
    if (!sessionKey) return state as ChatStore

    const existing = state.chatSubscriptions[sessionKey]
    const nextStatus = payload.status ?? existing?.status ?? 'idle'
    const nextNotify = payload.notify ?? existing?.notify ?? false
    const nextExecutionStatus = resolveNextExecutionStatus(nextStatus, payload.executionStatus)
    const payloadRecord = payload as Record<string, unknown>
    const nextExecutionId = hasOwn(payloadRecord, 'executionId')
      ? payload.executionId
      : (nextStatus === 'idle' ? undefined : existing?.executionId)
    const executionIdentityChanged = Boolean(
      existing &&
      existing.executionId !== nextExecutionId &&
      (existing.executionId || nextExecutionId)
    )
    const inheritedDeliveryStatus = executionIdentityChanged ? undefined : existing?.deliveryStatus
    const nextDeliveryStatus = hasOwn(payloadRecord, 'deliveryStatus')
      ? payload.deliveryStatus
      : isDeliveryStatusCompatibleWithRuntime(nextStatus, nextExecutionStatus, inheritedDeliveryStatus)
        ? inheritedDeliveryStatus
        : undefined
    const nextMessageCount =
      typeof payload.messageCount === 'number' && Number.isFinite(payload.messageCount)
        ? payload.messageCount
        : existing?.messageCount
    const nextSubBase = {
      sessionKey,
      sessionId: hasOwn(payloadRecord, 'sessionId')
        ? (payload.sessionId ?? null)
        : (existing?.sessionId ?? null),
      sessionName: hasOwn(payloadRecord, 'sessionName')
        ? resolvePayloadNullableText(payload.sessionName)
        : (existing?.sessionName ?? null),
      aiInstanceId: payload.aiInstanceId,
      aiName: hasOwn(payloadRecord, 'aiName')
        ? resolvePayloadText(payload.aiName)
        : existing?.aiName,
      profileImageUrl: hasOwn(payloadRecord, 'profileImageUrl')
        ? resolvePayloadNullableText(payload.profileImageUrl)
        : (existing?.profileImageUrl ?? null),
      source: hasOwn(payloadRecord, 'source')
        ? payload.source
        : existing?.source,
      triggerId: hasOwn(payloadRecord, 'triggerId')
        ? payload.triggerId
        : existing?.triggerId,
      executionId: nextExecutionId,
      eventsUrl: hasOwn(payloadRecord, 'eventsUrl')
        ? (payload.eventsUrl ?? null)
        : (nextStatus === 'idle' ? null : existing?.eventsUrl ?? null),
      statusUrl: hasOwn(payloadRecord, 'statusUrl')
        ? (payload.statusUrl ?? null)
        : (nextStatus === 'idle' ? null : existing?.statusUrl ?? null),
      transcriptOwner: hasOwn(payloadRecord, 'transcriptOwner')
        ? payload.transcriptOwner
        : (nextStatus === 'idle' ? undefined : existing?.transcriptOwner),
      status: nextStatus,
      executionStatus: nextExecutionStatus,
      deliveryStatus: nextDeliveryStatus,
      messageCount: nextMessageCount,
      notify: nextNotify,
    }

    const isUnchanged = Boolean(existing) &&
      existing.sessionKey === nextSubBase.sessionKey &&
      existing.sessionId === nextSubBase.sessionId &&
      existing.sessionName === nextSubBase.sessionName &&
      existing.aiInstanceId === nextSubBase.aiInstanceId &&
      existing.aiName === nextSubBase.aiName &&
      existing.profileImageUrl === nextSubBase.profileImageUrl &&
      existing.source === nextSubBase.source &&
      existing.triggerId === nextSubBase.triggerId &&
      existing.executionId === nextSubBase.executionId &&
      existing.eventsUrl === nextSubBase.eventsUrl &&
      existing.statusUrl === nextSubBase.statusUrl &&
      existing.transcriptOwner === nextSubBase.transcriptOwner &&
      existing.status === nextSubBase.status &&
      existing.executionStatus === nextSubBase.executionStatus &&
      existing.deliveryStatus === nextSubBase.deliveryStatus &&
      existing.messageCount === nextSubBase.messageCount &&
      existing.notify === nextSubBase.notify
    // Store/event replay may deliver the same live subscription snapshot many times.
    // Treat an exact replay as a no-op: moving it to the front makes two pending
    // approvals alternately steal the leading slot and visually thrash forever.
    if (isUnchanged) {
      return state as ChatStore
    }

    const nextSub: ChatSubscription = {
      ...nextSubBase,
      lastUpdatedAt: isUnchanged ? existing!.lastUpdatedAt : Date.now(),
    }

    const nextOrder = state.chatSubscriptionOrder.filter((key) => key !== sessionKey)
    nextOrder.unshift(sessionKey)

    return {
      chatSubscriptions: { ...state.chatSubscriptions, [sessionKey]: nextSub },
      chatSubscriptionOrder: nextOrder,
    } as ChatStore
  }),

  unsubscribeChatSession: (sessionKey) => set((state) => {
    if (!sessionKey || !state.chatSubscriptions[sessionKey]) return state as ChatStore
    const { [sessionKey]: _removed, ...rest } = state.chatSubscriptions
    return {
      chatSubscriptions: rest,
      chatSubscriptionOrder: state.chatSubscriptionOrder.filter((key) => key !== sessionKey),
    } as ChatStore
  }),

  updateChatSubscriptionStatus: (sessionKey, status, options) => set((state) => {
    const existing = state.chatSubscriptions[sessionKey]
    if (!existing) return state as ChatStore

    const nextNotify = options?.notify ?? existing.notify
    const nextExecutionStatus = resolveNextExecutionStatus(status)
    const nextDeliveryStatus = isDeliveryStatusCompatibleWithRuntime(
      status,
      nextExecutionStatus,
      existing.deliveryStatus
    )
      ? existing.deliveryStatus
      : undefined
    const nextExecutionId = status === 'idle' ? undefined : existing.executionId
    const nextEventsUrl = status === 'idle' ? null : existing.eventsUrl ?? null
    const nextStatusUrl = status === 'idle' ? null : existing.statusUrl ?? null
    const nextTranscriptOwner = status === 'idle' ? undefined : existing.transcriptOwner
    if (
      existing.status === status &&
      existing.notify === nextNotify &&
      existing.executionStatus === nextExecutionStatus &&
      existing.deliveryStatus === nextDeliveryStatus &&
      existing.executionId === nextExecutionId &&
      existing.eventsUrl === nextEventsUrl &&
      existing.statusUrl === nextStatusUrl &&
      existing.transcriptOwner === nextTranscriptOwner
    ) {
      return state as ChatStore
    }

    return {
      chatSubscriptions: {
        ...state.chatSubscriptions,
        [sessionKey]: {
          ...existing,
          status,
          executionStatus: nextExecutionStatus,
          deliveryStatus: nextDeliveryStatus,
          executionId: nextExecutionId,
          eventsUrl: nextEventsUrl,
          statusUrl: nextStatusUrl,
          transcriptOwner: nextTranscriptOwner,
          notify: nextNotify,
          lastUpdatedAt: Date.now(),
        },
      },
    } as ChatStore
  }),

  markChatSubscriptionSeen: (sessionKey) => set((state) => {
    const existing = state.chatSubscriptions[sessionKey]
    if (!existing || !existing.notify) return state as ChatStore
    return {
      chatSubscriptions: {
        ...state.chatSubscriptions,
        [sessionKey]: {
          ...existing,
          notify: false,
          lastUpdatedAt: Date.now(),
        },
      },
    } as ChatStore
  }),

  migrateChatSubscriptionKey: (fromKey, toKey) => set((state) => {
    if (!fromKey || !toKey || fromKey === toKey) return state as ChatStore
    const fromSub = state.chatSubscriptions[fromKey]
    if (!fromSub) return state as ChatStore

    const toSub = state.chatSubscriptions[toKey]
    const merged: ChatSubscription = {
      ...fromSub,
      ...toSub,
      sessionKey: toKey,
      sessionId: toSub?.sessionId ?? toKey,
      sessionName: pickNonEmptyText(toSub?.sessionName, fromSub.sessionName),
      lastUpdatedAt: Date.now(),
    }

    const { [fromKey]: _removed, ...rest } = state.chatSubscriptions
    const nextSubscriptions = { ...rest, [toKey]: merged }
    const nextOrder = state.chatSubscriptionOrder
      .map((key) => (key === fromKey ? toKey : key))
      .filter((key, idx, arr) => arr.indexOf(key) === idx)

    return {
      chatSubscriptions: nextSubscriptions,
      chatSubscriptionOrder: nextOrder,
    } as ChatStore
  }),
})
