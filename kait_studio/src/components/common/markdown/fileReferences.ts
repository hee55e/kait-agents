import { getFileNameFromPath, inferMediaType } from '../../viewport/slots/preview/utils'

export type MarkdownFileReferenceKind =
  | 'image'
  | 'video'
  | 'audio'
  | 'pdf'
  | 'document'
  | 'markdown'
  | 'code'
  | 'html'
  | 'text'
  | 'file'


export type MarkdownFileReferenceAction = 'open' | 'reveal'

export interface MarkdownFileReference {
  raw: string
  path: string
  displayPath: string
  href: string
  fileName: string
  extension: string | null
  typeLabel: string
  kind: MarkdownFileReferenceKind

  action: MarkdownFileReferenceAction
  lineNumber?: number
}


export type MarkdownFileReferenceSyntax = 'literal' | 'markdown-destination'

export interface ResolveMarkdownFileReferenceOptions {
  syntax?: MarkdownFileReferenceSyntax
}

const INTERNAL_WEB_PATH_PREFIXES = [
  '/api/',
  '/files/',
  '/assets/',
  '/static/',
  '/favicon',
]

const KAIT_FILE_REFERENCE_PREFIX = '#kait-file:'

const KAIT_REVEAL_REFERENCE_PREFIX = '#kait-reveal:'

const KNOWN_CODE_EXTENSIONS = new Set([
  'astro',
  'bash',
  'bat',
  'c',
  'cjs',
  'clj',
  'cmd',
  'cpp',
  'cs',
  'css',
  'cts',
  'dart',
  'go',
  'h',
  'hpp',
  'java',
  'js',
  'jsx',
  'kt',
  'lua',
  'mjs',
  'mts',
  'php',
  'ps1',
  'py',
  'rb',
  'rs',
  'scss',
  'sh',
  'sql',
  'svelte',
  'swift',
  'tsx',
  'ts',
  'vue',
])

const KNOWN_TEXT_EXTENSIONS = new Set([
  'csv',
  'env',
  'ini',
  'json',
  'jsonl',
  'log',
  'toml',
  'txt',
  'xml',
  'yaml',
  'yml',
])

const KNOWN_ARTIFACT_EXTENSIONS = new Set([
  ...KNOWN_CODE_EXTENSIONS,
  ...KNOWN_TEXT_EXTENSIONS,
  'avif',
  'bmp',
  'doc',
  'docx',
  'gif',
  'htm',
  'html',
  'ico',
  'jpeg',
  'jpg',
  'm4a',
  'm4v',
  'markdown',
  'md',
  'mdx',
  'mov',
  'mp3',
  'mp4',
  'ogg',
  'pdf',
  'png',
  'ppt',
  'pptx',
  'rtf',
  'svg',
  'tsv',
  'wav',
  'webm',
  'webp',
  'xls',
  'xlsx',
])

function stripSymmetricWrapper(value: string): string {
  const trimmed = value.trim()
  if (trimmed.length < 2) return trimmed

  const first = trimmed[0]
  const last = trimmed[trimmed.length - 1]
  if (
    (first === '"' && last === '"')
    || (first === "'" && last === "'")
    || (first === '`' && last === '`')
    || (first === '<' && last === '>')
  ) {
    return trimmed.slice(1, -1).trim()
  }
  return trimmed
}

function trimTrailingPunctuation(value: string): string {
  let next = value.trim()
  while (/[),.;\]]$/.test(next)) {
    next = next.slice(0, -1).trimEnd()
  }
  return next
}

function splitLineSuffix(value: string): { path: string; lineNumber?: number } {
  const match = value.match(/^(.+\.[A-Za-z0-9][A-Za-z0-9_-]{0,11}):([1-9][0-9]*)$/)
  if (!match) return { path: value }
  return {
    path: match[1],
    lineNumber: Number(match[2]),
  }
}

function decodeKaitPathReferenceHref(value: string, prefix: string): string | null {
  if (!value.startsWith(prefix)) return null

  try {
    const decoded = decodeURIComponent(value.slice(prefix.length))
    return decoded.trim() || null
  } catch {
    return null
  }
}


function hasUnsafeFilesystemControlCharacters(value: string): boolean {
  for (let index = 0; index < value.length; index++) {
    const charCode = value.charCodeAt(index)
    if (charCode <= 0x1f || charCode === 0x7f) return true
  }
  return false
}

function decodeMarkdownDestinationPath(value: string): string | null {
  try {
    const decoded = decodeURIComponent(value)
    if (!decoded || hasUnsafeFilesystemControlCharacters(decoded)) return null
    return decoded
  } catch {
    return null
  }
}

function canonicalizeFilesystemPath(value: string): string {
  if (isWindowsAbsolutePath(value) || isUncPath(value)) {
    return value.replace(/\//g, '\\')
  }
  return value
}

export function toMarkdownFileReferenceTransportHref(
  reference: Pick<MarkdownFileReference, 'displayPath'> & Partial<Pick<MarkdownFileReference, 'action'>>
): string {
  const prefix = reference.action === 'reveal'
    ? KAIT_REVEAL_REFERENCE_PREFIX
    : KAIT_FILE_REFERENCE_PREFIX
  return `${prefix}${encodeURIComponent(reference.displayPath)}`
}

function isFileUrl(value: string): boolean {
  return /^file:/i.test(value)
}

function fileUrlToPath(value: string): string | null {
  try {
    const parsed = new URL(value)
    if (parsed.protocol !== 'file:') return null

    const decodedPathname = decodeURIComponent(parsed.pathname || '')
    if (parsed.host) {
      const uncPath = `//${parsed.host}${decodedPathname}`
      return uncPath.replace(/\//g, '\\')
    }

    if (/^\/[A-Za-z]:\//.test(decodedPathname)) {
      return decodedPathname.slice(1).replace(/\//g, '\\')
    }

    return decodedPathname || null
  } catch {
    return null
  }
}

function isWindowsAbsolutePath(value: string): boolean {
  return /^[A-Za-z]:[\\/]/.test(value)
}

function isUncPath(value: string): boolean {
  return /^(?:\\\\|\/\/)[^\\/]+[\\/][^\\/]+/.test(value)
}

function isPosixAbsolutePath(value: string): boolean {
  if (!value.startsWith('/')) return false
  const lowered = value.toLowerCase()
  return !INTERNAL_WEB_PATH_PREFIXES.some((prefix) => lowered.startsWith(prefix))
}

/** A trailing separator is the only reliable signal that a path names a directory. */
function hasTrailingSeparator(value: string): boolean {
  return /[\\/]$/.test(value)
}

function stripTrailingSeparators(value: string): string {
  let next = value
  while (next.length > 1 && hasTrailingSeparator(next)) next = next.slice(0, -1)
  return next
}

function isRelativeFilePath(value: string): boolean {
  if (value.startsWith('/') || value.startsWith('\\')) return false
  return /^\.{1,2}[\\/]/.test(value) || /^[^\s<>:"|?*]+[\\/]/.test(value)
}

function hasPathSeparator(value: string): boolean {
  return /[\\/]/.test(value)
}

function getExtension(fileName: string): string | null {
  const match = fileName.match(/\.([A-Za-z0-9][A-Za-z0-9_-]{0,11})$/)
  return match ? match[1].toLowerCase() : null
}

function isLikelyFilePath(value: string, extension: string | null): boolean {
  if (!extension) return false

  if (isFileUrl(value)) return true
  if (isWindowsAbsolutePath(value)) return true
  if (isUncPath(value)) return true
  if (isPosixAbsolutePath(value)) return true

  if (!hasPathSeparator(value)) return false
  if (!isRelativeFilePath(value)) return false
  return KNOWN_ARTIFACT_EXTENSIONS.has(extension)
}

function toFileReferenceHref(path: string, originalValue: string): string {
  if (isFileUrl(originalValue)) return originalValue

  const slashPath = path.replace(/\\/g, '/')
  if (/^[A-Za-z]:\//.test(slashPath)) {
    return `file:///${encodeURI(slashPath)}`
  }
  if (slashPath.startsWith('//')) {
    return `file:${encodeURI(slashPath)}`
  }
  if (slashPath.startsWith('/')) {
    return `file://${encodeURI(slashPath)}`
  }

  return `#kait-file:${encodeURIComponent(path)}`
}

function resolveKind(fileName: string, extension: string | null): MarkdownFileReferenceKind {
  if (extension === 'html' || extension === 'htm') return 'html'
  if (extension && KNOWN_CODE_EXTENSIONS.has(extension)) return 'code'
  if (extension === 'md' || extension === 'markdown' || extension === 'mdx') return 'markdown'
  if (extension && KNOWN_TEXT_EXTENSIONS.has(extension)) return 'text'

  const mediaType = inferMediaType({
    explicitType: null,
    mimeType: null,
    fileName,
  })

  if (
    mediaType === 'image'
    || mediaType === 'video'
    || mediaType === 'audio'
    || mediaType === 'pdf'
    || mediaType === 'document'
  ) {
    return mediaType
  }

  return 'file'
}

function resolveTypeLabel(kind: MarkdownFileReferenceKind, extension: string | null): string {
  if (extension === 'htm') return 'HTML'
  if (extension) return extension.toUpperCase()

  switch (kind) {
    case 'image':
      return 'IMAGE'
    case 'video':
      return 'VIDEO'
    case 'audio':
      return 'AUDIO'
    case 'pdf':
      return 'PDF'
    case 'document':
      return 'DOC'
    case 'markdown':
      return 'MD'
    case 'code':
      return 'CODE'
    case 'html':
      return 'HTML'
    case 'text':
      return 'TEXT'
    default:
      return 'FILE'
  }
}

export function resolveMarkdownFileReference(
  rawValue: string | null | undefined,
  options: ResolveMarkdownFileReferenceOptions = {}
): MarkdownFileReference | null {
  if (!rawValue) return null

  const original = String(rawValue)
  const unwrapped = stripSymmetricWrapper(trimTrailingPunctuation(original))
  if (!unwrapped || hasUnsafeFilesystemControlCharacters(unwrapped)) return null

  const isFileTransportReference = unwrapped.startsWith(KAIT_FILE_REFERENCE_PREFIX)
  const isRevealTransportReference = unwrapped.startsWith(KAIT_REVEAL_REFERENCE_PREFIX)
  const isTransportReference = isFileTransportReference || isRevealTransportReference
  const transportedPath = isFileTransportReference
    ? decodeKaitPathReferenceHref(unwrapped, KAIT_FILE_REFERENCE_PREFIX)
    : isRevealTransportReference
      ? decodeKaitPathReferenceHref(unwrapped, KAIT_REVEAL_REFERENCE_PREFIX)
      : null
  if (isTransportReference && !transportedPath) return null

  const fileUrl = isFileUrl(unwrapped)
  const decodedFileUrlPath = fileUrl ? fileUrlToPath(unwrapped) : null
  if (fileUrl && !decodedFileUrlPath) return null

  const markdownDestinationPath = (
    !isTransportReference
    && !fileUrl
    && options.syntax === 'markdown-destination'
  )
    ? decodeMarkdownDestinationPath(unwrapped)
    : null
  if (
    options.syntax === 'markdown-destination'
    && !isTransportReference
    && !fileUrl
    && !markdownDestinationPath
  ) return null

  const candidate = canonicalizeFilesystemPath(
    transportedPath || decodedFileUrlPath || markdownDestinationPath || unwrapped
  )
  if (!candidate || hasUnsafeFilesystemControlCharacters(candidate)) return null

  const { path: rawPath, lineNumber } = splitLineSuffix(candidate)
  // A directory carries no extension, so extension-based detection would reject it and the
  // caller would fall back to a raw anchor. A raw `file://` anchor navigates the whole
  // application window away from the app shell, which is unrecoverable from the UI.
  // Directories therefore resolve as reveal references, exactly like `#kait-reveal:`.
  const isDirectory = !lineNumber && hasTrailingSeparator(rawPath)
  const path = isDirectory ? stripTrailingSeparators(rawPath) : rawPath
  const fileName = getFileNameFromPath(path) || ''
  if (!fileName) return null

  const extension = isDirectory ? null : getExtension(fileName)
  const isRevealableAbsolutePath = (isRevealTransportReference || isDirectory) && (
    isWindowsAbsolutePath(path)
    || isUncPath(path)
    || isPosixAbsolutePath(path)
  )
  if (isDirectory && !isRevealableAbsolutePath) return null
  if (!isRevealableAbsolutePath && !isLikelyFilePath(path, extension)) return null

  const kind = resolveKind(fileName, extension)
  const action: MarkdownFileReferenceAction = (isRevealTransportReference || isDirectory) ? 'reveal' : 'open'
  return {
    raw: original,
    path,
    displayPath: candidate,
    href: action === 'reveal'
      ? `${KAIT_REVEAL_REFERENCE_PREFIX}${encodeURIComponent(path)}`
      : toFileReferenceHref(
          path,
          transportedPath || (fileUrl && lineNumber) ? path : unwrapped
        ),
    fileName,
    extension,
    typeLabel: resolveTypeLabel(kind, extension),
    kind,

    action,
    ...(lineNumber ? { lineNumber } : {}),
  }
}
