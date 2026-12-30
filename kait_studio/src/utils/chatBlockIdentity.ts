import { areChatPayloadsEqual, stableComparablePayloadSignature } from './chatComparablePayload'
import { findCanonicalFileDiff } from './diff/canonicalFileDiff'

export interface ChatBlockLike {
  type?: unknown
  [key: string]: unknown
}

const blockSignatureCache = new WeakMap<object, string>()

function asNonEmptyString(value: unknown): string | null {
  if (typeof value !== 'string') return null
  const trimmed = value.trim()
  return trimmed.length > 0 ? trimmed : null
}

function pickBlockKeyPart(block: ChatBlockLike, keys: string[]): string | null {
  for (const key of keys) {
    const value = asNonEmptyString(block[key])
    if (value) return value
  }
  return null
}

function normalizeBlockType(block: ChatBlockLike): string {
  return asNonEmptyString(block.type)?.toLowerCase() || 'block'
}

function getStableBlockIdentity(block: ChatBlockLike): string | null {
  const type = normalizeBlockType(block)
  const stableParts = [
    pickBlockKeyPart(block, ['block_id', 'blockId', 'segment_id', 'segmentId']),
    pickBlockKeyPart(block, ['tool_call_id', 'call_id', 'callId']),
    pickBlockKeyPart(block, ['checkpoint_id', 'execution_id']),
    pickBlockKeyPart(block, ['node_id', 'nodeId']),
    pickBlockKeyPart(block, ['viewport_id', 'app_id', 'processor_id', 'processorId']),
  ].filter((part): part is string => Boolean(part))

  if (stableParts.length > 0) {
    return [type, ...stableParts].join(':')
  }

  const toolName = pickBlockKeyPart(block, ['toolName', 'tool_name'])
  const timestamp = pickBlockKeyPart(block, ['timestamp', 'created_at'])
  if (toolName && timestamp) {
    return `${type}:${toolName}:${timestamp}`
  }

  return null
}

export function getChatBlockRenderKey(block: ChatBlockLike, index: number): string {
  return getStableBlockIdentity(block) || `${normalizeBlockType(block)}:idx:${index}`
}

function getDuplicateChatBlockRenderKey(baseKey: string, block: ChatBlockLike, occurrence: number): string {
  const renderSlot = pickBlockKeyPart(block, ['renderSlot', 'render_slot'])
  const status = pickBlockKeyPart(block, ['status'])
  const suffix = renderSlot || status || 'dup'
  return `${baseKey}:${suffix}:${occurrence}`
}

export function buildChatBlockRenderKeys(blocks: ChatBlockLike[]): string[] {
  const occurrenceByBaseKey = new Map<string, number>()
  return blocks.map((block, index) => {
    const baseKey = getChatBlockRenderKey(block, index)
    const occurrence = occurrenceByBaseKey.get(baseKey) || 0
    occurrenceByBaseKey.set(baseKey, occurrence + 1)
    if (occurrence === 0) {
      return baseKey
    }
    return getDuplicateChatBlockRenderKey(baseKey, block, occurrence)
  })
}

export function getChatBlockRenderSignature(block: ChatBlockLike): string {
  if (!block || typeof block !== 'object') return ''
  const cached = blockSignatureCache.get(block)
  if (cached !== undefined) return cached

  const baseSignature = stableComparablePayloadSignature(block)
  const blockType = normalizeBlockType(block)
  const canonicalFileDiff = blockType === 'tool_call' || blockType === 'parallel_container'
    ? findCanonicalFileDiff(block)
    : null
  const signature = canonicalFileDiff
    ? `${baseSignature}|file_diff:${stableComparablePayloadSignature(canonicalFileDiff)}`
    : baseSignature

  blockSignatureCache.set(block, signature)
  return signature
}

function chatBlockContentText(block: ChatBlockLike): string | null {
  const content = (block as { content?: unknown }).content
  return typeof content === 'string' ? content : null
}

export function areChatBlocksRenderEquivalent(
  left: ChatBlockLike | null | undefined,
  right: ChatBlockLike | null | undefined
): boolean {
  if (!left || !right) return false
  if (left === right) return true
  if (normalizeBlockType(left) !== normalizeBlockType(right)) return false

  const leftIdentity = getStableBlockIdentity(left)
  const rightIdentity = getStableBlockIdentity(right)
  if (leftIdentity && rightIdentity && leftIdentity !== rightIdentity) return false

  // The comparable-payload signature trims/collapses whitespace, but block text
  // is markdown where whitespace IS structure ("\n\n" before "## heading",
  // the space in "# title"). A streaming append of a whitespace-only token must
  // not be judged render-equivalent, or the store write guard swallows it and
  // every later token stacks onto the stale text (live markdown collapse).
  if (chatBlockContentText(left) !== chatBlockContentText(right)) return false

  return areChatPayloadsEqual(left, right)
}

export function reconcileChatBlockReferences<TBlock extends ChatBlockLike>(
  existing: readonly TBlock[] | null | undefined,
  incoming: readonly TBlock[] | null | undefined
): TBlock[] {
  if (existing === incoming) return (existing || []) as TBlock[]
  const existingBlocks = (Array.isArray(existing) ? existing : []) as TBlock[]
  const incomingBlocks = (Array.isArray(incoming) ? incoming : []) as TBlock[]

  if (incomingBlocks.length === 0) {
    return existingBlocks.length === 0 ? existingBlocks : []
  }
  if (existingBlocks.length === 0) return incomingBlocks

  const existingByIdentity = new Map<string, TBlock>()
  existingBlocks.forEach((block) => {
    const identity = getStableBlockIdentity(block)
    if (identity && !existingByIdentity.has(identity)) {
      existingByIdentity.set(identity, block)
    }
  })

  let changed = incomingBlocks.length !== existingBlocks.length
  const usedExisting = new Set<TBlock>()
  const nextBlocks = incomingBlocks.map((block, index) => {
    const sameIndexBlock = existingBlocks[index]
    if (sameIndexBlock && areChatBlocksRenderEquivalent(sameIndexBlock, block)) {
      usedExisting.add(sameIndexBlock)
      return sameIndexBlock
    }

    const identity = getStableBlockIdentity(block)
    const keyedBlock = identity ? existingByIdentity.get(identity) : null
    if (
      keyedBlock &&
      !usedExisting.has(keyedBlock) &&
      areChatBlocksRenderEquivalent(keyedBlock, block)
    ) {
      usedExisting.add(keyedBlock)
      changed = true
      return keyedBlock
    }

    if (sameIndexBlock !== block) {
      changed = true
    }
    return block
  })

  return changed ? nextBlocks : existingBlocks
}
