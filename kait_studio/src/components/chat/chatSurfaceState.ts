import { useEffect, useMemo, useRef } from 'react'

import { stableComparablePayloadSignature } from '../../utils/chatComparablePayload'

export interface ChatSurfaceMessageLike {
  message_id?: unknown
  message_order?: unknown
  role?: unknown
  content?: unknown
  isStreaming?: unknown
  timestamp?: unknown
  blocks?: unknown
  metadata?: unknown
  persistedCompareSources?: unknown
  result?: unknown
  results?: unknown
  pendingInputState?: unknown
}

interface StableChatSurfaceMessageEntry<T extends ChatSurfaceMessageLike> {
  signature: string | null
  message: T
}

interface StableChatSurfaceMessageCache<T extends ChatSurfaceMessageLike> {
  surfaceIdentity: string
  entries: Map<string, StableChatSurfaceMessageEntry<T>>
  messages: T[]
}

const EMPTY_CHAT_SURFACE_MESSAGES: ChatSurfaceMessageLike[] = []
const messageSignatureCache = new WeakMap<object, string>()

export type ChatSurfaceReadiness = 'messages' | 'empty' | 'opening'

export interface ChatSurfaceStateResult<T extends ChatSurfaceMessageLike> {
  renderedMessages: T[]
  showEmptyState: boolean
  showOpeningState: boolean
  readiness: ChatSurfaceReadiness
}

export function isTransientChatSurfaceIdentity(identity: string | null | undefined): boolean {
  const normalized = typeof identity === 'string' ? identity.trim() : ''
  if (!normalized) return true
  return normalized === 'default' || normalized.startsWith('draft-')
}

export function buildTransientStreamingAssistantMessage<T extends ChatSurfaceMessageLike>(): T {
  return {
    role: 'assistant',
    content: '',
    timestamp: new Date().toISOString(),
    isStreaming: true,
    blocks: [],
  } as T
}

function normalizeMessageRole(role: unknown): string {
  return typeof role === 'string' ? role.trim().toLowerCase() : ''
}

function normalizeMessageKeyPart(value: unknown): string {
  if (typeof value === 'string') return value.trim()
  if (typeof value === 'number' && Number.isFinite(value)) return String(Math.trunc(value))
  return ''
}

function resolveChatSurfaceMessageKeyBase<T extends ChatSurfaceMessageLike>(message: T, index: number): string {
  const messageId = normalizeMessageKeyPart(message?.message_id)
  if (messageId) return `id:${messageId}`

  const messageOrder = normalizeMessageKeyPart(message?.message_order)
  if (messageOrder) return `order:${messageOrder}`

  const timestamp = normalizeMessageKeyPart(message?.timestamp)
  const role = normalizeMessageRole(message?.role)
  if (timestamp || role) return `local:${role}:${timestamp}:${index}`

  return `index:${index}`
}

function resolveChatSurfaceMessageStableKey<T extends ChatSurfaceMessageLike>(
  message: T,
  index: number,
  keyCounts: Map<string, number>
): string {
  const baseKey = resolveChatSurfaceMessageKeyBase(message, index)
  const nextCount = (keyCounts.get(baseKey) || 0) + 1
  keyCounts.set(baseKey, nextCount)
  return nextCount === 1 ? baseKey : `${baseKey}#${nextCount}`
}

export function buildChatSurfaceMessageRenderSignature<T extends ChatSurfaceMessageLike>(message: T): string {
  if (!message || typeof message !== 'object') return ''
  const cached = messageSignatureCache.get(message)
  if (cached !== undefined) return cached
  const signature = stableComparablePayloadSignature({
    message_id: message?.message_id,
    message_order: message?.message_order,
    role: message?.role,
    content: message?.content,
    isStreaming: message?.isStreaming,
    timestamp: message?.timestamp,
    blocks: message?.blocks,
    metadata: message?.metadata,
    persistedCompareSources: message?.persistedCompareSources,
    result: message?.result,
    results: message?.results,
    pendingInputState: message?.pendingInputState,
  })
  messageSignatureCache.set(message, signature)
  return signature
}

function resolveStableChatSurfaceEntrySignature<T extends ChatSurfaceMessageLike>(
  entry: StableChatSurfaceMessageEntry<T>
): string {
  if (entry.signature !== null) return entry.signature
  const signature = buildChatSurfaceMessageRenderSignature(entry.message)
  entry.signature = signature
  return signature
}

function stabilizeChatSurfaceMessages<T extends ChatSurfaceMessageLike>(
  messages: T[],
  previousEntries: Map<string, StableChatSurfaceMessageEntry<T>> | null,
  previousMessages: T[] | null
): {
  messages: T[]
  entries: Map<string, StableChatSurfaceMessageEntry<T>>
} {
  if (messages.length === 0) {
    const emptyMessages = previousMessages && previousMessages.length === 0
      ? previousMessages
      : EMPTY_CHAT_SURFACE_MESSAGES as T[]
    return {
      messages: emptyMessages,
      entries: new Map(),
    }
  }

  const keyCounts = new Map<string, number>()
  const nextEntries = new Map<string, StableChatSurfaceMessageEntry<T>>()
  const nextMessages = messages.map((message, index) => {
    const stableKey = resolveChatSurfaceMessageStableKey(message, index, keyCounts)
    const previous = previousEntries?.get(stableKey)

    if (!previous) {
      nextEntries.set(stableKey, {
        signature: null,
        message,
      })
      return message
    }

    if (previous.message === message) {
      nextEntries.set(stableKey, previous)
      return message
    }

    const previousSignature = resolveStableChatSurfaceEntrySignature(previous)
    const signature = buildChatSurfaceMessageRenderSignature(message)
    const stableMessage = previousSignature === signature ? previous.message : message
    nextEntries.set(stableKey, {
      signature: previousSignature === signature ? previousSignature : signature,
      message: stableMessage,
    })
    return stableMessage
  })

  if (
    previousMessages &&
    previousMessages.length === nextMessages.length &&
    nextMessages.every((message, index) => message === previousMessages[index])
  ) {
    return {
      messages: previousMessages,
      entries: nextEntries,
    }
  }

  return {
    messages: nextMessages,
    entries: nextEntries,
  }
}

function useStableChatSurfaceMessages<T extends ChatSurfaceMessageLike>(
  messages: T[],
  surfaceIdentity: string
): T[] {
  const cacheRef = useRef<StableChatSurfaceMessageCache<T> | null>(null)

  const stableResult = useMemo(() => {
    const previousCache = cacheRef.current?.surfaceIdentity === surfaceIdentity
      ? cacheRef.current
      : null
    return stabilizeChatSurfaceMessages(
      messages,
      previousCache?.entries || null,
      previousCache?.messages || null
    )
  }, [messages, surfaceIdentity])

  useEffect(() => {
    cacheRef.current = {
      surfaceIdentity,
      entries: stableResult.entries,
      messages: stableResult.messages,
    }
  }, [stableResult.entries, stableResult.messages, surfaceIdentity])

  return stableResult.messages
}

function shouldAppendTransientStreamingAssistant<T extends ChatSurfaceMessageLike>(messages: T[]): boolean {
  if (messages.length === 0) return false
  const hasStreamingAssistant = messages.some((message) => (
    normalizeMessageRole(message?.role) === 'assistant' && Boolean(message?.isStreaming)
  ))
  if (hasStreamingAssistant) return false
  const lastMessage = messages[messages.length - 1]
  return normalizeMessageRole(lastMessage?.role) === 'user'
}

export function resolveChatSurfaceState<T extends ChatSurfaceMessageLike>({
  messages,
  fallbackMessages,
  isStreamingRecovery,
  isSessionOpening,
  transientStreamingAssistantMessage,
}: {
  messages?: T[] | null
  fallbackMessages?: T[] | null
  isStreamingRecovery: boolean
  isSessionOpening?: boolean
  transientStreamingAssistantMessage?: T | null
}): ChatSurfaceStateResult<T> {
  const currentMessages = Array.isArray(messages) ? messages : []
  const transientAssistantMessage = transientStreamingAssistantMessage || buildTransientStreamingAssistantMessage<T>()
  if (currentMessages.length > 0) {
    if (isStreamingRecovery && shouldAppendTransientStreamingAssistant(currentMessages)) {
      return {
        renderedMessages: [...currentMessages, transientAssistantMessage],
        showEmptyState: false,
        showOpeningState: false,
        readiness: 'messages',
      }
    }

    return {
      renderedMessages: currentMessages,
      showEmptyState: false,
      showOpeningState: false,
      readiness: 'messages',
    }
  }

  if (isStreamingRecovery) {
    const stableMessages = Array.isArray(fallbackMessages) ? fallbackMessages : []
    if (stableMessages.length > 0) {
      return {
        renderedMessages: stableMessages,
        showEmptyState: false,
        showOpeningState: false,
        readiness: 'messages',
      }
    }

    return {
      renderedMessages: [transientAssistantMessage],
      showEmptyState: false,
      showOpeningState: false,
      readiness: 'messages',
    }
  }

  if (isSessionOpening) {
    return {
      renderedMessages: [],
      showEmptyState: false,
      showOpeningState: true,
      readiness: 'opening',
    }
  }

  return {
    renderedMessages: [],
    showEmptyState: true,
    showOpeningState: false,
    readiness: 'empty',
  }
}

export function useStableChatSurfaceState<T extends ChatSurfaceMessageLike>({
  surfaceIdentity,
  messages,
  chatLoading,
  streamingPhase,
}: {
  surfaceIdentity?: string | null
  messages?: T[] | null
  chatLoading: boolean
  streamingPhase?: { phase?: string | null } | null
}): ChatSurfaceStateResult<T> & { isStreamingRecovery: boolean } {
  const normalizedIdentity =
    typeof surfaceIdentity === 'string' && surfaceIdentity.trim().length > 0
      ? surfaceIdentity.trim()
      : 'default'
  const inputMessages = Array.isArray(messages) ? messages : EMPTY_CHAT_SURFACE_MESSAGES as T[]
  const currentMessages = useStableChatSurfaceMessages(inputMessages, normalizedIdentity)
  const normalizedPhase =
    typeof streamingPhase?.phase === 'string' && streamingPhase.phase.trim().length > 0
      ? streamingPhase.phase.trim().toLowerCase()
      : 'idle'
  const isStreamingRecovery = Boolean(chatLoading && normalizedPhase !== 'idle')
  const isSessionOpening = Boolean(
    chatLoading &&
    normalizedPhase === 'idle' &&
    currentMessages.length === 0 &&
    !isTransientChatSurfaceIdentity(normalizedIdentity)
  )

  const lastStableMessagesRef = useRef<T[]>(currentMessages)
  const previousIdentityRef = useRef<string>(normalizedIdentity)
  const transientStreamingAssistantMessage = useMemo(
    () => (isStreamingRecovery ? buildTransientStreamingAssistantMessage<T>() : null),
    [isStreamingRecovery, normalizedIdentity]
  )

  useEffect(() => {
    const previousIdentity = previousIdentityRef.current
    const identityChanged = previousIdentity !== normalizedIdentity
    const allowTransientCarryOver =
      identityChanged &&
      isStreamingRecovery &&
      isTransientChatSurfaceIdentity(previousIdentity) &&
      !isTransientChatSurfaceIdentity(normalizedIdentity)

    if (identityChanged && !allowTransientCarryOver) {
      lastStableMessagesRef.current = []
    }

    previousIdentityRef.current = normalizedIdentity

    if (currentMessages.length > 0) {
      lastStableMessagesRef.current = currentMessages
      return
    }

    if (!isStreamingRecovery) {
      lastStableMessagesRef.current = []
    }
  }, [currentMessages, isStreamingRecovery, normalizedIdentity])

  const resolvedState = useMemo(
    () => resolveChatSurfaceState<T>({
      messages: currentMessages,
      fallbackMessages: lastStableMessagesRef.current,
      isStreamingRecovery,
      isSessionOpening,
      transientStreamingAssistantMessage,
    }),
    [currentMessages, isSessionOpening, isStreamingRecovery, transientStreamingAssistantMessage]
  )

  return {
    ...resolvedState,
    isStreamingRecovery,
  }
}
