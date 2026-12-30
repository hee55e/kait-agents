import type {
  ChatBlock,
  NativeToolCallBlock,
  ParallelContainerBlock,
  ParallelSlot,
  ToolCallBlock,
} from './messageHelpers'
import {
  isCommandRunnerToolName,
  normalizeCommandRunnerToolName,
} from './commandRunnerTools'
import { normalizeCorpusToolName } from '../../../utils/corpusTool'

const COMMAND_RUNNER_NESTED_KEYS = ['output', 'result', 'data', 'payload'] as const

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

export function normalizeToolName(toolName: unknown): string {
  const commandNormalized = normalizeCommandRunnerToolName(toolName)
  return normalizeCorpusToolName(commandNormalized)
}

function normalizeCommandStatus(value: unknown): string | null {
  if (typeof value !== 'string') return null
  const normalized = value.trim().toLowerCase()
  if (!normalized) return null
  if (normalized === 'running') return 'running'
  if (normalized === 'done' || normalized === 'completed') return 'done'
  if (normalized === 'error' || normalized === 'failed') return 'error'
  if (normalized === 'not_found' || normalized === 'not-found') return 'not_found'
  return null
}

function parseArgumentsPayload(argumentsValue: unknown): Record<string, unknown> | null {
  if (isRecord(argumentsValue)) return argumentsValue
  if (typeof argumentsValue !== 'string') return null
  const trimmed = argumentsValue.trim()
  if (!trimmed.startsWith('{') && !trimmed.startsWith('[')) return null
  try {
    const parsed = JSON.parse(trimmed) as unknown
    return isRecord(parsed) ? parsed : null
  } catch {
    return null
  }
}

function parseResultPayload(result: unknown): Record<string, unknown> | null {
  if (isRecord(result)) return result
  if (typeof result !== 'string') return null
  const trimmed = result.trim()
  if (!trimmed.startsWith('{') && !trimmed.startsWith('[')) return null
  try {
    const parsed = JSON.parse(trimmed) as unknown
    return isRecord(parsed) ? parsed : null
  } catch {
    return null
  }
}

function pickCommandId(payload: Record<string, unknown> | null): string | null {
  if (!payload) return null
  const directCommandId = payload.command_id
  if (typeof directCommandId === 'string' && directCommandId.trim().length > 0) {
    return directCommandId.trim()
  }
  for (const key of COMMAND_RUNNER_NESTED_KEYS) {
    const nestedPayload = payload[key]
    if (!isRecord(nestedPayload)) continue
    const nestedCommandId = pickCommandId(nestedPayload)
    if (nestedCommandId) return nestedCommandId
  }
  return null
}

function pickCommandStatus(payload: Record<string, unknown> | null): string | null {
  if (!payload) return null
  const directStatus = normalizeCommandStatus(payload.status)
  if (directStatus) return directStatus
  for (const key of COMMAND_RUNNER_NESTED_KEYS) {
    const nestedPayload = payload[key]
    if (!isRecord(nestedPayload)) continue
    const nestedStatus = pickCommandStatus(nestedPayload)
    if (nestedStatus) return nestedStatus
  }
  return null
}

export function isToolCallIncomplete(block: ToolCallBlock): boolean {
  if (block.completed === true) return false
  const status = typeof block.status === 'string' ? block.status : ''
  return status !== 'completed' && status !== 'error' && status !== 'cancelled'
}

function isNativeToolCallIncomplete(block: NativeToolCallBlock): boolean {
  if (block.completed === true) return false
  const status = typeof block.status === 'string' ? block.status : ''
  return status !== 'completed' && status !== 'error'
}

export function extractCommandRunnerCommandId(
  toolName: string | undefined,
  options: { arguments?: unknown; result?: unknown } = {}
): string | null {
  const normalizedToolName = normalizeToolName(toolName)
  if (!isCommandRunnerToolName(normalizedToolName)) {
    return null
  }
  const fromResult = pickCommandId(parseResultPayload(options.result))
  if (fromResult) return fromResult
  return pickCommandId(parseArgumentsPayload(options.arguments))
}


export function mergeToolArguments(
  previousArguments: unknown,
  incomingArguments: unknown
): Record<string, unknown> | undefined {
  const previous = isRecord(previousArguments) ? previousArguments : null
  const incoming = isRecord(incomingArguments) ? incomingArguments : null
  if (!previous && !incoming) return undefined
  if (!previous && incoming) return { ...incoming }
  if (previous && !incoming) return { ...previous }

  const merged = { ...(previous as Record<string, unknown>), ...(incoming as Record<string, unknown>) }
  const incomingCommand = (incoming as Record<string, unknown>).command
  if (
    !(typeof incomingCommand === 'string' && incomingCommand.trim().length > 0) &&
    typeof (previous as Record<string, unknown>).command === 'string'
  ) {
    merged.command = (previous as Record<string, unknown>).command
  }
  return merged
}

function resolveToolBlockCommandId(block: ToolCallBlock): string | null {
  const explicitCommandId = (block as { commandId?: unknown }).commandId
  if (typeof explicitCommandId === 'string' && explicitCommandId.trim().length > 0) {
    return explicitCommandId.trim()
  }
  return extractCommandRunnerCommandId(block.toolName, {
    arguments: block.arguments,
    result: block.result,
  })
}

export function getCommandRunnerRuntime(
  toolName: string | undefined,
  result: unknown
): { isBackgroundRunning: boolean; status: string | null } {
  const normalizedToolName = normalizeToolName(toolName)
  if (!isCommandRunnerToolName(normalizedToolName)) {
    return { isBackgroundRunning: false, status: null }
  }

  const resultPayload = parseResultPayload(result)
  if (!resultPayload) {
    return { isBackgroundRunning: false, status: null }
  }

  const status = pickCommandStatus(resultPayload)
  const commandId = extractCommandRunnerCommandId(toolName, { result })
  const hasCommandId = typeof commandId === 'string' && commandId.trim().length > 0
  return {
    status,
    isBackgroundRunning: hasCommandId && status === 'running',
  }
}

export function findMatchingToolCallIndex(
  blocks: ChatBlock[],
  resultCallId: string | undefined,
  incomingToolName: string | undefined,
  options: { incomingArguments?: unknown; incomingResult?: unknown } = {}
): number {
  const normalizedIncomingToolName = normalizeToolName(incomingToolName)
  const incomingCommandId = extractCommandRunnerCommandId(incomingToolName, {
    arguments: options.incomingArguments,
    result: options.incomingResult,
  })

  if (normalizedIncomingToolName && incomingCommandId) {
    for (let i = blocks.length - 1; i >= 0; i -= 1) {
      const block = blocks[i]
      if (block.type !== 'tool_call') continue
      const toolBlock = block as ToolCallBlock
      if (
        normalizeToolName(toolBlock.toolName) === normalizedIncomingToolName &&
        resolveToolBlockCommandId(toolBlock) === incomingCommandId &&
        isToolCallIncomplete(toolBlock)
      ) {
        return i
      }
    }
  }

  if (resultCallId) {
    for (let i = blocks.length - 1; i >= 0; i -= 1) {
      const block = blocks[i]
      if (block.type !== 'tool_call') continue
      if ((block as ToolCallBlock).callId === resultCallId) {
        return i
      }
    }
  }

  if (normalizedIncomingToolName) {
    for (let i = blocks.length - 1; i >= 0; i -= 1) {
      const block = blocks[i]
      if (block.type !== 'tool_call') continue
      const toolBlock = block as ToolCallBlock
      if (
        normalizeToolName(toolBlock.toolName) === normalizedIncomingToolName &&
        isToolCallIncomplete(toolBlock)
      ) {
        return i
      }
    }
  }

  // Identity-less fallback: only safe when exactly one tool call is in flight.
  // With no commandId/callId/toolName match AND multiple incomplete calls pending,
  // returning the most-recent one would bind this result to an unrelated call
  // (a parallel tool card shows another call's output). Decline instead of guessing.
  let soleIncompleteIndex = -1
  for (let i = blocks.length - 1; i >= 0; i -= 1) {
    const block = blocks[i]
    if (block.type !== 'tool_call') continue
    if (isToolCallIncomplete(block as ToolCallBlock)) {
      if (soleIncompleteIndex !== -1) {
        return -1
      }
      soleIncompleteIndex = i
    }
  }

  return soleIncompleteIndex
}

export function finalizeTerminalBlocks(blocks: ChatBlock[]): ChatBlock[] {
  return blocks.map((block) => {
    if (block.type === 'tool_call') {
      const typed = block as ToolCallBlock
      if (!isToolCallIncomplete(typed)) return block
      const runtime = getCommandRunnerRuntime(typed.toolName, typed.result)
      if (runtime.isBackgroundRunning) {
        return {
          ...typed,
          status: 'running',
          completed: false,
        } as ToolCallBlock
      }
      return {
        ...typed,
        status: 'completed',
        completed: true,
      } as ToolCallBlock
    }

    if (block.type === 'native_tool_call') {
      const typed = block as NativeToolCallBlock
      if (!isNativeToolCallIncomplete(typed)) return block
      return {
        ...typed,
        status: 'completed',
        completed: true,
      } as NativeToolCallBlock
    }

    if (block.type === 'processor_start') {
      const typed = block as { completed?: boolean }
      if (typed.completed === true) return block
      return {
        ...block,
        completed: true,
      } as ChatBlock
    }

    if (block.type !== 'parallel_container') {
      return block
    }

    const container = block as ParallelContainerBlock
    return {
      ...container,
      slots: container.slots.map((slot) => finalizeParallelSlot(slot)),
    } as ParallelContainerBlock
  })
}

function finalizeParallelSlot(slot: ParallelSlot): ParallelSlot {
  return {
    ...slot,
    status: slot.status === 'running' ? 'completed' : slot.status,
    blocks: finalizeTerminalBlocks(slot.blocks),
  }
}
