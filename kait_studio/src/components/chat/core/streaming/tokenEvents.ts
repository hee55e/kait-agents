import type { ChatBlock, ParallelSlot } from '../../utils/messageHelpers'
import type { SSEEvent, SSEEventData, StreamingPhase } from '../types'

type UpdateParallelSlot = (
  groupId: string,
  nodeId: string,
  updater: (slot: ParallelSlot) => ParallelSlot,
  expectedNodes?: string[],
  sessionKey?: string | null
) => boolean

export interface StreamStateLike {
  hasTokens: boolean
  [key: string]: unknown
}

interface TokenEventContext {
  event: SSEEvent
  eventType: string | null | undefined
  data: SSEEventData | undefined
  resolvedSessionKey: string
  debugMode: boolean
  nodeIsTerminal: boolean | undefined
  streamState: StreamStateLike
  currentStreamingPhase: StreamingPhase | undefined
  streamingContentBySession: Record<string, string>
  updateParallelSlot: UpdateParallelSlot
  setStreamingPhaseForSession: (sessionKey: string, phase: StreamingPhase) => void
  applyStreamBlocksToLastMessage: (
    event: SSEEvent,
    sessionKey?: string | null,
    options?: { defer?: boolean; preferNewTurnPlaceholder?: boolean }
  ) => { blocks: ChatBlock[]; status: unknown; meta: unknown } | null
  detectAndPrefetchStreamingUrls: (content: string) => void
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

function patchEventWithText(
  event: SSEEvent,
  data: SSEEventData | undefined,
  text: string
): SSEEvent {
  return {
    ...event,
    data: {
      ...(data || {}),
      content: text,
      delta: {
        text,
      },
    },
  }
}

function resolveRawToken(data: SSEEventData | undefined): string {
  return (
    (data?.content as string) ||
    (data?.delta as { text?: string } | undefined)?.text ||
    (data?.token as string) ||
    ''
  )
}

function hasExplicitParallelTokenOwner(data: SSEEventData | undefined): boolean {
  const groupId = typeof data?.group_id === 'string' ? data.group_id.trim() : ''
  const nodeId = typeof data?.node_id === 'string' ? data.node_id.trim() : ''
  return Boolean(groupId || nodeId)
}

function shouldSuppressMainTokenProjection(context: TokenEventContext): boolean {
  if (context.debugMode) return false
  if (context.nodeIsTerminal !== false) return false
  return hasExplicitParallelTokenOwner(context.data)
}

function appendParallelToken(context: TokenEventContext): boolean {
  const target = resolveParallelTarget(context.data)
  if (!target) return false

  return context.updateParallelSlot(
    target.groupId,
    target.nodeId,
    (slot) => {
      const token = resolveRawToken(context.data)
      if (!token) return slot
      const lastBlock = slot.blocks[slot.blocks.length - 1]
      if (lastBlock?.type === 'content') {
        const nextBlock = {
          ...lastBlock,
          content: `${(lastBlock as { content: string }).content || ''}${token}`,
        } as ChatBlock
        return { ...slot, blocks: [...slot.blocks.slice(0, -1), nextBlock] }
      }
      return {
        ...slot,
        blocks: [
          ...slot.blocks,
          {
            type: 'content',
            content: token,
            timestamp: new Date().toISOString(),
          } as unknown as ChatBlock,
        ],
      }
    },
    [],
    context.resolvedSessionKey
  )
}

function appendParallelFinalChunk(context: TokenEventContext): boolean {
  const target = resolveParallelTarget(context.data)
  if (!target) return false

  return context.updateParallelSlot(
    target.groupId,
    target.nodeId,
    (slot) => {
      const finalChunk = resolveRawToken(context.data)
      if (!finalChunk) return slot
      if (slot.blocks.some((block) => block.type === 'content')) return slot
      return {
        ...slot,
        blocks: [
          ...slot.blocks,
          {
            type: 'content',
            content: finalChunk,
            timestamp: new Date().toISOString(),
          } as unknown as ChatBlock,
        ],
      }
    },
    [],
    context.resolvedSessionKey
  )
}

function countTrailingNewlines(text: string): number {
  let count = 0
  for (let index = text.length - 1; index >= 0 && text[index] === '\n'; index -= 1) {
    count += 1
  }
  return count
}

function countLeadingNewlines(text: string): number {
  let count = 0
  for (let index = 0; index < text.length && text[index] === '\n'; index += 1) {
    count += 1
  }
  return count
}

function withParagraphBreak(currentContent: string, appendedText: string): string {
  const junctionNewlines =
    countTrailingNewlines(currentContent) + countLeadingNewlines(appendedText)
  if (junctionNewlines >= 2) return appendedText
  return '\n'.repeat(2 - junctionNewlines) + appendedText
}

function handleParagraphBreakEvent(context: TokenEventContext): boolean {
  if (hasExplicitParallelTokenOwner(context.data)) return true
  const currentContent =
    context.streamingContentBySession[context.resolvedSessionKey] || ''
  if (!currentContent) return true
  context.streamState.pendingParagraphBreak = true
  return true
}

function markWriting(context: TokenEventContext): void {
  context.setStreamingPhaseForSession(
    context.resolvedSessionKey,
    buildPhase(context.currentStreamingPhase, {
      phase: 'writing',
      toolName: null,
    })
  )
}

function appendMainText(context: TokenEventContext, text: string): void {
  const currentContent = context.streamingContentBySession[context.resolvedSessionKey] || ''
  let textToAppend = text
  if (context.streamState.pendingParagraphBreak) {
    context.streamState.pendingParagraphBreak = false
    if (currentContent) {
      textToAppend = withParagraphBreak(currentContent, text)
    }
  }
  const nextText = `${currentContent}${textToAppend}`
  context.streamingContentBySession[context.resolvedSessionKey] = nextText
  context.detectAndPrefetchStreamingUrls(nextText)
  context.applyStreamBlocksToLastMessage(
    patchEventWithText(context.event, context.data, textToAppend),
    context.resolvedSessionKey,
    // Typed deltas still update the in-memory ordered block projection for every
    // event, but committing every token to Zustand rebuilds the active message,
    // surface signature, markdown row, and DOM work. The stream block buffer
    // owns paint-bounded coalescing; non-token lifecycle/tool events flush it
    // before applying their own mutation, so visible ordering stays exact.
    { defer: true }
  )
}

function handleTokenEvent(context: TokenEventContext): boolean {
  if (appendParallelToken(context)) return true
  if (shouldSuppressMainTokenProjection(context)) return true

  markWriting(context)
  const token = resolveRawToken(context.data)
  if (token) {
    context.streamState.hasTokens = true
    appendMainText(context, token)
    return true
  }

  const deltaObj = context.data?.delta as
    | { type?: string; image_url?: { url?: string }; image?: { url?: string } }
    | undefined
  const imageUrl = deltaObj?.image_url?.url || deltaObj?.image?.url
  if (imageUrl) {
    context.applyStreamBlocksToLastMessage(context.event, context.resolvedSessionKey, {
      defer: Boolean(context.streamState.hasTokens),
    })
  }
  return true
}

function handleFinalChunkEvent(context: TokenEventContext): boolean {
  if (appendParallelFinalChunk(context)) return true
  if (shouldSuppressMainTokenProjection(context)) return true

  markWriting(context)
  const finalChunk = resolveRawToken(context.data)
  if (!finalChunk) return true

  if (!context.streamState.hasTokens) {
    context.streamState.hasTokens = true
    appendMainText(context, finalChunk)
    return true
  }

  // Typed text deltas own the live lane, but final_chunk carries the
  // authoritative cumulative text: when transport dropped trailing tokens,
  // the missing suffix must still render (final_chunk "Hello world" after
  // tokens delivered only "Hello "). Anything that does not cleanly extend
  // the received-text SSOT is a replayed snapshot and is dropped — merging
  // it would create a second text owner.
  const currentContent = context.streamingContentBySession[context.resolvedSessionKey] || ''
  if (!currentContent) return true
  if (currentContent === finalChunk || currentContent.endsWith(finalChunk)) return true
  if (finalChunk.startsWith(currentContent)) {
    // The repaired suffix is a pure ordered delta at this point; project it
    // through the token lane so downstream block reducers append instead of
    // re-applying the final_chunk fallback-only guard.
    appendMainText(
      {
        ...context,
        event: { ...context.event, event: 'llm_token' } as typeof context.event,
        eventType: 'llm_token',
      },
      finalChunk.slice(currentContent.length)
    )
  }
  return true
}

export function handleTokenStreamEvent(context: TokenEventContext): boolean {
  switch (context.eventType) {
    case 'llm_token':
    case 'content_chunk':
    case 'intermediate_token':
      return handleTokenEvent(context)
    case 'final_chunk':
      return handleFinalChunkEvent(context)
    case 'new_paragraph':
      return handleParagraphBreakEvent(context)
    default:
      return false
  }
}
