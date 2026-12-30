import {
  hasAssistantTranscriptEvidence,
  isCompletedProcessorStatusOnlyAssistantMessage,
  isEmptyAssistantMessageBubble,
} from '../helpers/checkpointHydration'
import { resolveTraceIdentityFromUnknown } from '../../contracts/traceIdentity'
import { isSessionCompactionBoundaryMessage } from '../../utils/sessionCompaction'
import type { ChatMessage } from '../types'

export type CurrentTurnAssistantOwnerState =
  | 'none'
  | 'streaming_current_turn'
  | 'completed_current_turn'
  | 'stale_previous_turn_streaming'
  | 'stale_previous_turn_completed'

export interface CurrentTurnAssistantOwnerResolution {
  targetSessionKey: string
  targetMessageIndex: number | null
  ownerState: CurrentTurnAssistantOwnerState
  latestUserIndex: number
  latestCompactionBoundaryIndex: number
  latestStreamingAssistantIndex: number
  requiresPostCompactionAssistantOwner: boolean
  hasCompletedAssistantForCurrentTurn: boolean
  currentTurnAssistantIndices: number[]
  currentTurnStreamingAssistantIndices: number[]
  currentTurnMeaningfulStreamingAssistantIndices: number[]
  currentTurnCompletedAssistantIndices: number[]
  currentTurnCompletedProcessorStatusOnlyAssistantIndices: number[]
  sameOwnerDuplicateAssistantIndices: number[]
  stalePreviousTurnStreamingIndices: number[]
  stalePreviousTurnCompletedIndices: number[]
}

function isMeaningfulAssistantMessage(message: ChatMessage | null | undefined): boolean {
  return Boolean(message)
    && message?.role === 'assistant'
    && hasAssistantTranscriptEvidence({ messages: [message] })
}

function extractAssistantTraceKey(message: ChatMessage | null | undefined): string {
  const metadata = message?.metadata
  const traceIdentity = resolveTraceIdentityFromUnknown({ metadata })
  if (typeof traceIdentity?.key === 'string' && traceIdentity.key.trim()) {
    return traceIdentity.key.trim()
  }
  if (typeof traceIdentity?.executionId === 'string' && traceIdentity.executionId.trim()) {
    return `execution_id:${traceIdentity.executionId.trim()}`
  }
  return ''
}

export function isRemovableCompletedProcessorStatusOnlyAssistant(
  message: ChatMessage | null | undefined,
  incomingTraceKey: string | null | undefined
): boolean {
  if (!isCompletedProcessorStatusOnlyAssistantMessage(message)) return false

  const residueTraceKey = extractAssistantTraceKey(message)
  const normalizedIncomingTraceKey = typeof incomingTraceKey === 'string'
    ? incomingTraceKey.trim()
    : ''
  if (!residueTraceKey || !normalizedIncomingTraceKey) return false

  return residueTraceKey === normalizedIncomingTraceKey
}


export type CurrentTurnAssistantOwnerCleanupMode = 'strict_create' | 'reuse' | 'create'

export interface CurrentTurnAssistantOwnerTransitionPlan {
  terminalizeIndices: number[]
  cleanupIndices: number[]
}

function isRemovableStrictStreamingPlaceholder(
  message: ChatMessage | null | undefined,
  incomingTraceKey: string | null | undefined
): boolean {
  if (
    !message
    || message.role !== 'assistant'
    || !message.isStreaming
    || !isEmptyAssistantMessageBubble(message)
  ) {
    return false
  }

  const normalizedIncomingTraceKey = typeof incomingTraceKey === 'string'
    ? incomingTraceKey.trim()
    : ''
  const placeholderTraceKey = extractAssistantTraceKey(message)
  if (!placeholderTraceKey || !normalizedIncomingTraceKey) return false

  return placeholderTraceKey === normalizedIncomingTraceKey
}

export function collectCurrentTurnAssistantOwnerCleanupIndices(
  sessionMessages: ChatMessage[],
  resolution: CurrentTurnAssistantOwnerResolution,
  options: {
    mode: CurrentTurnAssistantOwnerCleanupMode
    incomingTraceKey?: string | null
  }
): number[] {
  const processorStatusResidueIndices = new Set(
    resolution.currentTurnCompletedProcessorStatusOnlyAssistantIndices
  )
  const normalizedIncomingTraceKey = typeof options.incomingTraceKey === 'string'
    ? options.incomingTraceKey.trim()
    : ''
  const allowProcessorStatusCleanup = normalizedIncomingTraceKey.length > 0
    && (
      options.mode !== 'reuse'
      || resolution.ownerState === 'streaming_current_turn'
    )

  return resolution.currentTurnAssistantIndices.filter((index) => {
    if (
      options.mode === 'reuse'
      && index === resolution.targetMessageIndex
    ) {
      return false
    }

    const candidate = sessionMessages[index]
    if (
      options.mode === 'strict_create'
      && isRemovableStrictStreamingPlaceholder(
        candidate,
        options.incomingTraceKey
      )
    ) {
      return true
    }

    return allowProcessorStatusCleanup
      && processorStatusResidueIndices.has(index)
      && isRemovableCompletedProcessorStatusOnlyAssistant(
        candidate,
        options.incomingTraceKey
      )
  })
}

export function collectCurrentTurnAssistantOwnerTransitionPlan(
  sessionMessages: ChatMessage[],
  resolution: CurrentTurnAssistantOwnerResolution,
  options: {
    mode: CurrentTurnAssistantOwnerCleanupMode
    incomingTraceKey?: string | null
  }
): CurrentTurnAssistantOwnerTransitionPlan {
  const visibleStreamingIndices = Array.from(new Set([
    ...resolution.currentTurnStreamingAssistantIndices,
    ...resolution.stalePreviousTurnStreamingIndices,
  ])).sort((left, right) => left - right)
  const terminalizeIndices = options.mode === 'strict_create'
    ? visibleStreamingIndices
    : options.mode === 'reuse'
      ? visibleStreamingIndices.filter((index) => index !== resolution.targetMessageIndex)
      : []

  return {
    terminalizeIndices,
    cleanupIndices: collectCurrentTurnAssistantOwnerCleanupIndices(
      sessionMessages,
      resolution,
      options
    ),
  }
}

export function collectStrictCurrentTurnAssistantOwnerTransitionPlan(
  sessionMessages: ChatMessage[],
  resolution: CurrentTurnAssistantOwnerResolution,
  options: { incomingTraceKey?: string | null } = {}
): CurrentTurnAssistantOwnerTransitionPlan {
  return collectCurrentTurnAssistantOwnerTransitionPlan(
    sessionMessages,
    resolution,
    {
      mode: 'strict_create',
      incomingTraceKey: options.incomingTraceKey,
    }
  )
}

function isSameTraceAsAny(
  message: ChatMessage | null | undefined,
  candidates: Array<ChatMessage | null | undefined>
): boolean {
  const traceKey = extractAssistantTraceKey(message)
  if (!traceKey) return false
  return candidates.some((candidate) => extractAssistantTraceKey(candidate) === traceKey)
}

function isMeaningfulCompletedCurrentTurnAssistantMessage(
  message: ChatMessage | null | undefined,
  meaningfulStreamingMessages: Array<ChatMessage | null | undefined>
): boolean {
  if (!isMeaningfulAssistantMessage(message)) return false
  return !isSameTraceAsAny(message, meaningfulStreamingMessages)
}

export function collectCurrentTurnAssistantOwnerResolution(
  sessionMessages: ChatMessage[],
  targetSessionKey: string,
  options: { allowReuseCompletedCurrentTurnOwner?: boolean } = {},
): CurrentTurnAssistantOwnerResolution {
  const resolution: CurrentTurnAssistantOwnerResolution = {
    targetSessionKey,
    targetMessageIndex: null,
    ownerState: 'none',
    latestUserIndex: -1,
    latestCompactionBoundaryIndex: -1,
    latestStreamingAssistantIndex: -1,
    requiresPostCompactionAssistantOwner: false,
    hasCompletedAssistantForCurrentTurn: false,
    currentTurnAssistantIndices: [],
    currentTurnStreamingAssistantIndices: [],
    currentTurnMeaningfulStreamingAssistantIndices: [],
    currentTurnCompletedAssistantIndices: [],
    currentTurnCompletedProcessorStatusOnlyAssistantIndices: [],
    sameOwnerDuplicateAssistantIndices: [],
    stalePreviousTurnStreamingIndices: [],
    stalePreviousTurnCompletedIndices: [],
  }

  for (let index = sessionMessages.length - 1; index >= 0; index -= 1) {
    const message = sessionMessages[index]
    const isCompactionBoundary =
      message?.role === 'user' && isSessionCompactionBoundaryMessage(message)
    if (resolution.latestCompactionBoundaryIndex < 0 && isCompactionBoundary) {
      resolution.latestCompactionBoundaryIndex = index
    }
    if (
      resolution.latestUserIndex < 0
      && message?.role === 'user'
      && !isCompactionBoundary
      // An optimistic steering bubble is not an applied assistant boundary.
      && !(message.metadata?.input_injection_id && (
        message.pendingInputState === 'queued'
        || message.pendingInputState === 'accepted'
        || message.pendingInputState === 'submitting'
      ))
    ) {
      resolution.latestUserIndex = index
    }
    if (
      resolution.latestStreamingAssistantIndex < 0
      && message?.role === 'assistant'
      && Boolean(message?.isStreaming)
    ) {
      resolution.latestStreamingAssistantIndex = index
    }
    if (resolution.latestUserIndex >= 0 && resolution.latestStreamingAssistantIndex >= 0) {
      break
    }
  }

  const hasCompactionContinuationBoundary =
    resolution.latestCompactionBoundaryIndex > resolution.latestUserIndex
  const meaningfulCurrentTurnStreamingMessages = sessionMessages.filter(
    (message, index) =>
      index > resolution.latestUserIndex &&
      message?.role === 'assistant' &&
      Boolean(message?.isStreaming) &&
      isMeaningfulAssistantMessage(message)
  )
  const postCompactionStreamingMessages = hasCompactionContinuationBoundary
    ? sessionMessages.filter(
        (message, index) =>
          index > resolution.latestCompactionBoundaryIndex
          && message?.role === 'assistant'
          && Boolean(message?.isStreaming)
      )
    : meaningfulCurrentTurnStreamingMessages
  const sameOwnerStreamingMessages = postCompactionStreamingMessages.filter(
    (message) => isMeaningfulAssistantMessage(message) || Boolean(extractAssistantTraceKey(message))
  )

  sessionMessages.forEach((message, index) => {
    if (message?.role !== 'assistant') return

    const isStreaming = Boolean(message?.isStreaming)
    const isCurrentTurn = index > resolution.latestUserIndex

    if (isCurrentTurn) {
      resolution.currentTurnAssistantIndices.push(index)
      if (isStreaming) {
        resolution.currentTurnStreamingAssistantIndices.push(index)
        if (isMeaningfulAssistantMessage(message)) {
          resolution.currentTurnMeaningfulStreamingAssistantIndices.push(index)
        }
      } else if (isCompletedProcessorStatusOnlyAssistantMessage(message)) {
        resolution.currentTurnCompletedProcessorStatusOnlyAssistantIndices.push(index)
      } else if (isMeaningfulCompletedCurrentTurnAssistantMessage(
        message,
        sameOwnerStreamingMessages
      )) {
        resolution.currentTurnCompletedAssistantIndices.push(index)
      } else if (
        isMeaningfulAssistantMessage(message)
        && isSameTraceAsAny(message, sameOwnerStreamingMessages)
      ) {
        // A durable/terminal row and the still-live projection can briefly
        // coexist before history rebuild. Keep the terminal row as evidence;
        // this index is diagnostic only and never grants cleanup authority.
        resolution.sameOwnerDuplicateAssistantIndices.push(index)
      }
      return
    }

    if (isStreaming) {
      resolution.stalePreviousTurnStreamingIndices.push(index)
    } else if (isMeaningfulAssistantMessage(message)) {
      resolution.stalePreviousTurnCompletedIndices.push(index)
    }
  })

  const postCompactionStreamingAssistantIndex = hasCompactionContinuationBoundary
    ? resolution.currentTurnStreamingAssistantIndices.find(
        (index) => index > resolution.latestCompactionBoundaryIndex
      ) ?? null
    : null
  resolution.requiresPostCompactionAssistantOwner =
    hasCompactionContinuationBoundary
    && !resolution.currentTurnAssistantIndices.some(
      (index) => index > resolution.latestCompactionBoundaryIndex
    )
  resolution.hasCompletedAssistantForCurrentTurn =
    resolution.currentTurnCompletedAssistantIndices.length > 0

  const meaningfulOwnerIndex = hasCompactionContinuationBoundary
    ? resolution.currentTurnMeaningfulStreamingAssistantIndices.find(
        (index) => index > resolution.latestCompactionBoundaryIndex
      ) ?? null
    : resolution.currentTurnMeaningfulStreamingAssistantIndices[0] ?? null
  if (typeof meaningfulOwnerIndex === 'number') {
    resolution.targetMessageIndex = meaningfulOwnerIndex
    resolution.ownerState = 'streaming_current_turn'
    return resolution
  }

  if (typeof postCompactionStreamingAssistantIndex === 'number') {
    // A compaction summary is a visible continuation divider, not a new human
    // request. Its empty post-boundary placeholder still owns the next patch;
    // reusing a completed pre-boundary row would render new output above the divider.
    resolution.targetMessageIndex = postCompactionStreamingAssistantIndex
    resolution.ownerState = 'streaming_current_turn'
    return resolution
  }

  if (
    options.allowReuseCompletedCurrentTurnOwner !== false
    && !resolution.requiresPostCompactionAssistantOwner
    && resolution.currentTurnCompletedAssistantIndices.length > 0
  ) {
    resolution.targetMessageIndex = resolution.currentTurnCompletedAssistantIndices.at(-1) ?? null
    resolution.ownerState = 'completed_current_turn'
    return resolution
  }

  if (resolution.currentTurnStreamingAssistantIndices.length > 0) {
    resolution.targetMessageIndex = resolution.currentTurnStreamingAssistantIndices[0] ?? null
    resolution.ownerState = 'streaming_current_turn'
    return resolution
  }

  if (resolution.stalePreviousTurnStreamingIndices.length > 0) {
    resolution.ownerState = 'stale_previous_turn_streaming'
  } else if (resolution.stalePreviousTurnCompletedIndices.length > 0) {
    resolution.ownerState = 'stale_previous_turn_completed'
  }

  return resolution
}
