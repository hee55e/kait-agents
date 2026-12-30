import type { ChatBlock, NativeToolCallBlock, ParallelContainerBlock, ToolCallBlock } from '../../messageHelpers'
import type { EventContext, MutableProcessState } from '../context'
import {
  extractAssetUrlsFromSavedMedia,
  removeImageMarkdownContentDuplicates,
} from '../media'
import { findParallelContainer, updateParallelSlot } from '../parallel'
import {
  extractCommandRunnerCommandId,
  findMatchingToolCallIndex,
  getCommandRunnerRuntime,
  mergeToolArguments,
} from '../../toolRuntime'
import type { ProcessEventOptions, ToolSlotKey, ToolSlotMode } from '../types'
import { resolveToolAppTemplateOverride } from '../../mcpApp'
import { isCommandRunnerAuxiliaryEvent } from '../../commandRunnerAuxiliary'
import {
  isToolResultFailureEventData,
  isToolResultInterruptedEventData,
  resolveToolResultErrorText,
} from '../../toolResultFailure'
import { accumulatePartialArguments } from '../../../core/streaming/toolEvents'
import { placeResolvedItemAtArrival } from '../../toolResultArrival'
import {
  buildCompletedNativeToolBlock,
  buildNativeToolFallbackId,
  buildRunningNativeToolBlock,
  findNativeToolCallIndex,
  mergeNativeToolCallStartBlock,
  mergeNativeToolResultBlock,
  mergeNativeToolUpdateBlock,
  pickNativeToolString,
  resolveNativeToolIdentity,
} from '../../nativeToolBlocks'

function getToolRenderProps(
  toolName: string | undefined,
  slot: ToolSlotKey,
  options?: ProcessEventOptions,
  canonicalTemplateOverride?: string
): Pick<ToolCallBlock, 'templateOverride' | 'renderSlot'> {
  if (!toolName || !options?.resolveToolSlotConfig) {
    return {
      renderSlot: slot,
      templateOverride: canonicalTemplateOverride,
    }
  }
  const config = options.resolveToolSlotConfig(toolName)
  const slotConfig = config?.[slot]
  const mode: ToolSlotMode = slotConfig?.mode || 'default'
  return {
    renderSlot: slot,
    templateOverride:
      mode === 'template'
        ? slotConfig?.template_id
        : mode === 'off'
          ? undefined
          : canonicalTemplateOverride,
  }
}

const RESULT_PROJECTION_MARKER_KEYS = [
  'stream_payload_sanitized',
  'stream_projection_full_result_ssot',
  'stream_payload_policy',
  'tool_result_budget',
] as const

function resolveToolResultProjection(data: Record<string, unknown> | undefined): Record<string, unknown> | undefined {
  if (!data) return undefined
  const markers: Record<string, unknown> = {}

  RESULT_PROJECTION_MARKER_KEYS.forEach((key) => {
    if (data[key] !== undefined) {
      markers[key] = data[key]
    }
  })

  return Object.keys(markers).length > 0 ? markers : undefined
}

export function handleToolEvent(context: EventContext, state: MutableProcessState): boolean {
  switch (context.eventType) {
    case 'tool_call_start':
      applyToolCallStart(context, state)
      return true
    case 'tool_call_partial':
      applyToolCallPartial(context, state)
      return true
    case 'tool_call':
    case 'tool_start':
    case 'tool_use':
      applyToolCall(context, state)
      return true
    case 'tool_result':
    case 'tool_end':
    case 'tool_error':
      applyToolResult(context, state)
      return true
    case 'native_tool_call':
      applyNativeToolCall(context, state)
      return true
    case 'native_tool_update':
      applyNativeToolUpdate(context, state)
      return true
    case 'native_tool_result':
      applyNativeToolResult(context, state)
      return true
    default:
      return false
  }
}

function findToolCallIndexByCallId(
  blocks: ChatBlock[],
  callId: string | undefined
): number {
  if (!callId) return -1
  for (let i = blocks.length - 1; i >= 0; i -= 1) {
    const block = blocks[i]
    if (block.type !== 'tool_call') continue
    if ((block as ToolCallBlock).callId === callId) {
      return i
    }
  }
  return -1
}

function applyToolCallStart(context: EventContext, state: MutableProcessState): void {
  if (isCommandRunnerAuxiliaryEvent(context.data?.tool_name, context.data?.arguments || context.data?.tool_args)) {
    return
  }
  state.status = 'tool_calling'
  state.meta = { toolName: context.data?.tool_name }
  const toolName = context.data?.tool_name || ''
  const callId = context.data?.tool_call_id || context.data?.call_id
  const startBlock: ToolCallBlock = {
    type: 'tool_call',
    toolName,
    callId,
    nodeId: context.data?.node_id || context.nodeId,
    processorName: context.data?.processor_name,
    processorId: context.data?.processor_id,
    timestamp: new Date().toISOString(),
    status: 'generating',
    startTime: Date.now(),
    completed: false,
    ...getToolRenderProps(toolName, 'skeleton', context.options),
  }
  if (context.isParallelEvent && context.groupId && context.nodeId) {
    const containerResult = findParallelContainer(state.blocks, context.groupId)
    const slot = containerResult?.container.slots.find((candidate) => candidate.nodeId === context.nodeId)
    if (slot && findToolCallIndexByCallId(slot.blocks, callId) >= 0) {
      return
    }

    state.blocks = updateParallelSlot(
      state.blocks,
      context.groupId,
      context.nodeId,
      context.nodeName,
      startBlock
    )
    return
  }

  if (findToolCallIndexByCallId(state.blocks, callId) >= 0) {
    return
  }

  state.blocks.push(startBlock)
}

function applyToolCallPartial(context: EventContext, state: MutableProcessState): void {
  const callId = context.data?.tool_call_id || context.data?.call_id
  const toolName = context.data?.tool_name
  state.status = 'tool_calling'
  state.meta = { toolName, streaming: true }

  for (let i = state.blocks.length - 1; i >= 0; i--) {
    const block = state.blocks[i]
    if (
      block.type === 'tool_call' &&
      (block as ToolCallBlock).callId === callId &&
      (block as ToolCallBlock).status === 'generating'
    ) {
      state.blocks[i] = {
        ...(block as ToolCallBlock),
        // Deltas are appended; a full snapshot still replaces (see
        // accumulatePartialArguments).
        partialArguments: accumulatePartialArguments(
          (block as ToolCallBlock).partialArguments,
          context.data
        ) || '',
        isStreaming: true,
        ...getToolRenderProps(
          (block as ToolCallBlock).toolName || toolName || '',
          'skeleton',
          context.options
        ),
      }
      break
    }
  }
}

function applyToolCall(context: EventContext, state: MutableProcessState): void {
  const toolName = context.data?.tool_name || context.data?.name || 'tool'
  const callId = context.data?.tool_call_id || context.data?.call_id
  const incomingArguments = context.data?.arguments || context.data?.tool_args
  const isAuxiliaryCommandEvent = isCommandRunnerAuxiliaryEvent(toolName, incomingArguments)
  const commandId = extractCommandRunnerCommandId(toolName, {
    arguments: incomingArguments,
  })
  state.status = 'tool_calling'
  state.meta = { toolName }
  const toolBlock: ToolCallBlock = {
    type: 'tool_call',
    toolName,
    arguments: incomingArguments,
    callId,
    nodeId: context.data?.node_id || context.nodeId,
    processorName: context.data?.processor_name,
    processorId: context.data?.processor_id,
    timestamp: new Date().toISOString(),
    status: 'running',
    outputType: context.data?.output_type,
    preview: context.data?.preview,
    estimatedTime: context.data?.estimated_time_seconds,
    progressTrackable: context.data?.progress_trackable,
    startTime: Date.now(),
    isStreaming: false,
    completed: false,
    ...getToolRenderProps(toolName, 'tool_call', context.options),
  }
  if (commandId) {
    ;(toolBlock as { commandId?: string }).commandId = commandId
  }

  if (context.isParallelEvent && context.groupId && context.nodeId) {
    state.blocks = updateParallelSlot(
      state.blocks,
      context.groupId,
      context.nodeId,
      context.nodeName,
      toolBlock
    )
    return
  }

  const existingIdx = findMatchingToolCallIndex(
    state.blocks,
    callId,
    toolName,
    { incomingArguments }
  )
  if (existingIdx >= 0) {
    const existing = state.blocks[existingIdx] as ToolCallBlock
    const existingIsTerminal =
      existing.completed === true || existing.status === 'completed' || existing.status === 'error'
    if (existingIsTerminal && existing.callId && callId && existing.callId === callId) {
      return
    }
    state.blocks[existingIdx] = {
      ...existing,
      ...toolBlock,
      timestamp: existing.timestamp,
      arguments: mergeToolArguments(existing.arguments, incomingArguments),
      commandId: commandId || (existing as { commandId?: string }).commandId,
      startTime: existing.startTime,
      result: undefined,
      savedImages: undefined,
      savedVideos: undefined,
      savedAudios: undefined,
      artifactData: undefined,
      templateOverride: undefined,
    }
    return
  }
  if (isAuxiliaryCommandEvent) {
    return
  }
  state.blocks.push(toolBlock)
}

function applyToolResult(context: EventContext, state: MutableProcessState): void {
  state.status = 'generating'
  state.meta = { toolName: undefined }
  const resultCallId = context.data?.tool_call_id || context.data?.call_id
  const isFailed = isToolResultFailureEventData(context.data)
  const incomingToolName = context.data?.tool_name
  const savedMediaUrls = [
    ...extractAssetUrlsFromSavedMedia(context.data?.saved_images, 'image'),
    ...extractAssetUrlsFromSavedMedia(context.data?.saved_videos, 'video'),
    ...extractAssetUrlsFromSavedMedia(context.data?.saved_audios, 'audio'),
  ]

  if (context.isParallelEvent && context.groupId && context.nodeId) {
    applyParallelToolResult(context, state, resultCallId, incomingToolName, isFailed)
  } else {
    applyLinearToolResult(context, state, resultCallId, incomingToolName, isFailed)
  }

  if (savedMediaUrls.length > 0) {
    state.blocks = removeImageMarkdownContentDuplicates(state.blocks, savedMediaUrls)
  }
}

function applyParallelToolResult(
  context: EventContext,
  state: MutableProcessState,
  resultCallId: string | undefined,
  incomingToolName: string | undefined,
  isFailed: boolean
): void {
  const isInterrupted = !isFailed && isToolResultInterruptedEventData(context.data)
  const containerResult = findParallelContainer(state.blocks, context.groupId as string)
  if (!containerResult) return
  const resultProjection = resolveToolResultProjection(context.data)

  const slot = containerResult.container.slots.find((s) => s.nodeId === context.nodeId)
  if (!slot) return

  const matchedIndex = findMatchingToolCallIndex(
    slot.blocks,
    resultCallId,
    incomingToolName,
    {
      incomingArguments: context.data?.arguments || context.data?.tool_args,
      incomingResult: context.data?.result,
    }
  )
  if (matchedIndex >= 0) {
    const block = slot.blocks[matchedIndex] as ToolCallBlock
    const resolvedToolName = incomingToolName || block.toolName
    const runtime = getCommandRunnerRuntime(resolvedToolName, context.data?.result)
    const commandId = extractCommandRunnerCommandId(resolvedToolName, {
      arguments: context.data?.arguments || context.data?.tool_args,
      result: context.data?.result,
    })
    const templateOverride = resolveToolAppTemplateOverride(
      context.data?.output_type,
      context.data?.artifact_data,
      resolvedToolName
    )
    const resolvedBlock = {
      ...block,
      callId: resultCallId || block.callId,
      result: context.data?.result,
      resultProjection: resultProjection || block.resultProjection,
      completed: isFailed ? true : isInterrupted ? true : !runtime.isBackgroundRunning,
      status: isFailed ? 'error' : isInterrupted ? 'interrupted' : runtime.isBackgroundRunning ? 'running' : 'completed',
      toolName: resolvedToolName,
      nodeId: block.nodeId || context.data?.node_id || context.nodeId,
      processorName: block.processorName || context.data?.processor_name,
      processorId: (block as { processorId?: string }).processorId || context.data?.processor_id,
      outputType: context.data?.output_type || block.outputType,
      hideToolCall: context.data?.hide_tool_call,
      savedImages: context.data?.saved_images,
      savedVideos: context.data?.saved_videos,
      savedAudios: context.data?.saved_audios,
      artifactData: context.data?.artifact_data,
      error: isFailed ? resolveToolErrorText(context.data) : undefined,
      templateOverride,
      commandId: commandId || (block as { commandId?: string }).commandId,
      ...getToolRenderProps(
        resolvedToolName,
        'tool_output',
        context.options,
        templateOverride
      ),
    } as ToolCallBlock
    slot.blocks = placeResolvedItemAtArrival(slot.blocks, matchedIndex, resolvedBlock)
  } else {
    const incomingArguments = context.data?.arguments || context.data?.tool_args
    if (isCommandRunnerAuxiliaryEvent(incomingToolName, incomingArguments)) {
      state.blocks[containerResult.index] = { ...containerResult.container }
      return
    }
    const resolvedToolName = incomingToolName || 'tool'
    const runtime = getCommandRunnerRuntime(resolvedToolName, context.data?.result)
    const commandId = extractCommandRunnerCommandId(resolvedToolName, {
      arguments: incomingArguments,
      result: context.data?.result,
    })
    const templateOverride = resolveToolAppTemplateOverride(
      context.data?.output_type,
      context.data?.artifact_data,
      resolvedToolName
    )
    slot.blocks.push({
      type: 'tool_call',
      toolName: resolvedToolName,
      callId: resultCallId,
      nodeId: context.data?.node_id || context.nodeId,
      processorName: context.data?.processor_name,
      processorId: context.data?.processor_id,
      result: context.data?.result,
      resultProjection,
      completed: isFailed ? true : isInterrupted ? true : !runtime.isBackgroundRunning,
      status: isFailed ? 'error' : isInterrupted ? 'interrupted' : runtime.isBackgroundRunning ? 'running' : 'completed',
      outputType: context.data?.output_type,
      hideToolCall: context.data?.hide_tool_call,
      savedImages: context.data?.saved_images,
      savedVideos: context.data?.saved_videos,
      savedAudios: context.data?.saved_audios,
      artifactData: context.data?.artifact_data,
      error: isFailed ? resolveToolErrorText(context.data) : undefined,
      templateOverride,
      commandId: commandId || undefined,
      timestamp: new Date().toISOString(),
      ...getToolRenderProps(
        resolvedToolName,
        'tool_output',
        context.options,
        templateOverride
      ),
    } as ToolCallBlock)
  }

  state.blocks[containerResult.index] = { ...containerResult.container }
}

function resolveToolErrorText(data: Record<string, unknown> | undefined): string | undefined {
  return resolveToolResultErrorText(data?.error)
    || resolveToolResultErrorText(data?.error_payload)
    || resolveToolResultErrorText(data?.message)
    || undefined
}

function buildResolvedToolResultBlock(
  block: ToolCallBlock,
  context: EventContext,
  resultCallId: string | undefined,
  incomingToolName: string | undefined,
  isFailed: boolean
): ToolCallBlock {
  const isInterrupted = !isFailed && isToolResultInterruptedEventData(context.data)
  const resultProjection = resolveToolResultProjection(context.data)
  const resolvedToolName = incomingToolName || block.toolName
  const runtime = getCommandRunnerRuntime(resolvedToolName, context.data?.result)
  const commandId = extractCommandRunnerCommandId(resolvedToolName, {
    arguments: context.data?.arguments || context.data?.tool_args,
    result: context.data?.result,
  })
  const templateOverride = resolveToolAppTemplateOverride(
    context.data?.output_type,
    context.data?.artifact_data,
    resolvedToolName
  )
  return {
    ...block,
    callId: resultCallId || block.callId,
    result: context.data?.result,
    resultProjection: resultProjection || block.resultProjection,
    completed: isFailed ? true : isInterrupted ? true : !runtime.isBackgroundRunning,
    status: isFailed ? 'error' : isInterrupted ? 'interrupted' : runtime.isBackgroundRunning ? 'running' : 'completed',
    toolName: resolvedToolName,
    nodeId: block.nodeId || context.data?.node_id || context.nodeId,
    processorName: block.processorName || context.data?.processor_name,
    processorId: (block as { processorId?: string }).processorId || context.data?.processor_id,
    outputType: context.data?.output_type || block.outputType,
    hideToolCall: context.data?.hide_tool_call,
    savedImages: context.data?.saved_images,
    savedVideos: context.data?.saved_videos,
    savedAudios: context.data?.saved_audios,
    artifactData: context.data?.artifact_data,
    error: isFailed ? resolveToolErrorText(context.data) : undefined,
    templateOverride,
    commandId: commandId || (block as { commandId?: string }).commandId,
    ...getToolRenderProps(
      resolvedToolName,
      'tool_output',
      context.options,
      templateOverride
    ),
  } as ToolCallBlock
}

/**
 * SDR-1 guard: a tool_call that lives inside a parallel_container slot but whose
 * matching tool_result arrives WITHOUT group_id/node_id reaches the linear reducer,
 * which only scans top-level blocks and would otherwise push a duplicate top-level
 * card while the running block stays in the slot. Merge the result into the slot
 * block instead. Only fires when a slot block with the same callId exists (additive
 * fallback; no effect on the normal top-level / parallel paths).
 */
function mergeLinearToolResultIntoParallelSlot(
  context: EventContext,
  state: MutableProcessState,
  resultCallId: string,
  incomingToolName: string | undefined,
  isFailed: boolean
): boolean {
  for (let bi = 0; bi < state.blocks.length; bi += 1) {
    const container = state.blocks[bi]
    if (container.type !== 'parallel_container') continue
    const parallelContainer = container as ParallelContainerBlock
    for (let si = 0; si < parallelContainer.slots.length; si += 1) {
      const slot = parallelContainer.slots[si]
      const blockIndex = slot.blocks.findIndex(
        (candidate) =>
          candidate.type === 'tool_call' &&
          (candidate as ToolCallBlock).callId === resultCallId
      )
      if (blockIndex < 0) continue
      const mergedBlock = buildResolvedToolResultBlock(
        slot.blocks[blockIndex] as ToolCallBlock,
        context,
        resultCallId,
        incomingToolName,
        isFailed
      )
      const nextSlotBlocks = placeResolvedItemAtArrival(
        slot.blocks,
        blockIndex,
        mergedBlock
      )
      const nextSlots = [...parallelContainer.slots]
      nextSlots[si] = {
        ...slot,
        blocks: nextSlotBlocks,
        status: mergedBlock.status === 'error' ? 'error' : slot.status,
      }
      state.blocks[bi] = { ...parallelContainer, slots: nextSlots }
      return true
    }
  }
  return false
}

function applyLinearToolResult(
  context: EventContext,
  state: MutableProcessState,
  resultCallId: string | undefined,
  incomingToolName: string | undefined,
  isFailed: boolean
): void {
  const isInterrupted = !isFailed && isToolResultInterruptedEventData(context.data)
  const resultProjection = resolveToolResultProjection(context.data)
  const matchedIndex = findMatchingToolCallIndex(
    state.blocks,
    resultCallId,
    incomingToolName,
    {
      incomingArguments: context.data?.arguments || context.data?.tool_args,
      incomingResult: context.data?.result,
    }
  )
  if (matchedIndex >= 0) {
    const block = state.blocks[matchedIndex] as ToolCallBlock
    const resolvedBlock = buildResolvedToolResultBlock(
      block,
      context,
      resultCallId,
      incomingToolName,
      isFailed
    )
    state.blocks = placeResolvedItemAtArrival(
      state.blocks,
      matchedIndex,
      resolvedBlock
    )
    return
  }

  const incomingArguments = context.data?.arguments || context.data?.tool_args
  if (isCommandRunnerAuxiliaryEvent(incomingToolName, incomingArguments)) {
    return
  }

  // A de-slotted result for a call that is still living inside a parallel slot must
  // merge into that slot, not push a duplicate top-level card (SDR-1).
  if (
    resultCallId &&
    mergeLinearToolResultIntoParallelSlot(context, state, resultCallId, incomingToolName, isFailed)
  ) {
    return
  }

  const resolvedToolName = incomingToolName || 'tool'
  const runtime = getCommandRunnerRuntime(resolvedToolName, context.data?.result)
  const commandId = extractCommandRunnerCommandId(resolvedToolName, {
    arguments: incomingArguments,
    result: context.data?.result,
  })
  const templateOverride = resolveToolAppTemplateOverride(
    context.data?.output_type,
    context.data?.artifact_data,
    resolvedToolName
  )
  state.blocks.push({
    type: 'tool_call',
    toolName: resolvedToolName,
    callId: resultCallId,
    nodeId: context.data?.node_id || context.nodeId,
    processorName: context.data?.processor_name,
    processorId: context.data?.processor_id,
    result: context.data?.result,
    resultProjection,
    completed: isFailed ? true : isInterrupted ? true : !runtime.isBackgroundRunning,
    status: isFailed ? 'error' : isInterrupted ? 'interrupted' : runtime.isBackgroundRunning ? 'running' : 'completed',
    outputType: context.data?.output_type,
    hideToolCall: context.data?.hide_tool_call,
    savedImages: context.data?.saved_images,
    savedVideos: context.data?.saved_videos,
    savedAudios: context.data?.saved_audios,
    artifactData: context.data?.artifact_data,
    error: isFailed ? resolveToolErrorText(context.data) : undefined,
    templateOverride,
    commandId: commandId || undefined,
    timestamp: new Date().toISOString(),
    ...getToolRenderProps(
      resolvedToolName,
      'tool_output',
      context.options,
      templateOverride
    ),
  } as ToolCallBlock)
}

function applyNativeToolCall(context: EventContext, state: MutableProcessState): void {
  state.status = 'tool_calling'
  state.meta = { toolName: context.data?.tool_name }
  const dataPayload = context.data?.data as Record<string, unknown> | undefined
  const resolvedNativeCallId = resolveNativeToolIdentity(context.data, dataPayload)
  const nativeCallId = resolvedNativeCallId || buildNativeToolFallbackId(context.data, dataPayload)
  const nativeBlock = buildRunningNativeToolBlock(context.data, nativeCallId, dataPayload)
  if (context.isParallelEvent && context.groupId && context.nodeId) {
    applyParallelNativeToolCall(context, state, nativeCallId, dataPayload, !resolvedNativeCallId, nativeBlock)
    return
  }

  const existingIndex = findNativeToolCallIndex(
    state.blocks,
    nativeCallId,
    context.data?.tool_name,
    !resolvedNativeCallId
  )
  if (existingIndex >= 0) {
    state.blocks[existingIndex] = mergeNativeToolCallStartBlock(
      state.blocks[existingIndex] as NativeToolCallBlock,
      context.data,
      nativeCallId,
      dataPayload
    )
    return
  }

  state.blocks.push(nativeBlock)
}

function applyParallelNativeToolCall(
  context: EventContext,
  state: MutableProcessState,
  nativeCallId: string,
  dataPayload: Record<string, unknown> | undefined,
  allowToolNameFallback: boolean,
  nativeBlock: NativeToolCallBlock
): void {
  if (!context.groupId || !context.nodeId) return
  const containerResult = findParallelContainer(state.blocks, context.groupId)
  const slot = containerResult?.container.slots.find((candidate) => candidate.nodeId === context.nodeId)
  if (!containerResult || !slot) {
    state.blocks = updateParallelSlot(
      state.blocks,
      context.groupId,
      context.nodeId,
      context.nodeName,
      nativeBlock
    )
    return
  }

  const existingIndex = findNativeToolCallIndex(
    slot.blocks,
    nativeCallId,
    context.data?.tool_name,
    allowToolNameFallback
  )
  const slotBlocks = [...slot.blocks]
  if (existingIndex < 0) {
    slotBlocks.push(nativeBlock)
  } else {
    slotBlocks[existingIndex] = mergeNativeToolCallStartBlock(
      slot.blocks[existingIndex] as NativeToolCallBlock,
      context.data,
      nativeCallId,
      dataPayload
    )
  }

  const updatedSlot = { ...slot, blocks: slotBlocks }
  state.blocks[containerResult.index] = {
    ...containerResult.container,
    slots: containerResult.container.slots.map((candidate) =>
      candidate.nodeId === context.nodeId ? updatedSlot : candidate
    ),
  }
}

function applyNativeToolUpdate(context: EventContext, state: MutableProcessState): void {
  const dataPayload = context.data?.data as Record<string, unknown> | undefined
  state.status = 'tool_calling'
  state.meta = { toolName: context.data?.tool_name }
  if (context.isParallelEvent && context.groupId && context.nodeId) {
    applyParallelNativeToolUpdate(context, state, dataPayload)
    return
  }
  const resolvedNativeCallId = resolveNativeToolIdentity(context.data, dataPayload)
  const nativeCallId = resolvedNativeCallId || buildNativeToolFallbackId(context.data, dataPayload)
  const existingIndex = findNativeToolCallIndex(state.blocks, nativeCallId, context.data?.tool_name, !resolvedNativeCallId)
  if (existingIndex < 0) {
    state.blocks.push(buildRunningNativeToolBlock(
      context.data,
      nativeCallId,
      dataPayload,
      pickNativeToolString(dataPayload?.status)
    ))
    return
  }
  state.blocks[existingIndex] = mergeNativeToolUpdateBlock(
    state.blocks[existingIndex] as NativeToolCallBlock,
    dataPayload
  )
}

function applyNativeToolResult(context: EventContext, state: MutableProcessState): void {
  const dataPayload = context.data?.data as Record<string, unknown> | undefined
  const resolvedNativeCallId = resolveNativeToolIdentity(context.data, dataPayload)
  const nativeCallId = resolvedNativeCallId || buildNativeToolFallbackId(context.data, dataPayload)
  if (context.isParallelEvent && context.groupId && context.nodeId) {
    applyParallelNativeToolResult(context, state, nativeCallId, dataPayload, !resolvedNativeCallId)
    return
  }
  const existingIndex = findNativeToolCallIndex(
    state.blocks,
    nativeCallId,
    context.data?.tool_name,
    !resolvedNativeCallId
  )

  if (existingIndex >= 0) {
    const resolvedBlock = mergeNativeToolResultBlock(
      state.blocks[existingIndex] as NativeToolCallBlock,
      context.data,
      nativeCallId,
      dataPayload,
      !resolvedNativeCallId
    ) as unknown as ChatBlock
    state.blocks = placeResolvedItemAtArrival(
      state.blocks,
      existingIndex,
      resolvedBlock
    )
    return
  }

  state.blocks.push(buildCompletedNativeToolBlock(context.data, nativeCallId, dataPayload))
}

function applyParallelNativeToolUpdate(
  context: EventContext,
  state: MutableProcessState,
  dataPayload: Record<string, unknown> | undefined
): void {
  if (!context.groupId || !context.nodeId) return
  const resolvedNativeCallId = resolveNativeToolIdentity(context.data, dataPayload)
  const nativeCallId = resolvedNativeCallId || buildNativeToolFallbackId(context.data, dataPayload)
  const containerResult = findParallelContainer(state.blocks, context.groupId)
  const slot = containerResult?.container.slots.find((candidate) => candidate.nodeId === context.nodeId)
  if (!containerResult || !slot) {
    state.blocks = updateParallelSlot(
      state.blocks,
      context.groupId,
      context.nodeId,
      context.nodeName,
      buildRunningNativeToolBlock(
        context.data,
        nativeCallId,
        dataPayload,
        pickNativeToolString(dataPayload?.status)
      )
    )
    return
  }

  const existingIndex = findNativeToolCallIndex(slot.blocks, nativeCallId, context.data?.tool_name, !resolvedNativeCallId)
  const slotBlocks = [...slot.blocks]
  if (existingIndex < 0) {
    slotBlocks.push(buildRunningNativeToolBlock(
      context.data,
      nativeCallId,
      dataPayload,
      pickNativeToolString(dataPayload?.status)
    ))
    const updatedSlot = { ...slot, blocks: slotBlocks }
    state.blocks[containerResult.index] = {
      ...containerResult.container,
      slots: containerResult.container.slots.map((candidate) =>
        candidate.nodeId === context.nodeId ? updatedSlot : candidate
      ),
    }
    return
  }
  const block = slot.blocks[existingIndex] as NativeToolCallBlock
  slotBlocks[existingIndex] = mergeNativeToolUpdateBlock(block, dataPayload)
  const updatedSlot = { ...slot, blocks: slotBlocks }
  state.blocks[containerResult.index] = {
    ...containerResult.container,
    slots: containerResult.container.slots.map((candidate) =>
      candidate.nodeId === context.nodeId ? updatedSlot : candidate
    ),
  }
}

function applyParallelNativeToolResult(
  context: EventContext,
  state: MutableProcessState,
  nativeCallId: string,
  dataPayload: Record<string, unknown> | undefined,
  allowToolNameFallback: boolean
): void {
  if (!context.groupId || !context.nodeId) return
  const completedBlock = buildCompletedNativeToolBlock(context.data, nativeCallId, dataPayload)
  const containerResult = findParallelContainer(state.blocks, context.groupId)
  const slot = containerResult?.container.slots.find((candidate) => candidate.nodeId === context.nodeId)
  if (!containerResult || !slot) {
    state.blocks = updateParallelSlot(
      state.blocks,
      context.groupId,
      context.nodeId,
      context.nodeName,
      completedBlock,
      true
    )
    return
  }

  const existingIndex = findNativeToolCallIndex(slot.blocks, nativeCallId, context.data?.tool_name, allowToolNameFallback)
  const slotBlocks = [...slot.blocks]
  let slotStatus: 'completed' | 'error' = completedBlock.status === 'error' ? 'error' : 'completed'
  if (existingIndex >= 0) {
    const mergedBlock = mergeNativeToolResultBlock(
      slotBlocks[existingIndex] as NativeToolCallBlock,
      context.data,
      nativeCallId,
      dataPayload,
      allowToolNameFallback
    )
    const placedBlocks = placeResolvedItemAtArrival(
      slotBlocks,
      existingIndex,
      mergedBlock as unknown as ChatBlock
    )
    slotBlocks.splice(0, slotBlocks.length, ...placedBlocks)
    if (mergedBlock.status === 'error') {
      slotStatus = 'error'
    }
  } else {
    slotBlocks.push(completedBlock)
  }
  const updatedSlot = { ...slot, blocks: slotBlocks, status: slotStatus }
  state.blocks[containerResult.index] = {
    ...containerResult.container,
    slots: containerResult.container.slots.map((candidate) =>
      candidate.nodeId === context.nodeId ? updatedSlot : candidate
    ),
  }
}

