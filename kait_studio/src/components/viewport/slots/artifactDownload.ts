import type { ArtifactType } from './ArtifactSkeleton'

interface ArtifactDownloadOptions {
  artifactType: ArtifactType
  content: string
  language?: string
  title?: string
}

interface ArtifactDownloadPayload {
  blob: Blob
  fileName: string
}

const DEFAULT_FILE_NAME = 'artifact'

const ARTIFACT_EXTENSION_MAP: Record<ArtifactType, string> = {
  app: 'tsx',
  code: 'txt',
  html: 'html',
  mermaid: 'mmd',
  react: 'tsx',
  svg: 'svg',
}

const LANGUAGE_EXTENSION_MAP: Record<string, string> = {
  bash: 'sh',
  css: 'css',
  html: 'html',
  javascript: 'js',
  js: 'js',
  json: 'json',
  jsx: 'jsx',
  markdown: 'md',
  md: 'md',
  mermaid: 'mmd',
  py: 'py',
  python: 'py',
  shell: 'sh',
  sql: 'sql',
  svg: 'svg',
  text: 'txt',
  ts: 'ts',
  tsx: 'tsx',
  typescript: 'ts',
  xml: 'xml',
  yaml: 'yml',
  yml: 'yml',
}

function sanitizeBaseName(value: string | undefined): string {
  const trimmed = typeof value === 'string' ? value.trim() : ''
  const normalized = trimmed.replace(/[^a-zA-Z0-9\uAC00-\uD7A3._-]+/g, '_').replace(/^_+|_+$/g, '')
  return normalized || DEFAULT_FILE_NAME
}

function normalizeExtension(value: string | null | undefined): string | null {
  if (typeof value !== 'string') return null
  const trimmed = value.trim().replace(/^\.+/, '').toLowerCase()
  return trimmed || null
}

function splitFileName(fileName: string): { baseName: string; extension: string | null } {
  const trimmed = fileName.trim()
  const lastDot = trimmed.lastIndexOf('.')
  if (lastDot <= 0 || lastDot === trimmed.length - 1) {
    return { baseName: trimmed, extension: null }
  }

  return {
    baseName: trimmed.slice(0, lastDot),
    extension: normalizeExtension(trimmed.slice(lastDot + 1)),
  }
}

export function resolveArtifactSourceExtension(artifactType: ArtifactType, language?: string): string {
  if (artifactType === 'code') {
    const normalizedLanguage = normalizeExtension(language)
    if (normalizedLanguage && LANGUAGE_EXTENSION_MAP[normalizedLanguage]) {
      return LANGUAGE_EXTENSION_MAP[normalizedLanguage]
    }
  }

  return ARTIFACT_EXTENSION_MAP[artifactType] || 'txt'
}

function resolveArtifactSourceMimeType(artifactType: ArtifactType): string {
  if (artifactType === 'svg') return 'image/svg+xml;charset=utf-8'
  if (artifactType === 'html') return 'text/html;charset=utf-8'
  return 'text/plain;charset=utf-8'
}

export function resolveArtifactDownloadName({
  artifactType,
  language,
  title,
}: Pick<ArtifactDownloadOptions, 'artifactType' | 'language' | 'title'>): string {
  const desiredExtension = resolveArtifactSourceExtension(artifactType, language)
  const { baseName } = splitFileName(sanitizeBaseName(title))
  return `${sanitizeBaseName(baseName)}.${desiredExtension}`
}

export function createArtifactDownloadPayload({
  artifactType,
  content,
  language,
  title,
}: ArtifactDownloadOptions): ArtifactDownloadPayload {
  return {
    blob: new Blob([content], { type: resolveArtifactSourceMimeType(artifactType) }),
    fileName: resolveArtifactDownloadName({ artifactType, language, title }),
  }
}
