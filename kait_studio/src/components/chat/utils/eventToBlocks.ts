/**
 * eventToBlocks - SSE event to blocks array conversion module
 *
 * Public facade retained for backward compatibility.
 * Internal implementation is split into SRP modules under
 * `utils/event_to_blocks/`.
 */

import type { ChatBlock, ContentBlock } from './messageHelpers'
import {
  createEventContext,
  createMutableProcessState,
  finalizeProcessState,
  finalizeProcessStateWithoutNormalization,
} from './event_to_blocks/context'
import { handleContentEvent } from './event_to_blocks/handlers/contentHandlers'
import {
  handlePipelineLifecycle,
  handleStructureEvent,
} from './event_to_blocks/handlers/pipelineHandlers'
import { handleToolEvent } from './event_to_blocks/handlers/toolHandlers'
import type {
  ArtifactData,
  ProcessEventMeta,
  ProcessEventOptions,
  ProcessEventResult,
  SSEEvent,
  SSEEventData,
  StreamingStatus,
  ToolSlotConfig,
  ToolSlotConfigMap,
  ToolSlotMode,
  VisualBlockData,
} from './event_to_blocks/types'

export type {
  ArtifactData,
  ProcessEventMeta,
  ProcessEventOptions,
  ProcessEventResult,
  SSEEvent,
  SSEEventData,
  StreamingStatus,
  ToolSlotConfig,
  ToolSlotConfigMap,
  ToolSlotMode,
  VisualBlockData,
}

export function processEventToBlocks(
  event: SSEEvent,
  blocks: ChatBlock[],
  options: ProcessEventOptions = {}
): ProcessEventResult {
  const context = createEventContext(event, options)
  const state = createMutableProcessState(blocks)

  const lifecycleResult = handlePipelineLifecycle(context, state)
  if (lifecycleResult) {
    return lifecycleResult
  }

  if (handleStructureEvent(context, state)) {
    return finalizeProcessStateWithoutNormalization(state)
  }

  if (handleToolEvent(context, state)) {
    return finalizeProcessState(state)
  }

  if (handleContentEvent(context, state)) {
    return finalizeProcessStateWithoutNormalization(state)
  }

  return finalizeProcessState(state)
}

export function extractTextFromBlocks(blocks: ChatBlock[] | undefined | null): string {
  if (!blocks?.length) return ''
  return blocks
    .filter((b): b is ContentBlock => b.type === 'content')
    .map((b) => b.content || '')
    .join('')
}

export default processEventToBlocks
