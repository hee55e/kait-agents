import type {
  ChatBlock,
  ParallelContainerBlock,
  ParallelSlot,
} from '../../utils/messageHelpers'

export function createParallelSlot(
  nodeId: string,
  status: ParallelSlot['status'] = 'running',
  title = 'Parallel Slot'
): ParallelSlot {
  return {
    nodeId,
    title,
    status,
    blocks: [],
  }
}

export function ensureParallelContainerBlocks(
  prevBlocks: ChatBlock[],
  groupId: string,
  expectedNodes: string[] = []
): ChatBlock[] {
  if (!groupId) return prevBlocks
  const groupIndex = (prevBlocks || []).findIndex(
    (block) =>
      block.type === 'parallel_container' &&
      (block as ParallelContainerBlock).groupId === groupId
  )

  if (groupIndex === -1) {
    const blocks = [...(prevBlocks || [])]
    blocks.push({
      type: 'parallel_container',
      groupId,
      expectedNodes: [...expectedNodes],
      slots: expectedNodes.map((nodeId, index) =>
        createParallelSlot(nodeId, 'running', `Slot ${index + 1}`)
      ),
      timestamp: new Date().toISOString(),
    } as unknown as ChatBlock)
    return blocks
  }

  const existingGroup = prevBlocks[groupIndex] as ParallelContainerBlock
  const expectedSet = new Set(existingGroup.expectedNodes || [])
  const existingSlots = existingGroup.slots || []
  let didChange = false
  const slots = [...existingSlots]

  expectedNodes.forEach((nodeId) => {
    if (!nodeId) return
    if (!expectedSet.has(nodeId)) {
      expectedSet.add(nodeId)
      didChange = true
    }
    if (!slots.find((slot) => slot.nodeId === nodeId)) {
      slots.push(createParallelSlot(nodeId, 'running', `Slot ${slots.length + 1}`))
      didChange = true
    }
  })

  if (!didChange) {
    return prevBlocks
  }

  const blocks = [...(prevBlocks || [])]
  blocks[groupIndex] = {
    ...existingGroup,
    expectedNodes: Array.from(expectedSet),
    slots,
  } as unknown as ChatBlock
  return blocks
}

export function updateParallelSlotBlocks(
  prevBlocks: ChatBlock[],
  groupId: string,
  nodeId: string,
  updater: (slot: ParallelSlot) => ParallelSlot,
  expectedNodes: string[] = []
): ChatBlock[] {
  if (!groupId || !nodeId) return prevBlocks
  const blocks = [...(prevBlocks || [])]
  let groupIndex = blocks.findIndex(
    (block) =>
      block.type === 'parallel_container' &&
      (block as ParallelContainerBlock).groupId === groupId
  )

  if (groupIndex === -1) {
    blocks.push({
      type: 'parallel_container',
      groupId,
      expectedNodes: expectedNodes.length ? [...expectedNodes] : [nodeId],
      slots: [],
      timestamp: new Date().toISOString(),
    } as unknown as ChatBlock)
    groupIndex = blocks.length - 1
  }

  const groupBlock = { ...(blocks[groupIndex] as ParallelContainerBlock) }
  const slots = [...(groupBlock.slots || [])]
  const expectedSet = new Set(groupBlock.expectedNodes || [])
  ;[...expectedNodes, nodeId].forEach((id) => {
    if (id) expectedSet.add(id)
  })

  let slotIndex = slots.findIndex((slot) => slot.nodeId === nodeId)
  if (slotIndex === -1) {
    slots.push(createParallelSlot(nodeId, 'running', `Slot ${slots.length + 1}`))
    slotIndex = slots.length - 1
  }

  const originalSlot = slots[slotIndex]
  const clonedSlot: ParallelSlot = {
    ...originalSlot,
    blocks: (originalSlot.blocks || []).map((block) => ({ ...block })),
  }
  const updatedSlot = updater(clonedSlot)

  const finalSlot: ParallelSlot = {
    ...updatedSlot,
    blocks: updatedSlot.blocks.map((block) => ({ ...block })),
  }
  slots[slotIndex] = finalSlot

  groupBlock.expectedNodes = Array.from(expectedSet)
  groupBlock.slots = slots
  blocks[groupIndex] = groupBlock as unknown as ChatBlock
  return blocks
}
