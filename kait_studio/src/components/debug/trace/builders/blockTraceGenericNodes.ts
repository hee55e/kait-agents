import type { Block, TraceNode } from '../model/types'
import { resolveBlockSequence, resolveBlockStep, resolveNodeLabel } from './blockTraceCommon'
import type { BlockBuildState } from './blockTraceState'

export function createVisualBlockNode(block: Block, msgIdx: number, blockIdx: number): TraceNode {
  return {
    id: `${msgIdx}-visual-${blockIdx}`,
    name: block.title || block.component || 'Visual Block',
    type: 'visual',
    component: block.component,
    input: null,
    output: block.data,
    duration: 0,
    success: true,
    metadata: {
      timestamp: block.timestamp,
      toolCallId: block.toolCallId,
      sequence: resolveBlockSequence(block),
      step: resolveBlockStep(block),
    },
    children: block.data
      ? [{ id: `${msgIdx}-visual-data-${blockIdx}`, type: 'output', content: `Data: ${JSON.stringify(block.data, null, 2)}` }]
      : [],
  }
}

export function createPerceptionNode(block: Block, msgIdx: number, blockIdx: number): TraceNode {
  return {
    id: `${msgIdx}-perception-${blockIdx}`,
    name: 'Cognitive State',
    type: 'perception',
    input: null,
    output: block.cognitiveState,
    cognitiveState: block.cognitiveState,
    duration: 0,
    success: true,
    metadata: {
      timestamp: block.timestamp,
      sequence: resolveBlockSequence(block),
      step: resolveBlockStep(block),
    },
    children: [],
  }
}

export function createEdgeTraversalNode(
  state: BlockBuildState,
  block: Block,
  msgIdx: number,
  blockIdx: number
): TraceNode {
  const source = block.source as string | undefined
  const target = block.target as string | undefined
  return {
    id: `${msgIdx}-edge-${blockIdx}`,
    name: `${resolveNodeLabel(state, source)} -> ${resolveNodeLabel(state, target)}`,
    type: 'edge',
    input: { source, target },
    output: null,
    duration: 0,
    success: true,
    metadata: {
      timestamp: block.timestamp,
      source,
      target,
      sequence: resolveBlockSequence(block),
      step: resolveBlockStep(block),
    },
    children: [],
  }
}

export function createGraphNodeUpdateNode(
  state: BlockBuildState,
  block: Block,
  msgIdx: number,
  blockIdx: number
): TraceNode {
  const nodeId = block.nodeId as string | undefined
  const status = block.status as string | undefined
  return {
    id: `${msgIdx}-node-update-${blockIdx}`,
    name: status ? `${resolveNodeLabel(state, nodeId)} (${status})` : resolveNodeLabel(state, nodeId),
    type: 'node_update',
    input: null,
    output: status || null,
    duration: 0,
    success: status !== 'failed',
    realNodeId: nodeId,
    metadata: {
      timestamp: block.timestamp,
      nodeId,
      status,
      sequence: resolveBlockSequence(block),
      step: resolveBlockStep(block),
    },
    children: [],
  }
}

export function createUnknownNode(block: Block, msgIdx: number, blockIdx: number): TraceNode {
  return {
    id: `${msgIdx}-unknown-${blockIdx}`,
    name: block.type || 'Unknown',
    type: block.type || 'unknown',
    input: null,
    output: block,
    duration: 0,
    success: true,
    metadata: {
      timestamp: block.timestamp,
      sequence: resolveBlockSequence(block),
      step: resolveBlockStep(block),
    },
    children: [],
  }
}
