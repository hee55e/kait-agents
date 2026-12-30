import type { DropAnalysis, DetectedProject } from '../../utils/projectDetector'
import { DOCUMENT_EXTENSIONS as PREVIEW_DOCUMENT_EXTENSIONS, DOCUMENT_MIME_TYPES } from './slots/preview/constants'

export type PreviewMediaType = 'image' | 'video' | 'audio' | 'pdf' | 'document' | 'unknown'

export interface DroppedFileDescriptor {
  file: File
  name: string
  mimeType: string | null
  size: number
  path?: string
}

export interface ProjectDropTarget {
  kind: 'project'
  project: DetectedProject
}

export interface FileDropTarget {
  kind: 'file' | 'preview'
  file: DroppedFileDescriptor
  previewMediaType: PreviewMediaType
}

export type DropOpenTarget = ProjectDropTarget | FileDropTarget

const IMAGE_EXTENSIONS = new Set(['.png', '.jpg', '.jpeg', '.gif', '.svg', '.webp', '.bmp', '.ico', '.tiff', '.avif'])
const VIDEO_EXTENSIONS = new Set(['.mp4', '.webm', '.ogg', '.mov', '.avi', '.mkv', '.wmv', '.m4v'])
const AUDIO_EXTENSIONS = new Set(['.mp3', '.wav', '.ogg', '.m4a', '.flac', '.aac', '.wma'])
const PDF_EXTENSIONS = new Set(['.pdf'])
const DOCUMENT_EXTENSIONS = new Set([...PREVIEW_DOCUMENT_EXTENSIONS].map((extension) => `.${extension}`))
function getExtension(fileName: string): string | null {
  const dotIndex = fileName.lastIndexOf('.')
  if (dotIndex < 0) return null
  return fileName.slice(dotIndex).toLowerCase()
}

export function inferPreviewMediaType(file: Pick<DroppedFileDescriptor, 'name' | 'mimeType'>): PreviewMediaType {
  const mime = (file.mimeType || '').toLowerCase().trim()
  if (mime.startsWith('image/')) return 'image'
  if (mime.startsWith('video/')) return 'video'
  if (mime.startsWith('audio/')) return 'audio'
  if (mime === 'application/pdf') return 'pdf'
  if (DOCUMENT_MIME_TYPES.has(mime)) {
    return 'document'
  }

  const extension = getExtension(file.name)
  if (!extension) return 'unknown'
  if (IMAGE_EXTENSIONS.has(extension)) return 'image'
  if (VIDEO_EXTENSIONS.has(extension)) return 'video'
  if (AUDIO_EXTENSIONS.has(extension)) return 'audio'
  if (PDF_EXTENSIONS.has(extension)) return 'pdf'
  if (DOCUMENT_EXTENSIONS.has(extension)) return 'document'
  return 'unknown'
}

function isProjectTarget(project: DetectedProject): boolean {
  const hasDirectory = project.files.some((entry) => entry.isDirectory)
  const actualFileCount = project.files.filter((entry) => !entry.isDirectory).length
  return hasDirectory || actualFileCount > 1
}

export function resolveDropOpenTarget(
  analysis: DropAnalysis,
  droppedFiles: DroppedFileDescriptor[],
): DropOpenTarget | null {
  if (analysis.isSupported && analysis.project && isProjectTarget(analysis.project)) {
    return {
      kind: 'project',
      project: analysis.project,
    }
  }

  const firstFile = droppedFiles[0]
  if (!firstFile) return null

  const previewMediaType = inferPreviewMediaType(firstFile)
  if (previewMediaType !== 'unknown') {
    return {
      kind: 'preview',
      file: firstFile,
      previewMediaType,
    }
  }

  return {
    kind: 'file',
    file: firstFile,
    previewMediaType: 'unknown',
  }
}
