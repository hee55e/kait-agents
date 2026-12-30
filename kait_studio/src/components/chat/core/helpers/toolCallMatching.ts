import type { ChatBlock, ToolCallBlock } from '../../utils/messageHelpers'
import {
  extractCommandRunnerCommandId,
  getCommandRunnerRuntime,
  isToolCallIncomplete,
  normalizeToolName,
} from '../../utils/toolRuntime'

export function isBackgroundCommandStillRunning(toolName: unknown, result: unknown): boolean {
  return getCommandRunnerRuntime(
    typeof toolName === 'string' ? toolName : undefined,
    result
  ).isBackgroundRunning
}

function resolveIncomingCommandId(
  toolName: string | undefined,
  options: { incomingArguments?: unknown; incomingResult?: unknown } = {}
): string | null {
  return extractCommandRunnerCommandId(toolName, {
    arguments: options.incomingArguments,
    result: options.incomingResult,
  })
}

function resolveBlockCommandId(block: ChatBlock): string | null {
  if (block.type !== 'tool_call') return null
  const typed = block as ToolCallBlock
  const explicitCommandId = (typed as { commandId?: unknown }).commandId
  if (typeof explicitCommandId === 'string' && explicitCommandId.trim().length > 0) {
    return explicitCommandId.trim()
  }
  return extractCommandRunnerCommandId(typed.toolName, {
    arguments: typed.arguments,
    result: typed.result,
  })
}

function isIncompleteToolCall(block: ChatBlock): block is ToolCallBlock {
  return block.type === 'tool_call' && isToolCallIncomplete(block as ToolCallBlock)
}

export function findToolCallMatchIndexForResult(
  blocks: ChatBlock[],
  resultCallId: string | undefined,
  toolName: string | undefined,
  options: { incomingArguments?: unknown; incomingResult?: unknown } = {}
): number {
  const normalizedToolName = normalizeToolName(toolName)
  const incomingCommandId = resolveIncomingCommandId(toolName, options)

  if (normalizedToolName && incomingCommandId) {
    for (let i = blocks.length - 1; i >= 0; i--) {
      const block = blocks[i]
      if (!isIncompleteToolCall(block)) continue
      if (
        normalizeToolName(block.toolName) === normalizedToolName &&
        resolveBlockCommandId(block) === incomingCommandId
      ) {
        return i
      }
    }
  }

  if (resultCallId) {
    for (let i = blocks.length - 1; i >= 0; i--) {
      const block = blocks[i]
      if (block.type !== 'tool_call') continue
      if ((block as ToolCallBlock).callId === resultCallId) {
        return i
      }
    }
  }

  if (normalizedToolName) {
    for (let i = blocks.length - 1; i >= 0; i--) {
      const block = blocks[i]
      if (!isIncompleteToolCall(block)) continue
      if (normalizeToolName(block.toolName) === normalizedToolName) {
        return i
      }
    }
  }

  // Without commandId, callId, or tool-name identity, a result may bind only
  // when exactly one call is still in flight. Picking the latest call here
  // mutates an unrelated trace whenever multiple tools overlap.
  let soleIncompleteIndex = -1
  for (let i = blocks.length - 1; i >= 0; i--) {
    if (!isIncompleteToolCall(blocks[i])) continue
    if (soleIncompleteIndex !== -1) return -1
    soleIncompleteIndex = i
  }

  return soleIncompleteIndex
}
