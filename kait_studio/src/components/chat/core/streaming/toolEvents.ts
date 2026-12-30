import type { ChatBlock, NativeToolCallBlock, ParallelSlot } from '../../utils/messageHelpers'

import type { SSEEvent, SSEEventData, StreamingPhase } from '../types'
import {
  findToolCallMatchIndexForResult,
  isBackgroundCommandStillRunning,
} from '../helpers/toolCallMatching'
import { resolveToolAppTemplateOverride } from '../../utils/mcpApp'
import { isCommandRunnerAuxiliaryEvent } from '../../utils/commandRunnerAuxiliary'
import { normalizeToolName } from '../../utils/toolRuntime'
import {
  isToolResultFailureEventData,
  isToolResultInterruptedEventData,
  resolveToolResultErrorText,
} from '../../utils/toolResultFailure'
import { placeResolvedItemAtArrival } from '../../utils/toolResultArrival'
import {
  buildCompletedNativeToolBlock,
  buildNativeToolFallbackId,
  buildRunningNativeToolBlock,
  findNativeToolCallIndex,
  mergeNativeToolResultBlock,
  mergeNativeToolUpdateBlock,
  pickNativeToolString,
  resolveNativeToolIdentity,
} from '../../utils/nativeToolBlocks'

type UpdateParallelSlot = (
  groupId: string,
  nodeId: string,
  updater: (slot: ParallelSlot) => ParallelSlot,
  expectedNodes?: string[],
  sessionKey?: string | null
) => boolean

interface ToolEventContext {
  event: SSEEvent
  eventType: string | null | undefined
  data: SSEEventData | undefined
  resolvedSessionKey: string
  currentStreamingPhase: StreamingPhase | undefined
  updateParallelSlot: UpdateParallelSlot
  setStreamingPhaseForSession: (sessionKey: string, phase: StreamingPhase) => void
  applyStreamBlocksToLastMessage: (
    event: SSEEvent,
    sessionKey?: string | null,
    options?: { defer?: boolean; preferNewTurnPlaceholder?: boolean }
  ) => { blocks: ChatBlock[]; status: unknown; meta: unknown } | null
  onToolLifecycle: (
    toolName: string,
    toolCallId?: string,
    terminalResult?: boolean,
    sessionKey?: string
  ) => void
  onToolResultArtifactData: (artifactData: Record<string, unknown>) => void
}

function buildPhase(
  base: StreamingPhase | undefined,
  patch: Partial<StreamingPhase>
): StreamingPhase {
  return {
    phase: base?.phase || 'idle',
    toolName: base?.toolName || null,
    processorName: base?.processorName || null,
    step: base?.step ?? null,
    startTime: base?.startTime ?? null,
    ...patch,
  }
}

function resolveParallelTarget(
  data: SSEEventData | undefined
): { groupId: string; nodeId: string } | null {
  const groupId = typeof data?.group_id === 'string' ? data.group_id : ''
  const nodeId = typeof data?.node_id === 'string' ? data.node_id : ''
  if (!groupId || !nodeId) return null
  return { groupId, nodeId }
}

function updateParallel(
  data: SSEEventData | undefined,
  resolvedSessionKey: string,
  updateParallelSlot: UpdateParallelSlot,
  updater: (slot: ParallelSlot) => ParallelSlot
): boolean {
  const target = resolveParallelTarget(data)
  if (!target) return false
  return updateParallelSlot(target.groupId, target.nodeId, updater, [], resolvedSessionKey)
}

function handleThinkingEvent(context: ToolEventContext): boolean {
  const { data, resolvedSessionKey, updateParallelSlot, currentStreamingPhase } = context
  const incomingThinking = typeof data?.content === 'string' ? data.content : ''
  const startsNewThinkingItem = data?.new_thinking_item === true
  const appended = updateParallel(
    data,
    resolvedSessionKey,
    updateParallelSlot,
    (slot) => {
      if (!incomingThinking) return slot
      const lastBlock = slot.blocks[slot.blocks.length - 1]
      if (lastBlock?.type === 'thinking') {
        const before = (lastBlock as { content?: string }).content || ''
        if (startsNewThinkingItem) {
          if (before === incomingThinking && (lastBlock as { newThinkingItem?: boolean }).newThinkingItem) {
            return slot
          }
          return {
            ...slot,
            blocks: [
              ...slot.blocks,
              {
                type: 'thinking',
                content: incomingThinking,
                timestamp: new Date().toISOString(),
                newThinkingItem: true,
              } as unknown as ChatBlock,
            ],
          }
        }
        if (incomingThinking === before) return slot
        const merged = `${before}${incomingThinking}`
        if (merged === before) return slot
        const mergedBlock = { ...lastBlock, content: merged } as ChatBlock
        return { ...slot, blocks: [...slot.blocks.slice(0, -1), mergedBlock] }
      }
      slot.blocks.push({
        type: 'thinking',
        content: incomingThinking,
        timestamp: new Date().toISOString(),
        ...(startsNewThinkingItem ? { newThinkingItem: true } : {}),
      } as unknown as ChatBlock)
      return slot
    }
  )
  if (appended) return true

  if (currentStreamingPhase?.phase !== 'thinking') {
    context.setStreamingPhaseForSession(
      resolvedSessionKey,
      buildPhase(currentStreamingPhase, {
        phase: 'thinking',
        toolName: null,
        processorName:
          typeof data?.processor_name === 'string'
            ? data.processor_name
            : currentStreamingPhase?.processorName || null,
        step: typeof data?.step === 'number' ? data.step : currentStreamingPhase?.step ?? null,
        startTime: currentStreamingPhase?.startTime || Date.now(),
      })
    )
  }
  context.applyStreamBlocksToLastMessage(context.event, resolvedSessionKey, { defer: true })
  return true
}

function handleToolCallStartEvent(context: ToolEventContext): boolean {
  const { data, resolvedSessionKey, updateParallelSlot, currentStreamingPhase } = context
  const isAuxiliaryCommandEvent = isCommandRunnerAuxiliaryEvent(
    data?.tool_name,
    data?.arguments || data?.tool_args
  )
  const appended = updateParallel(
    data,
    resolvedSessionKey,
    updateParallelSlot,
    (slot) => {
      if (isAuxiliaryCommandEvent) {
        return slot
      }
      slot.blocks.push({
        type: 'tool_call',
        toolName: data?.tool_name,
        callId: data?.tool_call_id,
        timestamp: new Date().toISOString(),
        status: 'generating',
        startTime: Date.now(),
      } as unknown as ChatBlock)
      return slot
    }
  )
  if (appended) return true
  if (isAuxiliaryCommandEvent) return true

  context.setStreamingPhaseForSession(
    resolvedSessionKey,
    buildPhase(currentStreamingPhase, {
      phase: 'tool_call',
      toolName: (data?.tool_name as string) || null,
      startTime: currentStreamingPhase?.startTime || Date.now(),
    })
  )
  context.applyStreamBlocksToLastMessage(context.event, resolvedSessionKey)
  return true
}

/**
 * Grow the live argument draft from a `tool_call_partial` event.
 *
 * The wire carries `partial_arguments_delta` — only what the model added since
 * the last update — so the draft is built by appending. Re-sending the whole
 * accumulated string each time made transfer grow with the square of the
 * argument size, which is why a preview cap used to truncate long drafts.
 *
 * `partial_arguments` is still honoured as a full-snapshot fallback so a
 * catch-up or an older event shape replaces the draft instead of corrupting it.
 */
export function accumulatePartialArguments(
  existing: unknown,
  data: SSEEventData | undefined
): string | undefined {
  const previous = typeof existing === 'string' ? existing : ''
  const delta = data?.partial_arguments_delta
  if (typeof delta === 'string') {
    return `${previous}${delta}`
  }
  const snapshot = data?.partial_arguments
  if (typeof snapshot === 'string') return snapshot
  return typeof existing === 'string' ? existing : undefined
}

function handleToolCallPartialEvent(context: ToolEventContext): boolean {
  const { data, resolvedSessionKey, updateParallelSlot } = context
  const isAuxiliaryCommandEvent = isCommandRunnerAuxiliaryEvent(
    data?.tool_name,
    data?.arguments || data?.tool_args
  )
  const updated = updateParallel(data, resolvedSessionKey, updateParallelSlot, (slot) => {
    const callId = data?.tool_call_id || data?.call_id
    const existingIdx = slot.blocks.findIndex(
      (block) =>
        block.type === 'tool_call' &&
        (block as { callId?: string }).callId === callId &&
        (block as { status?: string }).status === 'generating'
    )
    if (existingIdx >= 0) {
      const existing = slot.blocks[existingIdx] as { partialArguments?: unknown }
      slot.blocks[existingIdx] = {
        ...slot.blocks[existingIdx],
        partialArguments: accumulatePartialArguments(existing.partialArguments, data),
        isStreaming: true,
      } as unknown as ChatBlock
    }
    return slot
  })
  if (updated) return true
  if (isAuxiliaryCommandEvent) return true

  context.applyStreamBlocksToLastMessage(context.event, resolvedSessionKey)
  return true
}

function handleToolCallEvent(context: ToolEventContext): boolean {
  const { data, resolvedSessionKey, updateParallelSlot, currentStreamingPhase } = context
  const appended = updateParallel(data, resolvedSessionKey, updateParallelSlot, (slot) => {
    const callId = data?.tool_call_id || data?.call_id
    const incomingArguments = data?.arguments || data?.tool_args
    const isAuxiliaryCommandEvent = isCommandRunnerAuxiliaryEvent(data?.tool_name, incomingArguments)
    const toolBlock = {
      type: 'tool_call',
      toolName: data?.tool_name,
      arguments: incomingArguments,
      callId,
      timestamp: new Date().toISOString(),
      status: 'running',
      outputType: data?.output_type,
      preview: data?.preview,
      estimatedTime: data?.estimated_time_seconds,
      progressTrackable: data?.progress_trackable,
      startTime: Date.now(),
    } as unknown as ChatBlock

    const generatingIdx = slot.blocks.findIndex(
      (block) =>
        block.type === 'tool_call' &&
        (block as { callId?: string }).callId === callId &&
        (block as { status?: string }).status === 'generating'
    )
    const matchedIdx =
      generatingIdx >= 0
        ? generatingIdx
        : findToolCallMatchIndexForResult(
          slot.blocks,
          callId as string | undefined,
          data?.tool_name as string | undefined,
          {
            incomingArguments,
          }
        )

    if (matchedIdx >= 0) {
      const existing = slot.blocks[matchedIdx] as unknown as Record<string, unknown>
      const existingIsTerminal =
        existing.completed === true ||
        existing.status === 'completed' ||
        existing.status === 'error'
      if (
        existingIsTerminal &&
        typeof existing.callId === 'string' &&
        typeof callId === 'string' &&
        existing.callId === callId
      ) {
        return slot
      }
      ;(slot.blocks as unknown as Array<Record<string, unknown>>)[matchedIdx] = {
        ...existing,
        ...(toolBlock as unknown as Record<string, unknown>),
        result: undefined,
        savedImages: undefined,
        savedVideos: undefined,
        savedAudios: undefined,
        artifactData: undefined,
        templateOverride: undefined,
      }
    } else if (!isAuxiliaryCommandEvent) {
      slot.blocks.push(toolBlock)
    }
    return slot
  })
  if (appended) return true
  if (isCommandRunnerAuxiliaryEvent(data?.tool_name, data?.arguments || data?.tool_args)) return true

  context.setStreamingPhaseForSession(
    resolvedSessionKey,
    buildPhase(currentStreamingPhase, {
      phase: 'tool_call',
      toolName: (data?.tool_name as string) || null,
    })
  )
  context.applyStreamBlocksToLastMessage(context.event, resolvedSessionKey)
  return true
}

function handleNativeToolCallEvent(context: ToolEventContext): boolean {
  const { data, resolvedSessionKey, updateParallelSlot, currentStreamingPhase } = context
  const dataPayload = data?.data as Record<string, unknown> | undefined
  const resolvedNativeCallId = resolveNativeToolIdentity(data, dataPayload)
  const nativeCallId = resolvedNativeCallId || buildNativeToolFallbackId(data, dataPayload)
  const appended = updateParallel(
    data,
    resolvedSessionKey,
    updateParallelSlot,
    (slot) => {
      const existingIndex = findNativeToolCallIndex(
        slot.blocks,
        nativeCallId,
        data?.tool_name,
        !resolvedNativeCallId
      )
      if (existingIndex >= 0) {
        const existingBlock = slot.blocks[existingIndex] as NativeToolCallBlock
        slot.blocks[existingIndex] = {
          ...mergeNativeToolUpdateBlock(existingBlock, dataPayload),
          status: existingBlock.completed
            ? existingBlock.status
            : 'running',
          completed: existingBlock.completed || false,
        } as unknown as ChatBlock
      } else {
        slot.blocks.push(buildRunningNativeToolBlock(data, nativeCallId, dataPayload))
      }
      return slot
    }
  )
  if (appended) return true

  context.setStreamingPhaseForSession(
    resolvedSessionKey,
    buildPhase(currentStreamingPhase, {
      phase: 'native_tool',
      toolName: (data?.tool_name as string) || null,
      startTime: currentStreamingPhase?.startTime || Date.now(),
    })
  )
  context.applyStreamBlocksToLastMessage(context.event, resolvedSessionKey)
  return true
}

function handleNativeToolUpdateEvent(context: ToolEventContext): boolean {
  const { data, resolvedSessionKey, updateParallelSlot } = context
  const dataPayload = data?.data as Record<string, unknown> | undefined
  const resolvedNativeCallId = resolveNativeToolIdentity(data, dataPayload)
  const nativeCallId = resolvedNativeCallId || buildNativeToolFallbackId(data, dataPayload)
  const updated = updateParallel(data, resolvedSessionKey, updateParallelSlot, (slot) => {
    const existingIndex = findNativeToolCallIndex(
      slot.blocks,
      nativeCallId,
      data?.tool_name,
      !resolvedNativeCallId
    )
    if (existingIndex >= 0) {
      slot.blocks[existingIndex] = mergeNativeToolUpdateBlock(
        slot.blocks[existingIndex] as NativeToolCallBlock,
        dataPayload
      ) as unknown as ChatBlock
    } else {
      slot.blocks.push(buildRunningNativeToolBlock(
        data,
        nativeCallId,
        dataPayload,
        pickNativeToolString(dataPayload?.status)
      ))
    }
    return slot
  })
  if (updated) return true

  context.applyStreamBlocksToLastMessage(context.event, resolvedSessionKey)
  return true
}

function handleNativeToolResultEvent(context: ToolEventContext): boolean {
  const { data, resolvedSessionKey, updateParallelSlot } = context
  const dataPayload = data?.data as Record<string, unknown> | undefined
  const resolvedNativeCallId = resolveNativeToolIdentity(data, dataPayload)
  const nativeCallId = resolvedNativeCallId || buildNativeToolFallbackId(data, dataPayload)
  const updated = updateParallel(data, resolvedSessionKey, updateParallelSlot, (slot) => {
    let slotStatus: ParallelSlot['status'] = 'completed'
    const matchedIndex = findNativeToolCallIndex(
      slot.blocks,
      nativeCallId,
      data?.tool_name,
      !resolvedNativeCallId
    )

    if (matchedIndex !== -1) {
      const mergedBlock = mergeNativeToolResultBlock(
        slot.blocks[matchedIndex] as NativeToolCallBlock,
        data,
        nativeCallId,
        dataPayload,
        !resolvedNativeCallId
      ) as unknown as ChatBlock
      slot.blocks = placeResolvedItemAtArrival(
        slot.blocks,
        matchedIndex,
        mergedBlock
      )
      if ((mergedBlock as NativeToolCallBlock).status === 'error') {
        slotStatus = 'error'
      }
    } else {
      const completedBlock = buildCompletedNativeToolBlock(data, nativeCallId, dataPayload)
      slot.blocks.push(completedBlock)
      if (completedBlock.status === 'error') {
        slotStatus = 'error'
      }
    }
    return { ...slot, status: slotStatus }
  })
  advancePhaseAfterTerminalToolResult(context, {
    terminal: true,
    auxiliary: false,
    toolName: (data?.tool_name as string | undefined) || null,
  })
  if (updated) return true

  context.applyStreamBlocksToLastMessage(context.event, resolvedSessionKey)
  return true
}

/**
 * A finished tool must stop naming itself in the live indicator. The next
 * phase-setting event (token, processor, next tool) replaces this generic
 * processing phase; until then the rail says "Processing" instead of the
 * completed tool's name. Only a terminal result advances the phase, and only
 * while a tool phase is actually current, so a late result cannot knock a
 * live `writing` phase back.
 */
function advancePhaseAfterTerminalToolResult(
  context: ToolEventContext,
  params: { terminal: boolean; auxiliary: boolean; toolName?: string | null }
): void {
  if (!params.terminal || params.auxiliary) return
  const currentPhase = context.currentStreamingPhase?.phase
  if (currentPhase !== 'tool_call' && currentPhase !== 'native_tool') return
  // A parallel sibling may still be running under the phase's tool name; only
  // the tool the indicator is actually naming may clear it.
  const phaseToolName = context.currentStreamingPhase?.toolName
  if (
    phaseToolName &&
    params.toolName &&
    normalizeToolName(phaseToolName) !== normalizeToolName(params.toolName)
  ) {
    return
  }
  context.setStreamingPhaseForSession(
    context.resolvedSessionKey,
    buildPhase(context.currentStreamingPhase, {
      phase: 'processing',
      toolName: null,
    })
  )
}

function resolveToolArtifactData(
  data: SSEEventData | undefined
): Record<string, unknown> | null {
  const artifactData = data?.artifact_data as Record<string, unknown> | undefined
  if (!artifactData) return null
  const rawContent = typeof artifactData.content === 'string' ? artifactData.content : ''
  const content =
    rawContent && !/^\[omitted\s+.+\(\d+\s+chars\)\]$/i.test(rawContent.trim())
      ? rawContent
      : ''
  if (!artifactData.viewport_id || !content) return null
  return { ...artifactData, content }
}

function resolveToolErrorText(data: SSEEventData | undefined): string | undefined {
  return resolveToolResultErrorText(data?.error)
    || resolveToolResultErrorText(data?.error_payload)
    || resolveToolResultErrorText(data?.message)
    || undefined
}

function handleToolResultEvent(context: ToolEventContext): boolean {
  const { data, resolvedSessionKey, updateParallelSlot, onToolLifecycle } = context
  const isFailed = isToolResultFailureEventData(data)
  const isInterrupted = !isFailed && isToolResultInterruptedEventData(data)
  const failureText = isFailed ? resolveToolErrorText(data) : undefined
  const toolCallId = typeof data?.tool_call_id === 'string' && data.tool_call_id
    ? data.tool_call_id
    : typeof data?.call_id === 'string' && data.call_id
      ? data.call_id
      : undefined
  const resolvedToolName = typeof data?.tool_name === 'string' ? data.tool_name : ''
  const incomingArguments = data?.arguments || data?.tool_args
  const isAuxiliaryCommandResult = isCommandRunnerAuxiliaryEvent(
    resolvedToolName,
    incomingArguments
  )
  const updated = updateParallel(data, resolvedSessionKey, updateParallelSlot, (slot) => {
    const resultCallId = data?.tool_call_id || data?.call_id
    const matchedIndex = findToolCallMatchIndexForResult(
      slot.blocks,
      resultCallId as string | undefined,
      data?.tool_name as string | undefined,
      {
        incomingArguments,
        incomingResult: data?.result,
      }
    )

    if (matchedIndex >= 0) {
      const resolvedToolName =
        (data?.tool_name as string) ||
        (slot.blocks[matchedIndex] as { toolName?: string }).toolName
      const commandStillRunning = isBackgroundCommandStillRunning(
        resolvedToolName,
        data?.result
      )
      const templateOverride = resolveToolAppTemplateOverride(
        data?.output_type,
        data?.artifact_data,
        resolvedToolName
      )
      const resolvedBlock = {
        ...slot.blocks[matchedIndex],
        callId:
          (resultCallId as string | undefined) ||
          (slot.blocks[matchedIndex] as { callId?: string }).callId,
        result: data?.result,
        completed: isFailed ? true : isInterrupted ? true : !commandStillRunning,
        status: isFailed ? 'error' : isInterrupted ? 'interrupted' : commandStillRunning ? 'running' : 'completed',
        toolName: resolvedToolName,
        outputType:
          (data?.output_type as string) ||
          (slot.blocks[matchedIndex] as { outputType?: string }).outputType,
        hideToolCall: data?.hide_tool_call,
        savedImages: data?.saved_images,
        savedVideos: data?.saved_videos,
        savedAudios: data?.saved_audios,
        artifactData: data?.artifact_data,
        error: failureText,
        templateOverride,
      } as unknown as ChatBlock
      slot.blocks = placeResolvedItemAtArrival(
        slot.blocks,
        matchedIndex,
        resolvedBlock
      )
      return slot
    }

    const resolvedToolName = (data?.tool_name as string) || 'tool'
    if (isCommandRunnerAuxiliaryEvent(resolvedToolName, incomingArguments)) {
      return slot
    }
    const commandStillRunning = isBackgroundCommandStillRunning(
      resolvedToolName,
      data?.result
    )
    const templateOverride = resolveToolAppTemplateOverride(
      data?.output_type,
      data?.artifact_data,
      resolvedToolName
    )
    slot.blocks.push({
      type: 'tool_call',
      toolName: resolvedToolName,
      callId: resultCallId,
      timestamp: new Date().toISOString(),
      result: data?.result,
      completed: isFailed ? true : isInterrupted ? true : !commandStillRunning,
      status: isFailed ? 'error' : isInterrupted ? 'interrupted' : commandStillRunning ? 'running' : 'completed',
      outputType: data?.output_type,
      hideToolCall: data?.hide_tool_call,
      savedImages: data?.saved_images,
      savedVideos: data?.saved_videos,
      savedAudios: data?.saved_audios,
      artifactData: data?.artifact_data,
      error: failureText,
      templateOverride,
    } as unknown as ChatBlock)
    return slot
  })

  if (resolvedToolName) {
    if (!isAuxiliaryCommandResult) {
      const commandStillRunning = isBackgroundCommandStillRunning(resolvedToolName, data?.result)
      const isTerminalResult = isFailed || isInterrupted || !commandStillRunning
      onToolLifecycle(resolvedToolName, toolCallId, isTerminalResult, resolvedSessionKey)
    }
  }
  const artifactData = resolveToolArtifactData(data)
  if (artifactData) {
    context.onToolResultArtifactData(artifactData)
  }

  const resultToolName = resolvedToolName || 'tool'
  const commandStillRunning = isBackgroundCommandStillRunning(resultToolName, data?.result)
  advancePhaseAfterTerminalToolResult(context, {
    terminal: isFailed || isInterrupted || !commandStillRunning,
    auxiliary: isAuxiliaryCommandResult,
    toolName: resolvedToolName || null,
  })

  if (updated) return true

  context.applyStreamBlocksToLastMessage(context.event, resolvedSessionKey)
  return true
}

export function handleToolStreamEvent(context: ToolEventContext): boolean {
  switch (context.eventType) {
    case 'thinking':
      return handleThinkingEvent(context)
    case 'tool_call_start':
      return handleToolCallStartEvent(context)
    case 'tool_call_partial':
      return handleToolCallPartialEvent(context)
    case 'tool_call':
      return handleToolCallEvent(context)
    case 'native_tool_call':
      return handleNativeToolCallEvent(context)
    case 'native_tool_update':
      return handleNativeToolUpdateEvent(context)
    case 'native_tool_result':
      return handleNativeToolResultEvent(context)
    case 'tool_result':
    case 'tool_end':
    case 'tool_error':
      return handleToolResultEvent(context)
    default:
      return false
  }
}
