import type {
  ChatBlock,
  ContentBlock,
  ParallelContainerBlock,
  ParallelSlot,
  ThinkingBlock,
} from '../messageHelpers'
import { isImageMarkdownContent } from './media'

export function findParallelContainer(
  blocks: ChatBlock[],
  groupId: string
): { container: ParallelContainerBlock; index: number } | null {
  for (let i = 0; i < blocks.length; i++) {
    const block = blocks[i]
    if (
      block.type === 'parallel_container' &&
      (block as ParallelContainerBlock).groupId === groupId
    ) {
      return { container: block as ParallelContainerBlock, index: i }
    }
  }
  return null
}

export function ensureParallelContainer(
  blocks: ChatBlock[],
  groupId: string,
  expectedNodes?: string[]
): { blocks: ChatBlock[]; container: ParallelContainerBlock; index: number } {
  const existing = findParallelContainer(blocks, groupId)
  if (existing) {
    if (expectedNodes && expectedNodes.length > 0) {
      const updatedContainer: ParallelContainerBlock = {
        ...existing.container,
        expectedNodes: [...new Set([...existing.container.expectedNodes, ...expectedNodes])],
      }
      const newBlocks = [...blocks]
      newBlocks[existing.index] = updatedContainer
      return { blocks: newBlocks, container: updatedContainer, index: existing.index }
    }
    return { blocks, container: existing.container, index: existing.index }
  }

  const newContainer: ParallelContainerBlock = {
    type: 'parallel_container',
    groupId,
    expectedNodes: expectedNodes || [],
    slots: [],
    timestamp: new Date().toISOString(),
  }
  const newBlocks = [...blocks, newContainer]
  return { blocks: newBlocks, container: newContainer, index: newBlocks.length - 1 }
}

export function ensureSlot(
  container: ParallelContainerBlock,
  nodeId: string,
  nodeName?: string
): { slot: ParallelSlot; wasCreated: boolean } {
  const existingSlot = container.slots.find((s) => s.nodeId === nodeId)
  if (existingSlot) return { slot: existingSlot, wasCreated: false }

  const newSlot: ParallelSlot = {
    nodeId,
    title: nodeName || `Node ${nodeId.slice(0, 8)}`,
    status: 'running',
    blocks: [],
  }
  return { slot: newSlot, wasCreated: true }
}

export function updateParallelSlot(
  blocks: ChatBlock[],
  groupId: string,
  nodeId: string,
  nodeName: string | undefined,
  newBlock: ChatBlock,
  isTerminal?: boolean,
  options: {
    appendThinkingDelta?: boolean
    startNewThinkingItem?: boolean
  } = {}
): ChatBlock[] {
  const result = ensureParallelContainer(blocks, groupId)
  const { slot: existingSlot, wasCreated } = ensureSlot(result.container, nodeId, nodeName)
  const lastSlotBlock = existingSlot.blocks[existingSlot.blocks.length - 1]

  let updatedBlocks: ChatBlock[]
  if (
    newBlock.type === 'content' &&
    lastSlotBlock?.type === 'content' &&
    !isImageMarkdownContent((lastSlotBlock as ContentBlock).content)
  ) {
    const mergedBlock: ContentBlock = {
      ...lastSlotBlock,
      content: `${(lastSlotBlock as ContentBlock).content || ''}${
        (newBlock as ContentBlock).content || ''
      }`,
    } as ContentBlock
    updatedBlocks = [...existingSlot.blocks.slice(0, -1), mergedBlock]
  } else if (newBlock.type === 'thinking' && lastSlotBlock?.type === 'thinking') {
    const before = (lastSlotBlock as ThinkingBlock).content || ''
    const incoming = (newBlock as ThinkingBlock).content || ''
    if (options.startNewThinkingItem) {
      updatedBlocks = (
        before === incoming && (lastSlotBlock as ThinkingBlock).newThinkingItem
          ? [...existingSlot.blocks]
          : [...existingSlot.blocks, newBlock]
      )
    } else if (!incoming || (!options.appendThinkingDelta && incoming === before)) {
      updatedBlocks = [...existingSlot.blocks]
    } else {
      const mergedThinking: ThinkingBlock = {
        ...(lastSlotBlock as ThinkingBlock),
        content: `${before}${incoming}`,
      }
      updatedBlocks = [...existingSlot.blocks.slice(0, -1), mergedThinking]
    }
  } else {
    updatedBlocks = [
      ...existingSlot.blocks,
      newBlock,
    ]
  }

  const updatedSlot: ParallelSlot = {
    ...existingSlot,
    blocks: updatedBlocks,
    status: isTerminal
      ? (newBlock.type === 'error' || (newBlock as { status?: unknown }).status === 'error' ? 'error' : 'completed')
      : existingSlot.status,
  }

  const newSlots = wasCreated
    ? [...result.container.slots, updatedSlot]
    : result.container.slots.map((s) => (s.nodeId === nodeId ? updatedSlot : s))

  const updatedContainer: ParallelContainerBlock = {
    ...result.container,
    slots: newSlots,
  }

  const newBlocks = [...result.blocks]
  newBlocks[result.index] = updatedContainer
  return newBlocks
}
