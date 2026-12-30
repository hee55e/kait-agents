import type { ChatMessage } from '../types'
import { stableComparablePayloadSignature } from '../../../../utils/chatComparablePayload'
import { canonicalizeAssetPath } from '../../../../utils/mediaUrl'

type MessageLike = Partial<Pick<ChatMessage, 'content' | 'metadata'>>

type ComparableAccumulator = {
  textFragments: string[]
  assetRefs: Set<string>
}

const ABSOLUTE_SCHEME_PATTERN = /^[a-z][a-z0-9+.-]*:/i
const SIMPLE_MARKDOWN_URL_PATTERN = /!?\[[^\]]*\]\(((?:[^()]+|\([^()]*\))*)\)/g
const EMBEDDED_ASSET_URL_PATTERN = /(?:https?:\/\/[^\s)"']+|\/(?:files|api)\/[^\s)"']+)/gi

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function normalizeComparableText(value: string): string {
  return value.replace(/\s+/g, ' ').trim()
}

function stripComparableAssetDecorations(value: string): string {
  const trimmed = value.trim()
  if (!trimmed) return ''
  if (trimmed.startsWith('<') && trimmed.endsWith('>')) {
    return trimmed.slice(1, -1).trim()
  }
  return trimmed
}

export function normalizeComparableAssetReference(value: string): string {
  const stripped = stripComparableAssetDecorations(String(value || ''))
  if (!stripped) return ''

  if (/^data:/i.test(stripped)) {
    return `data:${stripped.slice(0, 48)}:len:${stripped.length}`
  }

  if (/^blob:/i.test(stripped)) {
    return stripped
  }

  let normalized = canonicalizeAssetPath(stripped)
  if (!normalized) return ''

  if (ABSOLUTE_SCHEME_PATTERN.test(normalized)) {
    try {
      const parsed = new URL(normalized)
      normalized = `${parsed.origin}${parsed.pathname}`
    } catch {
      // Keep the canonicalized absolute URL when parsing fails.
    }
  }

  normalized = normalized.split('#')[0]?.split('?')[0] || normalized
  return normalized.replace(/\/_preupload(?=\/)/ig, '')
}

function buildComparableFilenameSignature(filename: unknown, mime: unknown): string {
  const normalizedFilename = typeof filename === 'string' ? filename.trim().toLowerCase() : ''
  const normalizedMime = typeof mime === 'string' ? mime.trim().toLowerCase() : ''
  if (!normalizedFilename && !normalizedMime) return ''

  return stableComparablePayloadSignature({
    kind: 'file_ref',
    filename: normalizedFilename,
    mime: normalizedMime,
  })
}

function buildComparableInlineDataSignature(
  record: Record<string, unknown>,
  filename: unknown,
  mime: unknown,
): string {
  const rawData =
    (typeof record.content_base64 === 'string' && record.content_base64) ||
    (typeof record.base64 === 'string' && record.base64) ||
    (typeof record.data === 'string' && record.data) ||
    ''
  if (!rawData) return ''

  return stableComparablePayloadSignature({
    kind: 'inline_data',
    filename: typeof filename === 'string' ? filename.trim().toLowerCase() : '',
    mime: typeof mime === 'string' ? mime.trim().toLowerCase() : '',
    dataPrefix: rawData.slice(0, 96),
    dataLength: rawData.length,
  })
}

function pushComparableText(target: ComparableAccumulator, value: string): void {
  const normalized = normalizeComparableText(value)
  if (!normalized) return
  target.textFragments.push(normalized)
}

function pushComparableAssetRef(target: ComparableAccumulator, value: unknown): void {
  if (typeof value !== 'string' || !value.trim()) return
  const normalized = normalizeComparableAssetReference(value)
  if (!normalized) return
  target.assetRefs.add(normalized)
}

function collectComparableFromString(value: string, target: ComparableAccumulator): void {
  if (!value) return

  let remaining = value
  remaining = remaining.replace(SIMPLE_MARKDOWN_URL_PATTERN, (_full, rawUrl: string) => {
    pushComparableAssetRef(target, rawUrl)
    return ' '
  })

  remaining = remaining.replace(EMBEDDED_ASSET_URL_PATTERN, (rawUrl) => {
    const normalized = normalizeComparableAssetReference(rawUrl)
    if (!normalized) return rawUrl
    target.assetRefs.add(normalized)
    return ' '
  })

  pushComparableText(target, remaining)
}

function collectComparableFromValue(
  value: unknown,
  target: ComparableAccumulator,
  depth: number = 0,
): void {
  if (depth > 8 || value === null || value === undefined) return

  if (typeof value === 'string') {
    collectComparableFromString(value, target)
    return
  }

  if (typeof value === 'number' || typeof value === 'boolean') {
    pushComparableText(target, String(value))
    return
  }

  if (Array.isArray(value)) {
    value.forEach((item) => collectComparableFromValue(item, target, depth + 1))
    return
  }

  if (!isRecord(value)) {
    pushComparableText(target, String(value))
    return
  }

  const type = typeof value.type === 'string' ? value.type.trim().toLowerCase() : ''
  const filename =
    typeof value.filename === 'string'
      ? value.filename
      : typeof value.file_name === 'string'
        ? value.file_name
        : undefined
  const mime =
    typeof value.mime_type === 'string'
      ? value.mime_type
      : typeof value.mime === 'string'
        ? value.mime
        : undefined

  if (type === 'inline_data') {
    const inlineSignature = buildComparableInlineDataSignature(value, filename, mime)
    if (inlineSignature) {
      target.assetRefs.add(inlineSignature)
    }
  }

  const imageUrl = isRecord(value.image_url) ? value.image_url.url : undefined
  const imageValue = isRecord(value.image) ? value.image.url : undefined
  const assetCandidates: unknown[] = [
    imageUrl,
    imageValue,
    value.audio_url,
    value.video_url,
    value.file_url,
    value.reference,
    type !== 'text' ? value.url : undefined,
  ]
  assetCandidates.forEach((candidate) => pushComparableAssetRef(target, candidate))

  if (
    target.assetRefs.size === 0 &&
    (type === 'image' ||
      type === 'image_url' ||
      type === 'audio' ||
      type === 'video' ||
      type === 'file')
  ) {
    const filenameSignature = buildComparableFilenameSignature(filename, mime)
    if (filenameSignature) {
      target.assetRefs.add(filenameSignature)
    }
  }

  if (typeof value.text === 'string') {
    collectComparableFromString(value.text, target)
  }

  if (value.content !== undefined && value.content !== value) {
    collectComparableFromValue(value.content, target, depth + 1)
  }
}

function collectComparableUserRecoveryParts(
  message: MessageLike | null | undefined,
): ComparableAccumulator {
  const comparable: ComparableAccumulator = {
    textFragments: [],
    assetRefs: new Set<string>(),
  }
  if (!message) return comparable

  const metadata = isRecord(message.metadata) ? message.metadata : null
  const primarySource = Array.isArray(metadata?.user_input_segments)
    ? metadata.user_input_segments
    : message.content
  const fallbackAttachments = Array.isArray(metadata?.attachments)
    ? metadata.attachments
    : undefined

  collectComparableFromValue(primarySource, comparable)
  if (comparable.assetRefs.size === 0 && fallbackAttachments) {
    collectComparableFromValue(fallbackAttachments, comparable)
  }
  return comparable
}

export function buildComparableUserRecoveryTextSignature(
  message: MessageLike | null | undefined,
): string {
  const comparable = collectComparableUserRecoveryParts(message)
  const normalizedText = normalizeComparableText(comparable.textFragments.join(' '))
  return normalizedText ? stableComparablePayloadSignature({ text: normalizedText }) : ''
}

export function hasComparableUserRecoveryAssetSignal(
  message: MessageLike | null | undefined,
): boolean {
  return collectComparableUserRecoveryParts(message).assetRefs.size > 0
}

export function buildComparableUserRecoverySignature(
  message: MessageLike | null | undefined,
): string {
  if (!message) return ''

  const metadata = isRecord(message.metadata) ? message.metadata : null
  const fallbackAttachments = Array.isArray(metadata?.attachments)
    ? metadata.attachments
    : undefined
  const comparable = collectComparableUserRecoveryParts(message)

  const normalizedText = normalizeComparableText(comparable.textFragments.join(' '))
  const normalizedAssets = Array.from(comparable.assetRefs).sort()
  if (!normalizedText && normalizedAssets.length === 0) {
    return stableComparablePayloadSignature({
      content: message.content,
      user_input_segments: metadata?.user_input_segments,
      attachments: fallbackAttachments,
    })
  }

  return stableComparablePayloadSignature({
    text: normalizedText,
    assets: normalizedAssets,
  })
}

export function areComparableUserRecoveryMessagesSameTurn(
  left: MessageLike | null | undefined,
  right: MessageLike | null | undefined,
): boolean {
  const leftSignature = buildComparableUserRecoverySignature(left)
  const rightSignature = buildComparableUserRecoverySignature(right)
  if (leftSignature && rightSignature && leftSignature === rightSignature) return true

  const leftTextSignature = buildComparableUserRecoveryTextSignature(left)
  const rightTextSignature = buildComparableUserRecoveryTextSignature(right)
  if (!leftTextSignature || !rightTextSignature || leftTextSignature !== rightTextSignature) {
    return false
  }

  return hasComparableUserRecoveryAssetSignal(left) || hasComparableUserRecoveryAssetSignal(right)
}
