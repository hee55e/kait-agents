import type { Message, TraceNode } from '../model/types'

export interface BlockBuildState {
  nodes: TraceNode[]
  currentProcessor: TraceNode | null
  nodeIdx: number
  lastOutput: unknown
  nodeNameById: Map<string, string>
  parallelGroupIndex: Map<string, number>
  parallelSlotIndex: Map<string, number>
  toolCallIndexByCallId: Map<string, number>
  pendingToolSkeletonIndexByKey: Map<string, number>
}

export function createInitialState(userInput: string | null): BlockBuildState {
  return {
    nodes: [],
    currentProcessor: null,
    nodeIdx: 0,
    lastOutput: userInput,
    nodeNameById: new Map<string, string>(),
    parallelGroupIndex: new Map<string, number>(),
    parallelSlotIndex: new Map<string, number>(),
    toolCallIndexByCallId: new Map<string, number>(),
    pendingToolSkeletonIndexByKey: new Map<string, number>(),
  }
}

export function findPreviousUserInput(messages: Message[], msgIdx: number): string | null {
  for (let i = msgIdx - 1; i >= 0; i -= 1) {
    if (messages[i].role === 'user') {
      return messages[i].content || null
    }
  }
  return null
}
