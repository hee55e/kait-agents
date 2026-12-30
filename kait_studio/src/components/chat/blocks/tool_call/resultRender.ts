import { resolveMediaUrlForRender } from '../../../../utils/mediaUrl'
import { buildImageMarkdown } from '../../utils/imageMarkdown'

type MediaKind = 'image' | 'video' | 'audio'
type PreviewKind = MediaKind | 'document'

export interface VideoWindowSelection {
  modalities: string[]
  startSeconds: number | null
  endSeconds: number | null
}

export interface ToolResultMediaPreview {
  kind: PreviewKind
  url: string
  sourceText: string | null
  fileName: string | null
  mimeType: string | null
  label: string | null
  videoWindow?: VideoWindowSelection | null
}

const MAX_DEPTH = 6
const JSON_CANDIDATE_PREFIX = /^(?:\[|{)/
const DATA_URL_BASE64_PATTERN = /^data:([a-z]+\/[a-z0-9.+-]+);base64,([a-z0-9+/=\s]+)$/i
const BASE64_PAYLOAD_PATTERN = /^[A-Za-z0-9+/=\s]+$/
const HEAD_ONLY_TRUNCATED_PROJECTION_PATTERN = /(?:^|\n)\s*\.\.\.\s+\d+\s+chars omitted\s+\.\.\.\s*$/i
const MARKDOWN_KEYS = [
  'details_markdown',
  'output_markdown',
  'content_markdown',
  'markdown',
  'final_response',
  'result_text',
  'output_text',
  'text',
  'summary',
  'message',
  'answer',
]
const NESTED_KEYS = [
  'content',
  'result',
  'output',
  'final_response',
  'data',
  'payload',
  'response',
  'value',
  'items',
  'attachments',
  'generated_assets',
  'visual_artifacts',
  'assets',
  'task',
  'tasks',
  'result_payload',
  'primary_output',
  'saved_images',
  'saved_videos',
  'saved_audios',
  'source',
  'inline_data',
  'inlineData',
  'output_segments',
  'segments',
]
const PRIORITY_MEDIA_CONTAINER_KEYS = [
  'content',
  'output_segments',
  'segments',
  'attachments',
  'results',
  'asset',
  'assets',
  'provision',
] as const
const DIRECT_MEDIA_KEYS = ['image_url', 'image', 'video_url', 'video', 'audio_url', 'audio'] as const
const FALLBACK_MEDIA_KEYS = [
  'canonical_url',
  'asset_url',
  'file_url',
  'original_url',
  'reference',
  'src',
  'url',
  'file_uri',
  'uri',
  'href',
  'path',
  'local_path',
  'saved',
] as const
const RESULT_LIST_KEYS = ['results', 'matches', 'items', 'hits', 'images', 'images_results', 'organic_results', 'news_results']
const SAVED_MEDIA_COLLECTIONS = [
  { key: 'saved_images', idKey: 'image_id', prefix: '/api/v1/image-search/assets/', kind: 'image', mimeType: 'image/png' },
  { key: 'saved_videos', idKey: 'video_id', prefix: '/api/v1/video-search/assets/', kind: 'video', mimeType: 'video/mp4' },
  { key: 'saved_audios', idKey: 'audio_id', prefix: '/api/v1/audio-search/assets/', kind: 'audio', mimeType: 'audio/mpeg' },
] as const satisfies ReadonlyArray<{
  key: string
  idKey: string
  prefix: string
  kind: MediaKind
  mimeType: string
}>
const DOCUMENT_EXTENSION_PATTERN = /\.(pdf|doc|docx|xls|xlsx|ppt|pptx|rtf)(?:[?#].*)?$/i
const DOCUMENT_MIME_PATTERN = /^(application\/pdf|application\/msword|application\/vnd\.)/i
const WORLD_IMAGE_SEARCH_PROJECTION_PREFIX = /^OK\s+world\.image_search\b/i
const WORLD_IMAGE_SEARCH_ROW_PATTERN = /^\s*\d+\.\s+(.+)$/
export interface ToolResultJsonDisplay {
  label: 'Result JSON'
  text: string
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function pickString(value: unknown): string | null {
  if (typeof value !== 'string') return null
  const trimmed = value.trim()
  return trimmed || null
}

export function isHeadOnlyTruncatedProjectionText(value: unknown): value is string {
  if (typeof value !== 'string') return false
  return HEAD_ONLY_TRUNCATED_PROJECTION_PATTERN.test(value.trim())
}

function parseJsonCandidate(raw: string): unknown | null {
  const trimmed = raw.trim()
  if (!trimmed || !JSON_CANDIDATE_PREFIX.test(trimmed)) return null
  try {
    return JSON.parse(trimmed) as unknown
  } catch {
    return null
  }
}

function normalizeBase64(payload: string): string {
  return payload.replace(/\s+/g, '')
}

function isLikelyBase64(payload: string): boolean {
  const normalized = normalizeBase64(payload)
  if (normalized.length < 96) return false
  if (normalized.length % 4 !== 0) return false
  return BASE64_PAYLOAD_PATTERN.test(normalized)
}

function getFileNameFromPathLike(pathOrUrl: string | null | undefined): string | null {
  if (!pathOrUrl) return null
  const source = String(pathOrUrl).split('?')[0].split('#')[0]
  const fileName = source.split(/[\\/]/).pop()?.trim() || ''
  return fileName || null
}

function mediaKindFromUrl(url: string): MediaKind | null {
  const normalized = url.toLowerCase()
  if (normalized.startsWith('data:image/')) return 'image'
  if (normalized.startsWith('data:video/')) return 'video'
  if (normalized.startsWith('data:audio/')) return 'audio'
  if (/\.(png|jpe?g|gif|webp|svg|bmp|ico)(?:[?#].*)?$/i.test(normalized)) return 'image'
  if (/\.(mp4|mov|webm|m4v|ogv|ogg)(?:[?#].*)?$/i.test(normalized)) return 'video'
  if (/\.(mp3|wav|m4a|aac|flac|oga|opus|weba)(?:[?#].*)?$/i.test(normalized)) return 'audio'
  if (normalized.includes('/image-search/assets/')) return 'image'
  if (normalized.includes('/video-search/assets/')) return 'video'
  if (normalized.includes('/audio-search/assets/')) return 'audio'
  return null
}

function previewKindFromMimeOrUrl(url: string, mimeHint: string | null): PreviewKind | null {
  const normalizedMime = String(mimeHint || '').trim().toLowerCase()
  if (normalizedMime.startsWith('image/')) return 'image'
  if (normalizedMime.startsWith('video/')) return 'video'
  if (normalizedMime.startsWith('audio/')) return 'audio'
  if (DOCUMENT_MIME_PATTERN.test(normalizedMime)) return 'document'

  const mediaKind = mediaKindFromUrl(url)
  if (mediaKind) return mediaKind
  if (DOCUMENT_EXTENSION_PATTERN.test(url.toLowerCase())) return 'document'
  return null
}

function toMediaMarkdown(kind: MediaKind, url: string): string {
  if (kind === 'image') return buildImageMarkdown(url)
  if (kind === 'video') return `[Video Source](${url})`
  return `[Audio Source](${url})`
}

function resolveUrl(value: unknown): string | null {
  if (typeof value === 'string') {
    const trimmed = value.trim()
    return trimmed || null
  }
  if (!isRecord(value)) return null
  return pickString(value.url) || pickString(value.uri) || pickString(value.href)
}

function resolveMimeType(value: unknown): string | null {
  if (!isRecord(value)) return null
  return (
    pickString(value.media_type)
    || pickString(value.mime_type)
    || pickString(value.mimeType)
    || pickString(value.content_type)
    || pickString(value.contentType)
  )
}

const VIDEO_WINDOW_MODALITIES = new Set(['audio', 'frames'])
const VIDEO_WINDOW_MODE_MODALITIES: Record<string, string[]> = {
  audio: ['audio'],
  frames: ['frames'],
  both: ['frames', 'audio'],
}

function pickFiniteNumber(value: unknown): number | null {
  if (typeof value === 'number' && Number.isFinite(value)) return value
  if (typeof value === 'string' && value.trim()) {
    const parsed = Number(value)
    if (Number.isFinite(parsed)) return parsed
  }
  return null
}

/**
 * Normalize the durable perceive video selection.
 *
 * A result segment carries `video_window: { request: { modalities, start_seconds, end_seconds }, ... }`
 * while an assets entry carries the request itself as `video_window`. Both shapes describe the same
 * selection, and `mode` is input-only (the stored request lists `modalities`).
 */
export function resolveVideoWindowSelection(record: unknown): VideoWindowSelection | null {
  if (!isRecord(record)) return null
  const rawWindow = record.video_window
  if (!isRecord(rawWindow)) return null
  const request = isRecord(rawWindow.request) ? rawWindow.request : rawWindow
  const rawModalities = Array.isArray(request.modalities) ? request.modalities : []
  const modalities: string[] = []
  rawModalities.forEach((entry) => {
    const token = pickString(entry)?.toLowerCase()
    if (!token || !VIDEO_WINDOW_MODALITIES.has(token) || modalities.includes(token)) return
    modalities.push(token)
  })
  // `mode` is the input spelling (perceive validates mode, then stores modalities).
  // A user-input segment can still carry the input shape, so read it only when the
  // stored `modalities` array is absent.
  if (!Array.isArray(request.modalities)) {
    const mode = pickString(request.mode)?.toLowerCase()
    const mapped = mode && Object.hasOwn(VIDEO_WINDOW_MODE_MODALITIES, mode) ? VIDEO_WINDOW_MODE_MODALITIES[mode] : undefined
    if (mapped) modalities.push(...mapped)
  }
  const startSeconds = pickFiniteNumber(request.start_seconds)
  const endSeconds = pickFiniteNumber(request.end_seconds)
  if (modalities.length === 0 && (startSeconds === null || endSeconds === null)) return null
  return { modalities, startSeconds, endSeconds }
}

function videoWindowSignature(window: VideoWindowSelection | null | undefined): string {
  if (!window) return ''
  const modalities = [...window.modalities].sort().join('+')
  return `${modalities}|${window.startSeconds ?? ''}|${window.endSeconds ?? ''}`
}

function mediaPreviewIdentityKey(preview: ToolResultMediaPreview): string {
  return `${preview.url}|${videoWindowSignature(preview.videoWindow)}`
}

// Public projection prunes the empty video_window of a metadata-only request.
// Match the whole single-source envelope, never a filename, prose, or an
// ordinary video attachment that also happens to have dimensions.
function isMetadataOnlyPerceiveResult(record: Record<string, unknown>): boolean {
  if (record.action !== 'perceive' || !Array.isArray(record.assets) || record.assets.length !== 1) return false
  const asset = record.assets[0]
  return isRecord(asset) && asset.asset_kind === 'video' && isRecord(asset.video_metadata)
    && !resolveVideoWindowSelection(asset) && Array.isArray(record.segments) && record.segments.length > 0
    && record.segments.every((part) => isRecord(part) && part.type === 'text')
}

export function isMetadataOnlyVideoWindowRecord(record: unknown): boolean {
  if (!isRecord(record)) return false
  if (!('video_window' in record)) return isMetadataOnlyPerceiveResult(record)
  const rawWindow = record.video_window
  if (!isRecord(rawWindow)) return false
  return resolveVideoWindowSelection(record) === null
}

function isWindowedVideoRecord(record: Record<string, unknown>): boolean {
  if (isMetadataOnlyVideoWindowRecord(record)) return true
  if (!resolveVideoWindowSelection(record)) return false
  const mime = resolveMimeType(record)
  if (mime && previewKindFromMimeOrUrl('', mime) === 'video') return true
  for (const key of [...DIRECT_MEDIA_KEYS, ...FALLBACK_MEDIA_KEYS]) {
    const url = resolveUrl(record[key])
    if (url && previewKindFromMimeOrUrl(url, mime) === 'video') return true
  }
  return false
}

function normalizeDataUrl(raw: string, mime: string | null): string | null {
  const dataUrlMatch = raw.match(DATA_URL_BASE64_PATTERN)
  if (dataUrlMatch) {
    return `data:${dataUrlMatch[1].toLowerCase()};base64,${normalizeBase64(dataUrlMatch[2])}`
  }
  if (!isLikelyBase64(raw)) return null
  const normalizedPayload = normalizeBase64(raw)
  const normalizedMime = (mime || 'application/octet-stream').toLowerCase()
  return `data:${normalizedMime};base64,${normalizedPayload}`
}

function normalizePreviewSourceText(value: string | null): string | null {
  const trimmed = String(value || '').trim()
  if (!trimmed || trimmed.startsWith('data:')) return null
  return trimmed
}

function enrichPreview(preview: ToolResultMediaPreview, record: Record<string, unknown>): ToolResultMediaPreview {
  const recordMime = resolveMimeType(record)
  const recordSource = normalizePreviewSourceText(
    pickString(record.canonical_url)
    || pickString(record.file_uri)
    || pickString(record.url)
    || pickString(record.path)
    || pickString(record.local_path)
    || pickString(record.saved)
    || null
  )
  const fileName = preview.fileName
    || pickString(record.filename)
    || pickString(record.file_name)
    || pickString(record.name)
    || pickString(record.title)
    || getFileNameFromPathLike(preview.sourceText)
    || getFileNameFromPathLike(preview.url)
    || null
  const label = preview.label
    || pickString(record.title)
    || pickString(record.label)
    || pickString(record.caption)
    || pickString(record.prompt)
    || fileName
    || null

  return {
    ...preview,
    mimeType: preview.mimeType || recordMime || null,
    sourceText: preview.sourceText || recordSource,
    fileName,
    label,
    videoWindow: preview.videoWindow || resolveVideoWindowSelection(record),
  }
}

function mediaMarkdownFromRawUrl(rawUrl: string | null): string | null {
  if (!rawUrl) return null
  const resolvedUrl = resolveMediaUrlForRender(rawUrl) || rawUrl
  const kind = mediaKindFromUrl(resolvedUrl)
  if (!kind) return null
  return toMediaMarkdown(kind, resolvedUrl)
}

function previewFromRawUrl(
  rawUrl: string | null,
  mimeHint: string | null,
  record?: Record<string, unknown>
): ToolResultMediaPreview | null {
  if (!rawUrl) return null
  const resolvedUrl = resolveMediaUrlForRender(rawUrl) || rawUrl
  const kind = previewKindFromMimeOrUrl(resolvedUrl, mimeHint)
  if (!kind) return null

  const basePreview: ToolResultMediaPreview = {
    kind,
    url: resolvedUrl,
    sourceText: normalizePreviewSourceText(rawUrl),
    fileName: getFileNameFromPathLike(rawUrl) || getFileNameFromPathLike(resolvedUrl) || null,
    mimeType: mimeHint,
    label: null,
  }

  return record ? enrichPreview(basePreview, record) : basePreview
}

function extractSemicolonField(row: string, key: string): string | null {
  const pattern = new RegExp(`(?:^|;\\s*)${key}=([^;]+)`, 'i')
  const match = row.match(pattern)
  return match?.[1]?.trim() || null
}

function extractWorldImageSearchProjectionPreviews(text: string): ToolResultMediaPreview[] {
  const trimmed = text.trim()
  if (!WORLD_IMAGE_SEARCH_PROJECTION_PREFIX.test(trimmed)) return []

  const previews: ToolResultMediaPreview[] = []
  const seenUrls = new Set<string>()
  for (const line of trimmed.split('\n')) {
    const rowMatch = line.match(WORLD_IMAGE_SEARCH_ROW_PATTERN)
    if (!rowMatch) continue
    const row = rowMatch[1]
    const imageUrl = extractSemicolonField(row, 'image_url')
    if (!imageUrl || seenUrls.has(imageUrl)) continue
    const preview = previewFromRawUrl(imageUrl, 'image/*', {
      title: extractSemicolonField(row, 'title'),
      source_url: extractSemicolonField(row, 'source_url'),
      thumbnail_url: extractSemicolonField(row, 'thumbnail_url'),
      ref_id: extractSemicolonField(row, 'ref_id'),
    })
    if (!preview || preview.kind !== 'image') continue
    seenUrls.add(imageUrl)
    previews.push({
      ...preview,
      sourceText: extractSemicolonField(row, 'source_url') || preview.sourceText,
      label: extractSemicolonField(row, 'title') || preview.label,
    })
  }
  return previews
}

function previewFromSavedMediaItem(
  value: unknown,
  config: (typeof SAVED_MEDIA_COLLECTIONS)[number]
): ToolResultMediaPreview | null {
  if (!isRecord(value)) return null
  const id = pickString(value[config.idKey])
  if (!id) return null
  const preview = previewFromRawUrl(`${config.prefix}${id}`, config.mimeType, value)
  if (!preview) return null
  return {
    ...preview,
    kind: config.kind,
    mimeType: preview.mimeType || config.mimeType,
  }
}

function extractSavedMediaPreview(record: Record<string, unknown>): ToolResultMediaPreview | null {
  for (const config of SAVED_MEDIA_COLLECTIONS) {
    const direct = previewFromSavedMediaItem(record, config)
    if (direct) return direct

    const collection = record[config.key]
    if (!Array.isArray(collection)) continue
    for (const item of collection) {
      const preview = previewFromSavedMediaItem(item, config)
      if (preview) return preview
    }
  }
  return null
}

function savedMediaMarkdownFromRecord(record: Record<string, unknown>): string | null {
  const chunks: string[] = []

  for (const config of SAVED_MEDIA_COLLECTIONS) {
    const append = (item: unknown) => {
      const preview = previewFromSavedMediaItem(item, config)
      if (!preview) return
      chunks.push(toMediaMarkdown(config.kind, preview.url))
    }

    append(record)

    const collection = record[config.key]
    if (Array.isArray(collection)) {
      collection.forEach(append)
    }
  }

  return chunks.length > 0 ? chunks.join('\n\n') : null
}

function containsRenderableMediaMarkdown(markdown: string): boolean {
  return /!\[[^\]]*\]\([^)]+\)|\[(?:Video Source|Audio Source)[^\]]*\]\([^)]+\)/.test(markdown)
}

function dedupeMediaPreviews(previews: ToolResultMediaPreview[]): ToolResultMediaPreview[] {
  const deduped = new Map<string, ToolResultMediaPreview>()
  previews.forEach((preview) => {
    const key = mediaPreviewIdentityKey(preview)
    if (!deduped.has(key)) deduped.set(key, preview)
  })
  return Array.from(deduped.values())
}

function extractAllMediaPreviews(value: unknown, depth: number): ToolResultMediaPreview[] {
  if (value === null || value === undefined) return []
  if (depth > MAX_DEPTH) return []

  const results: ToolResultMediaPreview[] = []
  const seenKeys: Set<string> = new Set()

  function add(preview: ToolResultMediaPreview | null) {
    if (!preview) return
    const key = mediaPreviewIdentityKey(preview)
    if (seenKeys.has(key)) return
    seenKeys.add(key)
    results.push(preview)
  }

  if (typeof value === 'string') {
    const trimmed = value.trim()
    const worldImageSearchPreviews = extractWorldImageSearchProjectionPreviews(trimmed)
    if (worldImageSearchPreviews.length > 0) return worldImageSearchPreviews

    if (!trimmed) return []

    const preview = previewFromRawUrl(trimmed, null)
    if (preview) {
      add(preview)
      return results
    }

    const parsed = parseJsonCandidate(trimmed)
    if (parsed !== null) {
      return extractAllMediaPreviews(parsed, depth + 1)
    }

    return []
  }

  if (typeof value === 'number' || typeof value === 'boolean') {
    return []
  }

  if (Array.isArray(value)) {
    for (const item of value) {
      const subPreviews = extractAllMediaPreviews(item, depth + 1)
      for (const preview of subPreviews) {
        add(preview)
      }
    }
    return results
  }

  if (!isRecord(value)) return []

  if (isMetadataOnlyVideoWindowRecord(value)) return []

  for (const config of SAVED_MEDIA_COLLECTIONS) {
    const direct = previewFromSavedMediaItem(value, config)
    if (direct) add(direct)

    const collection = value[config.key]
    if (Array.isArray(collection)) {
      for (const item of collection) {
        const preview = previewFromSavedMediaItem(item, config)
        if (preview) add(preview)
      }
    }
  }

  const directMime = resolveMimeType(value)
  for (const key of DIRECT_MEDIA_KEYS) {
    if (key in value) {
      const preview = previewFromRawUrl(resolveUrl(value[key]), directMime, value)
      if (preview) add(preview)
    }
  }

  const inlineDataCandidate = isRecord(value.inline_data)
    ? value.inline_data
    : (isRecord(value.inlineData) ? value.inlineData : null)
  const sourceCandidate = isRecord(value.source) ? value.source : null

  const mimeHint =
    pickString(value.mime_type)
    || pickString(value.mime)
    || pickString(value.content_type)
    || resolveMimeType(inlineDataCandidate)
    || resolveMimeType(sourceCandidate)
    || null

  const rawData =
    pickString(value.data)
    || pickString(value.content_base64)
    || pickString(value.base64)
    || (inlineDataCandidate ? pickString(inlineDataCandidate.data) : null)
    || (sourceCandidate ? pickString(sourceCandidate.data) : null)

  if (rawData) {
    const dataUrl = normalizeDataUrl(rawData, mimeHint)
    if (dataUrl) {
      const preview = previewFromRawUrl(dataUrl, mimeHint, value)
      if (preview) add(preview)
    }
  }

  for (const key of FALLBACK_MEDIA_KEYS) {
    if (key in value) {
      const preview = previewFromRawUrl(resolveUrl(value[key]), mimeHint, value)
      if (preview) add(preview)
    }
  }

  const containerKeys = new Set<string>([
    ...PRIORITY_MEDIA_CONTAINER_KEYS,
    ...NESTED_KEYS,
    ...RESULT_LIST_KEYS
  ])

  for (const key of containerKeys) {
    if (key in value) {
      const subPreviews = extractAllMediaPreviews(value[key], depth + 1)
      for (const preview of subPreviews) {
        add(enrichPreview(preview, value))
      }
    }
  }

  return results
}

function extractMediaPreview(value: unknown, depth: number): ToolResultMediaPreview | null {
  if (value === null || value === undefined) return null
  if (depth > MAX_DEPTH) return null

  if (typeof value === 'string') {
    const trimmed = value.trim()
    if (!trimmed) return null

    const preview = previewFromRawUrl(trimmed, null)
    if (preview) return preview

    const parsed = parseJsonCandidate(trimmed)
    if (parsed !== null) {
      return extractMediaPreview(parsed, depth + 1)
    }

    return null
  }

  if (typeof value === 'number' || typeof value === 'boolean') {
    return null
  }

  if (Array.isArray(value)) {
    for (const item of value) {
      const preview = extractMediaPreview(item, depth + 1)
      if (preview) return preview
    }
    return null
  }

  if (!isRecord(value)) return null

  if (isMetadataOnlyVideoWindowRecord(value)) return null

  const savedPreview = extractSavedMediaPreview(value)
  if (savedPreview) return savedPreview

  for (const key of PRIORITY_MEDIA_CONTAINER_KEYS) {
    if (!(key in value)) continue
    const preview = extractMediaPreview(value[key], depth + 1)
    if (preview) return enrichPreview(preview, value)
  }

  const directMime = resolveMimeType(value)
  for (const key of DIRECT_MEDIA_KEYS) {
    const preview = previewFromRawUrl(resolveUrl(value[key]), directMime, value)
    if (preview) return preview
  }

  const inlineDataCandidate = isRecord(value.inline_data)
    ? value.inline_data
    : (isRecord(value.inlineData) ? value.inlineData : null)
  const sourceCandidate = isRecord(value.source) ? value.source : null

  const mimeHint =
    pickString(value.mime_type)
    || pickString(value.mime)
    || pickString(value.content_type)
    || resolveMimeType(inlineDataCandidate)
    || resolveMimeType(sourceCandidate)
    || null

  const rawData =
    pickString(value.data)
    || pickString(value.content_base64)
    || pickString(value.base64)
    || (inlineDataCandidate ? pickString(inlineDataCandidate.data) : null)
    || (sourceCandidate ? pickString(sourceCandidate.data) : null)

  if (rawData) {
    const dataUrl = normalizeDataUrl(rawData, mimeHint)
    if (dataUrl) {
      const preview = previewFromRawUrl(dataUrl, mimeHint, value)
      if (preview) return preview
    }
  }

  for (const key of FALLBACK_MEDIA_KEYS) {
    const preview = previewFromRawUrl(resolveUrl(value[key]), mimeHint, value)
    if (preview) return preview
  }

  for (const key of NESTED_KEYS) {
    if (!(key in value)) continue
    const preview = extractMediaPreview(value[key], depth + 1)
    if (preview) return enrichPreview(preview, value)
  }

  return null
}

function mediaMarkdownFromRecord(record: Record<string, unknown>, depth: number): string | null {
  // A windowed selection is a slice of the file, not the file itself: the receipt
  // preview owns the selection and the original opens explicitly, so the result
  // text must not embed the whole video a second time.
  if (isWindowedVideoRecord(record)) return null

  const savedMediaMarkdown = savedMediaMarkdownFromRecord(record)
  if (savedMediaMarkdown) return savedMediaMarkdown

  for (const key of PRIORITY_MEDIA_CONTAINER_KEYS) {
    if (!(key in record)) continue
    const nestedMarkdown = buildMarkdown(record[key], depth + 1)
    if (nestedMarkdown && containsRenderableMediaMarkdown(nestedMarkdown)) {
      return nestedMarkdown
    }
  }

  const directMime = resolveMimeType(record)
  for (const key of DIRECT_MEDIA_KEYS) {
    const directMarkdown = mediaMarkdownFromRawUrl(resolveUrl(record[key]))
    if (directMarkdown) return directMarkdown
  }

  const inlineDataCandidate = isRecord(record.inline_data)
    ? record.inline_data
    : (isRecord(record.inlineData) ? record.inlineData : null)
  const sourceCandidate = isRecord(record.source) ? record.source : null

  const mimeHint =
    pickString(record.mime_type)
    || pickString(record.mime)
    || pickString(record.content_type)
    || resolveMimeType(inlineDataCandidate)
    || resolveMimeType(sourceCandidate)
    || directMime
    || null

  const rawData =
    pickString(record.data)
    || pickString(record.content_base64)
    || pickString(record.base64)
    || (inlineDataCandidate ? pickString(inlineDataCandidate.data) : null)
    || (sourceCandidate ? pickString(sourceCandidate.data) : null)

  if (rawData) {
    const dataUrl = normalizeDataUrl(rawData, mimeHint)
    if (dataUrl) {
      const kind = mediaKindFromUrl(dataUrl)
      if (kind) return toMediaMarkdown(kind, dataUrl)
    }
  }

  for (const key of FALLBACK_MEDIA_KEYS) {
    const fallbackMarkdown = mediaMarkdownFromRawUrl(resolveUrl(record[key]))
    if (fallbackMarkdown) return fallbackMarkdown
  }

  return null
}

function renderString(value: string, depth: number): string | null {
  const trimmed = value.trim()
  if (!trimmed) return null

  const resolved = resolveMediaUrlForRender(trimmed) || trimmed
  const mediaKind = mediaKindFromUrl(resolved)
  if (mediaKind) return toMediaMarkdown(mediaKind, resolved)

  const parsed = parseJsonCandidate(trimmed)
  if (parsed !== null) {
    const parsedMarkdown = buildMarkdown(parsed, depth + 1)
    if (parsedMarkdown) return parsedMarkdown
  }

  const dataUrlMatch = trimmed.match(DATA_URL_BASE64_PATTERN)
  if (dataUrlMatch) return `[data-url omitted: ${dataUrlMatch[1].toLowerCase()}]`
  if (isLikelyBase64(trimmed)) return '[base64 omitted]'

  return trimmed
}

function buildStructuredListMarkdown(record: Record<string, unknown>): string | null {
  for (const key of RESULT_LIST_KEYS) {
    const rows = record[key]
    if (!Array.isArray(rows) || rows.length === 0) continue

    const lines: string[] = ['### Results', '']

    rows.forEach((row, index) => {
      if (typeof row === 'string') {
        const text = row.trim()
        if (!text) return
        const resolvedUrl = resolveMediaUrlForRender(text) || text
        if (/^(?:https?:|file:)/i.test(resolvedUrl)) {
          lines.push(`${index + 1}. [${resolvedUrl}](${resolvedUrl})`)
        } else {
          lines.push(`${index + 1}. ${text}`)
        }
        return
      }

      if (!isRecord(row)) {
        const text = String(row)
        if (text.trim()) lines.push(`${index + 1}. ${text}`)
        return
      }

      const rawUrl =
        resolveUrl(row.url)
        || resolveUrl(row.link)
        || resolveUrl(row.href)
        || resolveUrl(row.original)
        || resolveUrl(row.source_url)
        || resolveUrl(row.thumbnail)
        || resolveUrl(row.canonical_url)
      const resolvedUrl = rawUrl ? (resolveMediaUrlForRender(rawUrl) || rawUrl) : null
      const title =
        pickString(row.title)
        || pickString(row.name)
        || pickString(row.label)
        || pickString(row.source)
        || pickString(row.path)
        || resolvedUrl
        || `Result ${index + 1}`
      const snippet =
        pickString(row.snippet)
        || pickString(row.text)
        || pickString(row.summary)
        || pickString(row.excerpt)
        || pickString(row.content)

      if (resolvedUrl && /^(?:https?:|file:)/i.test(resolvedUrl)) {
        lines.push(`${index + 1}. [${title}](${resolvedUrl})`)
      } else {
        lines.push(`${index + 1}. ${title}`)
      }

      if (snippet) {
        lines.push(`   - ${snippet}`)
      }
    })

    if (lines.length > 2) {
      return lines.join('\n')
    }
  }

  return null
}

function buildMarkdown(value: unknown, depth: number): string | null {
  if (value === null || value === undefined) return null
  if (depth > MAX_DEPTH) return null

  if (typeof value === 'string') return renderString(value, depth)
  if (typeof value === 'number' || typeof value === 'boolean') return String(value)

  if (Array.isArray(value)) {
    const chunks = value
      .map((item) => buildMarkdown(item, depth + 1))
      .filter((item): item is string => Boolean(item && item.trim()))
    return chunks.length > 0 ? chunks.join('\n\n') : null
  }

  if (!isRecord(value)) return null

  if (isMetadataOnlyPerceiveResult(value)) return buildMarkdown(value.segments, depth + 1)
  const savedMediaMarkdown = savedMediaMarkdownFromRecord(value)
  if (savedMediaMarkdown) return savedMediaMarkdown

  const mediaMarkdown = mediaMarkdownFromRecord(value, depth)
  if (mediaMarkdown) return mediaMarkdown

  for (const key of MARKDOWN_KEYS) {
    const text = pickString(value[key])
    if (!text) continue
    const markdown = buildMarkdown(text, depth + 1)
    if (markdown) return markdown
  }

  for (const key of NESTED_KEYS) {
    if (!(key in value)) continue
    const markdown = buildMarkdown(value[key], depth + 1)
    if (markdown) return markdown
  }

  const listMarkdown = buildStructuredListMarkdown(value)
  if (listMarkdown) return listMarkdown

  return null
}

function toSingleLine(text: string, maxLength = 140): string {
  const compact = text.replace(/\s+/g, ' ').trim()
  if (compact.length <= maxLength) return compact
  return `${compact.slice(0, maxLength)}...`
}

export function summarizeToolResultMessageText(value: unknown, maxLength = 220): string | null {
  if (typeof value !== 'string') return null
  const trimmed = value.trim()
  if (!trimmed || trimmed.startsWith('{') || trimmed.startsWith('[')) return null

  return toSingleLine(trimmed, maxLength)
}

function looksStructuredText(text: string): boolean {
  const trimmed = text.trim()
  return trimmed.startsWith('{') || trimmed.startsWith('[')
}

export function summarizeGenericToolResultPayload(
  payload: Record<string, unknown>,
  rawText: string | null
): string {
  if (payload.error_code === 'browser_scope_mismatch') {
    return 'Browser scope mismatch detected'
  }
  if (isRecord(payload.scope_conflict)) {
    return pickString(payload.possible_root_cause)
      || pickString(payload.scope_conflict.summary)
      || 'Browser scope conflict detected'
  }
  const metadata = isRecord(payload.metadata) ? payload.metadata : null
  const delivery = metadata && isRecord(metadata.input_injection_delivery) ? metadata.input_injection_delivery : null
  const skillInvocation = metadata && isRecord(metadata.skill_invocation) ? metadata.skill_invocation : null
  const skillName = pickString(payload.skill_name) || (skillInvocation ? pickString(skillInvocation.skill_name) : null)
  if (delivery || skillInvocation || skillName) {
    return skillName ? `Successfully loaded skill: ${skillName}` : 'Successfully loaded skill'
  }

  const message = pickString(payload.message)
  if (message && !message.trim().startsWith('{') && !message.trim().startsWith('[')) {
    const messageMedia = mediaMarkdownFromRawUrl(message)
    return messageMedia && containsRenderableMediaMarkdown(messageMedia)
      ? 'Media preview available'
      : toSingleLine(message)
  }

  const textCandidate =
    pickString(payload.summary)
    || pickString(payload.output)
    || pickString(payload.result)
    || pickString(payload.text)
  if (textCandidate && !textCandidate.trim().startsWith('{') && !textCandidate.trim().startsWith('[')) {
    const textCandidateMedia = mediaMarkdownFromRawUrl(textCandidate)
    return textCandidateMedia && containsRenderableMediaMarkdown(textCandidateMedia)
      ? 'Media preview available'
      : toSingleLine(textCandidate)
  }

  if (rawText) {
    const resolvedRawMedia = mediaMarkdownFromRawUrl(rawText)
    if (resolvedRawMedia && containsRenderableMediaMarkdown(resolvedRawMedia)) {
      return 'Media preview available'
    }
    if (looksStructuredText(rawText)) return 'Structured result captured'
    return toSingleLine(rawText)
  }

  const mediaMarkdown = mediaMarkdownFromRecord(payload, 0)
  if (mediaMarkdown && containsRenderableMediaMarkdown(mediaMarkdown)) {
    return 'Media preview available'
  }
  if (extractAllMediaPreviews(payload, 0).some((preview) => preview.videoWindow)) {
    return 'Media preview available'
  }

  const keys = Object.keys(payload)
  if (keys.length > 0) {
    return `Structured result (${keys.length} fields)`
  }

  return 'Tool execution completed'
}

export function buildToolResultMarkdown(value: unknown): string | null {
  return buildMarkdown(value, 0)
}

export function extractToolResultMediaPreview(value: unknown): ToolResultMediaPreview | null {
  return extractMediaPreview(value, 0)
}

export function extractAllToolResultMediaPreviews(value: unknown): ToolResultMediaPreview[] {
  return extractAllMediaPreviews(value, 0)
}

export function buildToolResultJsonDisplay(value: unknown): ToolResultJsonDisplay | null {
  if (value === null || value === undefined) return null

  let normalized = value
  if (typeof normalized === 'string') {
    const parsed = parseJsonCandidate(normalized)
    if (parsed == null) return null
    normalized = parsed
  }

  if (!Array.isArray(normalized) && !isRecord(normalized)) return null

  let serialized: string
  try {
    serialized = JSON.stringify(normalized, null, 2)
  } catch {
    return null
  }
  if (!serialized || serialized === '{}' || serialized === '[]') return null

  return {
    label: 'Result JSON',
    text: serialized,
  }
}

export function toToolResultJsonDisplay(value: unknown): string | null {
  return buildToolResultJsonDisplay(value)?.text ?? null
}
