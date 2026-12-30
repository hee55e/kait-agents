import type { ViewportInstance } from '../types/viewport'
import { resolveMediaUrlForRender } from '../utils/mediaUrl'
import { isLocalFilesystemPath } from '../components/viewport/slots/preview/utils'

export interface MiniViewportMirrorState {
  viewportInstances: ViewportInstance[]
  activeViewportId: string | null
}

interface MiniViewportTransportPayload {
  projection: MiniViewportProjection | null
  viewportState: MiniViewportMirrorState | null
}

const PREVIEW_TEXT_EXCERPT_LIMIT = 160
const MINI_PREVIEW_INLINE_SRC_LIMIT = 120_000
const MINI_MIRROR_TEXT_LIMIT = 2_000
const MINI_MIRROR_URL_LIMIT = 4_096
const MINI_MIRROR_SUPPORTED_VIEWPORT_TYPES = new Set(['graph', 'preview', 'browser', 'app'])

type SupportedViewportType = 'graph' | 'preview' | 'browser' | 'app'
type ProjectionPreviewKind = 'graph' | 'image' | 'video' | 'text' | 'browser' | 'app' | 'icon'

export interface MiniViewportProjection {
  viewportId: string
  viewportType: SupportedViewportType
  title: string
  subtitle: string | null
  previewKind: ProjectionPreviewKind
  previewSrc: string | null
  previewText: string | null
  previewLabel: string | null
}

interface MiniViewportProjectionSource {
  activeViewportId?: string | null
  viewportInstances?: ViewportInstance[]
}

function normalizeText(value: unknown): string {
  return typeof value === 'string' ? value.trim() : ''
}

function asRecord(value: unknown): Record<string, unknown> {
  return value && typeof value === 'object' && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : {}
}

function firstNonEmptyString(state: Record<string, unknown>, keys: string[]): string {
  for (const key of keys) {
    const value = normalizeText(state[key])
    if (value) return value
  }
  return ''
}

function clampText(value: string, max = PREVIEW_TEXT_EXCERPT_LIMIT): string {
  if (value.length <= max) return value
  return `${value.slice(0, max - 1).trimEnd()}…`
}

function sanitizePreviewSrc(value: string | null): string | null {
  const normalized = normalizeText(value)
  if (!normalized) return null
  // The mini mirror is rendered on remote surfaces (mobile chat), where a local
  // filesystem path or file:// URL cannot resolve. Fall back to the meta card
  // instead of shipping a src that always renders broken.
  if (isLocalFilesystemPath(normalized)) return null
  if (normalized.length <= MINI_PREVIEW_INLINE_SRC_LIMIT) return normalized

  const lower = normalized.toLowerCase()
  const isReferenceUrl = lower.startsWith('http://')
    || lower.startsWith('https://')
    || lower.startsWith('/')
    || lower.startsWith('blob:')
  if (isReferenceUrl && normalized.length <= MINI_MIRROR_URL_LIMIT) return normalized

  return null
}

function normalizeMiniMirrorStateValue(key: string, value: unknown): unknown {
  if (typeof value === 'string') {
    const normalized = value.trim()
    if (!normalized) return undefined
    const lowerKey = key.toLowerCase()
    const isUrlLike = lowerKey.includes('url') || lowerKey.includes('path')
    return clampText(normalized, isUrlLike ? MINI_MIRROR_URL_LIMIT : MINI_MIRROR_TEXT_LIMIT)
  }

  if (typeof value === 'number' || typeof value === 'boolean' || value === null) {
    return value
  }

  return undefined
}

const MINI_MIRROR_STATE_KEYS_BY_TYPE: Record<SupportedViewportType, readonly string[]> = {
  graph: [
    'graph_title',
    'graph_mode',
    'ai_id',
    'ai_name',
  ],
  preview: [
    'file_path',
    'filePath',
    'path',
    'url',
    'source_url',
    'mime_type',
    'mimeType',
    'media_type',
    'mediaType',
    'text_content',
    'markdown_content',
  ],
  browser: [
    'url',
    'current_url',
    'last_opened_url',
    'initial_url',
    'page_title',
    'current_title',
    'title',
    'session_slot_type',
    'profile_name',
    'incognito',
    'viewport_id',
    'session_id',
    // The browser controller key is derived from {viewport_id, user_id, owner_profile_id}.
    // A surface that cannot see the owner resolves to the signed-in user instead and misses
    // an AI-bound browser, so the mirror carries the same scope the desktop registered with.
    'owner_profile_id',
    'bound_ai_id',
  ],
  app: [
    'viewport_id',
    'app_id',
    'mode',
    'title',
    'project_name',
    'artifactType',
    'artifact_type',
  ],
}

function buildCompactMiniMirrorState(instance: ViewportInstance): Record<string, unknown> {
  if (!MINI_MIRROR_SUPPORTED_VIEWPORT_TYPES.has(instance.type)) return {}
  const keys = MINI_MIRROR_STATE_KEYS_BY_TYPE[instance.type as SupportedViewportType]
  const sourceState = asRecord(instance.state)
  const compactState: Record<string, unknown> = {}

  keys.forEach((key) => {
    if (!Object.prototype.hasOwnProperty.call(sourceState, key)) return
    const normalized = normalizeMiniMirrorStateValue(key, sourceState[key])
    if (normalized === undefined) return
    compactState[key] = normalized
  })

  return compactState
}

function getFileNameFromPath(pathOrUrl: string): string {
  if (!pathOrUrl) return ''
  const source = pathOrUrl.split('?')[0].split('#')[0]
  return source.split(new RegExp('[/\\\\]')).pop() || ''
}

function getFileExtension(fileName: string): string {
  if (!fileName) return ''
  return fileName.split('.').pop()?.toLowerCase() || ''
}

function resolveUrlHost(urlValue: string): string {
  if (!urlValue) return ''
  try {
    return new URL(urlValue).hostname || urlValue
  } catch {
    return urlValue
  }
}

function resolveBrowserScreenshotSrc(state: Record<string, unknown>): string | null {
  const screenshotBase64 = firstNonEmptyString(state, ['screenshot_base64'])
  if (screenshotBase64) {
    return sanitizePreviewSrc(
      screenshotBase64.startsWith('data:')
        ? screenshotBase64
        : `data:image/jpeg;base64,${screenshotBase64}`
    )
  }

  const screenshotPath = firstNonEmptyString(state, ['screenshot'])
  return sanitizePreviewSrc(resolveMediaUrlForRender(screenshotPath))
}

const IMAGE_EXTENSIONS = new Set(['png', 'jpg', 'jpeg', 'gif', 'svg', 'webp', 'ico', 'bmp', 'tiff', 'avif'])
const VIDEO_EXTENSIONS = new Set(['mp4', 'webm', 'ogg', 'mov', 'avi', 'mkv', 'wmv', 'm4v'])
const AUDIO_EXTENSIONS = new Set(['mp3', 'wav', 'ogg', 'm4a', 'flac', 'aac', 'wma'])
const MARKDOWN_EXTENSIONS = new Set(['md', 'markdown', 'mdx'])
const TEXT_EXTENSIONS = new Set([
  'txt', 'log', 'json', 'jsonl', 'yaml', 'yml', 'toml', 'ini', 'csv', 'tsv',
  'xml', 'html', 'htm', 'css', 'js', 'ts', 'tsx', 'jsx', 'py', 'java', 'c',
  'cpp', 'h', 'hpp', 'go', 'rs', 'sh', 'sql',
])

function inferPreviewMediaKind(state: Record<string, unknown>, fileName: string, mimeType: string): ProjectionPreviewKind {
  const explicitType = normalizeText(state.media_type) || normalizeText(state.mediaType)
  if (explicitType === 'image') return 'image'
  if (explicitType === 'video') return 'video'
  if (explicitType === 'markdown' || explicitType === 'text' || explicitType === 'document') return 'text'

  const normalizedMime = mimeType.toLowerCase()
  if (normalizedMime.startsWith('image/')) return 'image'
  if (normalizedMime.startsWith('video/')) return 'video'
  if (normalizedMime.startsWith('text/')) return 'text'
  if (normalizedMime.includes('markdown')) return 'text'

  const extension = getFileExtension(fileName)
  if (IMAGE_EXTENSIONS.has(extension)) return 'image'
  if (VIDEO_EXTENSIONS.has(extension)) return 'video'
  if (MARKDOWN_EXTENSIONS.has(extension) || TEXT_EXTENSIONS.has(extension)) return 'text'
  if (AUDIO_EXTENSIONS.has(extension)) return 'icon'

  return 'icon'
}

function resolvePreviewMediaSource(state: Record<string, unknown>): string | null {
  const dataUrl = firstNonEmptyString(state, ['data_url'])
  if (dataUrl) return sanitizePreviewSrc(dataUrl)

  const base64 = firstNonEmptyString(state, ['base64'])
  const mimeType = firstNonEmptyString(state, ['mime_type', 'mimeType'])
  if (base64 && mimeType) {
    return sanitizePreviewSrc(`data:${mimeType};base64,${base64}`)
  }

  const sourceUrl = firstNonEmptyString(state, ['url', 'source_url'])
  if (sourceUrl) {
    return sanitizePreviewSrc(resolveMediaUrlForRender(sourceUrl) || sourceUrl)
  }

  return null
}

function buildGraphProjection(instance: ViewportInstance): MiniViewportProjection {
  const state = asRecord(instance.state)
  const title = firstNonEmptyString(state, ['graph_title']) || normalizeText(instance.title) || 'Graph'
  const aiName = firstNonEmptyString(state, ['ai_name'])

  return {
    viewportId: instance.id,
    viewportType: 'graph',
    title,
    subtitle: aiName || null,
    previewKind: 'graph',
    previewSrc: null,
    previewText: null,
    previewLabel: 'GRAPH',
  }
}

function buildPreviewProjection(instance: ViewportInstance): MiniViewportProjection | null {
  const state = asRecord(instance.state)
  const filePath = firstNonEmptyString(state, ['file_path', 'filePath', 'path'])
  const sourceUrl = firstNonEmptyString(state, ['url', 'source_url'])
  const mimeType = firstNonEmptyString(state, ['mime_type', 'mimeType'])
  const fileName = getFileNameFromPath(filePath || sourceUrl)
  const title = normalizeText(instance.title) || fileName || 'Preview'
  const previewKind = inferPreviewMediaKind(state, fileName, mimeType)
  const previewText = (() => {
    const markdown = firstNonEmptyString(state, ['markdown_content'])
    if (markdown) return clampText(markdown)
    const text = firstNonEmptyString(state, ['text_content'])
    if (text) return clampText(text)
    return null
  })()
  const previewSrc = (previewKind === 'image' || previewKind === 'video')
    ? resolvePreviewMediaSource(state)
    : null
  const subtitle = (() => {
    if (fileName && fileName !== title) return fileName
    if (mimeType) return mimeType
    return null
  })()

  if (!title && !previewSrc && !previewText) return null

  return {
    viewportId: instance.id,
    viewportType: 'preview',
    title,
    subtitle,
    previewKind: previewKind === 'text' && !previewText ? 'icon' : previewKind,
    previewSrc,
    previewText,
    previewLabel: null,
  }
}

function buildBrowserProjection(instance: ViewportInstance): MiniViewportProjection | null {
  const state = asRecord(instance.state)
  const currentUrl = firstNonEmptyString(state, ['url', 'last_opened_url', 'initial_url'])
  const host = resolveUrlHost(currentUrl)
  const title = firstNonEmptyString(state, ['page_title', 'title']) || normalizeText(instance.title) || host || 'Browser'
  const screenshotSrc = resolveBrowserScreenshotSrc(state)

  if (!title && !currentUrl && !screenshotSrc) return null

  return {
    viewportId: instance.id,
    viewportType: 'browser',
    title,
    subtitle: currentUrl || null,
    previewKind: screenshotSrc ? 'image' : 'browser',
    previewSrc: screenshotSrc,
    previewText: null,
    previewLabel: host || title,
  }
}

function buildAppProjection(instance: ViewportInstance): MiniViewportProjection | null {
  const state = asRecord(instance.state)
  const hasArtifactContent = normalizeText(state.content).length > 0
  const isProject = normalizeText(state.mode) === 'directory'
    || Boolean(state.project)
    || normalizeText(state.viewport_id).startsWith('project_')

  if (!hasArtifactContent && !isProject) return null

  const artifactType = firstNonEmptyString(state, ['artifactType', 'artifact_type'])
  const projectName = firstNonEmptyString(state, ['project_name', 'title'])
  const title = normalizeText(instance.title) || projectName || 'App'
  const subtitle = projectName || (artifactType ? artifactType.toUpperCase() : null)

  return {
    viewportId: instance.id,
    viewportType: 'app',
    title,
    subtitle,
    previewKind: 'app',
    previewSrc: null,
    previewText: null,
    previewLabel: isProject ? 'PROJECT' : (artifactType.toUpperCase() || 'APP'),
  }
}

export function buildMiniViewportProjection(instance: ViewportInstance | null | undefined): MiniViewportProjection | null {
  if (!instance?.id) return null
  if (instance.type === 'graph') return buildGraphProjection(instance)
  if (instance.type === 'preview') return buildPreviewProjection(instance)
  if (instance.type === 'browser') return buildBrowserProjection(instance)
  if (instance.type === 'app') return buildAppProjection(instance)
  return null
}

export function buildActiveMiniViewportProjection(source: MiniViewportProjectionSource): MiniViewportProjection | null {
  const activeViewportId = normalizeText(source.activeViewportId)
  if (!activeViewportId) return null
  const instances = Array.isArray(source.viewportInstances) ? source.viewportInstances : []
  const activeViewport = instances.find((instance) => instance.id === activeViewportId) || null
  return buildMiniViewportProjection(activeViewport)
}

function buildMiniViewportMirrorInstance(instance: ViewportInstance | null | undefined): ViewportInstance | null {
  if (!instance?.id) return null
  if (!MINI_MIRROR_SUPPORTED_VIEWPORT_TYPES.has(instance.type)) return null
  return {
    id: instance.id,
    type: instance.type,
    title: instance.title,
    pinned: instance.pinned ?? false,
    sessionId: instance.sessionId ?? null,
    state: buildCompactMiniMirrorState(instance),
  }
}

export function buildMiniViewportMirrorState(source: MiniViewportProjectionSource): MiniViewportMirrorState | null {
  const instances = Array.isArray(source.viewportInstances) ? source.viewportInstances : []
  const globalInstances = instances
    .filter((instance) => !normalizeText((instance.state || {}).canvas_node_id))
    .filter((instance) => buildMiniViewportProjection(instance) !== null)
    .map((instance) => buildMiniViewportMirrorInstance(instance))
    .filter((instance): instance is ViewportInstance => Boolean(instance))

  if (globalInstances.length === 0) return null

  const requestedActiveId = normalizeText(source.activeViewportId)
  const effectiveActiveId = globalInstances.some((instance) => instance.id === requestedActiveId)
    ? requestedActiveId
    : globalInstances[0].id

  return {
    viewportInstances: globalInstances,
    activeViewportId: effectiveActiveId || null,
  }
}

export function buildActiveMiniViewportTransportPayload(source: MiniViewportProjectionSource): MiniViewportTransportPayload {
  return {
    projection: buildActiveMiniViewportProjection(source),
    viewportState: buildMiniViewportMirrorState(source),
  }
}

export function serializeMiniViewportProjection(projection: MiniViewportProjection | null): string {
  return JSON.stringify(projection ?? null)
}

export function serializeMiniViewportMirrorState(viewportState: MiniViewportMirrorState | null): string {
  return JSON.stringify(viewportState ?? null)
}
