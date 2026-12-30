import {
  AUDIO_EXTENSIONS,
  DOCUMENT_EXTENSIONS,
  DOCUMENT_MIME_TYPES,
  IMAGE_EXTENSIONS,
  MARKDOWN_EXTENSIONS,
  TEXT_EXTENSIONS,
  TEXT_PREVIEW_CHAR_LIMIT,
  VIDEO_EXTENSIONS,
} from './constants'
import { resolveMediaUrlForRender } from '../../../../utils/mediaUrl'
import type {
  MediaType,
  PreviewCropPreset,
  PreviewDisplayMode,
  TrimmedPreviewText,
} from './types'

export function asString(value: unknown): string | null {
  return typeof value === 'string' && value.trim().length > 0 ? value : null
}

export function asNumber(value: unknown): number | null {
  return typeof value === 'number' && Number.isFinite(value) ? value : null
}

export function getFileExtension(fileName: string | null): string | null {
  if (!fileName) return null
  const extension = fileName.split('.').pop()?.toLowerCase()
  return extension || null
}

function sanitizeMediaType(rawType: string | null): MediaType | null {
  if (!rawType) return null
  const lowered = rawType.toLowerCase()
  if (lowered === 'auto') return null
  if (lowered === 'image') return 'image'
  if (lowered === 'video') return 'video'
  if (lowered === 'audio') return 'audio'
  if (lowered === 'pdf') return 'pdf'
  if (lowered === 'document') return 'document'
  if (lowered === 'markdown') return 'markdown'
  if (lowered === 'text') return 'text'
  if (lowered === 'unknown') return 'unknown'
  return null
}

export function formatTime(seconds: number): string {
  const mins = Math.floor(seconds / 60)
  const secs = Math.floor(seconds % 60)
  return `${mins}:${secs.toString().padStart(2, '0')}`
}

export function formatSize(bytes: number | undefined): string {
  if (!bytes) return ''
  if (bytes < 1024) return `${bytes} B`
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`
  if (bytes < 1024 * 1024 * 1024) return `${(bytes / (1024 * 1024)).toFixed(1)} MB`
  return `${(bytes / (1024 * 1024 * 1024)).toFixed(1)} GB`
}

export function formatPreviewDisplayModeLabel(mode: PreviewDisplayMode): string {
  switch (mode) {
    case 'fit':
      return 'Fit'
    case 'fill':
      return 'Fill'
    case 'pixel':
      return 'Pixel'
    default:
      return mode
  }
}

export function formatPreviewCropPresetLabel(preset: PreviewCropPreset): string {
  switch (preset) {
    case 'none':
      return 'Crop off'
    case 'square':
      return '1:1'
    case 'portrait':
      return '4:5'
    case 'landscape':
      return '16:9'
    default:
      return preset
  }
}

export function getFileNameFromPath(pathOrUrl: string | null): string | null {
  if (!pathOrUrl) return null
  const source = pathOrUrl.split('?')[0].split('#')[0]
  const fileName = source.split(/[/\\]/).pop()
  return fileName || null
}
function normalizeLocalPath(pathValue: string): string {
  if (typeof window !== 'undefined' && window.kaitDesktop?.platform === 'win32') {
    const wslMatch = pathValue.match(/^\/mnt\/([a-zA-Z])\/(.*)$/)
    if (wslMatch) {
      const drive = wslMatch[1].toUpperCase()
      const rest = wslMatch[2].replace(/\//g, '\\')
      return `${drive}:\\${rest}`
    }
  }
  return pathValue
}

const WINDOWS_ABSOLUTE_PATH_PATTERN = /^[A-Za-z]:[\\/]/
const UNC_PATH_PATTERN = /^(?:\\\\|\/\/)[^\\/]+[\\/][^\\/]+/
const WEB_PATH_PREFIXES = ['/api/', '/files/', '/assets/', '/static/', '/favicon']

/**
 * True when a path resolves only on the machine that owns it.
 *
 * A `file://` subresource is rejected by any http(s) document, so these paths
 * cannot render directly on mobile chat, tailnet surfaces, or the packaged
 * desktop renderer. They must be read through the authenticated file-browser
 * API and rendered from a blob URL.
 */
export function isLocalFilesystemPath(value: string | null | undefined): boolean {
  if (typeof value !== 'string') return false
  const trimmed = value.trim()
  if (!trimmed) return false
  if (/^file:/i.test(trimmed)) return true
  if (/^(?:https?:|data:|blob:|assets:|api\/|files\/)/i.test(trimmed)) return false
  if (WINDOWS_ABSOLUTE_PATH_PATTERN.test(trimmed)) return true
  if (UNC_PATH_PATTERN.test(trimmed)) return true
  if (!trimmed.startsWith('/')) return false
  const lowered = trimmed.toLowerCase()
  return !WEB_PATH_PREFIXES.some((prefix) => lowered.startsWith(prefix))
}

/** Convert a `file:` URL back to the filesystem path the file API expects. */
export function fileUrlToLocalPath(value: string | null | undefined): string | null {
  if (typeof value !== 'string') return null
  const trimmed = value.trim()
  if (!/^file:/i.test(trimmed)) return null
  try {
    const parsed = new URL(trimmed)
    const decoded = decodeURIComponent(parsed.pathname || '')
    if (parsed.host) return `//${parsed.host}${decoded}`.replace(/\//g, '\\')
    if (/^\/[A-Za-z]:\//.test(decoded)) return decoded.slice(1).replace(/\//g, '\\')
    return decoded || null
  } catch {
    return null
  }
}

/** Resolve the local path a preview should read through the file API, if any. */
export function resolveLocalIngressPath(
  sourceUrl: string | null,
  filePath: string | null
): string | null {
  const fromUrl = fileUrlToLocalPath(sourceUrl)
  if (fromUrl) return fromUrl
  if (isLocalFilesystemPath(sourceUrl)) return sourceUrl
  if (isLocalFilesystemPath(filePath)) return filePath
  return null
}

/**
 * Decide which local path a preview must read through the authenticated file API.
 *
 * Only media types rendered through `mediaSrc` need bytes; text, markdown and
 * office previews keep their own readers. Remote URLs and inline payloads need
 * no ingress at all.
 */
export function resolvePreviewIngressPath({
  mediaType,
  sourceUrl,
  filePath,
  hasInlineMedia,
  fileOpenIngress,
}: {
  mediaType: string
  sourceUrl: string | null
  filePath: string | null
  hasInlineMedia: boolean
  fileOpenIngress: boolean
}): string | null {
  if (mediaType !== 'image' && mediaType !== 'video' && mediaType !== 'audio' && mediaType !== 'pdf') {
    return null
  }
  if (hasInlineMedia) return null
  if (sourceUrl && !isLocalFilesystemPath(sourceUrl)) return null
  const localPath = resolveLocalIngressPath(sourceUrl, filePath)
  if (localPath) return localPath
  return fileOpenIngress ? filePath : null
}

export function toFileUrl(pathValue: string | null): string | null {
  if (!pathValue) return null

  if (/^(https?:|data:|blob:|file:)/i.test(pathValue)) {
    return pathValue
  }

  const normalizedPath = normalizeLocalPath(pathValue)
  const windowsPath = normalizedPath.replace(/\\/g, '/')

  if (/^[A-Za-z]:\//.test(windowsPath)) {
    return `file:///${encodeURI(windowsPath)}`
  }

  if (windowsPath.startsWith('/')) {
    return `file://${encodeURI(windowsPath)}`
  }

  return null
}

function looksLikeRenderableMediaUrl(pathValue: string): boolean {
  return (
    /^(https?:|data:|blob:|file:)/i.test(pathValue) ||
    pathValue.startsWith('/') ||
    pathValue.startsWith('api/') ||
    pathValue.startsWith('files/') ||
    pathValue.startsWith('./') ||
    pathValue.startsWith('../')
  )
}

export function resolvePreviewMediaSource({
  dataUrl,
  base64,
  mimeType,
  sourceUrl,
  filePath,
}: {
  dataUrl: string | null
  base64: string | null
  mimeType: string | null
  sourceUrl: string | null
  filePath: string | null
}): string | null {
  if (dataUrl) return dataUrl
  if (base64 && mimeType) return `data:${mimeType};base64,${base64}`

  if (sourceUrl) {
    // Local paths are resolved by the caller through the authenticated
    // file-browser API; emitting file:// here would render only on the owning
    // machine and fail on every other surface.
    if (isLocalFilesystemPath(sourceUrl)) return null
    if (looksLikeRenderableMediaUrl(sourceUrl)) {
      return resolveMediaUrlForRender(sourceUrl) || sourceUrl
    }
    return toFileUrl(sourceUrl) || resolveMediaUrlForRender(sourceUrl) || sourceUrl
  }

  if (filePath) return isLocalFilesystemPath(filePath) ? null : toFileUrl(filePath)

  return null
}

export function inferMediaType({
  explicitType,
  mimeType,
  fileName,
}: {
  explicitType: string | null
  mimeType: string | null
  fileName: string | null
}): MediaType {
  const forced = sanitizeMediaType(explicitType)
  if (forced) return forced

  if (mimeType) {
    const normalizedMime = mimeType.toLowerCase()
    if (normalizedMime.startsWith('image/')) return 'image'
    if (normalizedMime.startsWith('video/')) return 'video'
    if (normalizedMime.startsWith('audio/')) return 'audio'
    if (normalizedMime === 'application/pdf') return 'pdf'
    if (DOCUMENT_MIME_TYPES.has(normalizedMime)) return 'document'
    if (normalizedMime.startsWith('text/')) return 'text'
    if (normalizedMime.includes('markdown')) return 'markdown'
  }

  const extension = getFileExtension(fileName)
  if (extension) {
    if (IMAGE_EXTENSIONS.has(extension)) return 'image'
    if (VIDEO_EXTENSIONS.has(extension)) return 'video'
    if (AUDIO_EXTENSIONS.has(extension)) return 'audio'
    if (extension === 'pdf') return 'pdf'
    if (MARKDOWN_EXTENSIONS.has(extension)) return 'markdown'
    if (TEXT_EXTENSIONS.has(extension)) return 'text'
    if (DOCUMENT_EXTENSIONS.has(extension)) return 'document'
  }

  return 'unknown'
}

export function shouldOpenInPreviewViewport(mediaType: MediaType): boolean {
  return (
    mediaType === 'image'
    || mediaType === 'video'
    || mediaType === 'audio'
    || mediaType === 'pdf'
    || mediaType === 'document'
  )
}

export function trimPreviewText(content: string): TrimmedPreviewText {
  if (content.length <= TEXT_PREVIEW_CHAR_LIMIT) {
    return { preview: content, truncated: false }
  }
  return {
    preview: content.slice(0, TEXT_PREVIEW_CHAR_LIMIT),
    truncated: true,
  }
}

export function extractBase64PayloadFromDataUrl(dataUrl: string | null): {
  mimeType: string | null
  base64: string | null
} {
  if (!dataUrl) {
    return { mimeType: null, base64: null }
  }
  const match = dataUrl.match(/^data:([^;,]+)?(?:;charset=[^;,]+)?;base64,(.+)$/i)
  if (!match) {
    return { mimeType: null, base64: null }
  }
  return {
    mimeType: match[1] || null,
    base64: match[2] || null,
  }
}

export function resolveTransportablePreviewUrl(url: string | null): string | null {
  if (!url) return null
  const trimmed = url.trim()
  if (!trimmed || trimmed.startsWith('blob:') || trimmed.startsWith('file:')) return null
  return trimmed
}

export function resolvePreviewAttachmentMime(params: {
  mimeType: string | null
  mediaType: MediaType
  fileName: string | null
}): string | null {
  const explicitMime = asString(params.mimeType)
  if (explicitMime) return explicitMime

  switch (params.mediaType) {
    case 'image':
      return 'image/png'
    case 'video':
      return 'video/mp4'
    case 'audio':
      return 'audio/mpeg'
    case 'pdf':
      return 'application/pdf'
    case 'markdown':
      return 'text/markdown'
    case 'text':
      return 'text/plain'
    case 'document': {
      const extension = getFileExtension(params.fileName)
      switch (extension) {
        case 'doc':
        case 'dot':
          return 'application/msword'
        case 'docx':
          return 'application/vnd.openxmlformats-officedocument.wordprocessingml.document'
        case 'docm':
          return 'application/vnd.ms-word.document.macroEnabled.12'
        case 'dotx':
          return 'application/vnd.openxmlformats-officedocument.wordprocessingml.template'
        case 'dotm':
          return 'application/vnd.ms-word.template.macroEnabled.12'
        case 'xls':
          return 'application/vnd.ms-excel'
        case 'xlsx':
          return 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
        case 'xlsm':
          return 'application/vnd.ms-excel.sheet.macroEnabled.12'
        case 'xlsb':
          return 'application/vnd.ms-excel.sheet.binary.macroEnabled.12'
        case 'xlt':
          return 'application/vnd.ms-excel'
        case 'xltx':
          return 'application/vnd.openxmlformats-officedocument.spreadsheetml.template'
        case 'xltm':
          return 'application/vnd.ms-excel.template.macroEnabled.12'
        case 'ppt':
        case 'pps':
          return 'application/vnd.ms-powerpoint'
        case 'pptx':
          return 'application/vnd.openxmlformats-officedocument.presentationml.presentation'
        case 'pptm':
          return 'application/vnd.ms-powerpoint.presentation.macroEnabled.12'
        case 'ppsx':
          return 'application/vnd.openxmlformats-officedocument.presentationml.slideshow'
        case 'ppsm':
          return 'application/vnd.ms-powerpoint.slideshow.macroEnabled.12'
        case 'pot':
          return 'application/vnd.ms-powerpoint'
        case 'potx':
          return 'application/vnd.openxmlformats-officedocument.presentationml.template'
        case 'potm':
          return 'application/vnd.ms-powerpoint.template.macroEnabled.12'
        case 'rtf':
          return 'application/rtf'
        case 'odt':
          return 'application/vnd.oasis.opendocument.text'
        case 'ott':
          return 'application/vnd.oasis.opendocument.text-template'
        case 'ods':
          return 'application/vnd.oasis.opendocument.spreadsheet'
        case 'ots':
          return 'application/vnd.oasis.opendocument.spreadsheet-template'
        case 'odp':
          return 'application/vnd.oasis.opendocument.presentation'
        case 'otp':
          return 'application/vnd.oasis.opendocument.presentation-template'
        case 'hwp':
          return 'application/x-hwp'
        case 'hwpx':
          return 'application/vnd.hancom.hwpx'
        default:
          return 'application/octet-stream'
      }
    }
    default:
      return null
  }
}
