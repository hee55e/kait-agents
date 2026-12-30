import type {
  ChatBlock,
  ParallelContainerBlock,
  ParallelSlot,
  ToolCallBlock,
} from './messageHelpers'
import { isCommandRunnerToolName, normalizeCommandRunnerToolName } from './commandRunnerTools'
import {
  extractCommandRunnerCommandId,
  mergeToolArguments,
} from './toolRuntime'

function resolveCommandId(block: ToolCallBlock): string | null {
  if (!isCommandRunnerToolName(normalizeCommandRunnerToolName(block.toolName))) return null
  const explicitCommandId = (block as { commandId?: unknown }).commandId
  if (typeof explicitCommandId === 'string' && explicitCommandId.trim().length > 0) {
    return explicitCommandId.trim()
  }
  return extractCommandRunnerCommandId(block.toolName, {
    arguments: block.arguments,
    result: block.result,
  })
}

function mergeCommandRunnerBlocks(
  existing: ToolCallBlock,
  incoming: ToolCallBlock,
  commandId: string
): ToolCallBlock {
  const merged = {
    ...existing,
    ...incoming,
  } as ToolCallBlock

  merged.toolName = existing.toolName || incoming.toolName
  merged.timestamp = existing.timestamp || incoming.timestamp
  merged.commandId = commandId
  merged.arguments = mergeToolArguments(existing.arguments, incoming.arguments)
  merged.callId = incoming.callId || existing.callId
  merged.status = incoming.status || existing.status
  merged.completed =
    typeof incoming.completed === 'boolean' ? incoming.completed : existing.completed
  merged.error = incoming.error || existing.error
  merged.result = incoming.result !== undefined ? incoming.result : existing.result
  merged.startTime =
    (incoming as { startTime?: number }).startTime ??
    (existing as { startTime?: number }).startTime

  return merged
}

function collapseInSlot(slot: ParallelSlot): ParallelSlot {
  return {
    ...slot,
    blocks: collapseCommandRunnerBlocks(slot.blocks),
  }
}

export function collapseCommandRunnerBlocks(blocks: ChatBlock[] | null | undefined): ChatBlock[] {
  if (!Array.isArray(blocks) || blocks.length <= 1) {
    return Array.isArray(blocks) ? blocks : []
  }

  const collapsed: ChatBlock[] = []
  const commandRunnerIndexById = new Map<string, number>()

  blocks.forEach((block) => {
    if (block.type === 'parallel_container') {
      const container = block as ParallelContainerBlock
      collapsed.push({
        ...container,
        slots: (container.slots || []).map((slot) => collapseInSlot(slot)),
      } as ParallelContainerBlock)
      return
    }

    if (block.type !== 'tool_call') {
      collapsed.push(block)
      return
    }

    const toolBlock = block as ToolCallBlock
    const commandId = resolveCommandId(toolBlock)
    if (!commandId) {
      collapsed.push(toolBlock)
      return
    }

    const existingIndex = commandRunnerIndexById.get(commandId)
    if (existingIndex === undefined) {
      commandRunnerIndexById.set(commandId, collapsed.length)
      collapsed.push({
        ...toolBlock,
        commandId,
      } as ToolCallBlock)
      return
    }

    const existing = collapsed[existingIndex] as ToolCallBlock
    const merged = mergeCommandRunnerBlocks(existing, toolBlock, commandId)
    collapsed.splice(existingIndex, 1)
    for (const [knownCommandId, knownIndex] of commandRunnerIndexById.entries()) {
      if (knownIndex > existingIndex) {
        commandRunnerIndexById.set(knownCommandId, knownIndex - 1)
      }
    }
    commandRunnerIndexById.set(commandId, collapsed.length)
    collapsed.push(merged)
  })

  return collapsed
}
