import type { Attachment } from '../core/types'
import { isAttachmentEnabled, isViewportContextAttachment } from '../ViewportAttachmentChip'
import type { TokenGridState } from './tokenGrid'

export interface ComposerTokenPreview {
  baseTokens: number
  draftTokens: number
  usedTokens: number
  capacityTokens: number | null
  remainingTokens: number | null
  usagePercent: number | null
  hasDraft: boolean
  source: 'runtime' | 'draft'
  exactness: 'provider_measured' | 'runtime_estimated' | 'runtime_unknown' | 'draft_estimated'
}

const MESSAGE_OVERHEAD_TOKENS = 4
const IMAGE_TOKEN_COST = 512
const VIDEO_TOKEN_COST = 768
const AUDIO_TOKEN_COST = 512
const PDF_PAGE_TOKEN_COST = 258

const normalizeText = (value: unknown): string => (typeof value === 'string' ? value.trim() : '')

function estimateTextTokens(value: string): number {
  if (!value) return 0

  const encodedBytes = typeof TextEncoder !== 'undefined'
    ? new TextEncoder().encode(value).length
    : value.length
  const cjkCharacters = (value.match(/[\u1100-\u11ff\u2e80-\u9fff\uac00-\ud7af]/g) || []).length
  const whitespaceGroups = (value.match(/\s+/g) || []).length
  const punctuation = (value.match(/[.,!?;:()[\]{}<>/\\'"`~@#$%^&*+=|_-]/g) || []).length

  const byteEstimate = Math.ceil(encodedBytes / 4)
  const scriptAdjustedEstimate = Math.ceil(
    ((encodedBytes - (cjkCharacters * 3)) / 4)
      + cjkCharacters
      + (whitespaceGroups * 0.2)
      + (punctuation * 0.15)
  )

  return Math.max(1, byteEstimate, scriptAdjustedEstimate)
}

function resolveAttachmentMime(attachment: Attachment): string {
  const declaredMime = normalizeText(attachment.mime).toLowerCase()
  if (declaredMime) return declaredMime

  const filename = normalizeText(attachment.filename).toLowerCase()
  if (/\.(png|jpe?g|gif|webp|bmp|svg|ico|heic|heif)$/.test(filename)) return 'image/*'
  if (/\.(mp4|mov|avi|mkv|webm|m4v)$/.test(filename)) return 'video/*'
  if (/\.(mp3|wav|m4a|aac|ogg|flac|weba)$/.test(filename)) return 'audio/*'
  if (/\.pdf$/.test(filename)) return 'application/pdf'
  return ''
}

function readPositiveNumber(value: unknown): number | null {
  if (typeof value === 'number' && Number.isFinite(value) && value > 0) return value
  if (typeof value === 'string') {
    const parsed = Number(value)
    if (Number.isFinite(parsed) && parsed > 0) return parsed
  }
  return null
}

function estimateAttachmentTokens(attachment: Attachment): number {
  if (!isAttachmentEnabled(attachment)) return 0

  if (isViewportContextAttachment(attachment)) {
    const label = normalizeText(attachment.label) || normalizeText(attachment.filename) || 'viewport context'
    const viewportType = normalizeText(attachment.viewport_type) || 'viewport'
    return MESSAGE_OVERHEAD_TOKENS + estimateTextTokens(`Viewport context (${viewportType}): ${label}`)
  }

  const mime = resolveAttachmentMime(attachment)
  if (mime.startsWith('image/')) return IMAGE_TOKEN_COST
  if (mime.startsWith('video/')) {
    const duration = readPositiveNumber(attachment.duration_seconds)
      ?? (readPositiveNumber(attachment.duration_ms) !== null
        ? (readPositiveNumber(attachment.duration_ms) as number) / 1000
        : null)
    return duration ? Math.max(1, Math.round(duration * 263)) : VIDEO_TOKEN_COST
  }
  if (mime.startsWith('audio/')) {
    const duration = readPositiveNumber(attachment.duration_seconds)
      ?? (readPositiveNumber(attachment.duration_ms) !== null
        ? (readPositiveNumber(attachment.duration_ms) as number) / 1000
        : null)
    return duration ? Math.max(1, Math.round(duration * 32)) : AUDIO_TOKEN_COST
  }
  if (mime === 'application/pdf') {
    const pageCount = readPositiveNumber(attachment.page_count)
    return Math.max(1, Math.round(pageCount ?? 1)) * PDF_PAGE_TOKEN_COST
  }

  const extractedText = normalizeText(attachment.text)
    || normalizeText(attachment.extracted_text)
    || normalizeText(attachment.content)
  if (extractedText) return estimateTextTokens(extractedText)

  return 0
}

export function estimateComposerDraftTokens(
  input: string,
  attachments: Attachment[],
  liveViewportAttachment?: Attachment | null
): number {
  const textTokens = input.trim().length > 0
    ? MESSAGE_OVERHEAD_TOKENS + estimateTextTokens(input)
    : 0
  const attachmentTokens = attachments.reduce(
    (sum, attachment) => sum + estimateAttachmentTokens(attachment),
    0
  )
  const liveViewportTokens = liveViewportAttachment
    ? estimateAttachmentTokens(liveViewportAttachment)
    : 0

  return textTokens + attachmentTokens + liveViewportTokens
}

function resolveOccupancyGrid(tokenGrid: TokenGridState | null | undefined) {
  if (!tokenGrid || tokenGrid.metric !== 'prompt_occupancy') return null
  return tokenGrid.iteration_grid || tokenGrid.turn_grid || tokenGrid.grid || null
}

function resolveRuntimeBaseTokens(tokenGrid: TokenGridState | null | undefined): number {
  const activeGrid = resolveOccupancyGrid(tokenGrid)
  return Math.max(0, activeGrid?.used_tokens ?? 0)
}

function resolveRuntimeCapacity(tokenGrid: TokenGridState | null | undefined): number | null {
  const activeGrid = resolveOccupancyGrid(tokenGrid)
  return typeof activeGrid?.capacity_tokens === 'number' && activeGrid.capacity_tokens > 0
    ? activeGrid.capacity_tokens
    : null
}

export function buildComposerTokenPreview(args: {
  input: string
  attachments: Attachment[]
  liveViewportAttachment?: Attachment | null
  tokenGrid?: TokenGridState | null
  synchronizedDraftTokens?: number | null
  synchronizedExactness?: 'tokenizer' | 'heuristic' | null
}): ComposerTokenPreview {
  const localDraftTokens = estimateComposerDraftTokens(
    args.input,
    args.attachments,
    args.liveViewportAttachment
  )
  const draftTokens = typeof args.synchronizedDraftTokens === 'number' && args.synchronizedDraftTokens >= 0
    ? Math.floor(args.synchronizedDraftTokens)
    : localDraftTokens
  const baseTokens = resolveRuntimeBaseTokens(args.tokenGrid)
  const capacityTokens = resolveRuntimeCapacity(args.tokenGrid)
  const usedTokens = baseTokens + draftTokens
  const remainingTokens = capacityTokens !== null
    ? Math.max(capacityTokens - usedTokens, 0)
    : null
  const usagePercent = capacityTokens !== null
    ? Math.max(0, (usedTokens / capacityTokens) * 100)
    : null
  const hasDraft = draftTokens > 0

  const runtimeGrid = resolveOccupancyGrid(args.tokenGrid)
  const runtimeExactness = args.tokenGrid?.prompt_accounting?.provider_measured === true
    ? 'provider_measured'
    : (args.tokenGrid?.prompt_accounting ? 'runtime_estimated' : 'runtime_unknown')

  return {
    baseTokens,
    draftTokens,
    usedTokens,
    capacityTokens,
    remainingTokens,
    usagePercent,
    hasDraft,
    source: runtimeGrid ? 'runtime' : 'draft',
    // A measured base does not make the unsent draft-inclusive total measured.
    exactness: runtimeGrid
      ? (hasDraft && runtimeExactness === 'provider_measured' ? 'runtime_estimated' : runtimeExactness)
      : 'draft_estimated',
  }
}
