import { normalizeCommandRunnerToolName } from './commandRunnerTools'

export interface BlockRenderPolicyBlock {
  type?: unknown
  toolName?: unknown
  tool_name?: unknown
  outputType?: unknown
  output_type?: unknown
  result?: unknown
  arguments?: unknown
  toolArgs?: unknown
  tool_args?: unknown
  [key: string]: unknown
}

export interface BlockRenderPolicyInput {
  block: BlockRenderPolicyBlock
  isLast?: boolean
  isStreaming?: boolean
}

function normalizeToken(value: unknown): string {
  return typeof value === 'string' ? value.trim().toLowerCase() : ''
}

function asRecord(value: unknown): Record<string, unknown> | null {
  return value && typeof value === 'object' && !Array.isArray(value)
    ? value as Record<string, unknown>
    : null
}

function resolveToolName(block: BlockRenderPolicyBlock): string {
  const rawToolName = normalizeToken(block.toolName ?? block.tool_name)
  return rawToolName ? normalizeCommandRunnerToolName(rawToolName) : ''
}

function resolveToolAction(block: BlockRenderPolicyBlock): string {
  const args = asRecord(block.arguments)
    || asRecord(block.toolArgs)
    || asRecord(block.tool_args)
  return normalizeToken(args?.action)
}

const LIVE_CRITICAL_STREAM_BLOCK_TYPES = new Set([
  'error',
  'hitl_request',
  'native_tool_call',
  'parallel_container',
  'perception_log',
  'processor_start',
  'tool_call',
  'tool_output',
  'visual_block',
])

export function isLikelyInteractiveTerminalBlock(block: BlockRenderPolicyBlock): boolean {
  if (normalizeToken(block.type) !== 'tool_call') return false

  const toolName = resolveToolName(block)
  const action = resolveToolAction(block)
  const outputType = normalizeToken(block.outputType ?? block.output_type)
  const result = asRecord(block.result)

  if (toolName === 'terminal') return true
  if (action === 'spawn') return true
  if (outputType === 'terminal') return true
  if (typeof result?.terminal_id === 'string' && result.terminal_id.trim()) return true
  if (typeof result?.stream_url === 'string' && result.stream_url.trim()) return true

  return false
}

export function shouldBlockRenderEagerly({ block, isLast, isStreaming }: BlockRenderPolicyInput): boolean {
  const type = normalizeToken(block.type)

  if (type === 'content') return true
  // A following token or terminal event must not remount the protected form
  // under a new Suspense wrapper and erase its locally verified receipt.
  if (type === 'hitl_request' && asRecord(block.browser_auth)) return true
  if (type === 'thinking') return Boolean(isStreaming && isLast)
  if (Boolean(isStreaming && isLast) && LIVE_CRITICAL_STREAM_BLOCK_TYPES.has(type)) {
    return true
  }

  return false
}

export function getInitialBlockExpandedState({ block, isLast, isStreaming }: BlockRenderPolicyInput): boolean {
  // Active Thinking is the live assistant document lane, so show the arriving Markdown
  // without asking for a second disclosure click. Other detail surfaces remain opt-in.
  if (normalizeToken(block.type) === 'thinking' && isLast && isStreaming) return true

  // Keep terminal/shell command segments collapsed by default even while streaming;
  // the row/header remains eager so status still updates without forcing the log open.
  return false
}
