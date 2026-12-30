import type { ChatMessage } from '../types'

export const RESTART_HISTORY_LATER_ACTIVITY = 'restart_history_later_activity'

export function isRestartHistoryHold(reason: unknown): boolean {
  return reason === 'restart_history_unverified' || reason === RESTART_HISTORY_LATER_ACTIVITY
}

type AssistantCheckpointMessage = Pick<Partial<ChatMessage>, 'role' | 'metadata'>

const LEGACY_PROJECTION_KIND = 'provisional_assistant_stream_progress_checkpoint'
const LEGACY_PROJECTION_SOURCE = 'conversation_stream_progress_checkpoint'
const ASSISTANT_FINALITY_SCHEMA = 'kait.assistant_response_finality.v1'

function asRecord(value: unknown): Record<string, unknown> | null {
  return value && typeof value === 'object' && !Array.isArray(value)
    ? value as Record<string, unknown>
    : null
}

function readMetadataText(message: AssistantCheckpointMessage, key: string): string {
  const metadata = asRecord(message.metadata)
  const value = metadata?.[key]
  return typeof value === 'string' ? value.trim() : ''
}

function hasExplicitTerminalAssistantFinality(message: AssistantCheckpointMessage): boolean {
  const metadata = asRecord(message.metadata)
  const finality = asRecord(metadata?.assistant_response_finality)
  return Boolean(
    finality
    && finality.schema === ASSISTANT_FINALITY_SCHEMA
    && finality.state === 'final'
    && finality.terminal === true
    && finality.semantic_final === true
    && finality.durable_checkpoint === true
  )
}

/**
 * Decode-only compatibility for assistant rows written by the removed routine
 * stream-progress producer. Explicit canonical finality always wins over stale
 * legacy markers so this predicate can never reopen a terminal response.
 */
export function isLegacyProvisionalAssistantCheckpoint(
  message: AssistantCheckpointMessage,
): boolean {
  if (message.role !== 'assistant' || hasExplicitTerminalAssistantFinality(message)) {
    return false
  }

  const metadata = asRecord(message.metadata)
  const finality = asRecord(metadata?.assistant_response_finality)
  const finalityState = typeof finality?.state === 'string'
    ? finality.state.trim().toLowerCase()
    : ''

  return finalityState === 'provisional'
    || readMetadataText(message, 'projection_kind') === LEGACY_PROJECTION_KIND
    || readMetadataText(message, 'projection_source') === LEGACY_PROJECTION_SOURCE
}

/**
 * Durable interruption truth for a persisted assistant row.
 *
 * `interrupted` and `interrupt_reason` are persistence-allowlisted keys, so when
 * they are present the row itself states that the turn did not finish. History
 * rebuild previously stamped every assistant row `committed`, which relabelled
 * an interrupted turn as a completed answer after reload. Explicit terminal
 * finality still wins: a successor row that finished must not be downgraded by a
 * stale marker.
 */
export function resolveDurableAssistantInterruptionState(
  message: AssistantCheckpointMessage,
): 'interrupted' | null {
  if (message.role !== 'assistant' || hasExplicitTerminalAssistantFinality(message)) {
    return null
  }

  const metadata = asRecord(message.metadata)
  if (!metadata) return null
  if (metadata.interrupted === true) return 'interrupted'

  return readMetadataText(message, 'interrupt_reason') ? 'interrupted' : null
}
