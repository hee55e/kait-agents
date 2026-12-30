import {
  collapseNativeToolCallBlocks,
  collapseProcessorStartBlocks,
  type ChatBlock,
} from '../messageHelpers'
import { collapseCommandRunnerBlocks } from '../commandRunnerBlockDedupe'
import type {
  ProcessEventMeta,
  ProcessEventOptions,
  ProcessEventResult,
  SSEEvent,
  SSEEventData,
  StreamingStatus,
} from './types'

export interface EventContext {
  eventType?: string
  data?: SSEEventData
  options: ProcessEventOptions
  isParallelEvent: boolean
  groupId?: string
  nodeId?: string
  nodeName?: string
}

export interface MutableProcessState {
  blocks: ChatBlock[]
  status: StreamingStatus
  meta: ProcessEventMeta
}

export function createEventContext(
  event: SSEEvent,
  options: ProcessEventOptions
): EventContext {
  const data = event.data
  return {
    eventType: event.event || event.type,
    data,
    options,
    isParallelEvent: Boolean(data?.group_id && data?.node_id),
    groupId: data?.group_id,
    nodeId: data?.node_id,
    nodeName: data?.node_name || data?.processor_name,
  }
}

export function createMutableProcessState(blocks: ChatBlock[]): MutableProcessState {
  return {
    blocks: [...blocks],
    status: null,
    meta: {},
  }
}

export function finalizeProcessState(state: MutableProcessState): ProcessEventResult {
  const normalizedBlocks = collapseNativeToolCallBlocks(
    collapseProcessorStartBlocks(
      collapseCommandRunnerBlocks(state.blocks)
    )
  )
  return {
    blocks: normalizedBlocks,
    status: state.status,
    meta: Object.keys(state.meta).length > 0 ? state.meta : null,
  }
}

export function finalizeProcessStateWithoutNormalization(
  state: MutableProcessState
): ProcessEventResult {
  return {
    blocks: collapseNativeToolCallBlocks(collapseProcessorStartBlocks(state.blocks)),
    status: state.status,
    meta: Object.keys(state.meta).length > 0 ? state.meta : null,
  }
}
