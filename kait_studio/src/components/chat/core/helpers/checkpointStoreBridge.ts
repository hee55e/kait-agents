import type { ChatMessage as StoreChatMessage } from '../../../../stores/chatStore'
import type { ChatMessage as CoreChatMessage } from '../types'

type StoreLastMessageUpdater =
  | Partial<StoreChatMessage>
  | ((message: StoreChatMessage) => Partial<StoreChatMessage>)

type CoreLastMessageUpdater =
  | Partial<CoreChatMessage>
  | ((message: CoreChatMessage) => Partial<CoreChatMessage>)

function pickStoreContent(value: unknown): StoreChatMessage['content'] | undefined {
  return value === undefined ? undefined : (value as StoreChatMessage['content'])
}

function pickCoreTimestamp(value: unknown): string {
  if (typeof value === 'string' && value.trim().length > 0) {
    return value
  }
  return new Date().toISOString()
}

function pickCoreContent(value: unknown): CoreChatMessage['content'] {
  return value === undefined ? '' : (value as CoreChatMessage['content'])
}

function sanitizePatchContent(
  patch: Partial<CoreChatMessage>
): Partial<StoreChatMessage> {
  if (!('content' in patch)) {
    return patch as unknown as Partial<StoreChatMessage>
  }
  const { content, ...rest } = patch as Record<string, unknown>
  const normalizedContent = pickStoreContent(content)
  if (normalizedContent === undefined) {
    return rest as Partial<StoreChatMessage>
  }
  return {
    ...rest,
    content: normalizedContent,
  } as Partial<StoreChatMessage>
}

export function toStoreChatMessage(message: CoreChatMessage): StoreChatMessage {
  const { content, ...rest } = message
  const normalizedContent = pickStoreContent(content)
  if (normalizedContent === undefined) {
    return rest as unknown as StoreChatMessage
  }
  return {
    ...rest,
    content: normalizedContent,
  } as unknown as StoreChatMessage
}

export function toStoreChatMessages(messages: CoreChatMessage[]): StoreChatMessage[] {
  return messages.map((message) => toStoreChatMessage(message))
}

export function toCoreChatMessage(
  message: StoreChatMessage,
  cache?: WeakMap<object, CoreChatMessage>
): CoreChatMessage {
  if (message && typeof message === 'object') {
    const cached = cache?.get(message as object)
    if (cached) {
      return cached
    }
  }

  const converted = {
    ...(message as Record<string, unknown>),
    timestamp: pickCoreTimestamp(message.timestamp),
    content: pickCoreContent(message.content),
  } as CoreChatMessage

  if (cache && message && typeof message === 'object') {
    cache.set(message as object, converted)
  }

  return converted
}

export function toCoreChatMessages(
  messages: readonly unknown[],
  cache?: WeakMap<object, CoreChatMessage>
): CoreChatMessage[] {
  return messages.map((message) => toCoreChatMessage(message as StoreChatMessage, cache))
}

export function toStoreLastMessageUpdater(
  updater: CoreLastMessageUpdater
): StoreLastMessageUpdater {
  if (typeof updater !== 'function') {
    return sanitizePatchContent(updater)
  }

  return (message: StoreChatMessage) => {
    const patch = updater(message as unknown as CoreChatMessage)
    return sanitizePatchContent(patch)
  }
}
