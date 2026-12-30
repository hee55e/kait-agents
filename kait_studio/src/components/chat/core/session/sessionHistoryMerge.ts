import { stableComparablePayloadSignature } from '../../../../utils/chatComparablePayload'
import { collectConversationResults } from '../conversationResults'
import type { ChatMessage } from '../types'

export function normalizeSessionHistoryMessageOrder(value: unknown): number | null {
  if (typeof value !== 'number' || !Number.isFinite(value)) return null
  return Math.trunc(value)
}

export function resolveOldestSessionHistoryMessageOrder(messages: ChatMessage[]): number | null {
  let oldest: number | null = null
  messages.forEach((message) => {
    const order = normalizeSessionHistoryMessageOrder(message?.message_order)
    if (order === null) return
    oldest = oldest === null ? order : Math.min(oldest, order)
  })
  return oldest
}

export function buildSessionHistoryMessageDedupeKey(message: ChatMessage): string {
  const messageId = typeof message?.message_id === 'string' ? message.message_id.trim() : ''
  if (messageId) return `id:${messageId}`
  const messageOrder = normalizeSessionHistoryMessageOrder(message?.message_order)
  if (messageOrder !== null) return `order:${messageOrder}`
  return stableComparablePayloadSignature({
    role: message?.role,
    timestamp: message?.timestamp,
    content: message?.content,
    blocks: message?.blocks,
  })
}

export function mergeOlderSessionHistoryMessages(
  olderMessages: ChatMessage[],
  currentMessages: ChatMessage[]
): ChatMessage[] {
  if (olderMessages.length === 0) return [...currentMessages]
  const current = [...currentMessages]
  const older: ChatMessage[] = []
  const byKey = new Map<string, { rows: ChatMessage[]; index: number }>()
  current.forEach((message, index) => {
    const key = buildSessionHistoryMessageDedupeKey(message)
    if (!byKey.has(key)) byKey.set(key, { rows: current, index })
  })
  olderMessages.forEach((message) => {
    const key = buildSessionHistoryMessageDedupeKey(message)
    const match = byKey.get(key)
    if (!match) {
      byKey.set(key, { rows: older, index: older.length })
      older.push(message)
      return
    }
    if (!message.result && !message.results?.length) return
    const existing = match.rows[match.index]
    const existingResults = collectConversationResults(existing)
    const results = collectConversationResults(existing, message)
    if (results.length !== existingResults.length) match.rows[match.index] = { ...existing, results }
  })
  return [...older, ...current]
}
