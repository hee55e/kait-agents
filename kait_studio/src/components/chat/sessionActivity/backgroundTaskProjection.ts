import type { ChatMessage } from '../core/types'

import {
  backgroundTextOf,
  parseBackgroundTaskAck,
  parseBackgroundTaskTerminal,
  type BackgroundTaskAck,
} from './backgroundTaskAck'

export interface BackgroundTaskActivityItem {
  /** Stable identity for rendering keys and dedupe. */
  id: string
  taskId: string
  toolName: string
  handleField: string | null
  handleId: string | null
  reason: string | null
}

interface BlockLike {
  type?: string
  toolName?: string
  result?: unknown
  text?: unknown
}

function blocksOf(message: Partial<ChatMessage> | null | undefined): BlockLike[] {
  const blocks = message?.blocks
  return Array.isArray(blocks) ? (blocks as BlockLike[]) : []
}

function collectAcks(messages: Array<Partial<ChatMessage> | null | undefined>): BackgroundTaskAck[] {
  const acks: BackgroundTaskAck[] = []
  for (const message of messages) {
    for (const block of blocksOf(message)) {
      if (block?.type !== 'tool_call' && block?.type !== 'native_tool_call') continue
      const ack = parseBackgroundTaskAck(block.result, block.toolName)
      if (ack) acks.push(ack)
    }
  }
  return acks
}

/**
 * Collect every body a settlement could arrive in, so a later result can be matched
 * against a pending ack regardless of which tool family produced it.
 *
 * The runtime delivers a terminal wake as a *user* message
 * (`<tool_background_task_notification ... status="completed">`). Non-assistant
 * history resolves with `blocks: null` (`resolveTranscriptBlocks`), so the wake text
 * lives in `message.content` and a blocks-only scan never saw it — which is why a
 * finished task stayed counted as running forever.
 *
 * Message content is admitted only when it *is* the wake, i.e. it opens with the
 * notification tag. Prose and tool output routinely quote a task id next to
 * `operation_status: completed` while merely discussing it; scanning arbitrary
 * message text let a conversation about a task settle the task itself (observed:
 * a diagnostic message falsely settled a still-orphaned observer).
 */
const WAKE_PREFIX_RE = /^\s*<tool_background_task_notification\b/i

function collectResultBodies(messages: Array<Partial<ChatMessage> | null | undefined>): unknown[] {
  const bodies: unknown[] = []
  for (const message of messages) {
    // Stored content is a part array (`[{type:'text',text}]`), not a bare string, so
    // flatten it before testing the prefix.
    const contentText = backgroundTextOf(message?.content)
    if (contentText && WAKE_PREFIX_RE.test(contentText)) bodies.push(contentText)
    for (const block of blocksOf(message)) {
      if (block?.result !== undefined) bodies.push(block.result)
      const blockText = backgroundTextOf(block?.text)
      if (blockText && WAKE_PREFIX_RE.test(blockText)) bodies.push(blockText)
    }
  }
  return bodies
}

/**
 * Project the conversation's outstanding background work.
 *
 * A tool call that answered with the runtime's `background_running` receipt is
 * work the runtime still owes this conversation: the terminal result arrives by
 * auto-wake, not by another user message. Once a later result settles that task
 * id the item disappears, so the UI never promises a wake that already happened.
 */
export function buildBackgroundTaskActivity(
  messages: Array<Partial<ChatMessage> | null | undefined>,
): BackgroundTaskActivityItem[] {
  const acks = collectAcks(messages)
  if (acks.length === 0) return []

  const byTaskId = new Map<string, BackgroundTaskAck>()
  for (const ack of acks) {
    if (!byTaskId.has(ack.taskId)) byTaskId.set(ack.taskId, ack)
  }

  const bodies = collectResultBodies(messages)
  const pendingIds = new Set(byTaskId.keys())
  const settled = new Set<string>()
  for (const body of bodies) {
    const settledId = parseBackgroundTaskTerminal(body, pendingIds)
    if (settledId) settled.add(settledId)
  }

  return [...byTaskId.values()]
    .filter((ack) => !settled.has(ack.taskId))
    .map((ack) => ({
      id: `background:${ack.taskId}`,
      taskId: ack.taskId,
      toolName: ack.toolName,
      handleField: ack.handleField,
      handleId: ack.handleId,
      reason: ack.reason,
    }))
}

/** Distinct tool families with outstanding work, ordered for a stable label. */
export function backgroundTaskToolNames(
  tasks: readonly BackgroundTaskActivityItem[],
): string[] {
  return [...new Set(tasks.map((task) => task.toolName).filter(Boolean))].sort()
}
