import { getFileNameFromPath, inferMediaType, shouldOpenInPreviewViewport } from './slots/preview/utils'

export interface ResolveFilePathViewportOpenTargetParams {
  path: string
  fileName?: string | null
  fileSize?: number | null
}

export interface FilePathViewportOpenTarget {
  slotType: 'preview' | 'file'
  initialState: Record<string, unknown>
  title: string
}

function normalizeTitle(fileName: string | null | undefined, path: string): string {
  const trimmedName = typeof fileName === 'string' ? fileName.trim() : ''
  return trimmedName || getFileNameFromPath(path) || path
}

export function resolveFilePathViewportOpenTarget({
  path,
  fileName,
  fileSize,
}: ResolveFilePathViewportOpenTargetParams): FilePathViewportOpenTarget {
  const title = normalizeTitle(fileName, path)
  const mediaType = inferMediaType({
    explicitType: null,
    mimeType: null,
    fileName: title,
  })

  if (shouldOpenInPreviewViewport(mediaType)) {
    const initialState: Record<string, unknown> = {
      filePath: path,
      file_path: path,
      media_type: mediaType,
    }

    if (typeof fileSize === 'number' && Number.isFinite(fileSize)) {
      initialState.file_size = fileSize
    }

    return {
      slotType: 'preview',
      initialState,
      title,
    }
  }

  return {
    slotType: 'file',
    initialState: { filePath: path },
    title,
  }
}
