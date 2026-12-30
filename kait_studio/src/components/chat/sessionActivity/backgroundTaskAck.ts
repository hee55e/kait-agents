/**
 * Canonical reader for the runtime background-task ack.
 *
 * The backend already answers a detached tool call with one fixed receipt
 * (`tool_background_task.v1`): `status: background_running`, `result_pending: true`,
 * a `tool_task_id`, and the handle the caller must keep for manual inspection.
 * The terminal result is delivered later by the execution journal wake path.
 *
 * Studio used to render that receipt as ordinary tool output, so a pending
 * auto-wake looked identical to a finished call. This module turns the receipt
 * into one shape every tool family can share, so "this will wake up" is shown
 * consistently instead of only for AI-network workers.
 */

export interface BackgroundTaskAck {
  /** Tool family that detached the work (`shell`, `generate`, `assets`, ...). */
  toolName: string
  /** Durable task identity used by the wake path and by manual inspection. */
  taskId: string
  /** Field name of the handle the caller keeps (for example `command_id`). */
  handleField: string | null
  /** Value of that handle; usually equals `taskId`. */
  handleId: string | null
  /** Why the call was detached, when the tool explains it. */
  reason: string | null
  /** Contract version reported by the ack, for forward compatibility. */
  contractVersion: string | null
}

export interface BackgroundTaskTerminalMarker {
  taskId: string
  terminal: boolean
}

const BACKGROUND_STATUS = 'background_running'

/** Flatten a tool result into plain text without assuming one storage shape. */
export function backgroundTextOf(value: unknown): string {
  if (value === null || value === undefined) return ''
  if (typeof value === 'string') return value
  if (typeof value === 'number' || typeof value === 'boolean') return String(value)
  if (Array.isArray(value)) {
    return value.map((item) => backgroundTextOf(item)).filter(Boolean).join('\n')
  }
  if (typeof value === 'object') {
    const record = value as Record<string, unknown>
    // Text-part shapes (`{text}`, `{content}`, `{message}`) carry the receipt body;
    // nested `result`/`output` appear when a handler wraps its own payload.
    for (const key of ['text', 'content', 'message', 'output', 'result']) {
      if (record[key] !== undefined) {
        const nested = backgroundTextOf(record[key])
        if (nested) return nested
      }
    }
  }
  return ''
}

function readLine(text: string, key: string): string | null {
  // Receipt keys are emitted one per line as `key: value`.
  const match = new RegExp(`^\\s*${key}\\s*:\\s*(.+?)\\s*$`, 'm').exec(text)
  return match ? match[1] : null
}

function readHandle(text: string): { field: string | null; id: string | null } {
  const raw = readLine(text, 'handle')
  if (!raw) return { field: null, id: null }
  try {
    const parsed = JSON.parse(raw) as Record<string, unknown>
    const field = typeof parsed.field === 'string' ? parsed.field.trim() : ''
    const id = typeof parsed.id === 'string' ? parsed.id.trim() : ''
    return { field: field || null, id: id || null }
  } catch {
    return { field: null, id: null }
  }
}

function readContractVersion(text: string): string | null {
  const raw = readLine(text, 'tool_background_task')
  if (!raw) return null
  try {
    const parsed = JSON.parse(raw) as Record<string, unknown>
    const version = typeof parsed.contract_version === 'string' ? parsed.contract_version.trim() : ''
    return version || null
  } catch {
    return null
  }
}

/**
 * Return the background ack carried by one tool result, or null when the result
 * is an ordinary answer. Requires the explicit `result_pending: true` marker so a
 * terminal result that merely mentions the word "background" is never misread.
 */
export function parseBackgroundTaskAck(
  result: unknown,
  fallbackToolName?: string | null,
): BackgroundTaskAck | null {
  const text = backgroundTextOf(result)
  if (!text) return null
  if (!/result_pending\s*:\s*true/i.test(text)) return null

  const status = readLine(text, 'status')
  const taskId = readLine(text, 'tool_task_id')
  if (!taskId) return null
  // A terminal result may echo `result_pending: false`; only a running ack qualifies.
  if (status && status.trim().toLowerCase() !== BACKGROUND_STATUS) return null

  const handle = readHandle(text)
  const toolName = (readLine(text, 'tool_name') || fallbackToolName || '').trim()

  return {
    toolName: toolName || 'tool',
    taskId: taskId.trim(),
    handleField: handle.field,
    handleId: handle.id,
    reason: (readLine(text, 'background_reason') || '').trim() || null,
    contractVersion: readContractVersion(text),
  }
}

/**
 * Status words the runtime reports once detached work has stopped running.
 *
 * The wake notification carries its status as an XML attribute, so it needs its own
 * vocabulary instead of the `key: value` markers below. Failures settle too: the
 * badge promises a wake, and a failed task has already woken the conversation.
 */
const TERMINAL_STATUSES = new Set([
  'completed',
  'complete',
  'succeeded',
  'success',
  'failed',
  'failure',
  'error',
  'cancelled',
  'canceled',
  'killed',
  'aborted',
  'expired',
  'timeout',
  'timed_out',
])

/**
 * Recognize the runtime's terminal wake notification.
 *
 * The producer (`tool_background_task_prompt.py`) wakes the conversation with:
 *   <tool_background_task_notification event_type="tool_background_terminal"
 *     tool_name="..." tool_task_id="..." status="completed">
 * That status is an XML attribute, so `operation_status: completed` never matches it
 * and a finished task stayed counted as running forever.
 *
 * The whole opening tag must match, not a loose `status="..."` anywhere in the text.
 * Prose and tool output routinely quote these strings — a transcript that merely
 * *discusses* a completion would otherwise settle live work.
 */
const TERMINAL_NOTIFICATION_RE = new RegExp(
  '<tool_background_task_notification'
  + '(?=[^>]*\\bevent_type="tool_background_terminal")'
  + '[^>]*\\bstatus="([^"]*)"',
  'i',
)

function isTerminalNotification(text: string): boolean {
  const match = TERMINAL_NOTIFICATION_RE.exec(text)
  if (!match) return false
  return TERMINAL_STATUSES.has(match[1].trim().toLowerCase())
}

/**
 * Detect that a later result already settled a background task, so the UI stops
 * promising a wake that already happened.
 */
export function parseBackgroundTaskTerminal(
  result: unknown,
  taskIds: ReadonlySet<string>,
): string | null {
  const text = backgroundTextOf(result)
  if (!text) return null
  // A running ack is not a settlement even though it names the same task id.
  if (/result_pending\s*:\s*true/i.test(text)) return null

  const settled =
    /result_pending\s*:\s*false/i.test(text)
    || /terminal_result_available\s*:\s*true/i.test(text)
    || /operation_status\s*:\s*completed/i.test(text)
    || isTerminalNotification(text)
  if (!settled) return null

  for (const taskId of taskIds) {
    if (taskId && text.includes(taskId)) return taskId
  }
  return null
}
