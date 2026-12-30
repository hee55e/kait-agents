import { collectConversationResults } from '../conversationResults'
import { readPersistedCompareMarkdown } from '../../chatCompareSource'
import {
  buildOrderedAssistantTranscriptBlocks,
  buildOrderedContentBlocks,
  normalizeContent,
  restoreBlocksFromMetadata,
  type MessageMetadata,
  type ChatBlock,
  type ToolCallBlock,
  type NativeToolCallBlock,
  type ParallelContainerBlock,
  type ParallelSlot,
} from '../../utils/messageHelpers'
import {
  areThinkingTextsSemanticallyDuplicate,
  mergeThinkingText,
} from '../../utils/thinkingMerger'
import { isEmptyAssistantMessageBubble } from '../helpers/checkpointHydration'
import { getSteeringAttemptId } from '../streaming/inputInjectionPayload'
import { applyCurrentTurnProjectionMessagePatch } from '../streaming/currentTurnProjection'
import {
  findToolCallMatchIndexForResult,
  isBackgroundCommandStillRunning,
} from '../helpers/toolCallMatching'
import type { ChatMessage, HistoryMessage } from '../types'
import { isCanonicalFileDiff } from '../../../../utils/diff/canonicalFileDiff'
import {
  isLegacyProvisionalAssistantCheckpoint,
  isRestartHistoryHold,
  resolveDurableAssistantInterruptionState,
} from './sessionLegacyRoutineCheckpointDecode'

import { isTerminalParentWorkerFactContinuationMetadata } from '../../utils/workerFactBoundary'

const SLOT_STATUS_PRIORITY: Record<string, number> = {
  error: 3,
  interrupted: 3,
  completed: 2,
  running: 1,
  waiting: 0,
}

const HISTORY_USER_TOKENS = new Set([
  'user',
  'human',
  'owner_user',
  'external_user',
])

const HISTORY_ASSISTANT_TOKENS = new Set([
  'assistant',
  'ai',
  'tool',
  'function',
  'resident_ai',
])

const HISTORY_SYSTEM_TOKENS = new Set(['system'])

function sanitizeAssistantIngressActorMetadata(
  role: ChatMessage['role'],
  metadata: MessageMetadata | null | undefined
): MessageMetadata | undefined {
  if (!metadata || typeof metadata !== 'object') return undefined
  if (role !== 'assistant') return metadata
  const actor = metadata.actor
  if (actor?.kind !== 'worker_fact') return metadata
  const { actor: _ingressActor, ...rest } = metadata
  return rest
}

// Once transcript-authority blocks are built, the raw canonical_turn_transcript in
// metadata is a byte-for-byte duplicate of what the blocks already carry (including
// full tool payloads). Retaining both doubles per-turn heap for the whole session
// lifetime, so the consumed copy is dropped from the retained message metadata.
function stripCanonicalTurnTranscriptFromMetadata(
  metadata: MessageMetadata | undefined
): MessageMetadata | undefined {
  if (!metadata || typeof metadata !== 'object') return metadata
  const record = metadata as Record<string, unknown>
  const responseMetadata = record.response_metadata
  const hasTopLevel = Object.prototype.hasOwnProperty.call(record, 'canonical_turn_transcript')
  const hasNested =
    !!responseMetadata &&
    typeof responseMetadata === 'object' &&
    !Array.isArray(responseMetadata) &&
    Object.prototype.hasOwnProperty.call(responseMetadata, 'canonical_turn_transcript')
  if (!hasTopLevel && !hasNested) return metadata

  const next: Record<string, unknown> = { ...record }
  delete next.canonical_turn_transcript
  if (hasNested) {
    const nextResponseMetadata = { ...(responseMetadata as Record<string, unknown>) }
    delete nextResponseMetadata.canonical_turn_transcript
    next.response_metadata = nextResponseMetadata
  }
  return next as MessageMetadata
}

function normalizeHistoryToken(value: unknown): string {
  if (typeof value !== 'string') return ''
  return value.trim().toLowerCase()
}

function resolveHistoryRole(message: HistoryMessage): ChatMessage['role'] {
  const senderType = normalizeHistoryToken((message as { sender_type?: unknown }).sender_type)
  const role = normalizeHistoryToken((message as { role?: unknown }).role)

  if (HISTORY_USER_TOKENS.has(senderType) || HISTORY_USER_TOKENS.has(role)) return 'user'
  if (HISTORY_ASSISTANT_TOKENS.has(senderType) || HISTORY_ASSISTANT_TOKENS.has(role)) return 'assistant'
  if (HISTORY_SYSTEM_TOKENS.has(senderType) || HISTORY_SYSTEM_TOKENS.has(role)) return 'system'

  const metadata = (message as { message_metadata?: unknown }).message_metadata
  if (metadata && typeof metadata === 'object') {
    const metadataRecord = metadata as Record<string, unknown>
    const actor = metadataRecord.actor
    if (actor && typeof actor === 'object') {
      const actorKind = normalizeHistoryToken((actor as { kind?: unknown; type?: unknown }).kind)
        || normalizeHistoryToken((actor as { kind?: unknown; type?: unknown }).type)
      if (HISTORY_USER_TOKENS.has(actorKind)) return 'user'
      if (HISTORY_ASSISTANT_TOKENS.has(actorKind)) return 'assistant'
      if (HISTORY_SYSTEM_TOKENS.has(actorKind)) return 'system'
    }
  }

  // Ambiguous historical rows should prefer user to avoid user->assistant role flips.
  return 'user'
}

function isDefaultSlotTitle(title: string = ''): boolean {
  if (!title) return true
  if (title === 'Parallel Slot') return true
  return /^Slot\s+\d+$/i.test(title.trim())
}

function cloneSlot(slot: ParallelSlot): ParallelSlot {
  return {
    ...slot,
    blocks: [...(slot.blocks || [])],
  }
}

function normalizeForIdentity(value: unknown): unknown {
  if (Array.isArray(value)) return value.map(normalizeForIdentity)
  if (value && typeof value === 'object') {
    const out: Record<string, unknown> = {}
    Object.keys(value as Record<string, unknown>)
      .sort()
      .forEach((key) => {
        if (key === 'timestamp' || key === 'startTime') return
        out[key] = normalizeForIdentity((value as Record<string, unknown>)[key])
      })
    return out
  }
  return value
}

function blockIdentity(block: unknown): string {
  return JSON.stringify(normalizeForIdentity(block))
}

function normalizeAssistantBlockKeyValue(value: unknown): string {
  if (value === undefined) return ''
  return JSON.stringify(normalizeForIdentity(value))
}

// Content/thinking/error blocks are keyed purely on their text, so two DISTINCT
// recursion rounds that emit byte-identical text (or, for thinking, share a
// heading) collapse into one during canonical-transcript rebuild.  We stamp each
// round's narrative blocks with a per-round ordinal so distinct rounds stay
// distinct while genuine re-delivery of the SAME round (same ordinal, or no
// ordinal on the live path) still dedups.
const ROUND_ORDINAL_TYPES: ReadonlySet<string> = new Set(['content', 'thinking', 'error'])

function stampRoundOrdinal(blocks: ChatBlock[], ordinal: number): ChatBlock[] {
  let thinkingItemOrdinal = 0
  return blocks.map((block) => {
    if (!block || !ROUND_ORDINAL_TYPES.has(block.type)) return block
    const stamped = {
      ...(block as unknown as Record<string, unknown>),
      roundOrdinal: ordinal,
      ...(block.type === 'thinking' ? { thinkingItemOrdinal: thinkingItemOrdinal++ } : {}),
    }
    return stamped as unknown as ChatBlock
  })
}

function stripRoundOrdinal(blocks: ChatBlock[]): ChatBlock[] {
  return blocks.map((block) => {
    if (!block || !ROUND_ORDINAL_TYPES.has(block.type)) return block
    const record = block as unknown as Record<string, unknown>
    if (!('roundOrdinal' in record)) return block
    const {
      roundOrdinal: _omitRound,
      thinkingItemOrdinal: _omitThinkingItem,
      ...rest
    } = record
    return rest as unknown as ChatBlock
  })
}

// Two narrative blocks belong to different rounds only when BOTH carry a numeric
// roundOrdinal and those differ.  If either side lacks an ordinal (live path), we
// fall back to content-based matching, preserving prior behavior.
function blocksShareRound(left: ChatBlock, right: ChatBlock): boolean {
  const leftOrdinal = (left as unknown as Record<string, unknown>).roundOrdinal
  const rightOrdinal = (right as unknown as Record<string, unknown>).roundOrdinal
  if (typeof leftOrdinal === 'number' && typeof rightOrdinal === 'number') {
    return leftOrdinal === rightOrdinal
  }
  return true
}

function blocksShareThinkingItem(left: ChatBlock, right: ChatBlock): boolean {
  const leftMarked = (left as unknown as Record<string, unknown>).newThinkingItem === true
  const rightMarked = (right as unknown as Record<string, unknown>).newThinkingItem === true
  if (leftMarked || rightMarked) {
    const leftContent = (left as unknown as Record<string, unknown>).content
    const rightContent = (right as unknown as Record<string, unknown>).content
    if (leftContent !== rightContent) return false
  }
  if (!blocksShareRound(left, right)) return false
  const leftOrdinal = (left as unknown as Record<string, unknown>).thinkingItemOrdinal
  const rightOrdinal = (right as unknown as Record<string, unknown>).thinkingItemOrdinal
  if (typeof leftOrdinal === 'number' && typeof rightOrdinal === 'number') {
    return leftOrdinal === rightOrdinal
  }
  return true
}

function blockMatchKey(block: ChatBlock): string {
  const record = block as unknown as Record<string, unknown>

  switch (block.type) {
    case 'content':
    case 'thinking':
    case 'error': {
      const ordinal = typeof record.roundOrdinal === 'number' ? `#${record.roundOrdinal}` : ''
      return `${block.type}:${ordinal}:${typeof record.content === 'string' ? record.content : ''}`
    }

    case 'tool_call': {
      const callId = typeof record.callId === 'string' ? record.callId.trim() : ''
      if (callId) return `tool_call:${callId}`
      const toolName = typeof record.toolName === 'string' ? record.toolName.trim().toLowerCase() : ''
      const nodeId = typeof record.nodeId === 'string' ? record.nodeId.trim() : ''
      const argsKey = normalizeAssistantBlockKeyValue(record.arguments)
      return `tool_call:${toolName}:${nodeId}:${argsKey}`
    }

    case 'native_tool_call': {
      const callId = typeof record.callId === 'string' ? record.callId.trim() : ''
      if (callId) return `native_tool_call:${callId}`
      const toolName = typeof record.toolName === 'string' ? record.toolName.trim().toLowerCase() : ''
      const provider = typeof record.provider === 'string' ? record.provider.trim().toLowerCase() : ''
      const dataKey = normalizeAssistantBlockKeyValue(record.data)
      return `native_tool_call:${toolName}:${provider}:${dataKey}`
    }

    case 'processor_start': {
      const processorId = typeof record.processorId === 'string' ? record.processorId.trim() : ''
      const nodeId = typeof record.nodeId === 'string' ? record.nodeId.trim() : ''
      const processorName =
        typeof record.processorName === 'string' ? record.processorName.trim().toLowerCase() : ''
      const sequence =
        typeof record.sequence === 'number' && Number.isFinite(record.sequence)
          ? String(record.sequence)
          : ''
      const step =
        typeof record.step === 'number' && Number.isFinite(record.step)
          ? String(record.step)
          : ''
      return `processor_start:${processorId}:${nodeId}:${processorName}:${sequence}:${step}`
    }

    case 'graph_edge_traversal':
      return `graph_edge_traversal:${String(record.source || '')}:${String(record.target || '')}`

    case 'graph_node_update':
      return `graph_node_update:${String(record.nodeId || '')}`

    case 'parallel_group_start':
      return `parallel_group_start:${String(record.groupId || '')}`

    case 'parallel_container':
      return `parallel_container:${String(record.groupId || '')}`

    case 'hitl_request':
      return `hitl_request:${String(record.checkpointId || '')}:${String(record.resumeToken || '')}`

    default:
      return `${block.type}:${blockIdentity(block)}`
  }
}

function blocksMatch(left: ChatBlock, right: ChatBlock): boolean {
  if (left.type !== right.type) return false
  if (left.type === 'thinking') {
    // Distinct recursion rounds must never fuse even when their reasoning shares
    // a heading (areThinkingTextsSemanticallyDuplicate matches on heading keys
    // regardless of body).  A differing per-round ordinal marks them distinct.
    if (!blocksShareThinkingItem(left, right)) return false
    const leftContent = (left as unknown as Record<string, unknown>).content
    const rightContent = (right as unknown as Record<string, unknown>).content
    return areThinkingTextsSemanticallyDuplicate(
      typeof leftContent === 'string' ? leftContent : '',
      typeof rightContent === 'string' ? rightContent : ''
    )
  }
  return blockMatchKey(left) === blockMatchKey(right)
}

function mergeDefinedBlockFields<T extends ChatBlock>(preferred: T, fallback: T): T {
  const merged = { ...(fallback as unknown as Record<string, unknown>) }
  Object.entries(preferred as unknown as Record<string, unknown>).forEach(([key, value]) => {
    if (value !== undefined) {
      merged[key] = value
    }
  })
  return merged as unknown as T
}

function reconcileMatchingAssistantBlock(existing: ChatBlock, incoming: ChatBlock): ChatBlock {
  if (!blocksMatch(existing, incoming)) return incoming
  if (existing.type === 'thinking' && incoming.type === 'thinking') {
    const existingContent = (existing as unknown as Record<string, unknown>).content
    const incomingContent = (incoming as unknown as Record<string, unknown>).content
    return {
      ...(existing as unknown as Record<string, unknown>),
      ...(incoming as unknown as Record<string, unknown>),
      content: mergeThinkingText(
        typeof existingContent === 'string' ? existingContent : '',
        typeof incomingContent === 'string' ? incomingContent : ''
      ),
    } as ChatBlock
  }
  if (existing.type === 'parallel_container' && incoming.type === 'parallel_container') {
    return mergeParallelBlock(existing as ParallelContainerBlock, incoming as ParallelContainerBlock)
  }
  return mergeDefinedBlockFields(existing, incoming)
}

function findContainedBlockSequenceIndex(
  haystack: ChatBlock[],
  needle: ChatBlock[]
): number {
  if (needle.length === 0 || haystack.length < needle.length) return -1

  const maxStart = haystack.length - needle.length
  for (let start = 0; start <= maxStart; start += 1) {
    const matched = needle.every((block, offset) => blocksMatch(haystack[start + offset], block))
    if (matched) return start
  }
  return -1
}

function semanticTextKey(value: unknown): string {
  return typeof value === 'string' ? value.trim() : ''
}

function normalizeComparableAssistantText(value: string): string {
  return value.replace(/\s+/g, ' ').trim()
}

function collectAssistantContentText(blocks: ChatBlock[] | null | undefined): string {
  if (!Array.isArray(blocks) || blocks.length === 0) return ''
  return blocks
    .filter((block) => block.type === 'content')
    .map((block) => {
      const content = (block as { content?: unknown }).content
      return typeof content === 'string' ? content : ''
    })
    .join('')
}

function collectAssistantContentTextFragmentsDeep(blocks: ChatBlock[] | null | undefined): string[] {
  if (!Array.isArray(blocks) || blocks.length === 0) return []
  const fragments: string[] = []

  blocks.forEach((block) => {
    if (!block) return
    if (block.type === 'content') {
      const content = (block as { content?: unknown }).content
      if (typeof content === 'string' && content.length > 0) fragments.push(content)
      return
    }
    if (block.type === 'parallel_container') {
      const slots = (block as ParallelContainerBlock).slots || []
      slots.forEach((slot) => {
        fragments.push(...collectAssistantContentTextFragmentsDeep(slot.blocks as ChatBlock[]))
      })
    }
  })

  return fragments
}

function collectAssistantContentTextDeep(blocks: ChatBlock[] | null | undefined): string {
  return collectAssistantContentTextFragmentsDeep(blocks).join('')
}

function collectMarkdownImageUrlsFromText(value: string): string[] {
  const urls: string[] = []
  const pattern = /!\[[^\]]*\]\(([^)]+)\)/g
  let match: RegExpExecArray | null
  while ((match = pattern.exec(value)) !== null) {
    const url = (match[1] || '').trim()
    if (url) urls.push(url)
  }
  return urls
}

function collectAssistantMediaUrlsDeep(blocks: ChatBlock[] | null | undefined): string[] {
  return collectAssistantContentTextFragmentsDeep(blocks).flatMap(collectMarkdownImageUrlsFromText)
}

function mediaUrlsAreCoveredByParallelPresentation(
  transcriptBlocks: ChatBlock[],
  parallelBlocks: ChatBlock[]
): boolean {
  const transcriptUrls = collectAssistantMediaUrlsDeep(transcriptBlocks)
  if (transcriptUrls.length === 0) return false
  const parallelUrls = new Set(collectAssistantMediaUrlsDeep(parallelBlocks))
  return transcriptUrls.every((url) => parallelUrls.has(url))
}

function isContentOnlyTranscriptBlock(block: ChatBlock): boolean {
  return block.type === 'content' || block.type === 'thinking'
}

function restoreTranscriptCompatibleParallelBlocks(
  transcriptBlocks: ChatBlock[],
  metadataBlocks: ChatBlock[] | null | undefined
): ChatBlock[] | null {
  if (!Array.isArray(metadataBlocks) || metadataBlocks.length === 0) return null
  if (!Array.isArray(transcriptBlocks) || transcriptBlocks.length === 0) return null

  // Do not replace tool/native-tool canonical interleaving with presentation
  // metadata. Parallel restoration here is only for branch-local assistant
  // content that the canonical transcript already durably owns as text.
  if (!transcriptBlocks.every(isContentOnlyTranscriptBlock)) return null

  const parallelBlocks = metadataBlocks.filter(
    (block): block is ParallelContainerBlock => block.type === 'parallel_container'
  )
  if (parallelBlocks.length === 0) return null

  const transcriptComparable = normalizeComparableAssistantText(
    collectAssistantContentTextDeep(transcriptBlocks)
  )
  const parallelComparable = normalizeComparableAssistantText(
    collectAssistantContentTextDeep(parallelBlocks as unknown as ChatBlock[])
  )
  if (!transcriptComparable || !parallelComparable) return null

  if (transcriptComparable === parallelComparable) {
    return parallelBlocks as unknown as ChatBlock[]
  }

  const transcriptFragments = collectAssistantContentTextFragmentsDeep(transcriptBlocks)
    .map(normalizeComparableAssistantText)
    .filter((value) => value.length > 0)
  const parallelFragments = collectAssistantContentTextFragmentsDeep(parallelBlocks as unknown as ChatBlock[])
    .map(normalizeComparableAssistantText)
    .filter((value) => value.length > 0)
  const parallelSet = new Set(parallelFragments)
  if (transcriptFragments.length > 0 && transcriptFragments.every((fragment) => parallelSet.has(fragment))) {
    return parallelBlocks as unknown as ChatBlock[]
  }

  if (mediaUrlsAreCoveredByParallelPresentation(transcriptBlocks, parallelBlocks as unknown as ChatBlock[])) {
    return parallelBlocks as unknown as ChatBlock[]
  }

  // Some terminal payloads persist only a selected branch tail as canonical
  // final text while cognitiveSegments still carry every parallel branch. In
  // that case, the transcript text is a strict subset of the parallel block and
  // the parallel container is the lossless presentation of the same turn.
  if (parallelComparable.includes(transcriptComparable)) {
    return parallelBlocks as unknown as ChatBlock[]
  }

  return null
}

function hasStructuredAssistantToolBlocks(blocks: ChatBlock[] | null | undefined): boolean {
  if (!Array.isArray(blocks) || blocks.length === 0) return false
  return blocks.some((block) => block.type === 'tool_call' || block.type === 'native_tool_call')
}

function isDurableMeaningMetadataBlock(block: ChatBlock): boolean {
  if (
    block.type === 'thinking' ||
    block.type === 'tool_call' ||
    block.type === 'native_tool_call'
  ) {
    return true
  }
  if (block.type !== 'parallel_container') return false

  return ((block as ParallelContainerBlock).slots || []).some((slot) =>
    (slot.blocks || []).some((slotBlock) => isDurableMeaningMetadataBlock(slotBlock as ChatBlock))
  )
}

function filterCompletedHistoryPresentationMetadataBlocks(
  blocks: ChatBlock[] | null | undefined
): ChatBlock[] | null {
  if (!Array.isArray(blocks) || blocks.length === 0) return null
  const presentationBlocks = blocks.filter((block) => {
    if (isDurableMeaningMetadataBlock(block)) return false
    return block.type === 'processor_start' || block.type === 'parallel_container'
  })
  return presentationBlocks.length > 0 ? presentationBlocks : null
}

function areContentOnlyBlocks(blocks: ChatBlock[] | null | undefined): blocks is ChatBlock[] {
  if (!Array.isArray(blocks) || blocks.length === 0) return false
  return blocks.every((block) => block.type === 'content')
}

function normalizeIncomingAssistantAgainstStructuredTranscript(
  baseMessage: ChatMessage,
  incomingMessage: ChatMessage
): {
  blocks: ChatBlock[] | null | undefined
  content: ChatMessage['content']
} {
  const baseBlocks = Array.isArray(baseMessage.blocks) ? baseMessage.blocks : []
  const incomingBlocks = Array.isArray(incomingMessage.blocks) ? incomingMessage.blocks : []

  if (
    baseBlocks.length === 0 ||
    !hasStructuredAssistantToolBlocks(baseBlocks) ||
    !areContentOnlyBlocks(incomingBlocks)
  ) {
    return {
      blocks: incomingMessage.blocks,
      content: incomingMessage.content,
    }
  }

  const existingText = collectAssistantContentText(baseBlocks)
  const incomingText = collectAssistantContentText(incomingBlocks)
  const existingComparable = normalizeComparableAssistantText(existingText)
  const incomingComparable = normalizeComparableAssistantText(incomingText)

  if (!incomingComparable) {
    return {
      blocks: null,
      content: undefined,
    }
  }

  if (
    existingText === incomingText ||
    existingComparable === incomingComparable ||
    (existingComparable.length > 0 && existingComparable.includes(incomingComparable))
  ) {
    return {
      blocks: null,
      content: undefined,
    }
  }

  if (existingText && incomingText.startsWith(existingText)) {
    const suffix = incomingText.slice(existingText.length)
    if (!suffix.trim()) {
      return {
        blocks: null,
        content: undefined,
      }
    }
    const suffixSource = incomingBlocks[incomingBlocks.length - 1] as { timestamp?: string }
    return {
      blocks: [{
        type: 'content',
        content: suffix,
        timestamp: suffixSource.timestamp,
      } as ChatBlock],
      content: undefined,
    }
  }

  return {
    blocks: incomingMessage.blocks,
    content: undefined,
  }
}

function semanticBlockKey(block: ChatBlock): string | null {
  const record = block as unknown as Record<string, unknown>

  switch (block.type) {
    case 'content':
    case 'thinking':
    case 'error': {
      const text = semanticTextKey(record.content)
      return text ? `text:${text}` : null
    }
    case 'tool_call':
    case 'native_tool_call':
    case 'hitl_request':
      return blockMatchKey(block)
    default:
      return null
  }
}

function buildAssistantSemanticKeys(
  blocks: ChatBlock[] | null | undefined,
  options?: { includeThinking?: boolean }
): string[] {
  if (!Array.isArray(blocks) || blocks.length === 0) return []
  const includeThinking = options?.includeThinking !== false
  return blocks
    .filter((block) => includeThinking || block.type !== 'thinking')
    .map((block) => semanticBlockKey(block))
    .filter((key): key is string => typeof key === 'string' && key.length > 0)
}

function containsSemanticKeySubsequence(
  haystack: string[],
  needle: string[]
): boolean {
  if (needle.length === 0 || haystack.length < needle.length) return false

  let needleIndex = 0
  for (const key of haystack) {
    if (key !== needle[needleIndex]) continue
    needleIndex += 1
    if (needleIndex === needle.length) return true
  }
  return false
}

function findTailHeadOverlapSize(
  existingBlocks: ChatBlock[],
  incomingBlocks: ChatBlock[]
): number {
  const maxOverlap = Math.min(existingBlocks.length, incomingBlocks.length)
  for (let size = maxOverlap; size > 0; size -= 1) {
    const existingTail = existingBlocks.slice(existingBlocks.length - size)
    const incomingHead = incomingBlocks.slice(0, size)
    const matched = existingTail.every((block, index) => blocksMatch(block, incomingHead[index]))
    if (matched) return size
  }
  return 0
}

function reconcileAssistantBlockSequenceOverlap(
  existingBlocks: ChatBlock[],
  incomingBlocks: ChatBlock[]
): ChatBlock[] | null {
  if (existingBlocks.length === 0 || incomingBlocks.length === 0) return null

  const existingInIncomingIndex = findContainedBlockSequenceIndex(incomingBlocks, existingBlocks)
  if (existingInIncomingIndex >= 0) {
    const overlap = existingBlocks.map((block, index) =>
      reconcileMatchingAssistantBlock(block, incomingBlocks[existingInIncomingIndex + index])
    )
    return [
      ...incomingBlocks.slice(0, existingInIncomingIndex),
      ...overlap,
      ...incomingBlocks.slice(existingInIncomingIndex + existingBlocks.length),
    ]
  }

  const incomingInExistingIndex = findContainedBlockSequenceIndex(existingBlocks, incomingBlocks)
  if (incomingInExistingIndex >= 0) {
    const next = [...existingBlocks]
    incomingBlocks.forEach((block, index) => {
      const targetIndex = incomingInExistingIndex + index
      next[targetIndex] = reconcileMatchingAssistantBlock(next[targetIndex], block)
    })
    return next
  }

  const overlapSize = findTailHeadOverlapSize(existingBlocks, incomingBlocks)
  if (overlapSize > 0) {
    const prefix = existingBlocks.slice(0, existingBlocks.length - overlapSize)
    const overlap = existingBlocks.slice(existingBlocks.length - overlapSize).map((block, index) =>
      reconcileMatchingAssistantBlock(block, incomingBlocks[index])
    )
    return [...prefix, ...overlap, ...incomingBlocks.slice(overlapSize)]
  }

  return null
}

function shouldReplaceAssistantBlocksWithIncoming(
  existingBlocks: ChatBlock[] | null | undefined,
  incomingBlocks: ChatBlock[] | null | undefined
): boolean {
  // Canonical snapshots own the completed visible/tool timeline. Thinking blocks can
  // legitimately drift in shape between streaming projection and persistence
  // (adjacent phases may be coalesced or refined), so they must not prevent a
  // cumulative canonical snapshot from replacing the partial projection.
  if (
    hasStructuredAssistantToolBlocks(existingBlocks) &&
    hasStructuredAssistantToolBlocks(incomingBlocks)
  ) {
    const existingTimelineKeys = buildAssistantSemanticKeys(existingBlocks, { includeThinking: false })
    const incomingTimelineKeys = buildAssistantSemanticKeys(incomingBlocks, { includeThinking: false })
    if (existingTimelineKeys.length > 0 && incomingTimelineKeys.length > 0) {
      return containsSemanticKeySubsequence(incomingTimelineKeys, existingTimelineKeys)
    }
  }

  const existingSemanticKeys = buildAssistantSemanticKeys(existingBlocks)
  const incomingSemanticKeys = buildAssistantSemanticKeys(incomingBlocks)
  if (existingSemanticKeys.length === 0 || incomingSemanticKeys.length === 0) return false
  return containsSemanticKeySubsequence(incomingSemanticKeys, existingSemanticKeys)
}

function mergeSlotBlocks(existing: ParallelSlot, incoming: ParallelSlot): void {
  if (!incoming.blocks?.length) return
  const existingBlocks = [...(existing.blocks || [])]
  const incomingBlocks = [...incoming.blocks]
  const existingKeys = existingBlocks.map(blockIdentity)
  const incomingKeys = incomingBlocks.map(blockIdentity)

  const existingIsPrefix =
    existingKeys.length > 0 &&
    existingKeys.length <= incomingKeys.length &&
    existingKeys.every((key, index) => key === incomingKeys[index])
  if (existingIsPrefix) {
    existing.blocks = incomingBlocks
    return
  }

  const incomingIsPrefix =
    incomingKeys.length > 0 &&
    incomingKeys.length <= existingKeys.length &&
    incomingKeys.every((key, index) => key === existingKeys[index])
  if (incomingIsPrefix) return

  let overlap = 0
  const maxOverlap = Math.min(existingKeys.length, incomingKeys.length)
  for (let size = maxOverlap; size > 0; size--) {
    const existingTail = existingKeys.slice(existingKeys.length - size)
    const incomingHead = incomingKeys.slice(0, size)
    if (existingTail.every((key, index) => key === incomingHead[index])) {
      overlap = size
      break
    }
  }
  existing.blocks = [...existingBlocks, ...incomingBlocks.slice(overlap)]
}

function mergeParallelBlock(
  baseBlock: ParallelContainerBlock,
  incomingBlock: ParallelContainerBlock
): ParallelContainerBlock {
  const mergedExpected = Array.from(
    new Set([...(baseBlock.expectedNodes || []), ...(incomingBlock.expectedNodes || [])])
  )
  const baseSlots = (baseBlock.slots || []).map(cloneSlot)
  const slotIndexByNode = new Map(baseSlots.map((slot, index) => [slot.nodeId, index]))

  ;(incomingBlock.slots || []).forEach((incomingSlot) => {
    if (!incomingSlot?.nodeId) return
    const incomingClone = cloneSlot(incomingSlot)
    const existingIndex = slotIndexByNode.get(incomingSlot.nodeId)

    if (existingIndex === undefined) {
      slotIndexByNode.set(incomingSlot.nodeId, baseSlots.length)
      baseSlots.push(incomingClone)
      return
    }

    const existing = baseSlots[existingIndex]
    if (
      incomingClone.title &&
      isDefaultSlotTitle(existing.title) &&
      !isDefaultSlotTitle(incomingClone.title)
    ) {
      existing.title = incomingClone.title
    }

    const incomingPriority = SLOT_STATUS_PRIORITY[incomingClone.status] || 0
    const existingPriority = SLOT_STATUS_PRIORITY[existing.status] || 0
    if (incomingPriority > existingPriority) {
      existing.status = incomingClone.status
    }

    mergeSlotBlocks(existing, incomingClone)
  })

  return {
    ...baseBlock,
    expectedNodes: mergedExpected,
    slots: baseSlots,
  }
}

function mergeParallelContainerIntoBlocks(
  targetBlocks: ChatBlock[],
  containerBlock: ParallelContainerBlock
): boolean {
  const groupId = containerBlock.groupId
  if (!groupId) return false
  const blockIndex = targetBlocks.findIndex(
    (block) =>
      block.type === 'parallel_container' &&
      (block as ParallelContainerBlock).groupId === groupId
  )
  if (blockIndex < 0) return false

  targetBlocks[blockIndex] = mergeParallelBlock(
    targetBlocks[blockIndex] as ParallelContainerBlock,
    containerBlock
  )
  return true
}

function isToolHistoryMessage(message: HistoryMessage): boolean {
  const senderType = normalizeHistoryToken((message as { sender_type?: unknown }).sender_type)
  const role = normalizeHistoryToken((message as { role?: unknown }).role)
  return senderType === 'tool' || senderType === 'function' || role === 'tool' || role === 'function'
}

function collectPersistedToolResultIds(history: HistoryMessage[]): Set<string> {
  const ids = new Set<string>()
  history.forEach((message) => {
    if (!isToolHistoryMessage(message)) return
    const toolCallId =
      typeof message.tool_call_id === 'string' && message.tool_call_id.trim()
        ? message.tool_call_id.trim()
        : ''
    if (toolCallId) ids.add(toolCallId)
  })
  return ids
}

function readTranscriptToolCallId(value: unknown): string {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return ''
  const record = value as Record<string, unknown>
  for (const key of ['id', 'tool_call_id', 'tool_use_id', 'call_id', 'callId']) {
    const raw = record[key]
    if (typeof raw === 'string' && raw.trim()) return raw.trim()
  }
  return ''
}

function filterToolCallsToPersistedResults(
  toolCalls: HistoryMessage['tool_calls'],
  persistedToolResultIds: Set<string>
): HistoryMessage['tool_calls'] {
  if (!Array.isArray(toolCalls) || toolCalls.length === 0) return toolCalls
  return toolCalls.filter((toolCall) => persistedToolResultIds.has(readTranscriptToolCallId(toolCall)))
}

function normalizeHistoryTraceValue(value: unknown): string | null {
  if (value === null || value === undefined) return null
  if (typeof value !== 'string') return null
  const normalized = value.trim()
  return normalized.length > 0 ? normalized : null
}

function readTerminalParentWorkerFactContinuationExecutionId(
  metadata: MessageMetadata | null | undefined
): string | null {
  if (!metadata || typeof metadata !== 'object') return null
  const record = metadata as Record<string, unknown>
  const continuation = record.worker_fact_terminal_parent_continuation
  if (!continuation || typeof continuation !== 'object' || Array.isArray(continuation)) return null
  const continuationRecord = continuation as Record<string, unknown>
  return (
    normalizeHistoryTraceValue(continuationRecord.continuation_execution_id) ||
    normalizeHistoryTraceValue(continuationRecord.execution_id)
  )
}

type TurnSelector = {
  trace_key?: string
  execution_id?: string
}

function buildTurnSelector(metadata: MessageMetadata | null | undefined): TurnSelector | null {
  if (!metadata || typeof metadata !== 'object') return null

  const selector: TurnSelector = {}
  ;(['execution_id', 'trace_key'] as const).forEach((key) => {
    const value = normalizeHistoryTraceValue((metadata as Record<string, unknown>)[key])
    if (value) {
      selector[key] = value
    }
  })
  const continuationExecutionId = readTerminalParentWorkerFactContinuationExecutionId(metadata)
  if (!selector.execution_id && continuationExecutionId) {
    selector.execution_id = continuationExecutionId
  }

  return Object.keys(selector).length > 0 ? selector : null
}

function selectorsHaveCompatibleExecutionIdentity(
  baseSelector: TurnSelector | null,
  incomingSelector: TurnSelector | null
): boolean {
  if (!baseSelector || !incomingSelector) return false

  if (baseSelector.execution_id && incomingSelector.execution_id) {
    return baseSelector.execution_id === incomingSelector.execution_id
  }

  const baseExecutionTrace =
    baseSelector.trace_key || (
      baseSelector.execution_id ? `execution_id:${baseSelector.execution_id}` : undefined
    )
  const incomingExecutionTrace =
    incomingSelector.trace_key || (
      incomingSelector.execution_id ? `execution_id:${incomingSelector.execution_id}` : undefined
    )
  if (baseExecutionTrace && incomingExecutionTrace) {
    return baseExecutionTrace === incomingExecutionTrace
  }

  return false
}

function shouldMergeAssistantTurn(
  baseMessage: ChatMessage,
  incomingHistoryMessage: HistoryMessage
): boolean {
  if (assistantTurnsHaveHardBoundary(baseMessage, incomingHistoryMessage)) {
    return false
  }
  const baseSelector = buildTurnSelector(baseMessage.metadata)
  const incomingSelector = buildTurnSelector(incomingHistoryMessage.message_metadata)

  if (baseSelector && incomingSelector) {
    return selectorsHaveCompatibleExecutionIdentity(baseSelector, incomingSelector)
  }
  if (baseSelector || incomingSelector) return false
  return true
}

function assistantTurnsHaveHardBoundary(
  baseMessage: ChatMessage,
  incomingHistoryMessage: HistoryMessage
): boolean {
  return (
    isTerminalParentWorkerFactContinuationMetadata(baseMessage.metadata) !==
    isTerminalParentWorkerFactContinuationMetadata(incomingHistoryMessage.message_metadata)
  )
}

function collectParallelContainerGroupIds(
  blocks: ChatBlock[] | null | undefined
): Set<string> {
  const groupIds = new Set<string>()
  if (!Array.isArray(blocks) || blocks.length === 0) return groupIds

  blocks.forEach((block) => {
    if (block?.type !== 'parallel_container') return
    const groupId = (block as ParallelContainerBlock).groupId
    if (typeof groupId === 'string' && groupId.trim()) {
      groupIds.add(groupId.trim())
    }
  })
  return groupIds
}

function assistantCandidatesShareParallelGroup(
  baseMessage: ChatMessage,
  incomingMessage: ChatMessage
): boolean {
  const baseGroups = collectParallelContainerGroupIds(baseMessage.blocks)
  if (baseGroups.size === 0) return false

  const incomingGroups = collectParallelContainerGroupIds(incomingMessage.blocks)
  if (incomingGroups.size === 0) return false

  for (const groupId of incomingGroups) {
    if (baseGroups.has(groupId)) return true
  }
  return false
}

function getCanonicalTurnTranscript(message: HistoryMessage): Array<Record<string, unknown>> | null {
  if (isToolHistoryMessage(message)) {
    return null
  }

  const transcript = message.message_metadata?.canonical_turn_transcript
  if (!Array.isArray(transcript) || transcript.length === 0) {
    return null
  }

  const normalized = transcript.filter(
    (item): item is Record<string, unknown> => !!item && typeof item === 'object'
  )
  return normalized.length > 0 ? normalized : null
}

function hasCanonicalAssistantTranscript(message: HistoryMessage): boolean {
  return !!getCanonicalTurnTranscript(message)
}

function hasLegacyAssistantTranscriptContent(message: HistoryMessage): boolean {
  if (isToolHistoryMessage(message)) {
    return false
  }

  if (Array.isArray(message.tool_calls) && message.tool_calls.length > 0) {
    return true
  }

  if (!Array.isArray(message.content)) {
    return typeof message.content === 'string' && message.content.trim().length > 0
  }

  return message.content.some((part) => {
    if (!part || typeof part !== 'object') return false
    const type = typeof part.type === 'string' ? part.type.trim().toLowerCase() : ''
    if (type === 'tool_use') return true
    if (type === 'text') return typeof part.text === 'string' && part.text.trim().length > 0
    return type === 'image' || type === 'image_url'
  })
}

const INTERRUPTED_RESULT_STATUSES = new Set(['interrupted', 'outcome_unknown', 'outcome-unknown'])

function isInterruptedToolResult(result: unknown, status?: unknown): boolean {
  const normalizedStatus = typeof status === 'string' ? status.trim().toLowerCase() : ''
  if (normalizedStatus && INTERRUPTED_RESULT_STATUSES.has(normalizedStatus)) return true
  if (!result || typeof result !== 'object' || Array.isArray(result)) return false
  const record = result as Record<string, unknown>
  const resultStatus = typeof record.status === 'string' ? record.status.trim().toLowerCase() : ''
  if (resultStatus && INTERRUPTED_RESULT_STATUSES.has(resultStatus)) return true
  return record.outcome_unknown === true
}

function inferToolResultError(result: unknown): string | undefined {
  if (typeof result === 'string') {
    return /^error:\s*/i.test(result) ? result : undefined
  }
  if (!result || typeof result !== 'object' || Array.isArray(result)) return undefined
  const record = result as Record<string, unknown>
  // A call cut off before a durable result carries the synthetic closure's
  // success:false, but "started, outcome unknown" is not a confirmed failure.
  const status = typeof record.status === 'string' ? record.status.trim().toLowerCase() : ''
  if (status === 'interrupted' || status === 'outcome_unknown' || status === 'outcome-unknown') {
    return undefined
  }
  if (record.outcome_unknown === true) return undefined
  if (typeof record.error === 'string' && record.error.trim()) return record.error
  if (record.success === false) return 'Tool execution failed'
  if (status === 'error' || status === 'failed') {
    return typeof record.message === 'string' && record.message.trim()
      ? record.message
      : 'Tool execution failed'
  }
  return undefined
}

function parseStructuredHistoryToolText(text: string): unknown | null {
  const trimmed = text.trim()
  if (!trimmed.startsWith('{') && !trimmed.startsWith('[')) {
    return null
  }

  try {
    return JSON.parse(trimmed) as unknown
  } catch {
    try {
      const escaped = trimmed.replace(/\\(?![\\/"bfnrt])/g, '\\\\')
      return JSON.parse(escaped) as unknown
    } catch {
      return null
    }
  }
}

function normalizeToolHistoryResultContent(content: HistoryMessage['content']): unknown {
  if (typeof content === 'string') {
    return parseStructuredHistoryToolText(content) ?? content
  }

  if (!Array.isArray(content) || content.length !== 1) {
    return content
  }

  const [part] = content
  if (typeof part === 'string') {
    return parseStructuredHistoryToolText(part) ?? part
  }
  if (!part || typeof part !== 'object' || Array.isArray(part)) {
    return content
  }

  const partType = normalizeHistoryToken((part as { type?: unknown }).type)
  if (partType !== 'text') {
    return content
  }

  const text = typeof (part as { text?: unknown }).text === 'string'
    ? (part as { text?: string }).text || ''
    : ''

  return parseStructuredHistoryToolText(text) ?? text
}

function isStructuredToolResult(result: unknown): boolean {
  return !!result && typeof result === 'object'
}

function shouldKeepExistingToolResult(existingResult: unknown, incomingResult: unknown): boolean {
  if (existingResult === undefined) return false
  if (inferToolResultError(incomingResult)) return false

  if (!isStructuredToolResult(existingResult)) {
    return false
  }

  if (!isStructuredToolResult(incomingResult)) {
    return true
  }

  return false
}

function normalizeToolNameForHistory(value: unknown): string {
  return typeof value === 'string' ? value.trim().toLowerCase() : ''
}

type HydratableToolBlock = ToolCallBlock | NativeToolCallBlock

function collectHydratableToolBlocks(
  blocks: ChatBlock[] | null | undefined
): HydratableToolBlock[] {
  if (!Array.isArray(blocks) || blocks.length === 0) return []

  const collected: HydratableToolBlock[] = []
  blocks.forEach((block) => {
    if (!block) return
    if (block.type === 'tool_call' || block.type === 'native_tool_call') {
      collected.push(block as HydratableToolBlock)
      return
    }
    if (block.type !== 'parallel_container') return
    ;((block as ParallelContainerBlock).slots || []).forEach((slot) => {
      ;(slot.blocks || []).forEach((slotBlock) => {
        if (slotBlock.type === 'tool_call' || slotBlock.type === 'native_tool_call') {
          collected.push(slotBlock as HydratableToolBlock)
        }
      })
    })
  })
  return collected
}

function resolveHydratableToolCallId(block: HydratableToolBlock): string {
  return typeof block.callId === 'string' && block.callId.trim() ? block.callId.trim() : ''
}

function findHydrationToolBlockIndex(
  candidates: HydratableToolBlock[],
  target: HydratableToolBlock,
  used: Set<number>
): number {
  const targetCallId = resolveHydratableToolCallId(target)
  if (targetCallId) {
    const matchedById = candidates.findIndex((candidate, index) => (
      !used.has(index) &&
      candidate.type === target.type &&
      resolveHydratableToolCallId(candidate) === targetCallId
    ))
    if (matchedById >= 0) return matchedById
  }

  const targetToolName = normalizeToolNameForHistory(target.toolName)
  if (!targetToolName) return -1

  const targetArgsKey =
    target.type === 'tool_call'
      ? normalizeAssistantBlockKeyValue(target.arguments)
      : normalizeAssistantBlockKeyValue((target as NativeToolCallBlock).data)

  return candidates.findIndex((candidate, index) => {
    if (used.has(index) || candidate.type !== target.type) return false
    if (normalizeToolNameForHistory(candidate.toolName) !== targetToolName) return false

    if (!targetArgsKey) return true

    const candidateArgsKey =
      candidate.type === 'tool_call'
        ? normalizeAssistantBlockKeyValue((candidate as ToolCallBlock).arguments)
        : normalizeAssistantBlockKeyValue((candidate as NativeToolCallBlock).data)

    return candidateArgsKey === targetArgsKey
  })
}

function hydrateTranscriptToolBlockFromMetadata(
  transcriptBlock: HydratableToolBlock,
  metadataBlock: HydratableToolBlock
): HydratableToolBlock {
  if (transcriptBlock.type === 'tool_call' && metadataBlock.type === 'tool_call') {
    const transcriptToolName =
      typeof transcriptBlock.toolName === 'string' && transcriptBlock.toolName.trim()
        ? transcriptBlock.toolName
        : metadataBlock.toolName
    const metadataPreview = metadataBlock.preview ?? metadataBlock.result
    const shouldHydrateMetadataResult =
      metadataBlock.result !== undefined &&
      transcriptBlock.result !== undefined &&
      transcriptBlock.renderSlot === 'tool_output'
    const shouldHydrateMetadataPresentation =
      metadataBlock.artifactData !== undefined ||
      metadataBlock.templateOverride !== undefined ||
      metadataBlock.savedImages !== undefined ||
      metadataBlock.savedVideos !== undefined ||
      metadataBlock.savedAudios !== undefined
    const metadataCompleted = metadataBlock.completed === true || metadataBlock.status === 'completed'
    const metadataError = inferToolResultError(metadataBlock.result)
    const metadataInterrupted = isInterruptedToolResult(metadataBlock.result, metadataBlock.status)
    const metadataStatus = metadataError
      ? 'error'
      : metadataInterrupted
        ? 'interrupted'
        : metadataCompleted
          ? 'completed'
          : transcriptBlock.status
    return {
      ...transcriptBlock,
      toolName: transcriptToolName || 'tool',
      arguments: transcriptBlock.arguments ?? metadataBlock.arguments,
      callId: transcriptBlock.callId ?? metadataBlock.callId,
      preview: transcriptBlock.preview ?? metadataPreview,
      ...(shouldHydrateMetadataPresentation
        ? {
          outputType: transcriptBlock.outputType ?? metadataBlock.outputType,
          hideToolCall: transcriptBlock.hideToolCall ?? metadataBlock.hideToolCall,
          savedImages: transcriptBlock.savedImages ?? metadataBlock.savedImages,
          savedVideos: transcriptBlock.savedVideos ?? metadataBlock.savedVideos,
          savedAudios: transcriptBlock.savedAudios ?? metadataBlock.savedAudios,
          artifactData: transcriptBlock.artifactData ?? metadataBlock.artifactData,
          templateOverride: transcriptBlock.templateOverride ?? metadataBlock.templateOverride,
        }
        : {}),
      ...(shouldHydrateMetadataResult
        ? {
          result: metadataBlock.result,
          renderSlot: 'tool_output' as const,
          completed: metadataError ? true : metadataInterrupted ? true : metadataCompleted || transcriptBlock.completed,
          status: metadataStatus,
          error: metadataError ?? transcriptBlock.error,
        }
        : {}),
    } satisfies ToolCallBlock
  }

  if (transcriptBlock.type === 'native_tool_call' && metadataBlock.type === 'native_tool_call') {
    const transcriptToolName =
      typeof transcriptBlock.toolName === 'string' && transcriptBlock.toolName.trim()
        ? transcriptBlock.toolName
        : metadataBlock.toolName
    const shouldHydrateMetadataResult =
      metadataBlock.result !== undefined &&
      transcriptBlock.result !== undefined
    const shouldHydrateMetadataPresentation =
      metadataBlock.artifactData !== undefined ||
      metadataBlock.savedImages !== undefined ||
      metadataBlock.savedVideos !== undefined ||
      metadataBlock.savedAudios !== undefined
    const metadataCompleted = metadataBlock.completed === true || metadataBlock.status === 'completed'
    const metadataError = inferToolResultError(metadataBlock.result)
    const metadataInterrupted = isInterruptedToolResult(metadataBlock.result, metadataBlock.status)
    const metadataStatus = metadataError
      ? 'error'
      : metadataInterrupted
        ? 'interrupted'
        : metadataCompleted
          ? 'completed'
          : transcriptBlock.status
    return {
      ...transcriptBlock,
      toolName: transcriptToolName || 'tool',
      data: transcriptBlock.data ?? metadataBlock.data ?? {},
      callId: transcriptBlock.callId ?? metadataBlock.callId,
      preview: transcriptBlock.preview ?? metadataBlock.preview ?? metadataBlock.result,
      ...(shouldHydrateMetadataPresentation
        ? {
          outputType: transcriptBlock.outputType ?? metadataBlock.outputType,
          hideToolCall: transcriptBlock.hideToolCall ?? metadataBlock.hideToolCall,
          savedImages: transcriptBlock.savedImages ?? metadataBlock.savedImages,
          savedVideos: transcriptBlock.savedVideos ?? metadataBlock.savedVideos,
          savedAudios: transcriptBlock.savedAudios ?? metadataBlock.savedAudios,
          artifactData: transcriptBlock.artifactData ?? metadataBlock.artifactData,
        }
        : {}),
      ...(shouldHydrateMetadataResult
        ? {
          result: metadataBlock.result,
          completed: metadataError ? true : metadataCompleted || transcriptBlock.completed,
          status: metadataStatus,
          error: metadataError ?? transcriptBlock.error,
        }
        : {}),
    } satisfies NativeToolCallBlock
  }

  return transcriptBlock
}

function hydrateTranscriptToolBlocksFromMetadata(
  transcriptBlocks: ChatBlock[],
  metadataBlocks: ChatBlock[] | null | undefined
): ChatBlock[] {
  const candidates = collectHydratableToolBlocks(metadataBlocks)
  if (candidates.length === 0) return transcriptBlocks

  const used = new Set<number>()
  return transcriptBlocks.map((block) => {
    if (block.type !== 'tool_call' && block.type !== 'native_tool_call') {
      return block
    }

    const matchedIndex = findHydrationToolBlockIndex(
      candidates,
      block as HydratableToolBlock,
      used
    )
    if (matchedIndex < 0) return block

    used.add(matchedIndex)
    return hydrateTranscriptToolBlockFromMetadata(
      block as HydratableToolBlock,
      candidates[matchedIndex]
    ) as ChatBlock
  })
}

function isExecutionTraceOnlyTranscriptBlock(block: ChatBlock): boolean {
  return block.type === 'thinking' || block.type === 'processor_start' || block.type === 'perception_log'
}

function hasMetadataToolTraceBlock(blocks: ChatBlock[]): boolean {
  return blocks.some((block) => block.type === 'tool_call' || block.type === 'native_tool_call')
}

function collectExecutionTraceMetadataBlocks(
  blocks: ChatBlock[] | null | undefined
): ChatBlock[] {
  if (!Array.isArray(blocks) || blocks.length === 0) return []
  return blocks.filter((block) => (
    block.type === 'thinking' ||
    block.type === 'processor_start' ||
    block.type === 'perception_log' ||
    block.type === 'tool_call' ||
    block.type === 'native_tool_call'
  ))
}

function normalizeExecutionTraceMetadataBlock(block: ChatBlock): ChatBlock {
  if (block.type !== 'tool_call') return block

  const hasResult = (block as ToolCallBlock).result !== undefined
  const isCompleted = (block as ToolCallBlock).completed === true || (block as ToolCallBlock).status === 'completed'
  if (!hasResult || !isCompleted) return block

  return {
    ...(block as ToolCallBlock),
    renderSlot: 'tool_output',
  } satisfies ToolCallBlock
}

function restoreExecutionTraceToolBlocksFromMetadata(
  transcriptBlocks: ChatBlock[],
  metadataBlocks: ChatBlock[] | null | undefined
): ChatBlock[] {
  if (!Array.isArray(transcriptBlocks) || transcriptBlocks.length === 0) return transcriptBlocks
  if (!transcriptBlocks.every(isExecutionTraceOnlyTranscriptBlock)) return transcriptBlocks

  const metadataTraceBlocks = collectExecutionTraceMetadataBlocks(metadataBlocks)
    .map(normalizeExecutionTraceMetadataBlock)
  if (!hasMetadataToolTraceBlock(metadataTraceBlocks)) return transcriptBlocks

  return reconcileAssistantBlockSequenceOverlap(
    transcriptBlocks,
    metadataTraceBlocks
  ) || mergeAssistantBlocks(transcriptBlocks, metadataTraceBlocks) || transcriptBlocks
}

function buildBlocksFromCanonicalTurnTranscript(
  message: HistoryMessage,
  canonicalTurnTranscript: Array<Record<string, unknown>>
): ChatBlock[] {
  let accumulatedBlocks: ChatBlock[] = []

  canonicalTurnTranscript.forEach((row, rowIndex) => {
    const rowRole = typeof row.role === 'string' ? row.role.trim().toLowerCase() : ''
    if (rowRole === 'assistant') {
      // Stamp this round's narrative blocks with the transcript row index so a
      // later round emitting identical content/thinking is not collapsed into an
      // earlier round during mergeAssistantBlocks.
      const assistantBlocks = stampRoundOrdinal(
        buildOrderedAssistantTranscriptBlocks(
          row.content as Parameters<typeof buildOrderedAssistantTranscriptBlocks>[0],
          Array.isArray(row.tool_calls)
            ? (row.tool_calls as Array<Record<string, unknown>>)
            : null
        ),
        rowIndex
      )
      if (assistantBlocks.length > 0) {
        accumulatedBlocks = mergeAssistantBlocks(accumulatedBlocks, assistantBlocks) || []
      }
      return
    }

    if (rowRole !== 'tool') {
      return
    }

    const toolHistoryMessage: HistoryMessage = {
      ...message,
      sender_type: 'tool',
      role: 'tool',
      content: row.content as HistoryMessage['content'],
      message_metadata:
        row.metadata && typeof row.metadata === 'object' && !Array.isArray(row.metadata)
          ? row.metadata as MessageMetadata
          : undefined,
      tool_call_id:
        typeof row.tool_call_id === 'string' && row.tool_call_id.trim()
          ? row.tool_call_id
          : null,
      timestamp:
        typeof row.timestamp === 'string' && row.timestamp.trim()
          ? row.timestamp
          : message.timestamp,
    }

    const hydrated = applyTranscriptToolResult(
      {
        message_id: message.message_id,
        role: 'assistant',
        content: undefined,
        timestamp: toolHistoryMessage.timestamp || message.timestamp,
        metadata: message.message_metadata,
        blocks: accumulatedBlocks,
      },
      toolHistoryMessage
    )
    accumulatedBlocks = Array.isArray(hydrated.blocks) ? hydrated.blocks : accumulatedBlocks
  })

  // Drop the internal per-round ordinal before returning so it never leaks into
  // rendering, serialization, or downstream equality checks.
  return stripRoundOrdinal(accumulatedBlocks)
}

function hasRestorableAssistantTimelineBlocks(
  metadataBlocks: ChatBlock[] | null | undefined
): metadataBlocks is ChatBlock[] {
  if (!Array.isArray(metadataBlocks) || metadataBlocks.length === 0) return false
  return metadataBlocks.some((block) => block.type === 'processor_start')
}

function mergeTranscriptWithAssistantTimelineBlocks(
  transcriptBlocks: ChatBlock[],
  metadataBlocks: ChatBlock[] | null | undefined
): ChatBlock[] {
  if (!hasRestorableAssistantTimelineBlocks(metadataBlocks)) {
    return transcriptBlocks
  }

  const timelineBlocks = metadataBlocks.filter((block) => block.type === 'processor_start')
  if (timelineBlocks.length === 0) return transcriptBlocks

  // If the interleaved result already contains processor_start blocks (placed at their
  // original streaming positions), do not prepend them again to avoid duplication.
  if (transcriptBlocks.some((block) => block.type === 'processor_start')) return transcriptBlocks

  return [...timelineBlocks, ...transcriptBlocks]
}

function resolveTranscriptBlocks(
  msg: HistoryMessage,
  role: ChatMessage['role'],
  persistedToolResultIds: Set<string>
): { blocks: ChatBlock[] | null; content: ChatMessage['content']; transcriptAuthority: boolean } {
  const isToolHistory = isToolHistoryMessage(msg)
  const normalizedContent = isToolHistory ? undefined : normalizeContent(msg.content)

  if (role !== 'assistant') {
    return {
      blocks: null,
      content: msg.content,
      transcriptAuthority: false,
    }
  }

  const restoredMetadataBlocks = restoreBlocksFromMetadata(msg.message_metadata, msg.content)
  const metadataBlocks = filterCompletedHistoryPresentationMetadataBlocks(restoredMetadataBlocks)
  const canonicalTurnTranscript = getCanonicalTurnTranscript(msg)

  if (canonicalTurnTranscript) {
    const transcriptBlocks = restoreExecutionTraceToolBlocksFromMetadata(
      hydrateTranscriptToolBlocksFromMetadata(
        buildBlocksFromCanonicalTurnTranscript(
          msg,
          canonicalTurnTranscript
        ),
        restoredMetadataBlocks
      ),
      restoredMetadataBlocks
    )
    const presentationBlocks = restoreTranscriptCompatibleParallelBlocks(
      transcriptBlocks,
      metadataBlocks
    ) || transcriptBlocks
    const finalTranscriptBlocks = mergeTranscriptWithAssistantTimelineBlocks(
      presentationBlocks,
      metadataBlocks
    )

    return {
      blocks: finalTranscriptBlocks.length > 0 ? finalTranscriptBlocks : null,
      content: undefined,
      transcriptAuthority: true,
    }
  }

  const legacyAssistantMessage: HistoryMessage = {
    ...msg,
    tool_calls: filterToolCallsToPersistedResults(msg.tool_calls, persistedToolResultIds),
  }

  if (hasLegacyAssistantTranscriptContent(legacyAssistantMessage)) {
    const transcriptBlocks = hydrateTranscriptToolBlocksFromMetadata(
      buildOrderedAssistantTranscriptBlocks(
        legacyAssistantMessage.content,
        legacyAssistantMessage.tool_calls
      ),
      restoredMetadataBlocks
    )
    const presentationBlocks = restoreTranscriptCompatibleParallelBlocks(
      transcriptBlocks,
      metadataBlocks
    ) || transcriptBlocks
    const finalTranscriptBlocks = mergeTranscriptWithAssistantTimelineBlocks(
      presentationBlocks,
      metadataBlocks
    )

    return {
      blocks: finalTranscriptBlocks.length > 0 ? finalTranscriptBlocks : null,
      content: undefined,
      transcriptAuthority: true,
    }
  }

  if (
    normalizedContent &&
    hasRestorableAssistantTimelineBlocks(metadataBlocks)
  ) {
    return {
      blocks: mergeTranscriptWithAssistantTimelineBlocks(
        buildOrderedContentBlocks(msg.content),
        metadataBlocks
      ),
      content: undefined,
      transcriptAuthority: true,
    }
  }

  return {
    blocks: null,
    content: normalizedContent,
    transcriptAuthority: false,
  }
}

function mergeAssistantBlocks(
  existingBlocks: ChatBlock[] | null | undefined,
  incomingBlocks: ChatBlock[] | null | undefined
): ChatBlock[] | null {
  if (!Array.isArray(existingBlocks) || existingBlocks.length === 0) {
    return Array.isArray(incomingBlocks) && incomingBlocks.length > 0 ? [...incomingBlocks] : null
  }
  if (!Array.isArray(incomingBlocks) || incomingBlocks.length === 0) {
    return [...existingBlocks]
  }

  const reconciledSequence = reconcileAssistantBlockSequenceOverlap(existingBlocks, incomingBlocks)
  if (reconciledSequence) {
    return reconciledSequence
  }

  const mergedBlocks = [...existingBlocks]
  incomingBlocks.forEach((block) => {
    if (!block) return
    if (block.type === 'parallel_container') {
      const merged = mergeParallelContainerIntoBlocks(
        mergedBlocks,
        block as ParallelContainerBlock
      )
      if (merged) return
    }
    if (block.type === 'thinking') {
      const lastIndex = mergedBlocks.length - 1
      const lastBlock = mergedBlocks[lastIndex]
      // Unmarked adjacent thinking remains one streaming span. A provider-authored
      // item marker owns a visible boundary, so history reconciliation must not
      // fold that later item back into the preceding thinking row.
      if (
        lastBlock?.type === 'thinking' &&
        (block as unknown as Record<string, unknown>).newThinkingItem !== true
      ) {
        const previousContent = (lastBlock as unknown as Record<string, unknown>).content
        const incomingContent = (block as unknown as Record<string, unknown>).content
        mergedBlocks[lastIndex] = {
          ...(lastBlock as unknown as Record<string, unknown>),
          ...(block as unknown as Record<string, unknown>),
          content: mergeThinkingText(
            typeof previousContent === 'string' ? previousContent : '',
            typeof incomingContent === 'string' ? incomingContent : ''
          ),
        } as ChatBlock
        return
      }

      const duplicateIndex = mergedBlocks.findIndex(
        (candidate) => candidate.type === 'thinking' && blocksMatch(candidate, block)
      )
      if (duplicateIndex >= 0) {
        mergedBlocks[duplicateIndex] = reconcileMatchingAssistantBlock(
          mergedBlocks[duplicateIndex],
          block
        )
        return
      }
    }

    const blockKey = blockIdentity(block)
    const lastKey = mergedBlocks.length > 0 ? blockIdentity(mergedBlocks[mergedBlocks.length - 1]) : null
    if (blockKey === lastKey) return
    mergedBlocks.push(block)
  })
  return mergedBlocks
}

function mergeAssistantMetadata(
  baseMetadata: ChatMessage['metadata'],
  incomingMetadata: ChatMessage['metadata'],
  incomingHistoryMessage: HistoryMessage
): ChatMessage['metadata'] {
  const base =
    baseMetadata && typeof baseMetadata === 'object'
      ? { ...(baseMetadata as Record<string, unknown>) }
      : {}
  const incoming =
    incomingMetadata && typeof incomingMetadata === 'object'
      ? { ...(incomingMetadata as Record<string, unknown>) }
      : {}
  const merged: Record<string, unknown> = {
    ...base,
    ...incoming,
  }

  if (isToolHistoryMessage(incomingHistoryMessage) && base.actor) {
    merged.actor = base.actor
  }

  return Object.keys(merged).length > 0 ? merged : undefined
}

function mergeAssistantCandidateMessage(
  base: ChatMessage,
  incoming: ChatMessage,
  incomingHistoryMessage: HistoryMessage,
  options?: {
    replaceBlocks?: boolean
  }
): ChatMessage {
  const normalizedIncoming = normalizeIncomingAssistantAgainstStructuredTranscript(base, incoming)
  const mergedBlocks = options?.replaceBlocks
    ? (Array.isArray(normalizedIncoming.blocks) && normalizedIncoming.blocks.length > 0
      ? [...normalizedIncoming.blocks]
      : (Array.isArray(base.blocks) ? [...base.blocks] : null))
    : mergeAssistantBlocks(base.blocks || null, normalizedIncoming.blocks || null)
  const mergedMetadata = mergeAssistantMetadata(base.metadata, incoming.metadata, incomingHistoryMessage)
  const results = collectConversationResults(base, incoming)
  const mergedMessageId = base.message_id || incoming.message_id
  const mergedMessageOrder = typeof base.message_order === 'number'
    ? base.message_order
    : (typeof incoming.message_order === 'number' ? incoming.message_order : null)

  return {
    ...base,
    ...(incoming.persistedCompareSources ? {
      persistedCompareSources: [...new Map(
        [...(base.persistedCompareSources ?? []), ...incoming.persistedCompareSources].map(source => [source.messageId, source])
      ).values()],
    } : {}),
    ...(incoming.result ? { result: incoming.result } : {}),
    ...(results.length ? { results } : {}),
    message_id: mergedMessageId,
    message_order: mergedMessageOrder,
    content: normalizedIncoming.content || base.content,
    timestamp: incoming.timestamp || base.timestamp,
    metadata: mergedMetadata,
    blocks: mergedBlocks,
    ...(incoming.steeringAnnotations?.length ? {
      steeringAnnotations: [...new Map(
        [...(base.steeringAnnotations ?? []), ...incoming.steeringAnnotations].map((item) => [item.input_injection_id, item])
      ).values()],
    } : {}),
  }
}

function resolveHistoryRebuildProjectionOptions(
  message: ChatMessage
): { source: string; state: 'recovering' | 'interrupted' | 'committed' } {
  // A verified refusal ends the wait even if the saved text was provisional.
  if (isLegacyProvisionalAssistantCheckpoint(message) && !isRestartHistoryHold(message.metadata?.interrupt_reason)) {
    return { source: 'history_builder', state: 'recovering' }
  }
  if (resolveDurableAssistantInterruptionState(message) === 'interrupted') {
    return { source: 'history_builder', state: 'interrupted' }
  }
  return { source: 'history_builder', state: 'committed' }
}

function toCandidateMessage(
  msg: HistoryMessage,
  role: ChatMessage['role'],
  persistedToolResultIds: Set<string>
): {
  message: ChatMessage
  transcriptAuthority: boolean
} {
  const transcript = resolveTranscriptBlocks(msg, role, persistedToolResultIds)
  const sanitizedMetadata = sanitizeAssistantIngressActorMetadata(role, msg.message_metadata)
  const transcriptConsumedIntoBlocks =
    transcript.transcriptAuthority &&
    Array.isArray(transcript.blocks) &&
    transcript.blocks.length > 0
  const compareMarkdown = (msg.sender_type === 'ai' || msg.sender_type === 'user')
    ? readPersistedCompareMarkdown(msg.content) : undefined
  const legacyResult = role === 'assistant' && msg.result
    ? { messageId: msg.message_id, descriptor: msg.result } : undefined
  const results = role === 'assistant' ? collectConversationResults({
    results: msg.results?.map(descriptor => ({ messageId: msg.message_id, descriptor })),
    result: legacyResult,
  }) : []
  const message: ChatMessage = {
    ...(compareMarkdown ? { persistedCompareSources: [{ messageId: msg.message_id, markdown: compareMarkdown }] } : {}),
    message_id: msg.message_id,
    message_order: typeof msg.message_order === 'number' ? msg.message_order : null,
    role,
    content: role === 'assistant' ? transcript.content : msg.content,
    timestamp: msg.timestamp,
    metadata: transcriptConsumedIntoBlocks
      ? stripCanonicalTurnTranscriptFromMetadata(sanitizedMetadata)
      : sanitizedMetadata,
    blocks: transcript.blocks,
    ...(legacyResult ? { result: legacyResult } : {}),
    ...(results.length ? { results } : {}),
    ...(role === 'assistant' && msg.steering_annotations?.length ? { steeringAnnotations: msg.steering_annotations } : {}),
  }

  const projectedMessage = role === 'assistant'
    ? applyCurrentTurnProjectionMessagePatch(
      message as unknown as Record<string, unknown>,
      message as unknown as Record<string, unknown>,
      'history_rebuild',
      resolveHistoryRebuildProjectionOptions(message)
    ) as unknown as ChatMessage
    : message

  return {
    message: projectedMessage,
    transcriptAuthority: transcript.transcriptAuthority,
  }
}

function resolveToolPresentationResult(
  metadata: MessageMetadata | null | undefined
): unknown | undefined {
  const presentationResult = metadata?.tool_presentation_result
  return isCanonicalFileDiff(presentationResult) ? presentationResult : undefined
}


function applyTranscriptToolResult(
  baseMessage: ChatMessage,
  historyMessage: HistoryMessage
): ChatMessage {
  const existingBlocks = Array.isArray(baseMessage.blocks) ? [...baseMessage.blocks] : []
  const contentResult = normalizeToolHistoryResultContent(historyMessage.content)
  const incomingResult = resolveToolPresentationResult(historyMessage.message_metadata) ?? contentResult
  const resultCallId =
    typeof historyMessage.tool_call_id === 'string' && historyMessage.tool_call_id.trim()
      ? historyMessage.tool_call_id.trim()
      : undefined

  const matchedIndex = findToolCallMatchIndexForResult(
    existingBlocks,
    resultCallId,
    undefined,
    { incomingResult }
  )
  let lastToolCallIndex = -1
  if (matchedIndex < 0 && !resultCallId) {
    for (let index = existingBlocks.length - 1; index >= 0; index--) {
      if (existingBlocks[index]?.type === 'tool_call') {
        lastToolCallIndex = index
        break
      }
    }
  }
  const fallbackToolCallIndex =
    matchedIndex >= 0 || resultCallId
      ? matchedIndex
      : lastToolCallIndex
  const targetIndex = matchedIndex >= 0 ? matchedIndex : fallbackToolCallIndex

  if (targetIndex >= 0) {
    const targetBlock = existingBlocks[targetIndex] as ToolCallBlock
    const persistedMetadataBlocks = collectHydratableToolBlocks(
      restoreBlocksFromMetadata(historyMessage.message_metadata, historyMessage.content)
    )
    const metadataMatchIndex = findHydrationToolBlockIndex(
      persistedMetadataBlocks,
      targetBlock,
      new Set<number>()
    )
    const hydratedTarget = metadataMatchIndex >= 0
      ? hydrateTranscriptToolBlockFromMetadata(
        targetBlock,
        persistedMetadataBlocks[metadataMatchIndex]
      ) as ToolCallBlock
      : targetBlock
    const existing = hydratedTarget as unknown as Record<string, unknown>
    const toolName =
      typeof existing.toolName === 'string' && existing.toolName.trim()
        ? existing.toolName
        : 'tool'
    const error = inferToolResultError(incomingResult)
    const stillRunning = isBackgroundCommandStillRunning(toolName, incomingResult)
    const interruptedResult = isInterruptedToolResult(incomingResult, existing.status)
    const nextResult = shouldKeepExistingToolResult(existing.result, incomingResult)
      ? existing.result
      : incomingResult

    existingBlocks[targetIndex] = {
      ...existing,
      result: nextResult,
      callId: resultCallId || existing.callId,
      renderSlot: 'tool_output',
      completed: error ? true : interruptedResult ? true : !stillRunning,
      status: error ? 'error' : interruptedResult ? 'interrupted' : stillRunning ? 'running' : 'completed',
      error,
      timestamp: historyMessage.timestamp,
    } as ChatBlock
  }

  const updated = {
    ...baseMessage,
    timestamp: historyMessage.timestamp || baseMessage.timestamp,
    blocks: existingBlocks,
  }
  // The terminal marker can live on the final tool row, not the assistant
  // row. Carry just that marker across the matched turn, never tool metadata.
  const tail = historyMessage.message_metadata
  if (resolveDurableAssistantInterruptionState({ role: 'assistant', metadata: tail }) !== 'interrupted') {
    return updated
  }
  const metadata = { ...updated.metadata, interrupted: true, interrupt_reason: tail?.interrupt_reason }
  if (resolveDurableAssistantInterruptionState({ ...updated, metadata }) !== 'interrupted') return updated
  return applyCurrentTurnProjectionMessagePatch(
    baseMessage as unknown as Record<string, unknown>,
    { ...updated, metadata },
    'history_rebuild',
    { source: 'history_builder', state: 'interrupted' }
  )
}

// A late consumption produces both a durable input and a terminal receipt.
// Only move the badge within this display page; the stored rows stay intact.
function placeDurableSteeringBadges(messages: ChatMessage[]): void {
  if (!messages.some((message) => message.steeringAnnotations?.length)) return
  const inputs = new Map<string, Map<string, ChatMessage>>()
  for (const message of messages) {
    if (message.role !== 'user' || !message.message_id) continue
    const attempt = getSteeringAttemptId(message.metadata)
    const execution = normalizeHistoryTraceValue(message.metadata?.execution_id)
    if (!attempt || !execution) continue
    let attempts = inputs.get(execution)
    if (!attempts) {
      attempts = new Map()
      inputs.set(execution, attempts)
    }
    attempts.set(attempt, message)
  }
  for (const message of messages) {
    if (message.role !== 'assistant' || !message.steeringAnnotations?.length) continue
    const execution = normalizeHistoryTraceValue(message.metadata?.execution_id)
    const attempts = execution && inputs.get(execution)
    if (!attempts) continue
    message.steeringAnnotations = message.steeringAnnotations.filter((receipt) => {
      const input = attempts.get(receipt.input_injection_id)
      if (!input || receipt.state !== 'not_applied_terminal') return true
      input.pendingInputState = 'not_applied'
      return false
    })
  }
}

export function buildChatMessagesFromHistory(history: HistoryMessage[] = []): ChatMessage[] {
  const merged: ChatMessage[] = []
  let activeAssistantIndex: number | null = null
  const persistedToolResultIds = collectPersistedToolResultIds(history)

  history.forEach((msg) => {
    const role = resolveHistoryRole(msg)
    const isAssistant = role === 'assistant'
    const isUser = role === 'user'
    const isToolHistory = isToolHistoryMessage(msg)
    if (isUser) {
      activeAssistantIndex = null
    }

    const candidate = toCandidateMessage(msg, role, persistedToolResultIds)
    const candidateMessage = candidate.message

    // The backend deliberately keeps an otherwise-empty assistant row when its
    // metadata carries durable interruption truth
    // (`_EMPTY_ASSISTANT_METADATA_REASON_KEYS`). Dropping it here deleted the
    // only record that the turn stopped, so reload showed nothing at all.
    const durablyInterruptedAssistant = isAssistant
      && resolveDurableAssistantInterruptionState(candidateMessage) === 'interrupted'

    if (!isToolHistory && isAssistant && !durablyInterruptedAssistant && isEmptyAssistantMessageBubble(candidateMessage)) {
      return
    }

    if (isToolHistory && activeAssistantIndex === null && isEmptyAssistantMessageBubble(candidateMessage)) {
      return
    }

    if (!isUser) {
      if (isToolHistory && activeAssistantIndex !== null) {
        const baseMessage = merged[activeAssistantIndex]
        if (!shouldMergeAssistantTurn(baseMessage, msg)) {
          activeAssistantIndex = null
          if (isEmptyAssistantMessageBubble(candidateMessage)) {
            return
          }
        } else {
          merged[activeAssistantIndex] = applyTranscriptToolResult(baseMessage, msg)
          return
        }
      }

      if (activeAssistantIndex !== null) {
        const baseMessage = merged[activeAssistantIndex]
        const hasHardBoundary = assistantTurnsHaveHardBoundary(baseMessage, msg)
        const shouldMergeTurn =
          !hasHardBoundary &&
          (
            shouldMergeAssistantTurn(baseMessage, msg) ||
            assistantCandidatesShareParallelGroup(baseMessage, candidateMessage)
          )
        if (!shouldMergeTurn) {
          merged.push(candidateMessage)
          activeAssistantIndex = merged.length - 1
          return
        }
        const updatedMessage = mergeAssistantCandidateMessage(
          baseMessage,
          candidateMessage,
          msg,
          {
            replaceBlocks:
              candidate.transcriptAuthority &&
              hasCanonicalAssistantTranscript(msg) &&
              shouldReplaceAssistantBlocksWithIncoming(baseMessage.blocks, candidateMessage.blocks),
          }
        )
        merged[activeAssistantIndex] = updatedMessage
        return
      }
    }

    merged.push(candidateMessage)
    if (isAssistant) {
      activeAssistantIndex = merged.length - 1
    } else if (!isUser) {
      activeAssistantIndex = merged.length - 1
    }
  })

  placeDurableSteeringBadges(merged)
  return merged
}

export function createDraftSessionKey(): string {
  return `draft-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`
}
