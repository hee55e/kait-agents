/**
 * Runtime activity signal for the motion avatar.
 *
 * The runtime knows execution status only: idle / streaming / hitl / completed /
 * error. What the AI is *doing* while streaming — thinking, calling a tool,
 * driving a browser, reading corpus — is already carried by the message blocks
 * the chat surface renders (ChatMessage derives its StreamingPhase from them),
 * but none of it reached the motion avatar: the companion collapsed everything
 * into a single `isStreaming` boolean, so every activity resolved to one slot.
 *
 * This module derives an OPEN activity key from those same blocks. The key is
 * data, not an enum: a slot may declare any activity string it wants and the
 * renderer never interprets it. Adding a new activity needs no change here to
 * become usable — it only needs a slot that names it.
 *
 * `activityFromToolName` is the single place that guesses meaning from a tool
 * name, and it falls back to 'tool' rather than inventing a category. A tool it
 * does not recognise is not an error: it is a tool.
 */

/** A chat block, narrowed to the fields this resolver reads. */
export interface ActivityBlockLike {
  type?: unknown
  completed?: unknown
  status?: unknown
  toolName?: unknown
  tool_name?: unknown
  content?: unknown
  [key: string]: unknown
}

/** A chat message, narrowed to the fields this resolver reads. */
export interface ActivityMessageLike {
  role?: unknown
  content?: unknown
  blocks?: unknown
  isStreaming?: unknown
}

/**
 * An open activity key. The union below documents what the runtime currently
 * produces; it is deliberately `string` so a new activity is data, not a type
 * change, and so an Owner-authored slot can use a key nothing here knows.
 */
export type RuntimeActivity = string

export const RUNTIME_ACTIVITIES = {
  IDLE: 'idle',
  WAITING: 'waiting',
  ERROR: 'error',
  THINKING: 'thinking',
  TOOL: 'tool',
  BROWSER: 'browser',
  CORPUS: 'corpus',
  WRITING: 'writing',
  PROCESSING: 'processing',
} as const

function asText(value: unknown): string {
  return typeof value === 'string' ? value.trim() : ''
}

function readToolName(block: ActivityBlockLike): string {
  return asText(block.toolName) || asText(block.tool_name)
}

function isSettledToolStatus(status: string): boolean {
  return status === 'completed' || status === 'done' || status === 'error' || status === 'cancelled'
}

/**
 * Map a tool name onto an activity key.
 *
 * Only the browser and corpus families are distinguished, because those are the
 * two the Owner named as visually distinct. Everything else stays 'tool' — an
 * unrecognised tool is not a new category, and guessing more would make the
 * vocabulary grow without a slot to answer for it.
 */
export function activityFromToolName(toolName: string): RuntimeActivity {
  const name = toolName.trim().toLowerCase()
  if (!name) return RUNTIME_ACTIVITIES.TOOL
  if (name.includes('browser')) return RUNTIME_ACTIVITIES.BROWSER
  if (name.includes('corpus')) return RUNTIME_ACTIVITIES.CORPUS
  return RUNTIME_ACTIVITIES.TOOL
}

function readBlocks(message: ActivityMessageLike): ActivityBlockLike[] {
  const raw = message.blocks
  if (!Array.isArray(raw)) return []
  return raw.filter((block): block is ActivityBlockLike => Boolean(block) && typeof block === 'object')
}

/**
 * Derive the activity from the message's own blocks.
 *
 * Order matters and mirrors what the chat surface shows: rendered content means
 * the model is writing; otherwise the newest unfinished block names the step.
 * Returns null when the blocks say nothing, so the caller can fall back to the
 * execution status instead of guessing.
 */
export function activityFromBlocks(blocks: ActivityBlockLike[]): RuntimeActivity | null {
  for (let index = blocks.length - 1; index >= 0; index -= 1) {
    const block = blocks[index]
    if (asText(block?.type).toLowerCase() !== 'content') continue
    if (asText(block.content)) return RUNTIME_ACTIVITIES.WRITING
    break
  }

  for (let index = blocks.length - 1; index >= 0; index -= 1) {
    const block = blocks[index]
    if (!block) continue
    const type = asText(block.type).toLowerCase()
    if (!type) continue
    if (block.completed === true) continue

    if (type === 'thinking') return RUNTIME_ACTIVITIES.THINKING
    if (type === 'native_tool_call') return activityFromToolName(readToolName(block))
    if (type === 'tool_call') {
      if (isSettledToolStatus(asText(block.status).toLowerCase())) continue
      return activityFromToolName(readToolName(block))
    }
    if (type === 'processor_start') return RUNTIME_ACTIVITIES.PROCESSING
  }

  return null
}

/**
 * The activity the motion avatar should show.
 *
 * Execution status wins for the states that are not about *what* the AI is
 * doing but whether it needs the Owner (waiting) or failed (error). While
 * streaming, the blocks decide. With no blocks yet the AI is still starting up,
 * so 'processing' is the honest answer rather than 'idle'.
 */
export function resolveMotionActivity(input: {
  message?: ActivityMessageLike | null
  runtimeStatus?: string | null
  isStreaming?: boolean
}): RuntimeActivity {
  const runtimeStatus = asText(input.runtimeStatus).toLowerCase()
  if (runtimeStatus === 'hitl' || runtimeStatus === 'interrupted') return RUNTIME_ACTIVITIES.WAITING
  if (runtimeStatus === 'error' || runtimeStatus === 'failed' || runtimeStatus === 'timeout') {
    return RUNTIME_ACTIVITIES.ERROR
  }

  const message = input.message ?? null
  const streaming = input.isStreaming === true
    || message?.isStreaming === true
    || runtimeStatus === 'streaming'
    || runtimeStatus === 'running'

  if (!streaming) return RUNTIME_ACTIVITIES.IDLE
  if (!message) return RUNTIME_ACTIVITIES.PROCESSING

  if (asText(message.role).toLowerCase() === 'user') return RUNTIME_ACTIVITIES.IDLE

  const fromBlocks = activityFromBlocks(readBlocks(message))
  if (fromBlocks) return fromBlocks

  if (asText(message.content)) return RUNTIME_ACTIVITIES.WRITING
  return RUNTIME_ACTIVITIES.PROCESSING
}

/**
 * The newest assistant message that is still streaming, or the newest assistant
 * message at all. The companion needs the live one; when nothing streams the
 * caller passes the settled one so a completed turn can still show its last
 * activity instead of snapping to idle.
 */
export function selectActivityMessage<T extends ActivityMessageLike>(
  messages: readonly T[] | null | undefined,
): T | null {
  if (!Array.isArray(messages) || messages.length === 0) return null
  for (let index = messages.length - 1; index >= 0; index -= 1) {
    const message = messages[index]
    if (!message) continue
    if (asText(message.role).toLowerCase() === 'user') continue
    if (message.isStreaming === true) return message
  }
  for (let index = messages.length - 1; index >= 0; index -= 1) {
    const message = messages[index]
    if (!message) continue
    if (asText(message.role).toLowerCase() === 'user') continue
    return message
  }
  return null
}
